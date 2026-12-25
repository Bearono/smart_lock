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
        decision = self.post(
            "/api/lock/ack",
            dict(
                command_id=command["id"],
                status="executed",
                reported_status="UNLOCKED",
                execution_mode="SIMULATED",
            ),
            signed=False,
        )
        self.assertEqual(decision["command_id"], command["id"])
        self.assertIs(decision["receipt_accepted"], True)
        recovered = self.submit(challenge)
        self.assertEqual(
            (recovered["status"], recovered["execution_mode"]), ("executed", "SIMULATED")
        )
        with self.app.app_context():
            self.assertEqual(DoorCommand.query.count(), 1)
            self.assertEqual(MediaAsset.query.count(), 0)

    def test_rejected_receipts_identify_the_command_without_changing_its_outcome(self):
        command_id = self.submit(self.challenge())["command_id"]
        for identity, status, instant, code in (
            (command_id, "LOCKED", None, 400),
            (command_id, "UNLOCKED", 10**400, 400),
            ("0" * 32, "UNLOCKED", None, 404),
        ):
            data = dict(
                command_id=identity, status="executed", reported_status=status, executed_at=instant
            )
            packet = Envelope.seal(self.session, data, endpoint="/api/lock/ack")
            reply = self.app.test_client().post("/api/lock/ack", json=packet)
            self.assertEqual(reply.status_code, code)
            self.assertEqual(reply.json["command_id"], identity)
            self.assertIs(reply.json["receipt_accepted"], False)
        self.assertEqual(self.post("/api/lock/sync", {})["command"]["id"], command_id)

    def test_history_query_count_is_independent_of_page_size(self):
        from flask_jwt_extended import create_access_token
        from sqlalchemy import event

        commands = [self.submit(self.challenge())["command_id"] for _ in range(5)]
        self.submit(self.challenge(), username=None)
        with self.app.app_context():
            token = create_access_token(
                identity="resident", additional_claims={"auth_version": 0, "assurance": "password"}
            )
            engine = db.engine

        def history(size):
            statements = []

            def observe(conn, cursor, statement, parameters, context, executemany):
                statements.append(statement)

            event.listen(engine, "before_cursor_execute", observe)
            try:
                reply = self.app.test_client().get(
                    f"/api/resident/entries?per_page={size}",
                    headers={"Authorization": f"Bearer {token}"},
                )
            finally:
                event.remove(engine, "before_cursor_execute", observe)
            self.assertEqual(reply.status_code, 200)
            self.assertEqual(reply.json["total"], len(commands))
            return reply.json["items"], len(statements)

        first, small_count = history(1)
        page, full_count = history(10)
        self.assertEqual(first, page[:1])
        self.assertEqual([row["command_id"] for row in page], commands[::-1])
        self.assertEqual([row["status"] for row in page], ["pending"] + ["superseded"] * 4)
        self.assertEqual(full_count, small_count)

    def test_late_receipt_records_timely_execution_even_after_expiry_and_relock(self):
        from unittest.mock import patch

        result = self.submit(self.challenge())
        command = self.post("/api/lock/sync", {})["command"]
        with self.app.app_context():
            executed_at = db.session.get(DoorCommand, result["command_id"]).created_at + 1
        ack = dict(
            command_id=command["id"],
            status="executed",
            execution_mode="SIMULATED",
            reported_status="UNLOCKED",
            executed_at=executed_at,
        )
        with patch("app.door_commands.time.time", return_value=executed_at + 31):
            self.assertIsNone(self.post("/api/lock/sync", {})["command"])
            self.post("/api/lock/ack", ack, signed=False)
            self.post("/api/lock/ack", ack, signed=False)
        with self.app.app_context():
            saved = db.session.get(DoorCommand, command["id"])
            self.assertEqual(
                (saved.status, saved.receipt_status, saved.reported_status),
                ("executed", "executed", "UNLOCKED"),
            )
            self.assertEqual(saved.executed_at, executed_at)
            self.assertGreater(saved.acknowledged_at, saved.expires_at)
            self.assertNotEqual(
                Device.query.filter_by(device_id=self.device).one().reported_status, "UNLOCKED"
            )

    def test_late_receipt_preserves_newer_command_and_revocation(self):
        from app.door_commands import acknowledge, revoke_pending

        for prior in ("revoked", "superseded"):
            result = self.submit(self.challenge())
            with self.app.app_context():
                old = db.session.get(DoorCommand, result["command_id"])
                executed_at = old.created_at
                if prior == "revoked":
                    revoke_pending(self.device)
                else:
                    from app.door_commands import enqueue

                    newer = enqueue(self.device, "LOCKED", self.user_id)
                db.session.commit()
                self.assertEqual(
                    acknowledge(
                        old,
                        "executed",
                        "UNLOCKED",
                        execution_mode="SIMULATED",
                        executed_at=old.expires_at,
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    acknowledge(
                        old,
                        "executed",
                        "UNLOCKED",
                        execution_mode="SIMULATED",
                        executed_at=executed_at,
                    ).status_code,
                    200,
                )
                db.session.commit()
                self.assertEqual((old.status, old.receipt_status), (prior, "executed"))
                if prior == "superseded":
                    self.assertEqual(newer.status, "pending")

    def test_new_entry_preserves_an_unpolled_expiry(self):
        previous = self.submit(self.challenge())["command_id"]
        with self.app.app_context():
            db.session.get(DoorCommand, previous).expires_at = time.time() - 1
            db.session.commit()
        self.assertEqual(self.submit(self.challenge())["status"], "pending")
        with self.app.app_context():
            self.assertEqual(db.session.get(DoorCommand, previous).status, "expired")

    def test_repeated_security_denials_create_one_alarm_and_outbox(self):
        from app.models import AlarmLog, AlarmDelivery

        for _ in range(3):
            self.submit(self.challenge(), reason="FACE_MISSING")
        first = self.challenge()
        self.submit(first, username=None)
        self.submit(first, username=None)
        self.submit(self.challenge(), liveness=0.1)
        with self.app.app_context():
            self.assertEqual(AlarmLog.query.count(), 0)
        self.submit(self.challenge(), username=None)
        self.submit(self.challenge(), username=None)
        with self.app.app_context():
            alarm = AlarmLog.query.one()
            self.assertEqual((alarm.alarm_type, alarm.device_id), ("ENTRY_DENIALS", self.device))
            self.assertEqual(AlarmDelivery.query.one().alarm_id, alarm.id)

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
