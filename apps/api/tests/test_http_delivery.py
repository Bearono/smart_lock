"""Software acceptance over real loopback HTTP, using disposable services only.

The device fixture supplies synthetic recognition and receipts explicitly for
protocol testing. No camera, actuator, external host or real SMTP is contacted.
"""

from contextlib import ExitStack
import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pyotp
import requests
from flask import Flask, Response, jsonify
from loopback import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app, db
from app.models import FaceEnrollment
from smartlock_protocol.v2 import SecureResponse
from smartlock_protocol.v3 import Client as Spake2Client, Envelope as SecureEnvelope
import time


def http(method, url, **kwargs):
    with requests.Session() as session:
        session.trust_env = False
        return session.request(method, url, timeout=10, **kwargs)


class HTTPDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = Path(self.stack.enter_context(TemporaryDirectory(prefix="smart-lock-http-")))
        self.directory = directory
        self.app = create_app(
            {
                "DEPLOYMENT_ENV": "production",
                "TESTING": False,
                "AUTO_INIT_DB": False,
                "SECRET_KEY": "http-fixture-app-secret-" + "s" * 32,
                "JWT_SECRET_KEY": "http-fixture-jwt-secret-" + "j" * 32,
                "ALLOW_DEMO_DEVICES": False,
                "ALLOW_LEGACY_SECURE_UPLOAD": False,
                "DEVICE_DISPATCH_REQUIRED": True,
                "BCRYPT_LOG_ROUNDS": 4,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///" + (directory / "app.db").as_posix(),
                "UPLOAD_FOLDER": str(directory / "captures"),
                "SENDER_EMAIL": "",
                "SENDER_PASSWORD": "",
                "RECEIVER_EMAIL": "",
            }
        )
        self.stack.callback(self.dispose)
        self.cli = self.app.test_cli_runner()
        self.run_cli("init-db")
        self.run_cli(
            "create-admin", "--username", "operator", "--password", "fixture-admin-password"
        )
        self.backend = self.stack.enter_context(serve(self.app))
        self.device_password = "http-fixture-device-secret-" + "d" * 32
        device = Flask("software-device-fixture")
        root = Path(__file__).resolve().parents[3]
        spec = importlib.util.spec_from_file_location(
            "http_guard", root / "apps/device/command_guard.py"
        )
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        self.stack.enter_context(
            patch.dict("os.environ", {"DEVICE_STATE_DIR": str(directory / "device")})
        )
        guard.register_command_guard(device, SimpleNamespace(device_password=self.device_password))

        self.frame_at = time.time()

        @device.post("/entry/preview")
        def preview():
            return Response(
                b"\xff\xd8\xff\xd9",
                mimetype="image/jpeg",
                headers={
                    "X-Captured-At": str(self.frame_at),
                    "X-Frame-Sequence": "1",
                },
            )

        @device.post("/entry/status")
        def status():
            return jsonify(
                stage="waiting",
                reported_status="LOCKED",
                execution_mode="SIMULATED",
                observed_at=time.time(),
            )

        device_url = self.stack.enter_context(serve(device))
        self.device_url = device_url
        self.run_cli(
            "provision-device",
            "--device-id",
            "http_door",
            "--service-url",
            device_url,
            "--password",
            self.device_password,
        )
        self.secrets = {}
        self.admin_headers = self.login("operator", "fixture-admin-password")
        self.assertEqual(
            self.api(
                "POST",
                "/api/register",
                json={"username": "alice", "password": "fixture-user-password"},
            ).status_code,
            201,
        )
        users = self.api("GET", "/api/admin/users", headers=self.admin_headers).json()
        self.user_id = next(user["id"] for user in users if user["username"] == "alice")
        self.assertEqual(
            self.api(
                "POST", f"/api/admin/users/{self.user_id}/approve", headers=self.admin_headers
            ).status_code,
            200,
        )
        self.assertEqual(
            self.api(
                "PUT",
                f"/api/admin/users/{self.user_id}/devices/http_door",
                headers=self.admin_headers,
                json={"granted": True},
            ).status_code,
            200,
        )
        self.user_headers = self.login("alice", "fixture-user-password")
        self.revision = "e" * 64
        with self.app.app_context():
            db.session.add(
                FaceEnrollment(
                    user_id=self.user_id,
                    device_id="http_door",
                    status="completed",
                    revision=self.revision,
                )
            )
            db.session.commit()
        client = Spake2Client("http_door", self.device_password)
        state, message = client.begin()
        reply = self.api("POST", "/api/security/spake2/start", json=message)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.device_session = client.finish(state, reply.json())
        confirmation = self.api(
            "POST", "/api/security/spake2/confirm", json=client.confirmation(self.device_session)
        )
        self.assertEqual(confirmation.status_code, 200, confirmation.text)
        client.confirm(self.device_session, confirmation.json())

    def dispose(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def run_cli(self, *args):
        result = self.cli.invoke(args=list(args))
        self.assertEqual(result.exit_code, 0, result.output)

    def api(self, method, path, **kwargs):
        return http(method, self.backend + path, **kwargs)

    def login(self, username, password):
        response = self.api(
            "POST", "/api/login/pre", json={"username": username, "password": password}
        )
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        if data.get("authenticated"):
            return {"Authorization": "Bearer " + data["access_token"]}
        if not data["totp_bound"]:
            self.secrets[username] = data["secret"]
            self.assertTrue(data["qr_image"].startswith("data:image/png;base64,"))
        path = "/api/login/mfa/verify" if data["totp_bound"] else "/api/login/mfa/bind"
        response = self.api(
            "POST",
            path,
            json={"pre_token": data["pre_token"], "code": pyotp.TOTP(self.secrets[username]).now()},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return {"Authorization": "Bearer " + response.json()["access_token"]}

    def device_message(self, path, data):
        packet = SecureEnvelope.seal(
            self.device_session, {"device_id": "http_door", **data}, endpoint=path
        )
        reply = self.api("POST", path, json=packet)
        self.assertEqual(reply.status_code, 200, reply.text)
        return SecureResponse.verify(self.device_session, packet["header"], path, reply.json())

    def enter(self, attempt_id):
        challenge = self.device_message("/api/device/entry/challenge", {"attempt_id": attempt_id})
        result = {
            "attempt_id": attempt_id,
            "nonce": challenge["nonce"],
            "username": "alice",
            "revision": self.revision,
            "similarity": 0.99,
            "liveness": 0.99,
        }
        outcome = self.device_message("/api/device/entry/result", result)
        self.assertEqual(self.device_message("/api/device/entry/result", result), outcome)
        return outcome

    def test_device_entry_to_simulated_bolt_and_revocation(self):
        self.assertEqual(self.api("GET", "/health/ready").status_code, 200)
        outcome = self.enter("1" * 32)
        self.assertEqual(outcome["status"], "pending")
        command_id = outcome["command_id"]
        spec = importlib.util.spec_from_file_location(
            "http_executor", Path(__file__).resolve().parents[3] / "apps/device/command_executor.py"
        )
        executor_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(executor_module)
        fixture = self

        class HTTPTransport:
            def sync_lock(self):
                packet = SecureEnvelope.seal(
                    fixture.device_session, {"device_id": "http_door"}, endpoint="/api/lock/sync"
                )
                reply = fixture.api("POST", "/api/lock/sync", json=packet)
                reply.raise_for_status()
                return SecureResponse.verify(
                    fixture.device_session, packet["header"], "/api/lock/sync", reply.json()
                )

            def acknowledge_command(
                self,
                command_id,
                status,
                reported_status,
                failure_reason=None,
                execution_mode="UNKNOWN",
                executed_at=None,
            ):
                packet = SecureEnvelope.seal(
                    fixture.device_session,
                    dict(
                        device_id="http_door",
                        command_id=command_id,
                        status=status,
                        reported_status=reported_status,
                        failure_reason=failure_reason,
                        executed_at=executed_at,
                        execution_mode=execution_mode,
                    ),
                    endpoint="/api/lock/ack",
                )
                reply = fixture.api("POST", "/api/lock/ack", json=packet)
                reply.raise_for_status()
                return reply.json()

        sim_spec = importlib.util.spec_from_file_location(
            "http_bolt", Path(__file__).resolve().parents[3] / "apps/lock_sim/state.py"
        )
        sim_module = importlib.util.module_from_spec(sim_spec)
        sim_spec.loader.exec_module(sim_module)
        instant = time.time()
        bolt = sim_module.StateStore(self.directory / "bolt.db", clock=lambda: instant)

        class SoftwareActuator:
            execution_mode = "SIMULATED"

            def execute_command(self, command):
                return bolt.execute(command)

            def read_state(self):
                return bolt.read()["reported_status"]

        executor = executor_module.CommandExecutor(
            HTTPTransport(), SoftwareActuator(), self.directory / "executions.db"
        )
        executor.run_once()
        executor.run_once()
        self.assertEqual(bolt.read()["command_count"], 1)
        self.assertEqual(bolt.read()["reported_status"], "UNLOCKED")
        history = self.api("GET", "/api/resident/entries", headers=self.user_headers).json()[
            "items"
        ]
        self.assertEqual((history[0]["command_id"], history[0]["status"]), (command_id, "executed"))
        instant += 5
        self.assertEqual(bolt.read()["reported_status"], "LOCKED")
        path = f"/api/admin/users/{self.user_id}/devices/http_door"
        self.assertEqual(
            self.api("PUT", path, headers=self.admin_headers, json={"granted": False}).status_code,
            200,
        )
        self.assertEqual(self.enter("2" * 32)["status"], "denied")
        executor.run_once()
        self.assertEqual(bolt.read()["command_count"], 2)

    def test_live_demo_requires_admin_and_fresh_signed_device_reads(self):
        path = "/api/admin/devices/http_door"
        self.frame_at = time.time()
        self.assertEqual(http("POST", self.device_url + "/entry/preview", json={}).status_code, 401)
        self.assertEqual(
            self.api("GET", path + "/preview", headers=self.user_headers).status_code, 403
        )
        preview = self.api("GET", path + "/preview", headers=self.admin_headers)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.headers["Cache-Control"], "no-store")
        observation = self.api("GET", path + "/demo", headers=self.admin_headers)
        self.assertEqual(observation.json()["reported_status"], "LOCKED")
        self.frame_at -= 60
        self.assertEqual(
            self.api("GET", path + "/preview", headers=self.admin_headers).status_code, 503
        )

    def test_admin_can_issue_and_revoke_pending_guest_command(self):
        issue = {"device_id": "http_door", "guest_name": "fixture visitor"}
        path = "/api/mfa/guest/create"
        self.assertEqual(
            self.api("POST", path, headers=self.user_headers, json=issue).status_code, 403
        )
        response = self.api("POST", path, headers=self.admin_headers, json=issue)
        self.assertEqual(response.status_code, 200, response.text)
        credential = self.api(
            "POST", "/api/mfa/guest/verify", json={"pass_code": response.json()["pass_code"]}
        ).json()
        self.assertEqual(
            self.api("POST", "/api/lock/unlock-token/verify", json=credential).status_code, 200
        )
        issued = self.api("GET", "/api/mfa/guest/list", headers=self.admin_headers).json()[0]
        path = f"/api/mfa/guest/revoke/{issued['id']}"
        self.assertEqual(
            self.api("POST", path, headers=self.admin_headers, json={}).status_code, 200
        )
        self.assertEqual(
            self.api("POST", "/api/lock/command-status", json=credential).json()["status"],
            "revoked",
        )
