"""Role-specific sessions, enrollment confirmation and migration on disposable SQLite."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import requests
from smartlock_protocol.command_auth import signature, verify

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import bcrypt, db
from app.models import DeviceGrant, FaceEnrollment, GuestPass, PortalMigration, UnlockToken, User
from app.provisioning import revoke_device_capabilities
from app.schema import migrate_portal_authority
import test_auth_flow as fixtures


class ResidentWorkflowTests(unittest.TestCase):
    tearDown = fixtures.AuthFlowTests.tearDown

    def setUp(self):
        fixtures.AuthFlowTests.setUp(self)
        self.admin_headers = self.headers
        with self.app.app_context():
            user = User(
                username="resident",
                role="user",
                status="approved",
                password_hash=bcrypt.generate_password_hash("resident-password").decode(),
            )
            db.session.add(user)
            db.session.commit()
            self.resident_id = user.id
        login = self.client.post(
            "/api/login/pre", json={"username": "resident", "password": "resident-password"}
        )
        self.assertTrue(login.json["authenticated"])
        self.assertNotIn("pre_token", login.json)
        self.resident_headers = {"Authorization": "Bearer " + login.json["access_token"]}
        self.target = {"user_id": self.resident_id, "device_id": "door_a"}

    def overview(self):
        return self.client.get("/api/resident/overview", headers=self.resident_headers).json

    def test_resident_request_and_password_session_have_no_management_authority(self):
        self.assertEqual(self.overview()["doors"], [])
        for url, payload in (
            ("/api/admin/enrollments/start", self.target),
            ("/api/mfa/guest/create", {"device_id": "door_a"}),
            ("/api/mfa/bind/totp", {}),
            ("/api/mfa/unbind/totp", {"code": "123456"}),
            ("/api/mfa/admin/device/unlock", {"target_username": "resident"}),
            ("/api/video/capture", {"device_id": "door_a"}),
        ):
            self.assertEqual(
                self.client.post(url, json=payload, headers=self.resident_headers).status_code, 403
            )
        self.assertEqual(
            self.client.post(
                "/api/resident/enrollments", json={}, headers=self.resident_headers
            ).status_code,
            200,
        )
        self.assertTrue(self.overview()["pending_request"])
        self.assertEqual(
            self.client.get("/api/admin/enrollments", headers=self.admin_headers).json["items"][0][
                "username"
            ],
            "resident",
        )
        response = self.client.post(
            "/api/account/password",
            json={"current_password": "resident-password", "new_password": "new-resident-password"},
            headers=self.resident_headers,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.client.get("/api/account/session", headers=self.resident_headers).status_code, 401
        )

    def test_reapproval_requires_a_fresh_resident_session(self):
        for action in ("reject", "approve"):
            result = self.client.post(
                f"/api/admin/users/{self.resident_id}/{action}", headers=self.admin_headers
            )
            self.assertEqual(result.status_code, 200)
        self.assertEqual(
            self.client.get("/api/account/session", headers=self.resident_headers).status_code, 401
        )
        result = self.client.post(
            "/api/login/pre", json={"username": "resident", "password": "resident-password"}
        )
        self.assertTrue(result.json["authenticated"])

    def test_device_revocation_during_capture_prevents_confirmation(self):
        def rotate_during_capture(*args):
            revoke_device_capabilities("door_a")
            db.session.commit()
            return "c" * 64

        with patch("app.routes.enrollments.device_operation", side_effect=rotate_during_capture):
            result = self.client.post(
                "/api/admin/enrollments/start", json=self.target, headers=self.admin_headers
            )
        self.assertEqual(result.status_code, 409)
        self.assertFalse(self.overview()["doors"][0]["enrolled"])

    def test_signed_prepare_activate_and_retry_never_implicitly_grant_entry(self):
        revision = "a" * 64
        seen = []

        def dispatch(url, *, data, headers, **kwargs):
            path = "/enrollment/" + url.rsplit("/", 1)[1]
            key = "ChangeMe-Spake2-Device-Password"
            verify(key, "POST", path, data, headers)
            msg = json.loads(data)
            seen.append((path, msg["attempt"]))
            if path.endswith("activate") and len(seen) == 2:
                raise requests.Timeout()
            result = requests.Response()
            result.status_code = 200
            result._content = json.dumps(dict(attempt=msg["attempt"], revision=revision)).encode()
            result.headers["X-Enrollment-Proof"] = signature(
                key,
                "RESPONSE",
                path,
                headers["X-Command-Time"],
                headers["X-Command-Nonce"],
                result.content,
            )
            return result

        with patch("app.routes.enrollments.requests.post", side_effect=dispatch):
            first = self.client.post(
                "/api/admin/enrollments/start", json=self.target, headers=self.admin_headers
            )
            self.assertEqual(first.status_code, 503)
            self.assertFalse(self.overview()["doors"][0]["enrolled"])
            retry = self.client.post(
                "/api/admin/enrollments/start", json=self.target, headers=self.admin_headers
            )
            self.assertEqual(retry.status_code, 200, retry.json)
        self.assertEqual(
            [r[0] for r in seen],
            ["/enrollment/prepare", "/enrollment/activate", "/enrollment/activate"],
        )
        self.assertEqual(len({r[1] for r in seen}), 1)
        door = self.overview()["doors"][0]
        self.assertTrue(door["enrolled"])
        self.assertFalse(door["granted"])
        with self.app.app_context():
            db.session.add(DeviceGrant(user_id=self.resident_id, device_id="door_a"))
            db.session.commit()
        self.assertTrue(self.overview()["doors"][0]["granted"])
        with patch("app.routes.enrollments.device_operation", side_effect=ValueError("unverified")):
            self.assertEqual(
                self.client.post(
                    "/api/admin/enrollments/start", json=self.target, headers=self.admin_headers
                ).status_code,
                503,
            )
        self.assertTrue(self.overview()["doors"][0]["enrolled"])
        with self.app.app_context():
            self.assertEqual(
                db.session.get(FaceEnrollment, (self.resident_id, "door_a")).revision, revision
            )

    def test_upgrade_keeps_admin_guest_revokes_old_web_and_resident_authority(self):
        with self.app.app_context():
            db.session.delete(db.session.get(PortalMigration, "role-workspaces-v1"))
            for owner in (self.uid, self.resident_id):
                db.session.add(
                    GuestPass(
                        created_by=owner,
                        device_id="door_a",
                        pass_code=str(owner),
                        valid_from=datetime.now(),
                        valid_until=datetime.now() + timedelta(hours=1),
                    )
                )
            db.session.add(
                UnlockToken(
                    token="old",
                    user_id=self.resident_id,
                    request_id="old-web",
                    device_id="door_a",
                    expires_at=datetime.now() + timedelta(minutes=3),
                )
            )
            db.session.commit()
            migrate_portal_authority()
            db.session.commit()
            self.assertFalse(GuestPass.query.filter_by(created_by=self.resident_id).one().is_active)
            self.assertTrue(GuestPass.query.filter_by(created_by=self.uid).one().is_active)
            self.assertTrue(UnlockToken.query.filter_by(token="old").one().is_used)
            migrate_portal_authority()
            db.session.commit()
        self.assertEqual(
            self.client.post(
                "/api/mfa/open-door/request", json={}, headers=self.admin_headers
            ).status_code,
            404,
        )

    def test_existing_camera_label_can_be_confirmed_for_one_resident_only(self):
        payload = {**self.target, "template_name": "old-camera-label"}
        with patch("app.routes.enrollments.device_operation", return_value="c" * 64) as inspect:
            result = self.client.post(
                "/api/admin/enrollments/import", json=payload, headers=self.admin_headers
            )
            self.assertEqual(result.status_code, 200, result.json)
            self.assertEqual(inspect.call_args.args[3]["username"], "old-camera-label")
            self.assertEqual(
                self.client.post(
                    "/api/admin/enrollments/import",
                    json={**payload, "user_id": self.uid},
                    headers=self.admin_headers,
                ).status_code,
                409,
            )
            inspect.assert_called_once()
        with self.app.app_context():
            enrollment = db.session.get(FaceEnrollment, (self.resident_id, "door_a"))
            self.assertEqual(enrollment.template_name, "old-camera-label")
            self.assertIsNone(db.session.get(DeviceGrant, (self.resident_id, "door_a")))
