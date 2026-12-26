"""Isolated regression suite: real Flask routes, SQLite transactions and SPAKE2 envelopes.

Run from smart_lock: python -m unittest discover -s apps/api/tests -p 'test_*.py' -v
No live devices, existing databases, or SMTP calls are used.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import sys
import unittest
from unittest.mock import patch

import pyotp
from flask_jwt_extended import create_access_token

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app, db, bcrypt
from app.models import (
    Device,
    DeviceGrant,
    GuestPass,
    MFACredential,
    UnlockToken,
    User,
)
from smartlock_protocol.v2 import SecureEnvelope, Spake2Client


class AuthFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "BCRYPT_LOG_ROUNDS": 4,
                "ALLOW_DEMO_DEVICES": True,
                "RATE_LIMIT_ENABLED": False,
                "JWT_SECRET_KEY": "isolated-regression-test-key-32-bytes",
                "SQLALCHEMY_DATABASE_URI": "sqlite:///"
                + (Path(self.tmp.name) / "test.db").as_posix(),
                "UPLOAD_FOLDER": str(Path(self.tmp.name) / "captures"),
                "DEVICE_DISPATCH_REQUIRED": False,
            }
        )
        self.client = self.app.test_client()
        self.secret = pyotp.random_base32()
        with self.app.app_context():
            user = User(
                username="alice",
                role="admin",
                status="approved",
                password_hash=bcrypt.generate_password_hash("password").decode(),
            )
            db.session.add(user)
            db.session.flush()
            self.uid = user.id
            db.session.add(
                MFACredential(
                    user_id=user.id,
                    credential_type="totp",
                    credential_data=self.secret,
                    is_active=True,
                )
            )
            for device_id in ("door_a", "door_b"):
                db.session.add(DeviceGrant(user_id=user.id, device_id=device_id))
                db.session.add(
                    MFACredential(
                        user_id=user.id,
                        credential_type="device",
                        device_id=device_id,
                        credential_data="",
                        is_active=True,
                    )
                )
                from app.security_store import _cipher
                from app.models import DeviceProvisioning

                db.session.add(
                    DeviceProvisioning(
                        device_id=device_id,
                        service_url="https://camera.invalid",
                        enabled=True,
                        encrypted_password=_cipher().encrypt(b"ChangeMe-Spake2-Device-Password"),
                    )
                )
                db.session.add(Device(device_id=device_id))
            db.session.commit()
            self.headers = {
                "Authorization": "Bearer "
                + create_access_token(
                    identity="alice",
                    additional_claims={"assurance": "password_totp", "auth_version": 0},
                )
            }

    def tearDown(self):
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.tmp.cleanup()

    def post(self, path, body, authenticated=True, client=None):
        return (client or self.client).post(
            path, json=body, headers=self.headers if authenticated else {}
        )

    def test_invalid_unicode_and_out_of_range_offsets_return_client_errors(self):
        invalid_name = {"username": "😀" * 61, "password": "a-test-password"}
        self.assertEqual(self.client.post("/api/register", json=invalid_name).status_code, 400)
        for name in ("username", "password"):
            data = dict(username="resident", password="test-password-long")
            data[name] += "\ud800"
            for path in ("/api/register", "/api/login/pre"):
                with self.subTest(path=path, field=name):
                    self.assertEqual(self.client.post(path, json=data).status_code, 400)
        for route in ("alarms", "lock/history", "face/logs", "admin/entries", "resident/entries"):
            with self.subTest(route=route):
                response = self.client.get(f"/api/{route}?page={2**64}", headers=self.headers)
                self.assertEqual(response.status_code, 400)

    def test_password_reset_during_legacy_hash_check_cannot_be_overwritten(self):
        from sqlalchemy.orm import Session

        def reset_while_verifying(*args):
            with Session(db.engine) as other, other.begin():
                account = other.get(User, self.uid)
                account.password_hash = "replacement-hash"
                account.auth_version += 1
            return True

        with patch("app.passwords.bcrypt.check_password_hash", side_effect=reset_while_verifying):
            response = self.post(
                "/api/login/pre", {"username": "alice", "password": "password"}, False
            )
        self.assertEqual(response.status_code, 401)
        with self.app.app_context():
            self.assertEqual(db.session.get(User, self.uid).password_hash, "replacement-hash")

    def test_alarms_page_through_equal_timestamps_without_losing_older_rows(self):
        from app.models import AlarmLog

        with self.app.app_context():
            now = datetime.now()
            db.session.add_all(AlarmLog(alarm_type="fixture", timestamp=now) for _ in range(101))
            db.session.add(AlarmLog(alarm_type="handled", timestamp=now, status="resolved"))
            db.session.commit()
        url = "/api/alarms?status=pending&limit=100"
        first = self.client.get(url, headers=self.headers)
        last = self.client.get(url + "&page=2", headers=self.headers)
        self.assertEqual(first.headers["X-Total-Count"], "101")
        self.assertEqual([r["id"] for r in first.json + last.json], list(range(101, 0, -1)))
        self.assertEqual(last.json[0]["email_status"], "untracked")

    def test_optional_guest_name_handles_old_clients_that_send_blank_text(self):
        response = self.post("/api/mfa/guest/create", {"device_id": "door_a", "guest_name": "  "})
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            self.assertIsNone(GuestPass.query.one().guest_name)

    def test_repeated_enrollment_has_one_pending_secret(self):
        with self.app.app_context():
            MFACredential.query.filter_by(user_id=self.uid, credential_type="totp").update(
                {"is_active": False}
            )
            db.session.commit()
        first = self.post("/api/login/pre", {"username": "alice", "password": "password"}, False)
        second = self.post("/api/login/pre", {"username": "alice", "password": "password"}, False)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json["credential_id"], second.json["credential_id"])
        self.assertEqual(first.json["secret"], second.json["secret"])

    def test_registration_identity_can_be_used_as_a_safe_template_name(self):
        for username in ("../alice", "a/b", "a\\b", " alice ", "alice.", "a\x00b"):
            with self.subTest(username=username):
                self.assertEqual(
                    self.post(
                        "/api/register",
                        {"username": username, "password": "new-account-password"},
                        False,
                    ).status_code,
                    400,
                )
        self.assertEqual(
            self.post(
                "/api/register", {"username": "家人", "password": "new-account-password"}, False
            ).status_code,
            201,
        )

    def test_operator_can_clear_an_existing_authentication_lockout(self):
        with self.app.app_context():
            credential = MFACredential.query.filter_by(user_id=self.uid, device_id="door_a").one()
            credential.is_locked = True
            credential.failed_attempts = 5
            db.session.commit()
        result = self.post("/api/mfa/admin/device/unlock", {"target_username": "alice"})
        self.assertEqual(result.status_code, 200)
        with self.app.app_context():
            credential = MFACredential.query.filter_by(user_id=self.uid, device_id="door_a").one()
            self.assertFalse(credential.is_locked)
            self.assertEqual(credential.failed_attempts, 0)

    def test_historical_pending_secret_cannot_replace_active_authenticator(self):
        with self.app.app_context():
            pending_secret = pyotp.random_base32()
            pending = MFACredential(
                user_id=self.uid,
                credential_type="totp",
                credential_data=pending_secret,
                is_active=False,
            )
            db.session.add(pending)
            db.session.commit()
            pending_id = pending.id
        result = self.post(
            "/api/mfa/verify/totp",
            {"credential_id": pending_id, "code": pyotp.TOTP(pending_secret).now()},
        )
        self.assertEqual(result.status_code, 409)
        with self.app.app_context():
            self.assertEqual(
                MFACredential.query.filter_by(
                    user_id=self.uid, credential_type="totp", is_active=True
                ).count(),
                1,
            )

    def test_expired_pending_enrollment_is_rejected_and_rotated(self):
        with self.app.app_context():
            credential = MFACredential.query.filter_by(
                user_id=self.uid, credential_type="totp"
            ).one()
            credential.is_active = False
            credential.created_at = datetime.now() - timedelta(minutes=6)
            credential_id = credential.id
            db.session.commit()
        result = self.post(
            "/api/mfa/verify/totp",
            {"credential_id": credential_id, "code": pyotp.TOTP(self.secret).now()},
        )
        self.assertEqual(
            result.status_code, 401, "Removing the active authenticator must invalidate the old JWT"
        )
        pre = self.post("/api/login/pre", {"username": "alice", "password": "password"}, False)
        self.assertNotEqual(pre.json["secret"], self.secret)
        with self.app.app_context():
            credential = db.session.get(MFACredential, pre.json["credential_id"])
            credential.created_at = datetime.now() - timedelta(minutes=6)
            db.session.commit()
        self.assertEqual(
            self.post(
                "/api/login/mfa/bind",
                {"pre_token": pre.json["pre_token"], "code": pyotp.TOTP(pre.json["secret"]).now()},
                False,
            ).status_code,
            409,
        )
        pre = self.post("/api/login/pre", {"username": "alice", "password": "password"}, False)
        self.assertEqual(
            self.post(
                "/api/login/mfa/bind",
                {"pre_token": pre.json["pre_token"], "code": pyotp.TOTP(pre.json["secret"]).now()},
                False,
            ).status_code,
            200,
        )

    def packet(self, challenge, *, device="door_a", nonce=None, user="alice", score=0.95, **extra):
        spake = Spake2Client(device, "ChangeMe-Spake2-Device-Password")
        state, message = spake.begin()
        reply = self.post("/api/security/spake2/start", message, False)
        self.assertEqual(reply.status_code, 200, reply.json)
        session = spake.finish(state, reply.json)
        return SecureEnvelope.seal(
            session,
            dict(
                request_id=challenge["request_id"],
                device_id=device,
                session_nonce=challenge["nonce"] if nonce is None else nonce,
                face_user_id=user,
                similarity_score=score,
                **extra,
            ),
        )

    def issued(self):
        created = self.post("/api/mfa/guest/create", {"device_id": "door_a"})
        return self.post(
            "/api/mfa/guest/verify", {"pass_code": created.json["pass_code"]}, False
        ).json

    def concurrent(self, path, body, authenticated=True):
        barrier = Barrier(2)

        def submit():
            with self.app.test_client() as client:
                barrier.wait(timeout=10)
                response = self.post(path, body, authenticated, client)
                return response.status_code, response.json

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(lambda _: submit(), range(2)))

    def test_guest_revocation_reaches_already_accepted_command(self):
        created = self.post(
            "/api/mfa/guest/create", {"device_id": "door_a", "guest_name": "visitor"}
        )
        credential = self.post(
            "/api/mfa/guest/verify", {"pass_code": created.json["pass_code"]}, False
        ).json
        accepted = self.post("/api/lock/unlock-token/verify", credential, False)
        self.assertEqual(accepted.status_code, 200)
        with self.app.app_context():
            guest_id = GuestPass.query.one().id
        self.assertEqual(self.post(f"/api/mfa/guest/revoke/{guest_id}", {}).status_code, 200)
        self.assertEqual(
            self.post("/api/lock/command-status", credential, False).json["status"], "revoked"
        )

    def test_guest_device_deadline_is_bounded_by_the_visit(self):
        from app.door_commands import current

        credential = self.issued()
        deadline = datetime.now() + timedelta(seconds=10)
        with self.app.app_context():
            GuestPass.query.one().valid_until = deadline
            db.session.commit()
        accepted = self.post("/api/lock/unlock-token/verify", credential, False)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json["command_expires_at"], deadline.timestamp())
        with self.app.app_context():
            self.assertEqual(current("door_a").expires_at, deadline.timestamp())
            with patch("app.door_commands.time.time", return_value=deadline.timestamp()):
                self.assertIsNone(current("door_a"))

    def test_alarm_stale_changes_and_reopening(self):
        for alarm_type in ("  ", "line\nbreak"):
            self.assertEqual(self.post("/api/trigger_alarm", {"type": alarm_type}).status_code, 400)
        self.assertEqual(self.post("/api/trigger_alarm", {"type": "test"}).status_code, 200)
        alarm = self.client.get("/api/alarms", headers=self.headers).json[0]
        url = f"/api/alarms/{alarm['id']}"

        def change(before, after):
            return self.client.patch(
                url, headers=self.headers, json={"expected_status": before, "status": after}
            )

        handled = change("pending", "resolved")
        self.assertEqual(handled.json["handled_by"], "alice")
        self.assertTrue(handled.json["handled_at"])
        self.assertEqual(change("pending", "ignored").status_code, 409)
        self.assertEqual(change("resolved", "resolved").json, handled.json)
        reopened = change("resolved", "pending")
        self.assertEqual(reopened.status_code, 200)
        self.assertIsNone(reopened.json["handled_by"])
        self.assertIsNone(reopened.json["handled_at"])

    def test_guest_exchange_survives_lost_response_expired_token_and_parallel_retries(self):
        created = self.post("/api/mfa/guest/create", {"device_id": "door_a", "max_uses": 1})
        verify = "/api/mfa/guest/verify"
        request = {"pass_code": created.json["pass_code"], "exchange_id": "aa" * 16}
        retries = self.concurrent(verify, request, False)
        self.assertEqual([code for code, _ in retries], [200, 200])
        original = retries[0][1]["unlock_token"]
        self.assertEqual(original, retries[1][1]["unlock_token"])
        self.assertEqual(
            self.post(verify, {**request, "exchange_id": "bb" * 16}, False).status_code, 401
        )
        with self.app.app_context():
            UnlockToken.query.filter_by(token=original).one().expires_at = (
                datetime.now() - timedelta(seconds=1)
            )
            db.session.commit()
        renewed = self.post(verify, request, False).json
        self.assertNotEqual(renewed["unlock_token"], original)
        self.assertEqual(
            self.post("/api/lock/unlock-token/verify", retries[0][1], False).status_code, 401
        )
        command = self.post("/api/lock/unlock-token/verify", renewed, False).json["command_id"]
        self.assertEqual(self.post(verify, request, False).json["command_id"], command)
        with self.app.app_context():
            self.assertEqual(GuestPass.query.one().used_count, 1)
            self.assertEqual(UnlockToken.query.count(), 1)
            pass_id = GuestPass.query.one().id
        self.post(f"/api/mfa/guest/revoke/{pass_id}", {})
        self.assertEqual(self.post(verify, request, False).status_code, 401)

    def test_command_capability_is_read_only_and_device_scoped(self):
        credential = self.issued()
        missing = self.post("/api/lock/command-status", credential, False)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json["code"], "NO_ACCEPTED_COMMAND")
        accepted = self.post("/api/lock/unlock-token/verify", credential, False)
        for _ in range(2):
            result = self.post("/api/lock/command-status", credential, False)
            self.assertEqual(result.json["device_id"], credential["device_id"])
            self.assertEqual(result.json["id"], accepted.json["command_id"])
            self.assertEqual(result.json["status"], "pending")
        self.assertEqual(
            self.post(
                "/api/lock/command-status", dict(credential, device_id="door_b"), False
            ).status_code,
            404,
        )
        self.assertEqual(
            self.post("/api/lock/unlock-token/verify", credential, False).status_code, 401
        )

    def test_malformed_fields_and_device_credential_cannot_enter_totp_verification(self):
        for path, body in (
            ("/api/mfa/guest/create", {"device_id": "door_a", "guest_name": []}),
            ("/api/mfa/verify/totp", {"code": [], "credential_id": {}}),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.post(path, body).status_code, 400)
        with self.app.app_context():
            credential_id = MFACredential.query.filter_by(credential_type="device").first().id
        result = self.post(
            "/api/mfa/verify/totp",
            {"credential_id": credential_id, "code": pyotp.TOTP(self.secret).now()},
        )
        self.assertEqual(result.status_code, 400)

    def test_password_login_cannot_issue_token_and_totp_is_single_use(self):
        response = self.post("/api/login", {"username": "alice", "password": "password"}, False)
        self.assertNotIn("access_token", response.json)
        body = {"pre_token": response.json["pre_token"], "code": pyotp.TOTP(self.secret).now()}
        results = self.concurrent("/api/login/mfa/verify", body, False)
        self.assertEqual(sum(status == 200 for status, _ in results), 1, results)

    def test_password_change_requires_both_factors_and_invalidates_old_login(self):
        path = "/api/account/password"
        body = {
            "current_password": "wrong",
            "new_password": "changed-password-123",
            "code": pyotp.TOTP(self.secret).now(),
        }
        self.assertEqual(self.post(path, body).status_code, 401)
        self.assertEqual(self.client.get("/api/mfa/status", headers=self.headers).status_code, 200)
        body["current_password"] = "password"
        body["new_password"] = "short"
        self.assertEqual(self.post(path, body).status_code, 400)
        body["new_password"] = "changed-password-123"
        self.assertEqual(self.post(path, body).status_code, 200)
        self.assertEqual(self.client.get("/api/mfa/status", headers=self.headers).status_code, 401)
        self.assertEqual(
            self.post(
                "/api/login/pre", {"username": "alice", "password": "password"}, False
            ).status_code,
            401,
        )
        self.assertEqual(
            self.post(
                "/api/login/pre", {"username": "alice", "password": body["new_password"]}, False
            ).status_code,
            200,
        )

    def test_operator_recovery_rotates_totp_and_preserves_approval_and_role(self):
        result = self.app.test_cli_runner().invoke(
            args=[
                "recover-account",
                "--username",
                "alice",
                "--password",
                "recovered-password-123",
                "--reset-totp",
            ]
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.client.get("/api/mfa/status", headers=self.headers).status_code, 401)
        with self.app.app_context():
            user = db.session.get(User, self.uid)
            self.assertEqual((user.status, user.role), ("approved", "admin"))
            credential = MFACredential.query.filter_by(
                user_id=self.uid, credential_type="totp"
            ).one()
            self.assertFalse(credential.is_active)
            self.assertNotEqual(credential.credential_data, self.secret)
        response = self.post(
            "/api/login/pre", {"username": "alice", "password": "recovered-password-123"}, False
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json["totp_bound"])
        secret = response.json["secret"]
        response = self.post(
            "/api/login/mfa/bind",
            {"pre_token": response.json["pre_token"], "code": pyotp.TOTP(secret).now()},
            False,
        )
        self.assertEqual(response.status_code, 200)

    def test_wrong_totp_can_retry_but_is_bounded(self):
        pre = self.post("/api/login/pre", {"username": "alice", "password": "password"}, False).json
        valid = {
            pyotp.TOTP(self.secret).at(datetime.now() + timedelta(seconds=i * 30))
            for i in (-1, 0, 1)
        }
        wrong = next(str(i).zfill(6) for i in range(100) if str(i).zfill(6) not in valid)
        for attempt in range(5):
            res = self.post(
                "/api/login/mfa/verify", {"pre_token": pre["pre_token"], "code": wrong}, False
            )
            self.assertEqual(res.status_code, 401)
            self.assertEqual(res.json["restart_login"], attempt == 4)
        res = self.post(
            "/api/login/mfa/verify",
            {"pre_token": pre["pre_token"], "code": pyotp.TOTP(self.secret).now()},
            False,
        )
        self.assertEqual(res.status_code, 401)

    def test_enrollment_qr_round_trips_the_issued_uri(self):
        import base64
        import cv2
        import numpy as np

        with self.app.app_context():
            MFACredential.query.filter_by(user_id=self.uid, credential_type="totp").delete()
            db.session.commit()
        with patch("pyotp.random_base32", return_value="JBSWY3DPEHPK3PXP" * 2):
            pre = self.post(
                "/api/login/pre", {"username": "alice", "password": "password"}, False
            ).json
        header, text = pre["qr_image"].split(",", 1)
        self.assertEqual(header, "data:image/png;base64")
        raw = base64.b64decode(text, validate=True)
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
        self.assertLessEqual(max(frame.shape), 2048)
        self.assertEqual(cv2.QRCodeDetector().detectAndDecode(frame)[0], pre["qr_uri"])

    def test_first_login_binding_and_account_revocation(self):
        with self.app.app_context():
            MFACredential.query.filter_by(user_id=self.uid, credential_type="totp").update(
                {"is_active": False}
            )
            db.session.commit()
        pre = self.post("/api/login", {"username": "alice", "password": "password"}, False).json
        body = {"pre_token": pre["pre_token"], "code": pyotp.TOTP(pre["secret"]).now()}
        res = self.post("/api/login/mfa/bind", body, False)
        self.assertEqual(res.status_code, 200, res.json)
        with self.app.app_context():
            db.session.get(User, self.uid).status = "rejected"
            db.session.commit()
        self.assertEqual(
            self.client.get("/api/account/session", headers=self.headers).status_code, 401
        )

    def test_legacy_jwt_and_direct_unlock_rejected(self):
        with self.app.app_context():
            token = create_access_token(identity="alice")
        self.assertEqual(
            self.client.get(
                "/api/mfa/status", headers={"Authorization": "Bearer " + token}
            ).status_code,
            401,
        )
        self.assertEqual(
            self.post("/api/lock/control", {"action": "UNLOCK", "device_id": "door_a"}).status_code,
            404,
        )
        self.assertEqual(
            self.post("/api/lock/control", {"action": "LOCK", "device_id": "unknown"}).status_code,
            404,
        )

    def test_token_device_expiry_and_concurrent_consumption(self):
        credential = self.issued()
        self.assertEqual(
            self.post(
                "/api/lock/unlock-token/verify", dict(credential, device_id="door_b"), False
            ).status_code,
            403,
        )
        results = self.concurrent("/api/lock/unlock-token/verify", credential, False)
        self.assertEqual(sum(status == 200 for status, _ in results), 1, results)
        accepted = next(body for status, body in results if status == 200)
        self.assertTrue(accepted["command_accepted"])
        self.assertFalse(accepted["hardware_confirmed"])
        other = self.issued()
        with self.app.app_context():
            UnlockToken.query.filter_by(token=other["unlock_token"]).one().expires_at = (
                datetime.now() - timedelta(seconds=1)
            )
            db.session.commit()
        self.assertEqual(self.post("/api/lock/unlock-token/verify", other, False).status_code, 401)

    def test_heartbeat_cannot_bypass_unlock_authorization(self):
        response = self.client.get("/api/device/status?device_id=door_a", headers=self.headers)
        self.assertFalse(response.json["is_online"])
        body = {"device_id": "door_a", "lock_status": "UNLOCKED"}
        self.assertEqual(self.post("/api/device/heartbeat", body, False).status_code, 401)
        self.assertEqual(self.post("/api/lock/sync", body, False).status_code, 401)
        challenge = {"request_id": "heartbeat", "nonce": "unused"}
        packet = self.packet(challenge, lock_status="UNLOCKED")
        response = self.post("/api/device/heartbeat", packet, False)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json["device"]["reported_status"], "UNLOCKED")
        self.assertEqual(response.json["device"]["status"], "LOCKED")

    def test_actuator_health_is_authenticated_and_does_not_imply_lock_state(self):
        challenge = {"request_id": "heartbeat", "nonce": "unused"}
        for actuator, lock_status, expected in (
            ("UNAVAILABLE", "UNKNOWN", 200),
            ("UNAVAILABLE", "UNLOCKED", 400),
            ("ERROR", "LOCKED", 400),
            ("invalid", "UNKNOWN", 400),
            ("AVAILABLE", "UNKNOWN", 200),
        ):
            packet = self.packet(challenge, lock_status=lock_status, actuator_status=actuator)
            response = self.post("/api/device/heartbeat", packet, False)
            self.assertEqual(response.status_code, expected, response.json)
            if expected == 200:
                self.assertEqual(response.json["device"]["actuator_status"], actuator)
                self.assertEqual(response.json["device"]["reported_status"], "UNKNOWN")
        # A legacy sender must clear stale capability instead of retaining it.
        response = self.post(
            "/api/device/heartbeat", self.packet(challenge, lock_status="UNKNOWN"), False
        )
        self.assertEqual(response.json["device"]["actuator_status"], "UNKNOWN")
        self.post("/api/device/heartbeat", self.packet(challenge, lock_status="LOCKED"), False)
        response = self.post(
            "/api/device/heartbeat", self.packet(challenge, actuator_status="UNAVAILABLE"), False
        )
        self.assertEqual(response.json["device"]["reported_status"], "UNKNOWN")

    def test_session_revoked_before_heartbeat_write_cannot_restore_online_status(self):
        from app.provisioning import revoke_device_capabilities
        from app.secure_payload import decrypt_secure_payload

        packet = self.packet({"request_id": "heartbeat", "nonce": "unused"}, lock_status="UNLOCKED")

        def revoke_after_acceptance(value):
            payload = decrypt_secure_payload(value)
            revoke_device_capabilities("door_a")
            db.session.commit()
            return payload

        with patch("app.routes.device.decrypt_secure_payload", side_effect=revoke_after_acceptance):
            response = self.post("/api/device/heartbeat", packet, False)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json["code"], "SECURITY_SESSION_INVALID")
        with self.app.app_context():
            door = Device.query.filter_by(device_id="door_a").one()
            self.assertIsNone(door.last_update)
            self.assertFalse(door.is_online)

    def test_heartbeat_without_measurements_does_not_refresh_old_observations(self):
        challenge = {"request_id": "heartbeat", "nonce": "unused"}
        for fields in ({"actuator_status": "ERROR"}, {}):
            old = self.packet(challenge, lock_status="LOCKED", camera_status="ONLINE", battery=40)
            self.assertEqual(self.post("/api/device/heartbeat", old, False).status_code, 200)
            result = self.post("/api/device/heartbeat", self.packet(challenge, **fields), False)
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json["device"]["reported_status"], "UNKNOWN")
            self.assertEqual(result.json["device"]["camera_status"], "UNKNOWN")
            self.assertIsNone(result.json["device"]["battery"])

    def test_consumption_rolls_back_if_commit_fails(self):
        credential = self.issued()
        with patch.object(db.session, "commit", side_effect=RuntimeError("storage failure")):
            with self.assertRaises(RuntimeError):
                self.post("/api/lock/unlock-token/verify", credential, False)
        with self.app.app_context():
            self.assertFalse(
                UnlockToken.query.filter_by(token=credential["unlock_token"]).one().is_used
            )
            self.assertEqual(Device.query.filter_by(device_id="door_a").one().status, "LOCKED")
        self.assertEqual(
            self.post("/api/lock/unlock-token/verify", credential, False).status_code, 200
        )

    def test_guest_lifecycle_history_has_device_context_without_secret(self):
        from app.models import AccessLog

        response = self.post(
            "/api/mfa/guest/create", {"device_id": "door_a", "guest_name": "visitor"}
        )
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            guest_id = GuestPass.query.one().id
        self.assertEqual(self.post("/api/mfa/guest/revoke/" + str(guest_id), {}).status_code, 200)
        with self.app.app_context():
            entries = AccessLog.query.filter(
                AccessLog.action.in_(["GUEST_PASS_CREATED", "GUEST_PASS_REVOKED"])
            ).all()
            self.assertEqual(
                {entry.action for entry in entries}, {"GUEST_PASS_CREATED", "GUEST_PASS_REVOKED"}
            )
            self.assertTrue(
                all(entry.device_id == "door_a" and entry.username == "alice" for entry in entries)
            )
            self.assertNotIn(
                response.json["pass_code"], repr([entry.__dict__ for entry in entries])
            )

    def test_guest_budget_device_binding_and_revocation(self):
        response = self.post(
            "/api/mfa/guest/create", {"device_id": "door_a", "guest_name": "guest", "max_uses": 1}
        )
        self.assertEqual(response.status_code, 200, response.json)
        results = self.concurrent(
            "/api/mfa/guest/verify", {"pass_code": response.json["pass_code"]}, False
        )
        self.assertEqual(sum(status == 200 for status, _ in results), 1, results)
        credential = next(body for status, body in results if status == 200)
        self.assertEqual(credential["device_id"], "door_a")
        with self.app.app_context():
            guest = GuestPass.query.one()
            self.assertEqual(guest.used_count, 1)
            guest_id = guest.id
        self.post("/api/mfa/guest/revoke/" + str(guest_id), {})
        self.assertEqual(
            self.post("/api/lock/unlock-token/verify", credential, False).status_code, 401
        )


if __name__ == "__main__":
    unittest.main()
