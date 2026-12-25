"""Role-specific sessions, enrollment confirmation and migration on disposable SQLite."""

from datetime import datetime, timedelta
from io import BytesIO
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

    def test_withdraw_and_decline_are_scoped_to_the_current_request(self):
        def request(path, data, headers=None):
            return self.client.post(
                "/api/" + path, json=data, headers=headers or self.resident_headers
            )

        self.assertEqual(request("resident/enrollments", {}).status_code, 200)
        ref = self.overview()["request_ref"]
        self.assertEqual(
            request("resident/enrollments/cancel", {"request_ref": ref}).status_code, 200
        )
        self.assertFalse(self.overview()["pending_request"])
        with self.app.app_context():
            db.session.add(DeviceGrant(user_id=self.resident_id, device_id="door_a"))
            db.session.add(FaceEnrollment(**self.target, status="completed", revision="a" * 64))
            db.session.commit()
        self.assertEqual(request("resident/enrollments", {"device_id": "door_a"}).status_code, 200)
        payload = dict(self.target, request_ref=self.overview()["doors"][0]["request_ref"])
        self.assertEqual(request("admin/enrollments/decline", payload).status_code, 403)
        self.assertEqual(
            request("admin/enrollments/decline", payload, self.admin_headers).status_code, 200
        )
        door = self.overview()["doors"][0]
        self.assertTrue(door["enrolled"] and door["granted"])
        self.assertEqual(door["enrollment_status"], "completed")
        self.assertEqual(request("resident/enrollments", {"device_id": "door_a"}).status_code, 200)
        self.assertEqual(request("resident/enrollments/cancel", payload).status_code, 409)
        self.assertEqual(self.overview()["doors"][0]["enrollment_status"], "requested")

    def test_disabled_device_rejects_new_enrollment_and_stops_showing_online(self):
        from app.models import Device, DeviceProvisioning

        with self.app.app_context():
            db.session.add(DeviceGrant(user_id=self.resident_id, device_id="door_a"))
            db.session.get(DeviceProvisioning, "door_a").enabled = False
            Device.query.filter_by(device_id="door_a").one().last_update = datetime.now()
            db.session.commit()
        door = self.client.get(
            "/api/device/status?device_id=door_a", headers=self.admin_headers
        ).json
        self.assertFalse(door["enabled"])
        self.assertFalse(door["is_online"])
        self.assertFalse(self.overview()["doors"][0]["granted"])
        self.assertEqual(
            self.client.post(
                "/api/resident/enrollments",
                json={"device_id": "door_a"},
                headers=self.resident_headers,
            ).status_code,
            409,
        )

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

    def test_stale_decision_cannot_override_another_admin_and_retry_is_idempotent(self):
        from app.models import AccessLog

        base = f"/api/admin/users/{self.resident_id}"

        def review(action, expected):
            return self.client.post(
                base + "/" + action, json={"expected_status": expected}, headers=self.admin_headers
            )

        self.assertEqual(review("reject", "approved").status_code, 200)
        with self.app.app_context():
            version = db.session.get(User, self.resident_id).auth_version
        self.assertEqual(review("approve", "approved").status_code, 409)
        self.assertEqual(review("reject", "rejected").status_code, 200)
        with self.app.app_context():
            user = db.session.get(User, self.resident_id)
            self.assertEqual((user.status, user.auth_version), ("rejected", version))
            self.assertEqual(
                AccessLog.query.filter_by(action="ADMIN_REJECT_USER_resident").count(), 1
            )

    def test_bad_user_filter_never_falls_back_to_all_enrollments(self):
        for value in ("", "abc", "-1", "0", "123456789012345678901", "1&user_id=2"):
            response = self.client.get(
                "/api/admin/enrollments?user_id=" + value, headers=self.admin_headers
            )
            self.assertEqual(response.status_code, 400)
        self.assertEqual(
            self.client.get(
                "/api/admin/users/123456789012345678901/devices", headers=self.admin_headers
            ).status_code,
            400,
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

    def test_rejection_clears_primary_grants_and_enrollment_requests(self):
        from app.models import MFACredential

        base = f"/api/admin/users/{self.resident_id}"

        def change_grant(granted):
            self.assertEqual(
                self.client.put(
                    base + "/devices/door_a", json={"granted": granted}, headers=self.admin_headers
                ).status_code,
                200,
            )

        def devices():
            return self.client.get(base + "/devices", headers=self.admin_headers).json

        self.assertFalse(devices()["has_locked_binding"])
        with self.app.app_context():
            db.session.add(
                MFACredential(
                    user_id=self.resident_id,
                    device_id="door_a",
                    credential_type="device",
                    credential_data="",
                    is_locked=True,
                )
            )
            db.session.commit()
        self.assertTrue(devices()["has_locked_binding"])
        change_grant(True)
        self.assertTrue(self.overview()["doors"][0]["locked"])
        for data in ({}, {"device_id": "door_a"}):
            self.assertEqual(
                self.client.post(
                    "/api/resident/enrollments", json=data, headers=self.resident_headers
                ).status_code,
                200,
            )
        for action in ("reject", "approve"):
            self.assertEqual(
                self.client.post(base + "/" + action, headers=self.admin_headers).status_code, 200
            )
        self.assertEqual(devices()["device_ids"], [])
        items = self.client.get("/api/admin/enrollments", headers=self.admin_headers).json["items"]
        self.assertFalse(any(item["status"] == "requested" for item in items))
        actions = self.client.get(
            "/api/lock/history?device_id=door_a", headers=self.admin_headers
        ).json["data"]
        self.assertTrue(
            {"GRANT:resident:door_a", "REVOKE:resident:door_a"}
            <= {row["action"] for row in actions}
        )
        change_grant(True)
        self.assertEqual(devices()["device_ids"], ["door_a"])

    def test_upgrade_repairs_previously_reapproved_grants_without_removing_later_explicit_grant(
        self,
    ):
        from app.schema import migrate_rejected_grants
        from app.models import AccessLog

        with self.app.app_context():
            db.session.delete(db.session.get(PortalMigration, "revoked-grants-v2"))
            for name in ("door_a", "door_b"):
                db.session.add(DeviceGrant(user_id=self.resident_id, device_id=name))
                db.session.add(AccessLog(action="GRANT:resident:" + name, username="fixture"))
            db.session.flush()
            db.session.add(AccessLog(action="ADMIN_REJECT_USER_resident", username="fixture"))
            db.session.flush()
            db.session.add(AccessLog(action="ADMIN_APPROVE_USER_resident", username="fixture"))
            db.session.add(AccessLog(action="GRANT:resident:door_b", username="fixture"))
            db.session.commit()
            migrate_rejected_grants()
            db.session.commit()
            migrate_rejected_grants()
            self.assertIsNone(db.session.get(DeviceGrant, (self.resident_id, "door_a")))
            self.assertIsNotNone(db.session.get(DeviceGrant, (self.resident_id, "door_b")))
            self.assertEqual(AccessLog.query.filter_by(device_id="door_a").count(), 2)

    def test_assignment_closes_general_request_and_expired_preparation_allows_new_capture(self):
        self.client.post("/api/resident/enrollments", json={}, headers=self.resident_headers)
        ref = self.overview()["request_ref"]

        from app.routes.enrollments import device_operation as operate

        def device(door, origin, operation, payload):
            if operation == "prepare":
                self.assertFalse(self.overview()["pending_request"])
                stale = self.client.post(
                    "/api/resident/enrollments/cancel",
                    json={"request_ref": ref},
                    headers=self.resident_headers,
                )
                self.assertEqual(stale.status_code, 409)
                return "a" * 64
            response = requests.Response()
            response.status_code = 409
            response.raw = BytesIO(b'{"code":"ENROLLMENT_EXPIRED"}')
            with patch("app.routes.enrollments.requests.post", return_value=response):
                return operate(door, origin, operation, payload)

        with patch("app.routes.enrollments.device_operation", side_effect=device):
            failed = self.client.post(
                "/api/admin/enrollments/start", json=self.target, headers=self.admin_headers
            )
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(self.overview()["doors"][0]["enrollment_status"], "failed")
        with patch("app.routes.enrollments.device_operation", return_value="b" * 64):
            refreshed = self.client.post(
                "/api/admin/enrollments/start", json=self.target, headers=self.admin_headers
            )
        self.assertEqual(refreshed.status_code, 200)
        self.assertTrue(self.overview()["doors"][0]["enrolled"])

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
            if path.endswith("activate") and len(seen) == 3:
                result.status_code = 409
                result.raw = BytesIO(b'{"msg":"Camera is busy"}')
                return result
            result.status_code = 200
            raw = json.dumps(dict(attempt=msg["attempt"], revision=revision)).encode()
            result.raw = BytesIO(raw)
            result.headers["X-Enrollment-Proof"] = signature(
                key,
                "RESPONSE",
                path,
                headers["X-Command-Time"],
                headers["X-Command-Nonce"],
                raw,
            )
            return result

        with patch("app.routes.enrollments.requests.post", side_effect=dispatch):
            first = self.client.post(
                "/api/admin/enrollments/start", json=self.target, headers=self.admin_headers
            )
            self.assertEqual(first.status_code, 503)
            self.assertFalse(self.overview()["doors"][0]["enrolled"])
            pending = self.client.get("/api/admin/enrollments", headers=self.admin_headers).json[
                "items"
            ][0]
            self.assertEqual(pending["status"], "activating")
            self.assertEqual(pending["resume_attempt"], seen[0][1])
            payload = dict(self.target, resume_attempt=pending["resume_attempt"])
            busy = self.client.post(
                "/api/admin/enrollments/start", json=payload, headers=self.admin_headers
            )
            self.assertEqual(busy.status_code, 503)
            self.assertEqual(self.overview()["doors"][0]["enrollment_status"], "activating")
            retry = self.client.post(
                "/api/admin/enrollments/start", json=payload, headers=self.admin_headers
            )
            self.assertEqual(retry.status_code, 200, retry.json)
            repeated = self.client.post(
                "/api/admin/enrollments/start", json=payload, headers=self.admin_headers
            )
            self.assertEqual(repeated.status_code, 200)
            stale = self.client.post(
                "/api/admin/enrollments/start",
                json=dict(payload, resume_attempt="0" * 32),
                headers=self.admin_headers,
            )
            self.assertEqual(stale.status_code, 409)
        self.assertEqual(
            [r[0] for r in seen],
            ["/enrollment/prepare"] + ["/enrollment/activate"] * 3,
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
