"""Run repeatable software release checks; stop on failure and save evidence."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
import hashlib
import os
import tempfile
import uuid
from contextlib import contextmanager
import platform
from package_release import CHECK_NAMES, source_digest, source_hashes

ROOT = Path(__file__).resolve().parents[1]


def commands(output):
    npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm")
    if npm is None:
        raise RuntimeError("Node/npm is required for software acceptance")
    frontend = ROOT / "apps/web"
    python_sources = ["apps", "packages", "deploy", "tools", "manage.py"]
    checks = [
        ("repository", [sys.executable, "tools/check_repository.py"], ROOT),
        ("inventory", [sys.executable, "-B", "tools/inventory.py"], ROOT),
        (
            "python-lint",
            [sys.executable, "-m", "ruff", "check", *python_sources],
            ROOT,
        ),
        (
            "python-format",
            [sys.executable, "-m", "ruff", "format", "--check", *python_sources],
            ROOT,
        ),
        (
            "protocol-wheel",
            [
                sys.executable,
                "tools/verify_protocol_package.py",
                "--output",
                str(output / "protocol-wheel"),
            ],
            ROOT,
        ),
        (
            "backend",
            [
                sys.executable,
                "-B",
                "-W",
                "error",
                "-m",
                "unittest",
                "discover",
                "-s",
                "apps/api/tests",
                "-p",
                "test_*.py",
                "-v",
            ],
            ROOT,
        ),
        (
            "operations",
            [sys.executable, "-B", "-W", "error", "apps/api/tests/verify_operations.py"],
            ROOT,
        ),
        ("frontend-tests", [npm, "test"], frontend),
        ("frontend-lint", [npm, "run", "lint"], frontend),
        ("frontend-types", [npm, "run", "typecheck"], frontend),
        ("frontend-format", [npm, "run", "format:check"], frontend),
        ("frontend-build", [npm, "run", "build"], frontend),
    ]
    if tuple(name for name, _, _ in checks) != CHECK_NAMES:
        raise RuntimeError("Checks and release manifest disagree")
    return checks


def write_json(path, value, *, public=False):
    data = (json.dumps(value, indent=2) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        staged = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        if public:
            staged.chmod(0o644)
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    return hashlib.sha256(data).hexdigest()


@contextmanager
def output_lock(directory):
    # A process-scoped lock also releases after a crash, unlike a marker file.
    with (directory / ".verification.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("This output directory already has an active verification") from exc
        yield


def publish(output, report):
    summary = {
        key: value for key, value in report.items() if key not in ("artifacts", "source_hashes")
    }
    report["artifacts"]["public/security-report.json"] = write_json(
        output / "public/security-report.json", summary, public=True
    )
    run = output / "runs" / report["run_id"]
    write_json(run / "security-report.json", summary)
    write_json(run / "verification.json", report)
    # Older scripts read this local path; only the public subdirectory is mounted.
    write_json(output / "security-report.json", summary)
    write_json(output / "verification.json", report)


def verify(output):
    output.mkdir(parents=True, exist_ok=True)
    (output / "public").mkdir(exist_ok=True)
    with output_lock(output):
        return run_checks(output)


def run_checks(output):
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "scope": "software automated acceptance; excludes browser, container runtime and hardware",
        "passed": False,
        "checks": [],
        "source_hashes": {},
        "source_digest": "",
        "git_sha": "unversioned",
        "environment": f"{platform.system()} / Python {platform.python_version()}",
        "state": "running",
        "run_id": uuid.uuid4().hex,
        "artifacts": {},
    }
    run = output / "runs" / report["run_id"]
    run.mkdir(parents=True)
    publish(output, report)
    try:
        report["source_hashes"] = source_hashes()
        report["source_digest"] = source_digest(report["source_hashes"])
        if shutil.which("git"):
            git = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
            )
            if git.returncode == 0:
                tree = subprocess.run(
                    ["git", "rev-parse", "--show-toplevel"],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                if tree.returncode == 0 and Path(tree.stdout.strip()).resolve() == ROOT:
                    changes = subprocess.run(
                        ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True
                    )
                    dirty = changes.returncode or changes.stdout
                    report["git_sha"] = git.stdout.strip() + ("-dirty" if dirty else "")
        publish(output, report)
        for name, command, directory in commands(output):
            start = time.monotonic()
            print(f"Running {name}", flush=True)
            try:
                result = subprocess.run(command, cwd=directory, capture_output=True, timeout=600)
                log = result.stdout + result.stderr
                code = result.returncode
            except subprocess.TimeoutExpired as exc:
                log = (exc.stdout or b"") + (exc.stderr or b"") + b"\nVerification timed out\n"
                code = 124
            (output / f"{name}.log").write_bytes(log)
            (run / f"{name}.log").write_bytes(log)
            report["artifacts"][f"{name}.log"] = hashlib.sha256(log).hexdigest()
            report["checks"].append(
                {"name": name, "exit_code": code, "seconds": round(time.monotonic() - start, 3)}
            )
            if code:
                print(log.decode("utf-8", errors="replace"), file=sys.stderr)
                return code
            publish(output, report)
        if report["source_hashes"] != source_hashes():
            print(
                "Source changed during verification; rerun against a stable workspace",
                file=sys.stderr,
            )
            return 1
        report["passed"] = True
    finally:
        report["state"] = "passed" if report["passed"] else "failed"
        publish(output, report)
    print(f"All automated software checks passed. Evidence: {output}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "releases/verification")
    args = parser.parse_args()
    raise SystemExit(verify(args.output.resolve()))
