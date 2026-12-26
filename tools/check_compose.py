"""Render workstation and device configurations without starting containers."""

import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path("deploy/compose")
DEVICE = CONFIG / "device.yaml"
DEVICE_TLS = CONFIG / "device.tls.yaml"
SIMULATOR = CONFIG / "device.simulator.yaml"
SERVER = Path("compose.yaml")
SERVER_TLS = CONFIG / "server.tls.yaml"


def render(*files, notifications=False):
    # Never load operator credentials or inherit an active Compose profile.
    env = {
        k: os.environ[k] for k in ("PATH", "HOME", "SYSTEMROOT", "USERPROFILE") if k in os.environ
    }
    env.update(
        SMART_LOCK_DEVICE_ID="fixture",
        BACKEND_URL="https://backend.invalid",
        DEVICE_TLS_BIND_IP="192.0.2.1",
        SMART_LOCK_SIMULATOR_URL="https://lock-sim:5444",
        SMART_LOCK_SIMULATOR_SECRET_FILE=str(ROOT / "instance/lock-sim/simulator_key"),
    )
    command = ["docker", "compose"] if shutil.which("docker") else ["docker-compose"]
    command.extend(["--env-file", os.devnull])
    if notifications:
        command.extend(["--profile", "notifications"])
    for path in files:
        command.extend(["-f", str(path)])
    command.extend(["config", "--format", "json"])
    return json.loads(subprocess.check_output(command, cwd=ROOT, env=env, timeout=30))


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def check(project, name, volume):
    require(project["name"] == name, f"Unexpected project name for {name}")
    require(
        project["volumes"][volume]["name"] == f"{name}_{volume}", f"Unexpected volume for {name}"
    )
    for service, config in project["services"].items():
        build = config.get("build")
        if build:
            dockerfile = ROOT / build["dockerfile"]
            require(Path(build["context"]) == ROOT, f"Wrong build context for {service}")
            require(
                dockerfile.parent == ROOT / "deploy/docker" and dockerfile.is_file(),
                f"Wrong Dockerfile for {service}",
            )
        for mount in config.get("volumes", []):
            if mount["type"] != "bind":
                continue
            source = Path(mount["source"])
            if source.suffix == ".conf":
                require(
                    source.parent == ROOT / "deploy/nginx" and source.is_file(),
                    f"Missing Nginx configuration for {service}",
                )
            else:
                require(
                    source.parent
                    in (
                        ROOT / "deploy/tls",
                        ROOT / "deploy/device",
                        ROOT / "releases/verification",
                    ),
                    f"Unexpected bind source for {service}: {source}",
                )
    for key, secret in project["secrets"].items():
        folder = "instance/lock-sim" if key == "simulator_key" else "deploy/secrets"
        require(Path(secret["file"]) == ROOT / folder / key, f"Wrong path for {key}")


def main():
    for tls in (False, True):
        for notifications in (False, True):
            paths = (SERVER, SERVER_TLS) if tls else (SERVER,)
            server = render(*paths, notifications=notifications)
            check(server, "smart-lock", "data")
            for service, config in server["services"].items():
                if service == "init":
                    require(config.get("restart") == "no", "Migration must never loop")
                else:
                    require(
                        config.get("restart") == "on-failure:5", f"Unbounded restarts for {service}"
                    )
                    require(config.get("healthcheck"), f"Missing health check for {service}")
            web_mounts = {item["target"] for item in server["services"]["web"].get("volumes", [])}
            require(
                ("/etc/nginx/smartlock-listeners/tls.conf" in web_mounts) == tls,
                "Incorrect server TLS overlay",
            )
            require(
                ("notifications" in server["services"]) == notifications,
                "Incorrect notification profile",
            )

    lock = render(CONFIG / "lock-sim.yaml")
    check(lock, "smart-lock-arm-simulator", "lock_state")
    for tls in (False, True):
        for simulated in (False, True):
            files = [DEVICE]
            if tls:
                files.append(DEVICE_TLS)
            if simulated:
                files.append(SIMULATOR)
            device = render(*files)
            check(device, "smart-lock-device", "device_state")
            require(("device-tls" in device["services"]) == tls, "Incorrect device TLS overlay")
            require(
                ("simulator_key" in device["secrets"]) == simulated, "Incorrect simulator opt-in"
            )
            if simulated:
                network = device["networks"]["simulator"]
                require(
                    network["external"] and network["name"] == lock["networks"]["default"]["name"],
                    "Device and simulator networks do not match",
                )
    print("Compose checks passed for 9 server, simulator and device configurations.")


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError:
        raise SystemExit("Install Docker Compose v2 or later to run this check.") from None
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None
