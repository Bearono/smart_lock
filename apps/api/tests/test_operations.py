"""Operational state, least disclosure and concurrent incident handling."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
import unittest

import test_role_enrollment as fixtures
from app.extensions import db
from app.models import (
    AlarmDelivery,
    AlarmLog,
    AlarmTransition,
    Device,
    DeviceGrant,
    DeviceProvisioning,
    MFACredential,
    User,
)
from app.provisioning import revoke_device_capabilities
from flask_jwt_extended import create_access_token
from sqlalchemy import event


class OperationsTests(unittest.TestCase):
    setUp = fixtures.ResidentWorkflowTests.setUp
    tearDown = fixtures.ResidentWorkflowTests.tearDown

    def test_consistent_status_and_network_privacy(self):
        with self.app.app_context():
            db.session.add(DeviceGrant(**self.target))
            door = Device.query.filter_by(device_id="door_a").one()
            door.ip_address, door.battery = "192.0.2.10", 0
            door.is_online = True
            door.camera_status, door.actuator_status = "ONLINE", "AVAILABLE"
            door.reported_status, door.execution_mode = "UNLOCKED", "SIMULATED"
            db.session.commit()
            now = datetime.now()
            for age, enabled, connection in (
                (None, True, "NEVER_SEEN"),
                (-10, True, "CLOCK_SKEW"),
                (120, True, "ONLINE"),
                (121, True, "OFFLINE"),
                (5, False, "DISABLED"),
                (1, True, "ONLINE"),
            ):
                with self.subTest(connection=connection, age=age):
                    door.last_update = now - timedelta(seconds=age) if age is not None else None
                    db.session.get(DeviceProvisioning, "door_a").enabled = enabled
                    db.session.commit()
                    self.assertEqual(door.connection_state(enabled=enabled, now=now), connection)
                    if age == 120:
                        continue
                    online = connection == "ONLINE"
                    url = "/api/device/status?device_id=door_a"
                    admin = self.client.get(url, headers=self.admin_headers).json
                    self.assertEqual(admin.pop("ip_address"), door.ip_address if online else None)
                    for resource in ("device", "lock"):
                        path = f"/api/{resource}/status?device_id=door_a"
                        result = self.client.get(path, headers=self.resident_headers).json
                        self.assertEqual(admin, result)
                        self.assertNotIn("ip_address", result)
                        self.assertEqual(result["connection"], connection)
                        self.assertEqual(result["is_online"], online)
                        self.assertEqual(result["status"], "LOCKED")
                        self.assertEqual(result["battery"], 0 if online else None)
                        for key in (
                            "camera_status",
                            "actuator_status",
                            "reported_status",
                            "execution_mode",
                        ):
                            self.assertEqual(
                                result[key], getattr(door, key) if online else "UNKNOWN"
                            )
            revoke_device_capabilities("door_a")
            db.session.commit()
            self.assertFalse(self.client.get(url, headers=self.admin_headers).json["is_online"])

    def create_alarm(self):
        with self.app.app_context():
            alarm = AlarmLog(alarm_type="test", device_id="door_a")
            db.session.add(alarm)
            db.session.commit()
            return f"/api/alarms/{alarm.id}"

    def test_alarm_delivery_filter_composes_before_pagination(self):
        self.create_alarm()
        with self.app.app_context():
            for status in ("failed", "failed", "sent"):
                alarm = AlarmLog(alarm_type="test", device_id="door_a")
                db.session.add(alarm)
                db.session.flush()
                db.session.add(AlarmDelivery(alarm_id=alarm.id, status=status))
            db.session.commit()
        url = "/api/alarms?status=pending&device_id=door_a&limit=1&email_status="
        for state, total in (("failed", 2), ("sent", 1), ("untracked", 1), ("disabled", 0)):
            response = self.client.get(url + state, headers=self.admin_headers)
            self.assertEqual(response.headers["X-Total-Count"], str(total))
            self.assertEqual([r["email_status"] for r in response.json], [state] if total else [])
        self.assertEqual(
            self.client.get(url + "other", headers=self.admin_headers).status_code, 400
        )
        self.assertEqual(
            self.client.get(url + "sent", headers=self.resident_headers).status_code, 403
        )

    def test_acknowledge_is_independent_of_resolution_and_delivery(self):
        url = self.create_alarm()
        self.create_alarm()
        with self.app.app_context():
            db.session.add(
                AlarmDelivery(
                    alarm_id=int(url.split("/")[-1]),
                    status="pending",
                    attempts=2,
                    next_attempt_at=1893456000,
                    lease_id="private",
                )
            )
            db.session.commit()

        action = {"action": "acknowledge", "expected_revision": 0, "note": " 正在查看 "}
        for invalid in (
            {"action": "acknowledge"},
            {**action, "status": "resolved"},
            {**action, "expected_revision": False},
            {**action, "action": "other"},
        ):
            self.assertEqual(
                self.client.patch(url, headers=self.headers, json=invalid).status_code, 400
            )
        self.assertEqual(
            self.client.patch(url, headers=self.resident_headers, json=action).status_code, 403
        )
        response = self.client.patch(url, headers=self.headers, json=action)
        self.assertEqual(response.status_code, 200)
        row = response.json
        self.assertEqual(
            (row["revision"], row["status"], row["acknowledged_by"]), (1, "pending", "alice")
        )
        self.assertIsNotNone(row["acknowledged_at"])
        self.assertIsNone(row["handled_by"])
        self.assertIsNone(row["handled_at"])
        self.assertEqual(
            (row["email_status"], row["email_attempts"], row["email_max_attempts"]),
            ("pending", 2, 5),
        )
        self.assertEqual(row["email_retry_at"], "2030-01-01T00:00:00+00:00")
        self.assertNotIn("lease_id", row)
        for version in (0, 1):
            self.assertEqual(
                self.client.patch(
                    url, headers=self.headers, json={**action, "expected_revision": version}
                ).status_code,
                409,
            )
        listing = "/api/alarms?device_id=door_a&status=pending&limit=1"
        for suffix, total in (
            ("", 2),
            ("&acknowledged=true", 1),
            ("&acknowledged=false", 1),
            ("&acknowledged=true&email_status=untracked", 0),
        ):
            reply = self.client.get(listing + suffix, headers=self.headers)
            self.assertEqual(reply.headers["X-Total-Count"], str(total))
        self.assertEqual(
            self.client.get(listing + "&acknowledged=1", headers=self.headers).status_code, 400
        )

        def change(status, revision):
            return self.client.patch(
                url, headers=self.headers, json={"status": status, "expected_revision": revision}
            )

        self.assertEqual(change("resolved", 0).status_code, 409)
        closed = change("resolved", 1).json
        self.assertEqual(closed["acknowledged_at"], row["acknowledged_at"])
        self.assertEqual(closed["handled_by"], "alice")
        self.assertEqual(
            self.client.patch(
                url, headers=self.headers, json={**action, "expected_revision": 2}
            ).status_code,
            409,
        )
        reopened = change("pending", 2).json
        for key in ("acknowledged_at", "acknowledged_by", "handled_at", "handled_by"):
            self.assertIsNone(reopened[key])
        self.assertEqual(
            self.client.patch(
                url, headers=self.headers, json={**action, "expected_revision": 3}
            ).status_code,
            200,
        )
        log = self.client.get(url + "/history", headers=self.headers).json["items"]
        self.assertEqual(
            [entry["event"] for entry in log], ["acknowledge", "status", "status", "acknowledge"]
        )
        self.assertEqual(log[-1]["note"], "正在查看")
        self.assertEqual(log[-1]["changed_at"], row["acknowledged_at"])

    def test_mail_retry_time_does_not_expose_a_lease_or_completed_delivery(self):
        self.create_alarm()
        with self.app.app_context():
            for status in ("sending", "sent", "failed", "disabled"):
                alarm = AlarmLog(alarm_type="mail")
                db.session.add(alarm)
                db.session.flush()
                db.session.add(
                    AlarmDelivery(
                        alarm_id=alarm.id,
                        status=status,
                        attempts=1,
                        next_attempt_at=1893456000,
                        lease_id="private",
                    )
                )
            db.session.commit()
        rows = self.client.get("/api/alarms", headers=self.headers).json
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertIsNone(row["email_retry_at"])
            self.assertNotIn("lease_id", row)
            if row["email_status"] == "untracked":
                self.assertIsNone(row["email_attempts"])

    def test_revision_conflict_and_stable_history_cursor(self):
        url = self.create_alarm()
        history = url + "/history"
        self.assertEqual(self.client.get(history, headers=self.resident_headers).status_code, 403)
        self.assertEqual(self.client.get(history).status_code, 401)
        for values in (
            {"expected_revision": True},
            {"expected_revision": -1},
            {"note": 1},
            {"note": "a\nb"},
            {"note": "x" * 201},
        ):
            response = self.client.patch(
                url, headers=self.headers, json={"status": "ignored", **values}
            )
            self.assertEqual(response.status_code, 400)
        for suffix in ("?status=other", "?device_id=bad!", "/1/history?before=-1"):
            self.assertEqual(
                self.client.get("/api/alarms" + suffix, headers=self.headers).status_code, 400
            )
        self.assertEqual(
            self.client.get("/api/alarms?device_id=door_b", headers=self.headers).json, []
        )
        self.assertEqual(
            self.client.get("/api/alarms?device_id=door_a", headers=self.headers).headers[
                "X-Total-Count"
            ],
            "1",
        )

        def change(revision):
            return self.client.patch(
                url,
                headers=self.headers,
                json={
                    "expected_revision": revision,
                    "status": "pending" if revision % 2 else "resolved",
                    "expected_status": "resolved" if revision % 2 else "pending",
                    "note": "  已复核  ",
                },
            )

        for i in range(12):
            response = change(i)
            self.assertEqual(response.json["revision"], i + 1)
        self.assertEqual(change(0).status_code, 409)
        no_change = self.client.patch(url, headers=self.headers, json={"status": "pending"})
        self.assertEqual(no_change.json["revision"], 12)
        first = self.client.get(history, headers=self.headers).json
        self.assertEqual(first["next_before"], 3)
        self.assertEqual(first["items"][0]["note"], "已复核")
        self.assertEqual(first["items"][0]["actor"], "alice")
        self.assertEqual(first["items"][0]["from_status"], "resolved")
        self.assertEqual(first["items"][0]["to_status"], "pending")
        self.assertEqual(change(12).status_code, 200)
        last = self.client.get(history + "?before=3", headers=self.headers).json
        self.assertEqual([row["revision"] for row in last["items"]], [2, 1])
        self.assertIsNone(last["next_before"])

    def test_simultaneous_operators_have_one_winner(self):
        url = self.create_alarm()
        with self.app.app_context():
            other = User(username="other", password_hash="unused", role="admin", status="approved")
            db.session.add(other)
            db.session.flush()
            db.session.add(
                MFACredential(
                    user_id=other.id,
                    credential_type="totp",
                    credential_data=self.secret,
                    is_active=True,
                )
            )
            db.session.commit()
            token = create_access_token(
                identity="other",
                additional_claims={"auth_version": 0, "assurance": "password_totp"},
            )
        barrier = Barrier(2)

        def submit(headers, status):
            with self.app.test_client() as client:
                barrier.wait(timeout=10)
                return client.patch(
                    url, headers=headers, json={"status": status, "expected_revision": 0}
                ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(submit, self.headers, "resolved")
            two = pool.submit(submit, {"Authorization": "Bearer " + token}, "ignored")
            self.assertEqual(sorted([one.result(), two.result()]), [200, 409])
        with self.app.app_context():
            alarm = AlarmLog.query.one()
            change = AlarmTransition.query.one()
            self.assertEqual((change.actor, change.to_status), (alarm.handled_by, alarm.status))
            self.assertEqual(change.actor, "alice" if alarm.status == "resolved" else "other")

    def test_history_failure_rolls_back_status(self):
        url = self.create_alarm()

        def fail(*args):
            raise RuntimeError("unavailable")

        event.listen(AlarmTransition, "before_insert", fail)
        try:
            for action in (
                {"action": "acknowledge", "expected_revision": 0},
                {"status": "resolved"},
            ):
                with self.assertRaisesRegex(RuntimeError, "unavailable"):
                    self.client.patch(url, headers=self.headers, json=action)
        finally:
            event.remove(AlarmTransition, "before_insert", fail)
        with self.app.app_context():
            alarm = AlarmLog.query.one()
            self.assertEqual((alarm.revision, alarm.status), (0, "pending"))
            self.assertIsNone(alarm.acknowledged_at)
            self.assertIsNone(alarm.acknowledged_by)
            self.assertEqual(AlarmTransition.query.count(), 0)
