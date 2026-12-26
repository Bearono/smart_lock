"""Build an isolated development APK or a signer-verified, upgradeable release APK."""

import argparse
import hashlib
import ipaddress
import json
import os
import re
from pathlib import Path
import subprocess
import shutil
import ssl
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parent
ANDROID = "http://schemas.android.com/apk/res/android"
ET.register_namespace("android", ANDROID)


def validate_endpoint(value):
    """Reject origins that the mobile client cannot use before packaging resources."""
    invalid = "Endpoint must be a credential-free HTTPS origin"
    if len(value) > 512 or re.search(r"[\s\x00-\x1f\x7f\\?#%]", value):
        raise ValueError(invalid)
    origin = urlsplit(value)
    host = origin.hostname
    if (
        origin.scheme != "https"
        or not host
        or not origin.netloc.isascii()
        or origin.username is not None
        or origin.netloc.endswith(":")
        or origin.path not in ("", "/")
        or origin.port == 0
    ):
        raise ValueError(invalid)
    if ":" in host:
        ipaddress.IPv6Address(host)
        host = f"[{host}]"
    elif re.fullmatch(r"[0-9.]+", host):
        ipaddress.IPv4Address(host)
    elif not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
        for part in host.removesuffix(".").split(".")
    ):
        raise ValueError(invalid)
    port = f":{origin.port}" if origin.port not in (None, 443) else ""
    return f"https://{host}{port}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jdk", type=Path, required=True)
    parser.add_argument("--sdk", type=Path, default=ROOT / ".tools/sdk")
    parser.add_argument(
        "--release", action="store_true", help="Build the upgradeable distribution package"
    )
    parser.add_argument(
        "--keystore", type=Path, help="Existing distribution keystore (release only)"
    )
    parser.add_argument("--key-alias", help="Distribution signing alias (release only)")
    parser.add_argument(
        "--ca-cert", type=Path, help="Public course CA for this APK only; no OS trust change"
    )
    parser.add_argument("--endpoint", default="", help="Optional initial HTTPS service origin")
    args = parser.parse_args()
    version_file = ROOT / "version.properties"
    version = dict(
        line.split("=", 1) for line in version_file.read_text(encoding="ascii").splitlines()
    )
    if args.release:
        if not args.keystore or not args.keystore.is_file() or not args.key_alias:
            parser.error("Release requires an existing --keystore and --key-alias")
        if not all(
            os.environ.get(name) for name in ("SMARTLOCK_STORE_PASSWORD", "SMARTLOCK_KEY_PASSWORD")
        ):
            parser.error(
                "Provide SMARTLOCK_STORE_PASSWORD and SMARTLOCK_KEY_PASSWORD through the environment"
            )
    elif args.keystore or args.key_alias:
        parser.error("Distribution signing options require --release")
    if args.endpoint:
        args.endpoint = validate_endpoint(args.endpoint)
    ca_bytes = None
    if args.ca_cert:
        ca_bytes = args.ca_cert.read_bytes()
        if (
            len(ca_bytes) > 16384
            or ca_bytes.count(b"-----BEGIN CERTIFICATE-----") != 1
            or not ca_bytes.strip().startswith(b"-----BEGIN CERTIFICATE-----")
            or not ca_bytes.strip().endswith(b"-----END CERTIFICATE-----")
            or b"PRIVATE KEY" in ca_bytes
        ):
            raise ValueError("Expected one public PEM CA certificate, never a private key")
        ssl.create_default_context().load_verify_locations(cadata=ca_bytes.decode("ascii"))
    tools = args.sdk.resolve() / "build-tools/36.0.0"
    platform = args.sdk.resolve() / "platforms/android-36/android.jar"
    jdk = args.jdk.resolve() / "bin"
    suffix = ".exe" if os.name == "nt" else ""
    java, javac, keytool = (jdk / (name + suffix) for name in ("java", "javac", "keytool"))
    aapt2, zipalign = (tools / (name + suffix) for name in ("aapt2", "zipalign"))
    for required in (javac, java, keytool, aapt2, zipalign, platform):
        if not required.is_file():
            raise FileNotFoundError(required)
    build = ROOT / "app/build/sdk"
    classes, dex, generated, resources_dir = (
        build / name for name in ("classes", "dex", "generated", "res")
    )
    for path in (classes, dex, generated, resources_dir):
        path.resolve().relative_to((ROOT / "app/build").resolve())
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(parents=True, exist_ok=True)

    def run(*command):
        subprocess.run([str(part) for part in command], cwd=ROOT, check=True)

    shutil.copytree(ROOT / "app/src/main/res", resources_dir, dirs_exist_ok=True)
    strings = ET.parse(resources_dir / "values/strings.xml")
    strings.find("./string[@name='default_service_url']").text = args.endpoint
    app_name = strings.find("./string[@name='app_name']")
    if not args.release:
        app_name.text += " 开发版"
    strings.write(resources_dir / "values/strings.xml", encoding="utf-8", xml_declaration=True)
    if ca_bytes:
        (resources_dir / "raw").mkdir(exist_ok=True)
        (resources_dir / "raw/course_ca.pem").write_bytes(ca_bytes)
        network = ET.parse(resources_dir / "xml/network_security_config.xml")
        anchors = network.find("base-config/trust-anchors")
        ET.SubElement(anchors, "certificates", {"src": "@raw/course_ca"})
        network.write(
            resources_dir / "xml/network_security_config.xml",
            encoding="utf-8",
            xml_declaration=True,
        )
    manifest = ET.parse(ROOT / "app/src/main/AndroidManifest.xml")
    manifest.getroot().set("package", "org.smartlock.course")
    application = manifest.getroot().find("application")
    application.set(f"{{{ANDROID}}}debuggable", "false" if args.release else "true")
    manifest.write(build / "AndroidManifest.xml", encoding="utf-8", xml_declaration=True)
    run(aapt2, "compile", "--dir", resources_dir, "-o", build / "resources.zip")
    package_name = "org.smartlock.course" if args.release else "org.smartlock.course.dev"
    run(
        aapt2,
        "link",
        "-o",
        build / "resources.apk",
        "-I",
        platform,
        "--manifest",
        build / "AndroidManifest.xml",
        "--min-sdk-version",
        "26",
        "--target-sdk-version",
        "36",
        "--version-code",
        version["versionCode"],
        "--version-name",
        version["versionName"],
        "--rename-manifest-package",
        package_name,
        "--java",
        generated,
        build / "resources.zip",
    )
    sources = sorted((ROOT / "app/src/main/java").rglob("*.java")) + sorted(
        generated.rglob("*.java")
    )
    run(
        javac,
        "-Xlint:all",
        "-Werror",
        "--release",
        "17",
        "-encoding",
        "UTF-8",
        "-cp",
        platform,
        "-d",
        classes,
        *sources,
    )
    # Only this compilation's classes are included; removed source classes cannot leak from a prior build.
    expected_packages = {"org/smartlock/course"}
    class_files = sorted(classes.rglob("*.class"))
    with zipfile.ZipFile(build / "classes.jar", "w", zipfile.ZIP_DEFLATED) as output:
        source_stems = {source.stem for source in sources}
        for path in class_files:
            relative = path.relative_to(classes).as_posix()
            if (
                str(Path(relative).parent).replace("\\", "/") in expected_packages
                and path.stem.split("$")[0] in source_stems
            ):
                output.write(path, relative)
    run(
        java,
        "-cp",
        tools / "lib/d8.jar",
        "com.android.tools.r8.D8",
        "--lib",
        platform,
        "--min-api",
        "26",
        "--output",
        dex,
        build / "classes.jar",
    )
    with (
        zipfile.ZipFile(build / "resources.apk") as resources,
        zipfile.ZipFile(build / "unsigned.apk", "w") as output,
    ):
        for entry in resources.infolist():
            output.writestr(entry, resources.read(entry.filename))
        for file in sorted(dex.glob("classes*.dex")):
            output.write(file, file.name)
    run(zipalign, "-f", "4", build / "unsigned.apk", build / "aligned.apk")
    key = args.keystore.resolve() if args.release else ROOT / ".tools/development.keystore"
    if not args.release and not key.exists():
        key.parent.mkdir(parents=True, exist_ok=True)
        run(
            keytool,
            "-genkeypair",
            "-keystore",
            key,
            "-storepass",
            "android",
            "-keypass",
            "android",
            "-alias",
            "androiddebugkey",
            "-keyalg",
            "RSA",
            "-keysize",
            "2048",
            "-validity",
            "3650",
            "-dname",
            "CN=Android Debug,O=Android,C=US",
        )
    kind = "release" if args.release else "debug"
    apk = ROOT / f"app/build/outputs/apk/{kind}/app-{kind}.apk"
    apk.parent.mkdir(parents=True, exist_ok=True)
    run(
        java,
        "-jar",
        tools / "lib/apksigner.jar",
        "sign",
        "--ks",
        key,
        "--ks-pass",
        "env:SMARTLOCK_STORE_PASSWORD" if args.release else "pass:android",
        "--ks-key-alias",
        args.key_alias if args.release else "androiddebugkey",
        "--key-pass",
        "env:SMARTLOCK_KEY_PASSWORD" if args.release else "pass:android",
        "--out",
        build / "signed.apk",
        build / "aligned.apk",
    )
    signed = build / "signed.apk"
    verification = subprocess.check_output(
        [java, "-jar", tools / "lib/apksigner.jar", "verify", "--verbose", "--print-certs", signed],
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    print(verification)
    signers = re.findall(
        r"^Signer #\d+ certificate SHA-256 digest: ([a-f0-9]{64})$", verification, re.M
    )
    if len(signers) != 1 or (args.release and signers[0] != version["signerSha256"]):
        raise ValueError("Signing certificate does not match the distribution identity")
    badging = subprocess.check_output([aapt2, "dump", "badging", signed], encoding="utf-8")
    metadata = f"package: name='{package_name}' versionCode='{version['versionCode']}' versionName='{version['versionName']}'"
    if (
        not badging.startswith(metadata)
        or f"application-label:'{app_name.text}'" not in badging.splitlines()
        or ("application-debuggable" in badging.splitlines()) == args.release
    ):
        raise ValueError("Packaged application identity, version or debugging mode is incorrect")
    config = subprocess.check_output(
        [aapt2, "dump", "xmltree", signed, "--file", "res/xml/network_security_config.xml"],
        encoding="utf-8",
    )
    anchors = re.findall(r"^\s*A: src=(\S+)", config, re.M)
    if (
        anchors.count('"system"') != 1
        or len(anchors) != (2 if ca_bytes else 1)
        or any(
            anchor != '"system"' and not re.fullmatch(r"@0x[0-9a-fA-F]+", anchor)
            for anchor in anchors
        )
        or "cleartextTrafficPermitted=false" not in config
    ):
        raise ValueError("Packaged TLS trust anchors or cleartext policy is incorrect")
    if ca_bytes:
        with zipfile.ZipFile(signed) as contents:
            if contents.read("res/raw/course_ca.pem") != ca_bytes:
                raise ValueError("Packaged course CA differs from the supplied certificate")
    run(zipalign, "-c", "4", signed)
    signed.replace(apk)
    evidence = {
        "apk": apk.name,
        "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
        "bytes": apk.stat().st_size,
        "build_tools": "36.0.0",
        "compile_sdk": 36,
        "min_sdk": 26,
        "target_sdk": 36,
        "type": kind,
        "package": package_name,
        "signer_sha256": signers[0],
        "version": version["versionName"],
        "version_code": int(version["versionCode"]),
        "version_file_sha256": hashlib.sha256(version_file.read_bytes()).hexdigest(),
        "default_endpoint": args.endpoint,
        "course_ca_sha256": hashlib.sha256(ca_bytes).hexdigest() if ca_bytes else None,
        "source_sha256": {
            path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted((ROOT / "app/src/main").rglob("*"))
            if path.is_file()
        },
        "build_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    (apk.parent / "build-evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps({key: evidence[key] for key in ("apk", "sha256", "bytes")}, ensure_ascii=False)
    )


if __name__ == "__main__":
    main()
