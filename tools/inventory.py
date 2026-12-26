"""Build an offline CycloneDX inventory of declared, versioned release inputs."""

import argparse
import base64
import json
from pathlib import Path
import re
from urllib.parse import quote

from package_release import ROOT, source_digest, source_hashes

REQUIREMENTS = {
    "apps/api/requirements.lock": None,
    "apps/api/requirements.txt": "-c requirements.lock",
    "apps/lock_sim/requirements.txt": None,
    "apps/device/requirements.pi.txt": None,
    "requirements-dev.txt": "-r apps/api/requirements.txt",
}
PIN = re.compile(r"([A-Za-z0-9._-]+)==([A-Za-z0-9.+]+)")


def pinned_python(root=ROOT):
    packages = {}
    for name, include in REQUIREMENTS.items():
        for raw in (root / name).read_text(encoding="utf-8").splitlines():
            line = raw.partition("#")[0].strip()
            if not line or line == include:
                continue
            pin = PIN.fullmatch(line)
            if not pin:
                raise ValueError(f"Unpinned requirement in {name}")
            package, version = pin.groups()
            key = (re.sub(r"[-_.]+", "-", package).lower(), version)
            sources = packages.setdefault(key, set())
            if name == "apps/api/requirements.txt" and "apps/api/requirements.lock" not in sources:
                raise ValueError(f"Backend requirement missing or different in lockfile: {package}")
            sources.add(name)
    device = "deploy/docker/device.Dockerfile"
    for package, version in PIN.findall((root / device).read_text(encoding="utf-8")):
        key = (re.sub(r"[-_.]+", "-", package).lower(), version)
        packages.setdefault(key, set()).add(device)
    return {key: sorted(value) for key, value in packages.items()}


def npm_components(lock):
    if lock.get("lockfileVersion") != 3 or not lock.get("packages", {}).get(""):
        raise ValueError("Expected the npm v3 lockfile")
    components = {}
    for path, item in lock["packages"].items():
        if not path:
            continue
        name = path.split("node_modules/")[-1]
        version = item["version"]
        filename = name.split("/")[-1] + "-" + version + ".tgz"
        url = f"https://registry.npmjs.org/{name}/-/{filename}"
        if not re.fullmatch(r"(?:@[\w.-]+/)?[\w.-]+", name) or item.get("resolved") != url:
            raise ValueError(f"Unexpected registry or tarball for {name}")
        algo, _, digest = item.get("integrity", "").partition("-")
        if algo != "sha512" or len(raw := base64.b64decode(digest, validate=True)) != 64:
            raise ValueError(f"Missing SHA-512 integrity for {name}")
        purl = f"pkg:npm/{quote(name)}@{quote(version)}"
        component = {
            "type": "library",
            "name": name,
            "version": version,
            "purl": purl,
            "bom-ref": purl,
            "hashes": [{"alg": "SHA-512", "content": raw.hex()}],
        }
        if components.setdefault(purl, component) != component:
            raise ValueError(f"Conflicting npm integrity for {name}")
    if not components:
        raise ValueError("Empty npm inventory")
    return list(components.values())


def build_inputs(root):
    images, actions = {}, {}
    for path in sorted((root / "deploy/docker").glob("*.Dockerfile")):
        for image in re.findall(r"^\s*FROM\s+(\S+)", path.read_text(encoding="utf-8"), re.I | re.M):
            name, _, digest = image.partition("@sha256:")
            if (
                not re.fullmatch("[a-f0-9]{64}", digest)
                or images.setdefault(name, digest) != digest
            ):
                raise ValueError(f"Missing or conflicting image digest in {path.name}")
    for path in sorted((root / ".github/workflows").glob("*.y*ml")):
        for action in re.findall(
            r"^\s*(?:-\s*)?uses:\s*(\S+)", path.read_text(encoding="utf-8"), re.M
        ):
            name, _, commit = action.strip("'\"").partition("@")
            if not re.fullmatch("[a-f0-9]{40}", commit):
                raise ValueError(f"Action without an exact commit in {path.name}")
            actions[action] = {
                "type": "application",
                "name": name,
                "version": commit,
                "bom-ref": "action:" + action,
            }
    if not images or not actions:
        raise ValueError("Missing build inputs")
    return [
        {
            "type": "container",
            "name": name,
            "version": "sha256:" + digest,
            "bom-ref": f"docker:{name}@sha256:{digest}",
            "hashes": [{"alg": "SHA-256", "content": digest}],
        }
        for name, digest in images.items()
    ] + list(actions.values())


def inventory():
    digest = source_digest(source_hashes())
    components = []
    for (name, version), files in pinned_python().items():
        purl = f"pkg:pypi/{name}@{quote(version)}"
        components.append(
            {
                "type": "library",
                "name": name,
                "version": version,
                "bom-ref": purl,
                "purl": purl,
                "properties": [{"name": "menxu:declaration", "value": path} for path in files],
            }
        )
    lock = json.loads((ROOT / "apps/web/package-lock.json").read_text(encoding="utf-8"))
    components += npm_components(lock) + build_inputs(ROOT)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {
                "type": "application",
                "name": "Menxu",
                "version": digest,
                "description": "Declared release inputs only. Excludes installed OS packages, native camera libraries, model files and undeclared transitive dependencies.",
            }
        },
        "components": sorted(components, key=lambda item: item["bom-ref"]),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    destination = parser.parse_args().output
    result = json.dumps(inventory(), indent=2)
    if destination:
        destination.write_text(result + "\n", encoding="utf-8")
    else:
        print(result)
