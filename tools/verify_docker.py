"""Build a release snapshot and exercise Docker without using an installed stack."""

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from check_runtime import check_runtime
from package_release import ROOT, release_evidence, source_digest, source_hashes


def snapshot(destination, hashes):
    """Stage only release inputs. Do not copy operator credentials or deployment data."""
    for name, digest in hashes.items():
        source = ROOT / name
        if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
            raise ValueError(f"Invalid release input: {name}")
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(f"Source changed during staging: {name}")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def check_simulator(run, project, image, output, root):
    # Compose resolves relative mounts against the first file.
    override = root / "review.yaml"
    override.write_text(
        f"services:\n  lock-sim:\n    image: {image}\n    ports: !override ['127.0.0.1::5444']\n",
        encoding="utf-8",
    )
    compose = [
        "docker",
        "compose",
        "-p",
        project,
        "-f",
        "deploy/compose/lock-sim.yaml",
        "-f",
        str(override),
    ]
    run(sys.executable, "-B", "deploy/simulated_lock.py", "init")
    try:
        run(*compose, "up", "-d", "--no-build", "--wait", "--wait-timeout", "120")
        address = run(*compose, "port", "lock-sim", "5444", capture=True)
        host, port = address.rsplit(":", 1)
        if host != "127.0.0.1" or not 0 < int(port) <= 65535:
            raise ValueError("Expected a private loopback simulator port")
        run(
            sys.executable,
            "-B",
            "tools/verify_lock_sim.py",
            "--url",
            f"https://localhost:{port}",
            "--output",
            str(output / "simulator.json"),
        )
        check_runtime(run(*compose, "logs", "--no-color", "lock-sim", capture=True))
    finally:
        run(*compose, "down", "--volumes")


def verify(output, evidence=None):
    hashes = source_hashes()
    if evidence:
        release_evidence(evidence, hashes)
    project = "smart-lock-test-" + secrets.token_hex(8)
    report = output / project
    report.mkdir(parents=True)
    print(f"Docker review: {report}", flush=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("COMPOSE_", "SMART_LOCK_", "SMTP_"))
    }
    with tempfile.TemporaryDirectory(dir=report) as staging, ExitStack() as cleanup:
        root = Path(staging)
        snapshot(root, hashes)

        def run(*command, capture=False):
            result = subprocess.run(
                command,
                cwd=root,
                env=env,
                check=True,
                timeout=1800,
                text=True,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.STDOUT if capture else None,
            )
            return result.stdout.strip() if capture else None

        def build(name, *options):
            image = f"{project}-{name}:test"
            run(
                "docker",
                "build",
                *options,
                "-f",
                f"deploy/docker/{name}.Dockerfile",
                "-t",
                image,
                ".",
            )
            cleanup.callback(run, "docker", "image", "rm", "--no-prune", image)
            return image

        run("docker", "info", "--format", "{{.OSType}}/{{.Architecture}}")
        run(sys.executable, "-B", "tools/check_compose.py")
        backend, web = build("backend"), build("web")
        simulator = build("lock-sim", "--platform", "linux/arm64")
        device = build("device")
        offline = [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp",
            device,
            "python",
        ]
        run(*offline, "/app/device_smoke.py")
        run(*offline, "-B", "-W", "error", "-m", "unittest", "discover", "-s", "/app/tests")
        # Generate credentials only after all builds have consumed the clean snapshot.
        run(sys.executable, "-B", "deploy/init_local_tls.py", "--host", "lock-sim")
        run(
            sys.executable,
            "-B",
            "tools/test_tls_stack.py",
            "--output",
            str(report),
            "--backend-image",
            backend,
            "--web-image",
            web,
            *(["--verification", str(evidence)] if evidence else []),
        )
        check_simulator(run, project, simulator, report, root)

    if hashes != source_hashes():
        raise ValueError("Source changed during Docker review")
    if evidence:
        release_evidence(evidence, hashes)
    (report / "passed.json").write_text(
        json.dumps(
            {
                "source_digest": source_digest(hashes),
                "verification_mounted": bool(evidence),
                "checks": [
                    "compose",
                    "device-offline",
                    "device-tests",
                    "tls-stack",
                    "arm64-simulator",
                    "service-logs",
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Disposable Docker checks passed: {report}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "releases/docker-review")
    parser.add_argument("--verification", type=Path, help="Mount matching software evidence")
    args = parser.parse_args()
    verify(args.output.resolve(), args.verification.resolve() if args.verification else None)
