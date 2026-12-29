"""Data contracts and versioned security boundaries for the home experience."""

from concurrent.futures import ThreadPoolExecutor
import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import time
import unittest
from unittest.mock import patch
import requests
import cv2
import numpy as np
from flask_jwt_extended import create_access_token

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app, db
from app.models import User, Device, AccessLog, MediaAsset, MFACredential, SecureMessageReceipt
from smartlock_protocol.v3 import Client, Envelope, Session, VERSION


def camera_response(payload, status=200):
    response = requests.Response()
    response.status_code = status
    response.raw = BytesIO(json.dumps(payload).encode())
    return response


class HomeContractsTests(unittest.TestCase):
    def test_reencoded_images_keep_color_and_dimensions_without_trailing_metadata(self):
        from app.media_ingest import reencode_snapshot

        frame = np.full((10, 15, 3), (32, 16, 220), np.uint8)
        for kind in (".png", ".jpg"):
            ok, encoded = cv2.imencode(kind, frame)
            self.assertTrue(ok)
            raw = reencode_snapshot(encoded.tobytes() + b"private-metadata")
            self.assertEqual(raw[:2], b"\xff\xd8")
            self.assertNotIn(b"private-metadata", raw)
            decoded = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(decoded.shape, frame.shape)
            np.testing.assert_allclose(decoded, frame, atol=4)

    def test_unsupported_or_oversize_snapshots_never_reach_the_decoder(self):
        from app.media_ingest import reencode_snapshot

        with patch("app.media_ingest.cv2.imdecode") as decode:
            for raw in (b"", b"GIF89a", b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"):
                with self.assertRaises(ValueError):
                    reencode_snapshot(raw)
            for kind in (".png", ".jpg"):
                ok, encoded = cv2.imencode(kind, np.zeros((2000, 2001), dtype=np.uint8))
                self.assertTrue(ok)
                with self.assertRaisesRegex(ValueError, "dimensions"):
                    reencode_snapshot(encoded.tobytes())
                ok, small = cv2.imencode(kind, np.zeros((10, 10), dtype=np.uint8))
                self.assertTrue(ok)
                with self.assertRaisesRegex(ValueError, "Incomplete"):
                    reencode_snapshot(small.tobytes()[:-1])
            decode.assert_not_called()

    def test_handshake_rejects_non_object_json(self):
        for endpoint in ("start", "confirm"):
            for body in ([1], "invalid", 12, True):
                with self.subTest(endpoint=endpoint, body=body):
                    self.assertEqual(
                        self.client.post("/api/security/spake2/" + endpoint, json=body).status_code,
                        400,
                    )

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.app = create_app(
            {
                "TESTING": True,
                "ALLOW_DEMO_DEVICES": True,
                "RATE_LIMIT_ENABLED": False,
                "SECRET_KEY": "s" * 48,
                "JWT_SECRET_KEY": "j" * 48,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///"
                + (Path(self.tmp.name) / "test.db").as_posix(),
                "UPLOAD_FOLDER": str(Path(self.tmp.name) / "captures"),
            }
        )
        self.client = self.app.test_client()
        self.apps = [self.app]
        with self.app.app_context():
            db.session.add_all(
                [
                    User(
                        username="operator", role="admin", status="approved", password_hash="unused"
                    ),
                    User(username="member", role="user", status="approved", password_hash="unused"),
                    Device(device_id="test_device"),
                ]
            )
            db.session.commit()
            for user in User.query.all():
                db.session.add(
                    MFACredential(
                        user_id=user.id,
                        credential_type="totp",
                        credential_data="test",
                        is_active=True,
                    )
                )
            db.session.commit()
            self.headers = {
                name: {
                    "Authorization": "Bearer "
                    + create_access_token(
                        identity=name,
                        additional_claims={
                            "assurance": "password_totp" if name == "operator" else "password",
                            "auth_version": 0,
                        },
                    )
                }
                for name in ("operator", "member")
            }

    def tearDown(self):
        for app in self.apps:
            with app.app_context():
                db.session.remove()
                db.engine.dispose()
        self.tmp.cleanup()

    def provision_camera(self):
        from app.models import DeviceProvisioning
        from app.security_store import _cipher

        with self.app.app_context():
            db.session.add(
                DeviceProvisioning(
                    device_id="test_device",
                    enabled=True,
                    service_url="https://camera.invalid",
                    encrypted_password=_cipher().encrypt(b"independent-device-secret-32-bytes"),
                )
            )
            db.session.commit()

    def test_capture_requires_login_access_and_provisioning(self):
        with patch("app.routes.video.requests.post") as dispatch:
            self.assertEqual(
                self.client.post(
                    "/api/video/capture", json={"device_id": "test_device"}
                ).status_code,
                401,
            )
            self.assertEqual(
                self.client.post(
                    "/api/video/capture",
                    json={"device_id": "test_device"},
                    headers=self.headers["member"],
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/api/video/capture",
                    json={"device_id": "test_device"},
                    headers=self.headers["operator"],
                ).status_code,
                503,
            )
            self.assertEqual(
                self.client.post(
                    "/api/video/capture", json=[], headers=self.headers["operator"]
                ).status_code,
                400,
            )
            dispatch.assert_not_called()

    def test_capture_confirms_new_device_scoped_media_and_signs_command(self):
        self.provision_camera()
        filename = "b" * 32 + ".jpg"

        def upload(*args, **kwargs):
            with self.app.app_context():
                db.session.add(MediaAsset(filename=filename, device_id="test_device"))
                db.session.commit()
            return camera_response(
                {"status": "image_sent", "info": {"snapshot": "/api/media/" + filename}}
            )

        with patch("app.routes.video.requests.post", side_effect=upload) as dispatch:
            result = self.client.post(
                "/api/video/capture",
                json={"device_id": "test_device"},
                headers=self.headers["operator"],
            )
            self.assertEqual(result.status_code, 200, result.json)
            self.assertEqual(result.json["snapshot"], "/api/media/" + filename)
            self.assertIsNone(result.json["captured_at"])
            self.assertTrue(result.json["received_at"])
            self.assertEqual(dispatch.call_args.args[0], "https://camera.invalid/capture_and_send")
            self.assertFalse(dispatch.call_args.kwargs["allow_redirects"])
            self.assertEqual(len(dispatch.call_args.kwargs["headers"]["X-Command-Signature"]), 64)
        with self.app.app_context():
            self.assertEqual(AccessLog.query.one().action, "SNAPSHOT_CAPTURE")

    def test_capture_rejects_missing_foreign_and_old_receipts(self):
        self.provision_camera()
        with self.app.app_context():
            db.session.add_all(
                [
                    MediaAsset(filename="old.jpg", device_id="test_device"),
                    MediaAsset(filename="foreign.jpg", device_id="other_device"),
                ]
            )
            db.session.commit()
        for filename in ("missing.jpg", "foreign.jpg", "old.jpg"):
            reply = camera_response(
                {"status": "image_sent", "info": {"snapshot": "/api/media/" + filename}}
            )
            with patch("app.routes.video.requests.post", return_value=reply):
                result = self.client.post(
                    "/api/video/capture",
                    json={"device_id": "test_device"},
                    headers=self.headers["operator"],
                )
                self.assertEqual(result.status_code, 502)
        with self.app.app_context():
            self.assertEqual(AccessLog.query.count(), 0)

    def test_diagnostic_cli_reads_new_encrypted_snapshot_without_a_media_file(self):
        from app.media_ingest import save_snapshot_image

        self.provision_camera()
        ok, image = cv2.imencode(".jpg", np.full((8, 12, 3), (78, 56, 34), np.uint8))
        self.assertTrue(ok)

        def upload(url, **kwargs):
            self.assertEqual(url, "https://camera.invalid/diagnostics/capture")
            self.assertFalse(kwargs["allow_redirects"])
            with self.app.app_context():
                path = save_snapshot_image(
                    base64.b64encode(image).decode(), device_id="test_device"
                )
                db.session.commit()
            return camera_response({"status": "image_sent", "info": {"snapshot": path}})

        with (
            self.app.app_context(),
            patch("app.camera_capture.requests.post", side_effect=upload),
        ):
            result = self.app.test_cli_runner().invoke(
                args=["diagnose-camera", "capture", "test_device"]
            )
            self.assertEqual(result.exit_code, 0, result.output)
            reply = json.loads(result.output)
            data = base64.b64decode(reply["image64"], validate=True)
            self.assertEqual(
                cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR).shape, (8, 12, 3)
            )
            filename = reply["snapshot"].rsplit("/", 1)[1]
            self.assertNotEqual(db.session.get(MediaAsset, filename).encrypted_content, data)
            self.assertFalse((Path(self.app.config["UPLOAD_FOLDER"]) / filename).exists())
        result = self.client.get(reply["snapshot"], headers=self.headers["operator"])
        self.assertEqual(result.data, data)

    def test_camera_replies_are_limited_during_download_and_closed_on_failure(self):
        self.provision_camera()
        response = camera_response({"padding": "x" * 65536})
        stream = response.raw
        with patch("app.camera_capture.requests.post", return_value=response) as dispatch:
            result = self.client.post(
                "/api/video/capture",
                json={"device_id": "test_device"},
                headers=self.headers["operator"],
            )
        self.assertEqual(result.status_code, 502)
        self.assertTrue(dispatch.call_args.kwargs["stream"])
        self.assertTrue(stream.closed)

    def test_capture_timeout_and_invalid_reply_do_not_retry(self):
        self.provision_camera()
        for side_effect, reply, status in (
            (requests.Timeout(), None, 504),
            (None, camera_response({}, 302), 502),
            (None, camera_response([]), 502),
        ):
            with patch(
                "app.routes.video.requests.post", side_effect=side_effect, return_value=reply
            ) as dispatch:
                result = self.client.post(
                    "/api/video/capture",
                    json={"device_id": "test_device"},
                    headers=self.headers["operator"],
                )
                self.assertEqual(result.status_code, status)
                self.assertEqual(dispatch.call_count, 1)

    def test_capture_rate_limit_blocks_device_dispatch(self):
        self.provision_camera()
        self.app.config["RATE_LIMIT_ENABLED"] = True
        with (
            patch("app.routes.video.admit", return_value=(False, 20)),
            patch("app.routes.video.requests.post") as dispatch,
        ):
            result = self.client.post(
                "/api/video/capture",
                json={"device_id": "test_device"},
                headers=self.headers["operator"],
            )
            self.assertEqual(result.status_code, 429)
            self.assertEqual(result.headers["Retry-After"], "20")
            dispatch.assert_not_called()

    def session(self, confirm=True):
        client = Client("test_device", "ChangeMe-Spake2-Device-Password")
        state, start = client.begin()
        reply = self.client.post("/api/security/spake2/start", json=start)
        self.assertEqual(reply.status_code, 200, reply.json)
        session = client.finish(state, reply.json)
        if confirm:
            result = self.client.post(
                "/api/security/spake2/confirm", json=client.confirmation(session)
            )
            self.assertEqual(result.status_code, 200, result.json)
            client.confirm(session, result.json)
        return client, session

    def packet(self, session):
        return Envelope.seal(session, {"lock_status": "LOCKED"}, endpoint="/api/device/heartbeat")

    def test_encrypted_transport_preserves_durable_replay_gate(self):
        _, session = self.session()
        packet = self.packet(session)
        recovered = packet
        self.assertEqual(self.client.post("/api/device/heartbeat", json=recovered).status_code, 200)
        restarted_app = create_app(dict(self.app.config))
        self.apps.append(restarted_app)
        self.assertEqual(
            restarted_app.test_client().post("/api/device/heartbeat", json=recovered).json["code"],
            "SECURE_MESSAGE_REPLAY",
        )
        corrupted = self.packet(session)
        corrupted["ciphertext"] = "AAAA"
        # Rejected ciphertext cannot gain authority from a structurally valid envelope.
        self.assertGreaterEqual(
            self.client.post("/api/device/heartbeat", json=corrupted).status_code, 400
        )

    def test_name_is_persistent_authorized_and_audited(self):
        url = "/api/admin/devices/test_device/name"
        self.assertEqual(
            self.client.put(
                url, json={"display_name": "入户门"}, headers=self.headers["member"]
            ).status_code,
            403,
        )
        result = self.client.put(
            url, json={"display_name": "入户门"}, headers=self.headers["operator"]
        )
        self.assertEqual(result.json["display_name"], "入户门")
        self.assertEqual(
            self.client.get("/api/device/status", headers=self.headers["operator"]).json[0][
                "display_name"
            ],
            "入户门",
        )
        with self.app.app_context():
            self.assertEqual(AccessLog.query.one().device_id, "test_device")
        self.assertEqual(
            self.client.put(
                url, json={"display_name": "x" * 61}, headers=self.headers["operator"]
            ).status_code,
            400,
        )

    def test_snapshot_is_receipt_not_capture_time(self):
        with self.app.app_context():
            db.session.add(MediaAsset(filename="a" * 32 + ".jpg", device_id="test_device"))
            db.session.commit()
        result = self.client.get(
            "/api/video/latest?device_id=test_device", headers=self.headers["operator"]
        ).json
        self.assertIsNone(result["captured_at"])
        self.assertTrue(result["received_at"])

    def test_history_filter_is_scoped_and_checks_device_access(self):
        with self.app.app_context():
            db.session.add(Device(device_id="other_device"))
            db.session.add_all(
                [
                    AccessLog(username="operator", action="LOCK", device_id="test_device"),
                    AccessLog(username="operator", action="UNLOCK", device_id="other_device"),
                    AccessLog(username="operator", action="LOCK", device_id=None),
                ]
            )
            db.session.commit()
        result = self.client.get(
            "/api/lock/history?device_id=test_device", headers=self.headers["operator"]
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["total"], 1)
        self.assertEqual(result.json["data"][0]["device_id"], "test_device")
        denied = self.client.get(
            "/api/lock/history?device_id=test_device", headers=self.headers["member"]
        )
        self.assertEqual(denied.status_code, 403)

    def test_evidence_is_admin_only_and_has_no_secret(self):
        endpoint = "/api/admin/security/evidence"
        self.assertEqual(self.client.get(endpoint, headers=self.headers["member"]).status_code, 403)
        result = self.client.get(endpoint, headers=self.headers["operator"])
        self.assertEqual(result.json["protocol"]["version"], VERSION)
        self.assertNotIn("session_key", result.get_data(as_text=True))

    def test_gcm_replay_and_restart(self):
        _, session = self.session()
        packet = self.packet(session)
        self.assertEqual(self.client.post("/api/device/heartbeat", json=packet).status_code, 200)
        with self.app.app_context():
            self.assertEqual(SecureMessageReceipt.query.one().expires_at, session.expires_at)
        app = create_app(dict(self.app.config))
        self.apps.append(app)
        restarted = app.test_client()
        self.assertEqual(
            restarted.post("/api/device/heartbeat", json=packet).json["code"],
            "SECURE_MESSAGE_REPLAY",
        )

    def test_tamper_cross_endpoint_direction_and_downgrade(self):
        _, session = self.session()
        for mutate in ("ciphertext", "endpoint", "direction", "device_id", "version", "timestamp"):
            packet = self.packet(session)
            if mutate == "ciphertext":
                packet[mutate] = "AAAA"
            else:
                packet["header"][mutate] = 0 if mutate == "timestamp" else "tampered"
            self.assertGreaterEqual(
                self.client.post("/api/device/heartbeat", json=packet).status_code, 400
            )
        packet = self.packet(session)
        self.assertEqual(self.client.post("/api/lock/ack", json=packet).status_code, 400)
        with self.app.app_context():
            self.assertEqual(Device.query.one().reported_status, "UNKNOWN")

    def test_pending_session_cannot_execute(self):
        client, session = self.session(False)
        with self.assertRaises(ValueError):
            self.packet(session)
        session.confirmed = True  # Malicious client cannot activate the server record.
        packet = self.packet(session)
        self.assertEqual(self.client.post("/api/device/heartbeat", json=packet).status_code, 401)
        invalid = client.confirmation(session)
        invalid["proof"] = "AAAA"
        self.assertEqual(
            self.client.post("/api/security/spake2/confirm", json=invalid).status_code, 400
        )

    def test_nonce_uniqueness_under_concurrency(self):
        session = Session("s", "d", b"k" * 32, time.time() + 300, confirmed=True)
        with ThreadPoolExecutor(max_workers=8) as pool:
            packets = list(
                pool.map(
                    lambda _: Envelope.seal(session, {}, endpoint="/api/device/heartbeat"),
                    range(1000),
                )
            )
        self.assertEqual(len({item["header"]["nonce"] for item in packets}), 1000)
        session.counter = 2**32
        with self.assertRaises(ValueError):
            Envelope.seal(session, {}, endpoint="/api/device/heartbeat")

    def test_client_rejects_handshake_downgrade(self):
        client = Client("test_device", "password")
        state, _ = client.begin()
        with self.assertRaises(ValueError):
            client.finish(state, {"version": "SL-SEC-v2"})
        with self.assertRaises(ValueError):
            client.finish(state, [])

    def test_malformed_confirmation_and_extra_handshake_data_are_rejected(self):
        for session_id in (None, [], {}, True, "x" * 33):
            self.assertEqual(
                self.client.post(
                    "/api/security/spake2/confirm",
                    json={"session_id": session_id, "proof": "a" * 44},
                ).status_code,
                400,
            )
        client = Client("test_device", "password")
        _, message = client.begin()
        message["unbounded_context"] = "unexpected"
        self.assertEqual(
            self.client.post("/api/security/spake2/start", json=message).status_code, 400
        )

    def test_v2_can_be_explicitly_disabled(self):
        from smartlock_protocol.v2 import Spake2Client

        self.app.config["ALLOW_PROTOCOL_V2"] = False
        _, start = Spake2Client("test_device", "password").begin()
        self.assertEqual(
            self.client.post("/api/security/spake2/start", json=start).status_code, 400
        )
        _, session = self.session()
        self.assertEqual(
            self.client.post("/api/device/heartbeat", json=self.packet(session)).status_code, 200
        )

    def test_timezone_is_declared_not_guessed(self):
        from datetime import datetime
        from app.time_contract import timestamp

        with self.app.app_context():
            self.app.config["SERVER_TIMEZONE"] = None
            self.assertEqual(timestamp(datetime(2026, 10, 8, 12)), "2026-10-08T12:00:00")
            self.app.config["SERVER_TIMEZONE"] = "UTC"
            self.assertEqual(timestamp(datetime(2026, 10, 8, 12)), "2026-10-08T12:00:00+00:00")

    def test_report_loader_returns_only_allowlisted_metadata(self):
        import json

        from app.security_evidence import CHECK_NAMES

        path = Path(self.tmp.name) / "report.json"
        self.app.config["SECURITY_REPORT_PATH"] = str(path)
        built = path.with_suffix(".sha256")
        self.app.config["BUILD_DIGEST_PATH"] = str(built)
        built.write_text("b" * 64)
        fields = dict(
            created_at="2026-10-08T00:00:00Z",
            scope="software",
            git_sha="a" * 40,
            source_digest="b" * 64,
            environment="isolated",
            passed=True,
            checks=[{"name": name, "exit_code": 0} for name in CHECK_NAMES],
            secret="must not appear",
        )
        path.write_text(json.dumps(fields))
        result = self.client.get("/api/admin/security/evidence", headers=self.headers["operator"])
        self.assertEqual(result.json["verification"]["checks"][0]["exit_code"], 0)
        self.assertEqual(result.json["verification_status"], "passed")
        self.assertNotIn("must not appear", result.get_data(as_text=True))
        checks = fields["checks"]
        for invalid in (
            checks[:1],
            checks[:-1] + [checks[0]],
            checks[::-1],
            [dict(checks[0], exit_code=False), *checks[1:]],
        ):
            path.write_text(json.dumps(dict(fields, checks=invalid)))
            rejected = self.client.get(
                "/api/admin/security/evidence", headers=self.headers["operator"]
            ).json
            self.assertEqual(rejected["verification_status"], "invalid")
            self.assertIsNone(rejected["verification"])
        for state in ("running", "failed"):
            path.write_text(json.dumps(dict(fields, checks=checks[:1], state=state, passed=False)))
            partial = self.client.get(
                "/api/admin/security/evidence", headers=self.headers["operator"]
            ).json
            self.assertEqual(partial["verification_status"], state)
            self.assertFalse(partial["verification"]["passed"])
        path.write_text(json.dumps(fields))
        built.write_text("c" * 64)
        mismatch = self.client.get(
            "/api/admin/security/evidence", headers=self.headers["operator"]
        ).json
        self.assertEqual(mismatch["verification_status"], "mismatch")
        self.assertFalse(mismatch["verification"]["passed"])
        built.unlink()
        self.assertEqual(
            self.client.get("/api/admin/security/evidence", headers=self.headers["operator"]).json[
                "verification_status"
            ],
            "unidentified",
        )
        path.write_text("{broken")
        self.assertIsNone(
            self.client.get("/api/admin/security/evidence", headers=self.headers["operator"]).json[
                "verification"
            ]
        )
