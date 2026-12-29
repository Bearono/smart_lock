"""Build an allowlisted source delivery bundle without databases or credentials."""

import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    ".dockerignore",
    ".editorconfig",
    ".gitattributes",
    ".gitignore",
    "README.md",
    "compose.yaml",
    "manage.py",
    "pyproject.toml",
    "requirements-dev.txt",
    "workspace.toml",
    "apps/android/.gitignore",
    "apps/android/README.md",
    "apps/android/app/build.gradle",
    "apps/android/build.gradle",
    "apps/android/build_sdk.py",
    "apps/android/gradle.properties",
    "apps/android/settings.gradle",
    "apps/android/test_jvm.py",
    "apps/android/version.properties",
    "apps/api/README.md",
    "apps/api/app/verification_checks.json",
    "apps/api/config.py",
    "apps/api/requirements.lock",
    "apps/api/requirements.txt",
    "apps/api/run.py",
    "apps/device/README.md",
    "apps/device/requirements.pi.txt",
    "apps/device/requirements.txt",
    "apps/lock_sim/README.md",
    "apps/lock_sim/requirements.txt",
    "apps/web/.gitignore",
    "apps/web/.prettierignore",
    "apps/web/.prettierrc.json",
    "apps/web/README.md",
    "apps/web/eslint.config.mjs",
    "apps/web/index.html",
    "apps/web/package-lock.json",
    "apps/web/package.json",
    "apps/web/tsconfig.json",
    "apps/web/vite.config.mjs",
    "packages/smartlock_protocol/README.md",
    "packages/smartlock_protocol/pyproject.toml",
    "deploy/README.md",
    "deploy/compose/README.md",
    "deploy/compose/server.tls.yaml",
    "deploy/compose/lock-sim.yaml",
    "deploy/compose/device.yaml",
    "deploy/compose/device.tls.yaml",
    "deploy/compose/device.simulator.yaml",
)
TREES = {
    "apps/api/app": {".py"},
    "apps/api/tests": {".py", ".md", ".sh", ".ps1", ".json"},
    "apps/web/src": {".js", ".ts", ".vue", ".css", ".webp"},
    "apps/web/public": {".ico", ".svg", ".webp"},
    "packages/smartlock_protocol/smartlock_protocol": {".py"},
    "apps/device/tests": {".py"},
    "apps/lock_sim": {".py"},
    "apps/lock_sim/static": {".html", ".css", ".js", ".svg"},
    "apps/web/tests": {".cjs"},
    "docs": {".md", ".mmd"},
    ".github": {".yml", ".yaml", ".md"},
    "apps/android/app/src": {".java", ".xml"},
    "deploy/docker": {".Dockerfile"},
    "deploy/nginx": {".conf"},
    "tools": {".py", ".md"},
    "deploy/device_console": {".html", ".css", ".js"},
}


def collect_files():
    files = {ROOT / name for name in FILES}
    for directory, extensions in TREES.items():
        files.update(
            path
            for path in (ROOT / directory).rglob("*")
            if path.is_file()
            and path.suffix in extensions
            and not {"build", "__pycache__", "results"}
            & set(path.relative_to(ROOT / directory).parts)
        )
    # Only source scripts belong here. Never walk operator data in deploy/.
    for directory in ("apps/device", "apps/device/cv/code", "deploy"):
        files.update((ROOT / directory).glob("*.py"))
    for path in files:
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
            raise ValueError(f"Invalid release source: {path}")
        if path.suffix == ".py":
            ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    return sorted(files)


def source_hashes():
    return {
        path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in collect_files()
    }


def source_digest(hashes):
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()


CHECK_NAMES = tuple(
    json.loads((ROOT / "apps/api/app/verification_checks.json").read_text(encoding="utf-8"))
)
PUBLIC_REPORT = "public/security-report.json"
SUMMARY_FIELDS = {
    "created_at",
    "scope",
    "passed",
    "checks",
    "source_digest",
    "git_sha",
    "environment",
    "state",
    "run_id",
}


def validate_manifest(report, hashes):
    """Use the same evidence contract at packaging and offline receipt."""
    if (
        not isinstance(report, dict)
        or set(report) != SUMMARY_FIELDS | {"artifacts", "source_hashes"}
        or report["passed"] is not True
        or report["state"] != "passed"
        or report["source_hashes"] != hashes
        or report["source_digest"] != source_digest(hashes)
        or not isinstance(report["checks"], list)
        or len(report["checks"]) != len(CHECK_NAMES)
        or any(
            not isinstance(item, dict)
            or item.get("name") != name
            or type(item.get("exit_code")) is not int
            or item["exit_code"] != 0
            for item, name in zip(report["checks"], CHECK_NAMES, strict=True)
        )
    ):
        raise ValueError(
            "Run python manage.py verify after the last source change before packaging"
        )
    expected = {name + ".log" for name in CHECK_NAMES} | {PUBLIC_REPORT}
    artifacts = report["artifacts"]
    if (
        not isinstance(artifacts, dict)
        or set(artifacts) != expected
        or not all(is_sha256(value) for value in artifacts.values())
    ):
        raise ValueError("Incomplete verification artifact manifest")


def is_sha256(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def validate_summary(report, raw):
    if hashlib.sha256(raw).hexdigest() != report["artifacts"][PUBLIC_REPORT]:
        raise ValueError("Verification artifact changed: " + PUBLIC_REPORT)
    expected = {key: report[key] for key in SUMMARY_FIELDS}
    if json.dumps(json.loads(raw), sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("Published summary and verification manifest describe different runs")


def release_evidence(evidence, hashes):
    manifest = evidence / "verification.json"
    if manifest.is_symlink():
        raise ValueError("The verification manifest must be a regular file")
    raw = manifest.read_bytes()
    report = json.loads(raw)
    validate_manifest(report, hashes)
    contents = {"verification.json": raw}
    for name, digest in sorted(report["artifacts"].items()):
        path = evidence / name
        if path.is_symlink() or not path.resolve().is_relative_to(evidence):
            raise ValueError(f"Invalid verification artifact: {name}")
        data = path.read_bytes()
        # Full logs can contain machine paths or diagnostic context. Keep them local.
        if name == PUBLIC_REPORT:
            validate_summary(report, data)
            contents[name] = data
        elif hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Verification artifact changed: {name}")
    return contents


def package(archive, evidence=None):
    files = collect_files()
    evidence = Path(evidence).resolve() if evidence is not None else ROOT / "releases/verification"
    hashes = source_hashes()
    verified = release_evidence(evidence, hashes)
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "kind": "software-source-release",
        "excluded": [
            "secrets",
            "databases",
            "personal face templates",
            "CV models",
            "dependencies",
            "build outputs",
        ],
        "files": {},
    }
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=archive.parent) as directory:
        staged = Path(directory) / archive.name
        write_bundle(staged, manifest, files, hashes, verified)
        if (evidence / "verification.json").read_bytes() != verified[
            "verification.json"
        ] or hashes != source_hashes():
            raise ValueError("Verification or source changed during packaging")
        with staged.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        # Publish only a complete archive; a second publisher cannot overwrite it.
        if os.name == "nt":
            staged.rename(archive)
        else:
            os.link(staged, archive)
    archive.with_suffix(archive.suffix + ".sha256").write_text(
        f"{digest}  {archive.name}\n", encoding="ascii"
    )
    print(f"{archive}: {len(files)} files, SHA-256 {digest}")


def write_bundle(archive, manifest, files, hashes, verified):
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED) as bundle:
        for path in files:
            name = path.relative_to(ROOT).as_posix()
            content = path.read_bytes()
            manifest["files"][name] = hashlib.sha256(content).hexdigest()
            if manifest["files"][name] != hashes.get(name):
                raise ValueError(f"Source changed during packaging: {name}")
            bundle.writestr(name, content)
        for relative, content in verified.items():
            name = "verification/" + relative
            manifest["files"][name] = hashlib.sha256(content).hexdigest()
            bundle.writestr(name, content)
        bundle.writestr("RELEASE_MANIFEST.json", json.dumps(manifest, indent=2))
    # Read back every file and compare bytes to the manifest before delivery.
    with zipfile.ZipFile(archive) as bundle:
        for name, digest in manifest["files"].items():
            if hashlib.sha256(bundle.read(name)).hexdigest() != digest:
                raise ValueError(f"Release checksum mismatch: {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--verification",
        type=Path,
        default=ROOT / "releases/verification",
        help="Evidence directory from the matching verify.py run",
    )
    args = parser.parse_args()
    package(args.archive.resolve(), args.verification)
