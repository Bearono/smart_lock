"""Manage the workstation API, web gateway and ARM64 lock simulator together."""

import argparse
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SERVER_PROJECT = "smart-lock"
SERVER = [
    "docker",
    "compose",
    "-p",
    SERVER_PROJECT,
    "-f",
    "compose.yaml",
    "-f",
    "deploy/compose/server.tls.yaml",
]
SIMULATOR = [
    "docker",
    "compose",
    "-p",
    "smart-lock-arm-simulator",
    "-f",
    "deploy/compose/lock-sim.yaml",
]
WAIT = ["-d", "--wait", "--wait-timeout", "150"]
REQUIRED_FILES = (
    "deploy/secrets/app_key",
    "deploy/secrets/jwt_key",
    "deploy/tls/ca.crt",
    "deploy/tls/server.crt",
    "deploy/tls/server.key",
    "instance/lock-sim/simulator_key",
)


def run(command):
    subprocess.run(command, cwd=ROOT, check=True)


def output(command):
    return subprocess.check_output(command, cwd=ROOT, text=True).strip()


def start(build):
    missing = [name for name in REQUIRED_FILES if not (ROOT / name).is_file()]
    if missing:
        raise SystemExit(
            "Missing deployment files: "
            + ", ".join(missing)
            + ". See deploy/README.md for first installation or restore your existing keys."
        )

    # Create the read-only bind source as the operator, before the daemon can own it.
    evidence = os.environ.get("SMART_LOCK_VERIFICATION_DIR") or "releases/verification"
    (ROOT / evidence / "public").mkdir(parents=True, exist_ok=True)

    # Older releases published 8443 from a standalone, stateless TLS proxy.
    legacy = output(
        [
            "docker",
            "ps",
            "-aq",
            "--filter",
            f"label=com.docker.compose.project={SERVER_PROJECT}",
            "--filter",
            "label=com.docker.compose.service=tls",
        ],
    ).split()
    if build:
        run([*SERVER, "build", "backend", "web"])
        run([*SIMULATOR, "build", "lock-sim"])
    elif legacy:
        run([*SERVER, "build", "web"])

    initialized = output([*SERVER, "ps", "-a", "--format", "{{.State}}/{{.ExitCode}}", "init"])
    migrate = build or initialized != "exited/0"
    notifications_running = False
    if migrate:
        # Schema upgrades run with all database writers stopped.
        all_server = [*SERVER, "--profile", "notifications"]
        notifications_running = bool(
            output([*all_server, "ps", "--status", "running", "-q", "notifications"])
        )
        run([*all_server, "stop", "web", "backend", "notifications"])
    if legacy:
        run(["docker", "stop", *legacy])
    if migrate:
        run([*SERVER, "up", *WAIT, "web"])
    else:
        run([*SERVER, "up", *WAIT, "--no-deps", "backend", "web"])
    if notifications_running:
        run([*all_server, "up", "-d", "--no-deps", "notifications"])
    if legacy:
        run(["docker", "rm", *legacy])
    run([*SIMULATOR, "up", *WAIT, "lock-sim"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    up = commands.add_parser("up", help="start the workstation services and wait for readiness")
    up.add_argument("--build", action="store_true", help="rebuild images before starting services")
    commands.add_parser("status", help="show running and stopped workstation containers")
    commands.add_parser("stop", help="stop workstation services and retain all data")
    args = parser.parse_args()
    try:
        if args.action == "up":
            start(args.build)
            return 0
        action = (
            ["ps", "--all", "--format", "table {{.Service}}\t{{.Status}}\t{{.Ports}}"]
            if args.action == "status"
            else ["stop"]
        )
        results = [
            subprocess.run([*group, *action], cwd=ROOT).returncode
            for group in ([*SERVER, "--profile", "notifications"], SIMULATOR)
        ]
        return next((code for code in results if code), 0)
    except FileNotFoundError:
        parser.exit(1, "Docker CLI not found. Install Docker with Compose v2 or later.\n")
    except subprocess.CalledProcessError as exc:
        return exc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
