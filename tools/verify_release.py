"""Cross-platform candidate review using disposable source, browser and Docker workspaces."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

from package_release import (
    PUBLIC_REPORT,
    ROOT,
    is_sha256,
    package,
    source_digest,
    source_hashes,
    validate_manifest,
    validate_summary,
)
from verify_docker import DOCKER_CHECKS, snapshot

STEPS = (
    "npm-ci",
    "npm-audit",
    "osv",
    "software",
    "device",
    "jvm",
    "android",
    "browser",
    "docker-clean",
    "docker-mounted",
    "operations",
)
RECOVERY_CHECKS = (
    "counts",
    "checksum_rejection",
    "wrong_key_rejection",
    "key_rotation",
    "quarantine",
    "disabled_devices",
    "database_match",
    "readiness",
    "revoked_session",
    "private_media",
    "history",
)
# These must be observed independently in both deployments. A count alone cannot
# distinguish a replacement entry from the missing check it would conceal.
TLS_CHECKS = {
    "only backend and web stay running by default",
    "trusted TLS certificate and frontend response",
    "bundled entryway image in frontend styles",
    "local entryway WebP delivered over TLS",
    "bundled living-room image in frontend styles",
    "local living-room WebP delivered over TLS",
    "HTTP preview readiness",
    "HTTP preview and HTTPS serve the same frontend",
    "TLS response security headers",
    "anonymous session rejected",
    "resident password creates browser session",
    "resident can read own workspace",
    "resident excluded from management",
    "password challenge",
    "MFA browser login without bearer body",
    "concurrent scrypt logins fit production memory budget",
    "Secure HttpOnly Strict cookie",
    "authenticated session restored",
    "missing CSRF rejected",
    "incorrect CSRF rejected",
    "alarm created through TLS proxy",
    "acknowledged alarm stays pending and unhandled",
    "shared alarm metrics after acknowledgement",
    "operator metrics match worker data",
    "fresh deployment retention check",
    "administrator transition and history agree",
    "stale revision rejected by API behind proxy",
    "valid CSRF logout",
    "browser cookie cleared",
    "copied old cookie revoked",
    "access logs capture latency without request targets",
    "revocation persists across workers and restart",
    "notification worker passes its queue heartbeat",
    "no service warnings or errors after restart and worker shutdown",
    "fresh secrets and recovery hold",
    "offline backup read with container secrets",
}
SIMULATOR_CHECKS = {
    "automatic_relock_observed",
    "changed_identity_and_expired_commands_rejected",
    "jammed_bolt_does_not_report_success",
    "missing_feedback_is_unknown",
    "opening_receipt_survives_relock_and_idempotent_collection",
    "panel_is_read_only_and_viewer_credentials_cannot_control_lock",
    "panel_reflects_actual_execution_once",
    "request_replay_rejected_and_command_retry_idempotent",
    "unsigned_and_modified_requests_rejected",
}
FILES = {
    "source.zip",
    "source.zip.sha256",
    "app-debug.apk",
    "sbom.cdx.json",
    "osv.json",
    "npm-audit.json",
    "operations.json",
    "docker-clean.json",
    "docker-mounted.json",
}
PYTHON = [sys.executable, "-B", "-W", "error"]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def checksum(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def valid_step(step):
    if not isinstance(step, dict) or set(step) != {"seconds", "log_sha256"}:
        return False
    seconds = step["seconds"]
    return (
        type(seconds) in (int, float) and 0 <= seconds < math.inf and is_sha256(step["log_sha256"])
    )


def validate_operations(report, digest):
    load = report["load"]
    rows = load["requests_by_operation"]
    require(
        report["source_digest"] == digest
        and report["passed"] is True
        and load["passed"] is True
        and load["workers"] == 8
        and load["target_seconds"] == 310
        and math.isfinite(load["elapsed_seconds"])
        and load["elapsed_seconds"] >= 310
        and load["min_renewals_per_worker"] >= 1
        and load["min_cycles_per_worker"] >= 3
        and set(rows) == {"alarms", "evidence", "heartbeat", "history", "status", "transition"}
        and all(row["requests"] > 0 and 0 < row["p95_ms"] <= 500 for row in rows.values())
        and sum(row["requests"] for row in rows.values()) == load["requests"]
        and report["recovery"]["records"]["transitions"] == rows["transition"]["requests"]
        and report["recovery"]["checks"] == list(RECOVERY_CHECKS)
        and report["retention"] == ["audit", "preview", "bounded_apply", "recheck"],
        "Operations results incomplete, slow or from another snapshot",
    )


def check_archive(path, digest):
    with zipfile.ZipFile(path) as archive:
        members = archive.namelist()
        files = json.loads(archive.read("RELEASE_MANIFEST.json"))["files"]
        require(
            len(members) == len(set(members))
            and set(members) == set(files) | {"RELEASE_MANIFEST.json"}
            and {name for name in files if name.startswith("verification/")}
            == {"verification/verification.json", "verification/" + PUBLIC_REPORT},
            "Unexpected archive contents",
        )
        for name, expected in files.items():
            require(
                hashlib.sha256(archive.read(name)).hexdigest() == expected, "Source archive changed"
            )
        verification = json.loads(archive.read("verification/verification.json"))
        hashes = {
            name: value for name, value in files.items() if not name.startswith("verification/")
        }
        require(hashes and source_digest(hashes) == digest, "Unverified source snapshot")
        validate_manifest(verification, hashes)
        validate_summary(verification, archive.read("verification/" + PUBLIC_REPORT))
        return verification


def validate_docker(report, digest, mounted):
    tls = report["tls"]
    checks = tls["checks"]
    mode = (
        "mounted acceptance matches the running image"
        if mounted
        else "a fresh deployment reports missing evidence"
    )
    simulator = report["simulator"]
    require(
        report["source_digest"] == digest
        and report["verification_mounted"] is mounted
        and report["checks"] == list(DOCKER_CHECKS)
        and tls["passed"] is True
        and isinstance(checks, list)
        and all(isinstance(name, str) for name in checks)
        and len(checks) == len(TLS_CHECKS) + 1
        and set(checks) == TLS_CHECKS | {mode}
        and simulator["passed"] is True
        and set(simulator["checks"]) == SIMULATOR_CHECKS
        and all(value is True for value in simulator["checks"].values())
        and simulator["final_state"]["reported_status"] == "LOCKED",
        "Docker checks incomplete",
    )


def check_delivery(directory, expected_sha256=None):
    """Compare against a separately authenticated digest when supplied."""
    require(
        {item.name for item in directory.iterdir()} == FILES | {"evidence.json"},
        "Release missing files or contains additional data",
    )
    require(
        all(p.is_file() and not p.is_symlink() for p in directory.iterdir()),
        "Expected regular files",
    )
    raw = (directory / "evidence.json").read_bytes()
    manifest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None:
        require(manifest == expected_sha256, "Unexpected evidence.json SHA-256")
    report = json.loads(raw)
    digest = report["source_digest"]
    steps = report.get("steps")
    require(
        report.get("passed") is True
        and isinstance(steps, dict)
        and set(steps) == set(STEPS)
        and all(valid_step(step) for step in steps.values()),
        "Incomplete verification",
    )
    require(
        report["files"] == {name: checksum(directory / name) for name in FILES},
        "Candidate file changed",
    )
    candidate = directory / "source.zip"
    require(
        (directory / "source.zip.sha256").read_text(encoding="ascii").strip()
        == checksum(candidate) + "  source.zip",
        "Checksum mismatch",
    )
    verified = check_archive(candidate, digest)
    require(
        verified["artifacts"]["inventory.log"] == checksum(directory / "sbom.cdx.json")
        and read(directory / "sbom.cdx.json")["metadata"]["component"]["version"] == digest,
        "Inventory changed",
    )
    validate_operations(read(directory / "operations.json"), digest)
    audit = read(directory / "osv.json")
    require(
        audit["passed"] is True
        and audit["results"]
        and not any(row["advisories"] for row in audit["results"])
        and set((row["package"], row["version"]) for row in audit["results"])
        == {
            (item["name"], item["version"])
            for item in read(directory / "sbom.cdx.json")["components"]
            if item["bom-ref"].startswith("pkg:pypi/")
        },
        "Dependency audit failed",
    )
    require(
        read(directory / "npm-audit.json")["metadata"]["vulnerabilities"]["total"] == 0,
        "Npm audit failed",
    )
    validate_docker(read(directory / "docker-clean.json"), digest, False)
    validate_docker(read(directory / "docker-mounted.json"), digest, True)
    require(
        checksum(directory / "evidence.json") == manifest, "Manifest changed during verification"
    )
    return manifest


def review(output, options):
    hashes = source_hashes()
    digest = source_digest(hashes)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    logs = output / "logs"
    logs.mkdir()
    software = output / "verification"
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("npm required")
    print(f"Source snapshot {digest}\nLocal logs {logs}", flush=True)
    with (
        tempfile.TemporaryDirectory(prefix="menxu-build-") as tmp,
        tempfile.TemporaryDirectory(dir=output) as staging,
    ):
        source = Path(tmp).resolve()
        snapshot(source, hashes)
        delivery = Path(staging) / "delivery"
        delivery.mkdir()
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(
                (
                    "SMARTLOCK_",
                    "SMART_LOCK_",
                    "SMTP_",
                    "SENDER_",
                    "RECEIVER_",
                    "SECRET_KEY",
                    "JWT_",
                    "DATABASE_",
                    "COMPOSE_",
                    "VITE_",
                    "PYTHONOPTIMIZE",
                )
            )
        }
        env.update(
            PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(source / "packages/smartlock_protocol")
        )
        steps = {}

        def run(name, args, *, frontend=False, document=None):
            print(f"Running {name}", flush=True)
            start = time.monotonic()
            log = logs / (name + ".log")
            with log.open("xb") as handle:
                result = subprocess.run(
                    args,
                    cwd=source / "apps/web" if frontend else source,
                    env=env,
                    stdout=subprocess.PIPE if document else handle,
                    stderr=handle,
                    timeout=3600,
                )
            if document:
                (delivery / document).write_bytes(result.stdout)
            if result.returncode:
                raise RuntimeError(f"{name} failed ({result.returncode}). Inspect {log}")
            steps[name] = {
                "seconds": round(time.monotonic() - start, 3),
                "log_sha256": checksum(log),
            }
            print(f"Passed {name}", flush=True)

        # Check input pins before npm resolves any archive or Docker contacts a registry.
        subprocess.run(
            [*PYTHON, "tools/inventory.py", "--output", str(logs / "inputs.json")],
            env=env,
            cwd=source,
            check=True,
        )
        run(
            "npm-ci",
            [npm, "ci", "--ignore-scripts", "--prefer-offline", "--no-audit", "--no-fund"],
            frontend=True,
        )
        run(
            "npm-audit",
            [npm, "audit", "--audit-level=low", "--json"],
            frontend=True,
            document="npm-audit.json",
        )
        run("osv", [*PYTHON, "tools/audit_dependencies.py", "--output", str(delivery / "osv.json")])
        run("software", [*PYTHON, "tools/verify.py", "--output", str(software)])
        shutil.copyfile(software / "inventory.log", delivery / "sbom.cdx.json")
        require(
            checksum(logs / "inputs.json") == checksum(delivery / "sbom.cdx.json"),
            "Input inventory drift",
        )
        run("device", [*PYTHON, "-m", "unittest", "discover", "-s", "apps/device/tests", "-v"])
        jdk = ["--jdk", str(options.jdk.resolve())]
        run(
            "jvm",
            [
                *PYTHON,
                "apps/android/test_jvm.py",
                *jdk,
                "--junit",
                str(options.junit.resolve()),
                "--hamcrest",
                str(options.hamcrest.resolve()),
            ],
        )
        run(
            "android",
            [*PYTHON, "apps/android/build_sdk.py", *jdk, "--sdk", str(options.sdk.resolve())],
        )
        apk = delivery / "app-debug.apk"
        shutil.copyfile(source / "apps/android/app/build/outputs/apk/debug/app-debug.apk", apk)
        require(
            json.loads((logs / "android.log").read_text(encoding="utf8").splitlines()[-1])["sha256"]
            == checksum(apk),
            "APK changed after verification",
        )

        with ThreadPoolExecutor(max_workers=1) as pool:
            soak = pool.submit(
                run,
                "operations",
                [
                    *PYTHON,
                    "apps/api/tests/verify_operations.py",
                    "--workers",
                    "8",
                    "--seconds",
                    "310",
                    "--p95-ms",
                    "500",
                ],
                document="operations.json",
            )
            run("browser", [*PYTHON, "apps/api/tests/verify_browser.py"])
            shutil.copytree(source / "apps/web/test-artifacts", output / "screenshots")
            for name in ("docker-clean", "docker-mounted"):
                target = output / name
                command = [*PYTHON, "tools/verify_docker.py", "--output", str(target)]
                if name == "docker-mounted":
                    command += ["--verification", str(software)]
                run(name, command)
                (folder,) = target.glob("smart-lock-test-*")
                docker = read(folder / "passed.json")
                docker.update(
                    tls=read(folder / "tls-stack.json"), simulator=read(folder / "simulator.json")
                )
                save(delivery / (name + ".json"), docker)
            soak.result()
        require(source_hashes() == hashes, "Working tree changed during review")
        validate_operations(read(delivery / "operations.json"), digest)
        package(delivery / "source.zip", software)
        save(
            delivery / "evidence.json",
            {
                "source_digest": digest,
                "passed": True,
                "steps": steps,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "files": {name: checksum(delivery / name) for name in FILES},
                "scope": "Synthetic software review. Debug APK only. No physical devices or external SMTP.",
            },
        )
        manifest = check_delivery(delivery)
        require(source_hashes() == hashes, "Source changed during final verification")
        delivery.rename(output / "delivery")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", type=Path, help="Verify a candidate directory offline")
    parser.add_argument("--expected-sha256", help="Trusted evidence.json SHA-256 for --check")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "releases" / datetime.now(timezone.utc).strftime("candidate-%Y%m%dT%H%M%SZ"),
    )
    parser.add_argument("--jdk", type=Path)
    android = ROOT / "apps/android/.tools"
    parser.add_argument("--sdk", type=Path, default=android / "sdk")
    parser.add_argument("--junit", type=Path, default=android / "junit-4.13.2.jar")
    parser.add_argument("--hamcrest", type=Path, default=android / "hamcrest-core-1.3.jar")
    options = parser.parse_args()
    if options.check:
        manifest = check_delivery(options.check, options.expected_sha256)
    else:
        if options.expected_sha256 is not None:
            parser.error("--expected-sha256 requires --check")
        if not options.jdk:
            parser.error("--jdk required for a full build")
        manifest = review(options.output.resolve(), options)
    print("Verified evidence.json SHA-256", manifest)


if __name__ == "__main__":
    main()
