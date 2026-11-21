"""Authenticated device, temporary database and simulated command receipts; no camera required."""

import secrets
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app, db
from app.entry_flow import EntryAttempt
from app.models import (
    Device,
    DeviceGrant,
    DeviceProvisioning,
    DoorCommand,
    FaceEnrollment,
    MFACredential,
    MediaAsset,
    User,
)
from app.security_store import _cipher
from smartlock_protocol.v2 import SecureResponse
from smartlock_protocol.v3 import Client, Envelope


class AutomaticEntryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.device = "front"
        self.revision = "a" * 64
        self.secret = secrets.token_hex(32)
        self.app = create_app(
            dict(
                TESTING=True,
                RATE_LIMIT_ENABLED=False,
                ALLOW_DEMO_DEVICES=False,
                SQLALCHEMY_DATABASE_URI="sqlite:///"
                + (Path(self.temp.name) / "entry.db").as_posix(),
                UPLOAD_FOLDER=str(Path(self.temp.name) / "captures"),
            )
        )
        with self.app.app_context():
            db.session.add(
                DeviceProvisioning(
                    device_id=self.device,
                    enabled=True,
                    encrypted_password=_cipher().encrypt(self.secret.encode()),
                    service_url="https://pi.invalid",
                )
            )
            db.session.add(Device(device_id=self.device))
            user = User(
                username="resident", role="user", status="approved", password_hash="fixture"
            )
            db.session.add(user)
            db.session.flush()
            self.user_id = user.id
            db.session.add(DeviceGrant(user_id=user.id, device_id=self.device))
            db.session.add(
                FaceEnrollment(
                    user_id=user.id,
                    device_id=self.device,
                    revision=self.revision,
                    status="registered",
                )
            )
            db.session.commit()
        self.addCleanup(self.close)
        client = self.app.test_client()
        exchange = Client(self.device, self.secret)
        state, begin = exchange.begin()
        response = client.post("/api/security/spake2/start", json=begin)
        self.session = exchange.finish(state, response.json)
        confirmation = client.post(
            "/api/security/spake2/confirm", json=exchange.confirmation(self.session)
        )
        exchange.confirm(self.session, confirmation.json)

    def close(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def post(self, endpoint, data, *, signed=True):
        packet = Envelope.seal(self.session, data, endpoint=endpoint)
        response = self.app.test_client().post(endpoint, json=packet)
        self.assertEqual(response.status_code, 200, response.data)
        return (
            SecureResponse.verify(self.session, packet["header"], endpoint, response.json)
            if signed
            else response.json
        )

    def challenge(self):
        return self.post("/api/device/entry/challenge", {"attempt_id": secrets.token_hex(16)})

    def submit(self, challenge, **evidence):
        data = dict(username="resident", revision=self.revision, similarity=0.97, liveness=0.92)
        data.update(evidence)
        return self.post(
            "/api/device/entry/result",
            dict(data, nonce=challenge["nonce"], attempt_id=challenge["attempt_id"]),
        )

    def test_entry_command_receipt_and_no_image_storage(self):
        challenge = self.challenge()
        result = self.submit(challenge)
        self.assertEqual(result["status"], "pending")
        command = self.post("/api/lock/sync", {})["command"]
        self.assertEqual(command["id"], result["command_id"])
        self.post(
            "/api/lock/ack",
            dict(
                command_id=command["id"],
                status="executed",
                reported_status="UNLOCKED",
                execution_mode="SIMULATED",
            ),
            signed=False,
        )
        recovered = self.submit(challenge)
        self.assertEqual(
            (recovered["status"], recovered["execution_mode"]), ("executed", "SIMULATED")
        )
        with self.app.app_context():
            self.assertEqual(DoorCommand.query.count(), 1)
            self.assertEqual(MediaAsset.query.count(), 0)

    def test_concurrent_result_idempotency_and_revoke_before_delivery(self):
        challenge = self.challenge()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.submit(challenge), range(2)))
        self.assertEqual(len({r["command_id"] for r in results}), 1)
        with self.app.app_context():
            db.session.delete(db.session.get(DeviceGrant, (self.user_id, self.device)))
            db.session.commit()
        self.assertIsNone(self.post("/api/lock/sync", {})["command"])
        self.assertEqual(self.submit(challenge)["status"], "revoked")
        denied = self.submit(self.challenge())
        self.assertEqual(denied["reason"], "ACCESS_DENIED")
        with self.app.app_context():
            self.assertEqual(DoorCommand.query.count(), 1)

    def test_confirmed_template_alias_is_attributed_to_approved_resident(self):
        with self.app.app_context():
            enrollment = db.session.get(FaceEnrollment, (self.user_id, self.device))
            enrollment.template_name = "earlier_template"
            db.session.commit()
        wrong_name = self.submit(self.challenge(), username="resident")
        self.assertEqual((wrong_name["status"], wrong_name["username"]), ("denied", None))
        mapped = self.submit(self.challenge(), username="earlier_template")
        self.assertEqual((mapped["status"], mapped["username"]), ("pending", "resident"))

    def test_retired_binding_cannot_clear_an_administrative_lockout(self):
        with self.app.app_context():
            db.session.add(
                MFACredential(
                    user_id=self.user_id,
                    device_id=self.device,
                    credential_type="device",
                    credential_data="fixture",
                    is_active=False,
                    is_locked=True,
                )
            )
            db.session.commit()
        refused = self.submit(self.challenge())
        self.assertEqual((refused["reason"], refused["command_id"]), ("ACCESS_DENIED", None))

    def test_multiple_unknown_low_pad_and_stale_template_do_not_create_commands(self):
        for evidence, reason in [
            ({"reason": "MULTIPLE_FACES"}, "MULTIPLE_FACES"),
            ({"username": None}, "FACE_UNKNOWN"),
            ({"liveness": 0.5}, "LIVENESS_FAILED"),
            ({"revision": "b" * 64}, "ENROLLMENT_INACTIVE"),
        ]:
            with self.subTest(reason=reason):
                result = self.submit(self.challenge(), **evidence)
                self.assertIsNone(result["command_id"])
                self.assertIsNone(result["username"])
                self.assertEqual(result["reason"], reason)
        challenge = self.challenge()
        with self.app.app_context():
            db.session.get(EntryAttempt, (self.device, challenge["attempt_id"])).expires_at = (
                time.time() - 1
            )
            db.session.commit()
        self.assertEqual(self.submit(challenge)["status"], "expired")
        self.assertEqual(
            self.app.test_client().post("/api/device/entry/result", json={}).status_code, 401
        )
        self.assertIsNone(self.post("/api/lock/sync", {})["command"])
