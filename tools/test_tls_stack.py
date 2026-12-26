"""Verify production TLS and browser sessions in an isolated disposable Compose project.

Requires prebuilt backend/web images and existing local TLS material.
Never mounts the production data volume or production application secrets.
"""

import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import tempfile
import sys
from concurrent.futures import ThreadPoolExecutor

import pyotp
import requests

from check_runtime import check_runtime

ROOT = Path(__file__).resolve().parents[1]


def verify(
    output,
    backend_image="smart-lock-backend:local",
    web_image="smart-lock-web:local",
    verification=None,
):
    output.mkdir(parents=True, exist_ok=True)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "passed": False,
        "scope": "isolated production Compose HTTPS and browser session API",
        "images": {"backend": backend_image, "web": web_image},
        "checks": [],
    }
    project = "smart-lock-review-" + secrets.token_hex(4)
    with tempfile.TemporaryDirectory(prefix="tls-review-", dir=output) as directory:
        temporary = Path(directory)
        if verification is None:
            (temporary / "evidence/public").mkdir(parents=True)
        for name in ("app_key", "jwt_key"):
            path = temporary / name
            path.write_text(secrets.token_hex(32), encoding="ascii")
            # The temporary directory is private; Compose bind-mounts these files for UID 10001.
            path.chmod(0o444)
        override = {
            "services": {
                name: {"image": backend_image} for name in ("init", "backend", "notifications")
            },
            "secrets": {name: {"file": str(temporary / name)} for name in ("app_key", "jwt_key")},
        }
        override["services"]["web"] = {"image": web_image}
        config = temporary / "override.json"
        config.write_text(json.dumps(override), encoding="utf-8")
        command = [
            "docker",
            "compose",
            "--project-directory",
            str(ROOT),
            "-p",
            project,
            "-f",
            str(ROOT / "compose.yaml"),
            "-f",
            str(ROOT / "deploy/compose/server.tls.yaml"),
            "-f",
            str(config),
        ]
        env = dict(
            os.environ,
            COMPOSE_PROFILES="",
            SMART_LOCK_DATA_VOLUME=project + "_data",
            SMART_LOCK_WEB_PORT="0",
            SMART_LOCK_TLS_PORT="0",
            SMART_LOCK_TLS_BIND_IP="127.0.0.1",
            SMART_LOCK_VERIFICATION_DIR=str((verification or temporary / "evidence").resolve()),
            SMTP_SERVER="",
            SENDER_EMAIL="",
            SENDER_PASSWORD="",
            RECEIVER_EMAIL="",
        )

        def compose(*args, source=None, private=False):
            result = subprocess.run(
                command + list(args),
                input=source,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=180,
            )
            if not private:
                with (output / "tls-stack.log").open("a", encoding="utf-8") as log:
                    log.write(result.stdout + result.stderr)
            if result.returncode:
                raise RuntimeError("Disposable Compose operation failed: " + " ".join(args[:2]))
            if args[0] == "logs":
                return result.stdout + result.stderr
            return result.stdout

        def check(name, condition):
            if not condition:
                raise AssertionError(name)
            report["checks"].append(name)

        try:
            compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "120")
            check(
                "only backend and web stay running by default",
                set(compose("ps", "--status", "running", "--services").splitlines())
                == {"backend", "web"},
            )
            # Credentials exist only in this ephemeral database and process memory.
            seed = """from run import app
from app import db
from app.models import User, MFACredential
from app.passwords import hash_password
import secrets, pyotp, json
with app.app_context():
    password, secret = secrets.token_urlsafe(32), pyotp.random_base32()
    user = User(username='tls_review', status='approved', role='admin', password_hash=hash_password(password))
    db.session.add(user)
    db.session.add(User(username='tls_resident', status='approved', role='user', password_hash=hash_password(password)))
    db.session.flush()
    db.session.add(MFACredential(user_id=user.id, credential_type='totp', credential_data=secret, is_active=True))
    db.session.commit()
    print(json.dumps(dict(password=password, secret=secret)))
"""
            identity = json.loads(
                compose("exec", "-T", "backend", "python", "-", source=seed, private=True)
            )
            session = requests.Session()
            session.trust_env = False
            session.verify = str(ROOT / "deploy/tls/ca.crt")

            def published_port(container_port):
                binding = compose("port", "web", str(container_port)).strip()
                host, port = binding.rsplit(":", 1)
                if host != "127.0.0.1" or not 0 < int(port) < 65536:
                    raise RuntimeError("Test ports must be assigned on loopback")
                return port

            base = "https://localhost:" + published_port(8443)
            preview_url = "http://127.0.0.1:" + published_port(8080)

            def get(path):
                return session.get(base + path, timeout=15)

            def post(path, payload, headers=None):
                return session.post(base + path, json=payload, headers=headers, timeout=15)

            response = get("/")
            check(
                "trusted TLS certificate and frontend response",
                response.status_code == 200 and "门序".encode() in response.content,
            )
            styles = re.findall(r'href="(/assets/[\w.-]+\.css)"', response.text)
            sheets = [get(sheet).text for sheet in styles]
            for name in ("entryway", "living-room"):
                images = {
                    asset
                    for sheet in sheets
                    for asset in re.findall(rf"/assets/{name}-[\w-]+\.webp", sheet)
                }
                check(f"bundled {name} image in frontend styles", len(images) == 1)
                wallpaper = get(next(iter(images)))
                check(
                    f"local {name} WebP delivered over TLS",
                    wallpaper.status_code == 200
                    and wallpaper.headers.get("Content-Type") == "image/webp"
                    and wallpaper.content[:4] == b"RIFF"
                    and wallpaper.content[8:12] == b"WEBP",
                )
            check(
                "HTTP preview readiness",
                session.get(preview_url + "/health/ready", timeout=15).status_code == 200,
            )
            preview = session.get(preview_url + "/", timeout=15)
            check(
                "HTTP preview and HTTPS serve the same frontend",
                preview.status_code == 200 and preview.content == response.content,
            )
            check(
                "TLS response security headers",
                response.headers.get("X-Frame-Options") == "DENY"
                and response.headers.get("X-Content-Type-Options") == "nosniff",
            )
            marker = secrets.token_hex(12)
            check(
                "anonymous session rejected",
                get("/api/account/session?probe=" + marker).status_code == 401,
            )
            with requests.Session() as resident:
                resident.trust_env = False
                resident.verify = session.verify
                login = resident.post(
                    base + "/api/login/pre",
                    json={"username": "tls_resident", "password": identity["password"]},
                    headers={"X-SmartLock-Session": "browser"},
                    timeout=15,
                )
                check(
                    "resident password creates browser session",
                    login.ok
                    and login.json().get("authenticated") is True
                    and "access_token" not in login.json(),
                )
                check(
                    "resident can read own workspace",
                    resident.get(base + "/api/resident/overview", timeout=10).status_code == 200,
                )
                check(
                    "resident excluded from management",
                    resident.get(base + "/api/admin/users", timeout=10).status_code == 403,
                )
            pre = post(
                "/api/login/pre", {"username": "tls_review", "password": identity["password"]}
            )
            check("password challenge", pre.status_code == 200 and pre.json()["totp_bound"])
            response = post(
                "/api/login/mfa/verify",
                {
                    "pre_token": pre.json()["pre_token"],
                    "code": pyotp.TOTP(identity["secret"]).now(),
                },
                {"X-SmartLock-Session": "browser"},
            )
            check(
                "MFA browser login without bearer body",
                response.status_code == 200 and "access_token" not in response.json(),
            )

            def parallel_login(_):
                with requests.Session() as client:
                    client.trust_env = False
                    return client.post(
                        base + "/api/login/pre",
                        json={"username": "tls_review", "password": identity["password"]},
                        verify=session.verify,
                        timeout=30,
                    ).status_code

            with ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(parallel_login, range(4)))
            check(
                "concurrent scrypt logins fit production memory budget",
                codes == [200] * 4 and get("/health/ready").status_code == 200,
            )
            cookie = next(cookie for cookie in session.cookies if cookie.name == "smartlock_access")
            check(
                "Secure HttpOnly Strict cookie",
                cookie.secure
                and cookie.has_nonstandard_attr("HttpOnly")
                and cookie.get_nonstandard_attr("SameSite") == "Strict"
                and cookie.path == "/api",
            )
            check(
                "authenticated session restored",
                get("/api/account/session").json().get("username") == "tls_review",
            )
            evidence = get("/api/admin/security/evidence").json()
            if verification:
                check(
                    "mounted acceptance matches the running image",
                    evidence["verification_status"] == "passed"
                    and evidence["verification"]["passed"],
                )
            else:
                check(
                    "a fresh deployment reports missing evidence",
                    evidence["verification_status"] == "missing",
                )
            check("missing CSRF rejected", post("/api/logout", {}).status_code == 401)
            check(
                "incorrect CSRF rejected",
                post("/api/logout", {}, {"X-CSRF-TOKEN": "invalid"}).status_code == 401,
            )
            csrf = session.cookies.get("smartlock_csrf")
            headers = {"X-CSRF-TOKEN": csrf}
            check(
                "alarm created through TLS proxy",
                post("/api/trigger_alarm", {"type": "fixture"}, headers).status_code == 200,
            )
            alarm = get("/api/alarms?status=pending").json()[0]
            url = f"/api/alarms/{alarm['id']}"
            ack = session.patch(
                base + url,
                json={"action": "acknowledge", "expected_revision": alarm["revision"]},
                headers=headers,
                timeout=15,
            )
            check(
                "acknowledged alarm stays pending and unhandled",
                ack.status_code == 200
                and ack.json()["revision"] == 1
                and ack.json()["handled_at"] is None
                and get("/api/alarms?status=pending&acknowledged=true").json()[0]["id"]
                == alarm["id"],
            )
            gauges = get("/api/admin/security/evidence").json()["operations"]
            check(
                "shared alarm metrics after acknowledgement",
                gauges["alarms_pending"] == 1 and gauges["alarms_unacknowledged"] == 0,
            )
            metrics = compose("exec", "-T", "backend", "flask", "--app", "run", "ops-metrics")
            check(
                "operator metrics match worker data",
                "smartlock_alarms_pending 1" in metrics.splitlines()
                and "smartlock_alarms_unacknowledged 0" in metrics.splitlines(),
            )
            retention = json.loads(
                compose(
                    "exec",
                    "-T",
                    "backend",
                    "flask",
                    "--app",
                    "run",
                    "audit-retention",
                    "--older-than-days",
                    "30",
                    "--fail-on-overdue",
                )
            )
            check("fresh deployment retention check", not any(retention["overdue"].values()))
            change = {
                "status": "resolved",
                "expected_revision": ack.json()["revision"],
                "note": "已核对",
            }
            result = session.patch(base + url, json=change, headers=headers, timeout=15)
            check(
                "administrator transition and history agree",
                result.status_code == 200
                and result.json()["revision"] == 2
                and [
                    (entry["event"], entry["note"])
                    for entry in get(url + "/history").json()["items"]
                ]
                == [("status", "已核对"), ("acknowledge", None)],
            )
            check(
                "stale revision rejected by API behind proxy",
                session.patch(base + url, json=change, headers=headers, timeout=15).status_code
                == 409,
            )
            check(
                "valid CSRF logout",
                post("/api/logout", {}, {"X-CSRF-TOKEN": csrf}).status_code == 200,
            )
            check("browser cookie cleared", get("/api/account/session").status_code == 401)
            session.cookies.set_cookie(cookie)
            check("copied old cookie revoked", get("/api/account/session").status_code == 401)
            logs = compose("logs", "--no-color", "backend", "web", private=True)
            check(
                "access logs capture latency without request targets",
                marker not in logs
                and "source=api status=401 duration_us=" in logs
                and "source=proxy status=401 duration_s=" in logs,
            )
            compose("restart", "backend")
            compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "120")
            check(
                "revocation persists across workers and restart",
                get("/api/account/session").status_code == 401,
            )
            # The fixture was created with mail disabled. Never route to an external relay.
            env.update(
                COMPOSE_PROFILES="notifications",
                SMTP_SERVER="127.0.0.1",
                SMTP_PORT="465",
                SENDER_EMAIL="sender@example.invalid",
                RECEIVER_EMAIL="receiver@example.invalid",
                SENDER_PASSWORD=secrets.token_hex(16),
            )
            compose(
                "up",
                "-d",
                "--no-deps",
                "--no-build",
                "--wait",
                "--wait-timeout",
                "90",
                "notifications",
            )
            check(
                "notification worker passes its queue heartbeat",
                "notifications" in compose("ps", "--services", "--status", "running").splitlines(),
            )
            # No writers may run during a real offline backup, even in this disposable project.
            compose("stop", "web", "backend", "notifications")
            check_runtime(
                compose(
                    "logs", "--no-color", "backend", "web", "notifications", "init", private=True
                )
            )
            report["checks"].append(
                "no service warnings or errors after restart and worker shutdown"
            )
            # Match the operator procedure. A 0700 host directory is not traversable by
            # the unprivileged container UID on a native Linux bind mount.
            new_keys = temporary / "next"
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "deploy/init_secrets.py"),
                    "--directory",
                    str(new_keys),
                ],
                check=True,
                capture_output=True,
                timeout=15,
            )
            recovered = compose(
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "-v",
                f"{new_keys / 'app_key'}:/run/next/app_key:ro",
                "-v",
                f"{new_keys / 'jwt_key'}:/run/next/jwt_key:ro",
                "init",
                "sh",
                "-ec",
                "python /app/backup.py backup /tmp/offline.zip && "
                "python /app/backup.py verify /tmp/offline.zip && "
                "python /app/backup.py rotate /tmp/offline.zip --mode recovery "
                "--output /tmp/recovered.zip --next-secrets /run/next && "
                "mkdir /data/review-copy && SECRET_KEY_FILE=/run/next/app_key "
                "JWT_SECRET_KEY_FILE=/run/next/jwt_key python /app/backup.py install "
                "/tmp/recovered.zip --data /data/review-copy --mode recovery",
            )
            cutover = json.loads(recovered.splitlines()[-1])
            check("fresh secrets and recovery hold", cutover["quarantined"] is True)
            counts = cutover["records"]
            check(
                "offline backup read with container secrets",
                counts["users"] == 2
                and counts["credentials"] == 1
                and counts["alarms"] == 1
                and counts["transitions"] == 2,
            )
            report["passed"] = True
        finally:
            # Only the random project created above is removed, including its test volume.
            try:
                compose("logs", "--tail", "60")
            finally:
                try:
                    compose("down", "-v", "--remove-orphans")
                finally:
                    (output / "tls-stack.json").write_text(
                        json.dumps(report, indent=2), encoding="utf-8"
                    )
    print(
        f"Production TLS acceptance passed: {len(report['checks'])} checks; disposable stack removed"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "releases/verification")
    parser.add_argument("--backend-image", default="smart-lock-backend:local")
    parser.add_argument("--web-image", default="smart-lock-web:local")
    parser.add_argument(
        "--verification", type=Path, help="Check the matching public evidence mount"
    )
    args = parser.parse_args()
    verify(args.output.resolve(), args.backend_image, args.web_image, args.verification)
