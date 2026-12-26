"""Monitor data minimization, lease boundaries, retention and recovery failure cases."""

from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

import test_role_enrollment as fixtures
from app.extensions import db
from app.maintenance import prune_media, retention_report
from app.media_storage import protect
from app.models import (
    AlarmDelivery,
    AlarmLog,
    Device,
    DoorCommand,
    FaceRecognitionLog,
    MediaAsset,
)
from app.operating_metrics import samples
from operations_load import percentiles

ROOT = Path(__file__).resolve().parents[3]


class OperatingTests(unittest.TestCase):
    setUp = fixtures.ResidentWorkflowTests.setUp
    tearDown = fixtures.ResidentWorkflowTests.tearDown

    def test_private_gauges_share_access_controls_and_have_fixed_names(self):
        url = "/api/admin/security/evidence"
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self.client.get(url, headers=self.resident_headers).status_code, 403)
        with self.app.app_context():
            db.session.add(AlarmLog(alarm_type="private-type", message="private-message"))
            db.session.commit()
        response = self.client.get(url, headers=self.admin_headers)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        operations = response.json["operations"]
        self.assertEqual(operations["devices_never_seen"], 2)
        self.assertEqual(operations["alarms_pending"], 1)
        result = self.app.test_cli_runner().invoke(args=["ops-metrics"])
        self.assertEqual(result.exit_code, 0, result.exception)
        for private in ("alice", "door_a", "door_b", "private-", "192.0.", "{"):
            self.assertNotIn(private, result.output)
        rows = result.output.splitlines()
        self.assertEqual(len(rows), len(operations) * 3)
        for index in range(0, len(rows), 3):
            help_line, kind, sample = rows[index : index + 3]
            key, value = sample.split()
            self.assertRegex(key, "^smartlock_[a-z0-9_]+$")
            self.assertTrue(help_line.startswith(f"# HELP {key} "))
            self.assertEqual(kind, f"# TYPE {key} gauge")
            self.assertIn(key.removeprefix("smartlock_"), operations)
            self.assertGreaterEqual(float(value), 0)

    def test_metrics_distinguish_late_receipts_and_expired_final_leases(self):
        with self.app.app_context():
            now = datetime.now()
            timestamp = now.timestamp()
            for index, (status, attempts, offset) in enumerate(
                (
                    ("pending", 0, 0),
                    ("pending", 2, 1),
                    ("sending", 2, 10),
                    ("sending", 4, 0),
                    ("sending", 5, 0),
                    ("failed", 5, -10),
                    ("disabled", 0, 0),
                    ("sent", 1, 0),
                )
            ):
                alarm = AlarmLog(
                    alarm_type="fixture",
                    timestamp=now - timedelta(seconds=20),
                    acknowledged_at=now if index == 0 else None,
                )
                db.session.add(alarm)
                db.session.flush()
                db.session.add(
                    AlarmDelivery(
                        alarm_id=alarm.id,
                        status=status,
                        attempts=attempts,
                        next_attempt_at=timestamp + offset,
                    )
                )
            for index, (state, receipt, at) in enumerate(
                (
                    ("pending", None, None),
                    ("revoked", "failed", timestamp),
                    ("executed", "executed", timestamp - 300),
                    ("failed", "failed", timestamp + 1),
                )
            ):
                db.session.add(
                    DoorCommand(
                        id=str(index),
                        device_id="door_a",
                        target_status="LOCKED",
                        created_at=timestamp - 10,
                        expires_at=timestamp,
                        status=state,
                        receipt_status=receipt,
                        acknowledged_at=at,
                    )
                )
            device = Device.query.filter_by(device_id="door_a").one()
            device.last_update = now + timedelta(seconds=1)
            db.session.commit()
            result = {key: value for key, _, value in samples(now)}
            for key, expected in {
                "mail_ready": 1,
                "mail_delayed": 1,
                "mail_sending": 1,
                "mail_abandoned": 1,
                "mail_failed": 2,
                "alarms_pending": 8,
                "alarms_unacknowledged": 7,
                "oldest_pending_alarm_age_seconds": 20,
                "commands_overdue": 1,
                "commands_pending": 0,
                "devices_clock_skew": 1,
                "receipts_5m": 1,
                "receipt_errors_5m": 1,
                "max_receipt_delay_5m_seconds": 10,
            }.items():
                self.assertEqual(result[key], expected, key)
            self.assertEqual(DoorCommand.query.filter_by(status="pending").count(), 1)
            self.assertEqual(AlarmDelivery.query.filter_by(status="sending").count(), 3)

    def make_photo(self):
        directory = Path(self.app.config["UPLOAD_FOLDER"])
        directory.mkdir()
        name = "a" * 32 + ".jpg"
        path = "/api/media/" + name
        old = datetime.now() - timedelta(days=31)
        db.session.add(
            MediaAsset(
                filename=name,
                device_id="door_a",
                created_at=old,
                encrypted_content=protect(b"private", name, "door_a"),
            )
        )
        db.session.add(AlarmLog(alarm_type="fixture", timestamp=old, snapshot_path=path))
        db.session.add(FaceRecognitionLog(snapshot_path=path))
        db.session.commit()
        return directory / name, path

    def test_retention_audit_and_cleanup_preserve_records_and_remove_dead_links(self):
        with self.app.app_context():
            original, _ = self.make_photo()
            original.write_bytes(b"private")
            orphan = original.with_name("b" * 32 + ".jpg")
            orphan.write_bytes(b"other")
            os.utime(orphan, (1, 1))
            runner = self.app.test_cli_runner()
            args = ["audit-retention", "--older-than-days", "30"]
            dry = runner.invoke(args=args)
            self.assertEqual(dry.exit_code, 0, dry.exception)
            self.assertEqual(runner.invoke(args=[*args, "--fail-on-overdue"]).exit_code, 1)
            self.assertNotIn("private", dry.output)
            self.assertNotIn(original.name, dry.output)
            counts = json.loads(dry.output)
            self.assertEqual(counts["legacy_copies"], 1)
            for field in ("alarms", "media", "legacy_orphans"):
                self.assertEqual(counts["overdue"][field], 1)
            self.assertEqual(prune_media(30, limit=1, apply=True), 1)
            self.assertFalse(original.exists())
            self.assertTrue(orphan.is_file())
            self.assertEqual(retention_report(30)["overdue"]["media"], 0)
            self.assertIsNone(AlarmLog.query.one().snapshot_path)
            self.assertIsNone(FaceRecognitionLog.query.one().snapshot_path)

    def test_single_clear_refuses_conflicting_copy_and_preserves_references(self):
        with self.app.app_context():
            original, path = self.make_photo()
            original.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "differs"):
                prune_media(30, apply=True)

        def clear():
            return self.client.post(
                "/api/snapshot/clear", headers=self.admin_headers, json={"snapshot": path}
            )

        self.assertEqual(clear().status_code, 409)
        self.assertEqual(original.read_bytes(), b"other")
        with self.app.app_context():
            self.assertEqual(AlarmLog.query.one().snapshot_path, path)
        original.write_bytes(b"private")
        self.assertEqual(clear().status_code, 200)
        self.assertFalse(original.exists())
        with self.app.app_context():
            self.assertIsNone(AlarmLog.query.one().snapshot_path)
            self.assertEqual(MediaAsset.query.count(), 0)

    @unittest.skipIf(os.name == "nt", "Creating a symlink on Windows may require privileges")
    def test_retention_refuses_a_redirected_storage_directory(self):
        with self.app.app_context():
            root = Path(self.app.config["UPLOAD_FOLDER"])
            other = root.with_name("separate")
            other.mkdir()
            photo = other / ("c" * 32 + ".jpg")
            photo.write_bytes(b"preserve")
            os.utime(photo, (1, 1))
            root.symlink_to(other, target_is_directory=True)
            for operation in (lambda: retention_report(30), lambda: prune_media(30, apply=True)):
                with self.assertRaisesRegex(ValueError, "directory"):
                    operation()
            self.assertEqual(photo.read_bytes(), b"preserve")

    def test_offline_integrity_check_also_detects_orphaned_foreign_keys(self):
        with patch.object(sys, "path", [str(ROOT / "deploy"), *sys.path]):
            from backup import check_database
        path = Path(self.tmp.name) / "orphan.db"
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript("""
            PRAGMA foreign_keys=OFF;
            CREATE TABLE owners(id INTEGER PRIMARY KEY);
            CREATE TABLE grants(owner INTEGER REFERENCES owners(id));
            INSERT INTO grants VALUES(1);
            """)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        with self.assertRaisesRegex(ValueError, "foreign key"):
            check_database(path)

    def test_histogram_uses_nearest_rank(self):
        self.assertEqual(
            percentiles({500: 1, 10: 45, 70: 4, 2: 50}),
            {"requests": 100, "p50_ms": 2, "p95_ms": 10, "p99_ms": 70},
        )
