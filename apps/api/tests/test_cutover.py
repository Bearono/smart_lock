"""Fault tests against isolated, production-mode SQLite stores."""

from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy.exc import TimeoutError as PoolTimeout
from verify_operations import deployment, seed, PHOTO, CONTENT
from app import create_app, db
from app.database import BINDING_VERSION
from app.credential_storage import CredentialStorageError
from app.entry_flow import EntryAttempt
from app.models import (
    AlarmDelivery,
    AuthSession,
    DeviceGrant,
    DeviceProvisioning,
    DeviceSecuritySession,
    DoorCommand,
    FaceEnrollmentRequest,
    GuestPass,
    LoginChallenge,
    MediaAsset,
    MFACredential,
    PortalMigration,
    StorageBinding,
    UnlockToken,
    User,
)
from app.media_storage import read_asset
from app.passwords import RECOVERY_LOCK
from app.provisioning import device_password
from app.schema import upgrade_schema
from backup import backup, check_database, install_archive, rotate_archive, verify_archive


def keys():
    return secrets.token_hex(32), secrets.token_hex(32)


class CutoverTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.data = self.root / "data"
        self.data.mkdir()
        self.keys, self.new = keys(), keys()
        self.before, self.after = self.root / "before.zip", self.root / "after.zip"
        with deployment(self.data, self.keys, initialize=True):
            pass

    def populate(self):
        with deployment(self.data, self.keys) as app, app.app_context():
            doors, self.headers, _ = seed(2, 60)
            door, self.secret, _ = doors[0]
            self.totp = MFACredential.query.one().credential_data
            now = datetime.now()
            expires = now + timedelta(minutes=1)
            db.session.add_all(
                [
                    DeviceGrant(user_id=1, device_id=door),
                    FaceEnrollmentRequest(user_id=1),
                    GuestPass(
                        created_by=1,
                        device_id=door,
                        pass_code="guest",
                        valid_from=now,
                        valid_until=expires,
                    ),
                    DoorCommand(
                        id="queued",
                        user_id=1,
                        device_id=door,
                        target_status="UNLOCKED",
                        created_at=now.timestamp(),
                        expires_at=expires.timestamp(),
                    ),
                    DeviceSecuritySession(
                        id="test",
                        device_id=door,
                        encrypted_key=b"unused",
                        expires_at=expires.timestamp(),
                    ),
                    LoginChallenge(
                        user_id=1,
                        credential_id=1,
                        binding=False,
                        token_hash="pending",
                        expires_at=expires,
                    ),
                    AuthSession(
                        user_id=1,
                        device_id=door,
                        nonce="one",
                        request_id="req",
                        status="totp_required",
                    ),
                    EntryAttempt(
                        device_id=door,
                        attempt_id="entry",
                        nonce="two",
                        created_at=now.timestamp(),
                        expires_at=expires.timestamp(),
                    ),
                    UnlockToken(token="one", user_id=1, request_id="req", expires_at=expires),
                ]
            )
            AlarmDelivery.query.update({"status": "sending", "lease_id": "held"})
            db.session.commit()
        backup(self.data, self.before)
        self.original = self.before.read_bytes()

    def cutover(self, mode):
        result = rotate_archive(self.before, self.after, self.new, mode=mode, keys=self.keys)
        self.assertEqual(result["quarantined"], mode == "recovery")
        self.assertEqual(self.before.read_bytes(), self.original)
        self.assertEqual(verify_archive(self.before, keys=self.keys)["records"], result["records"])
        with self.assertRaises(CredentialStorageError):
            verify_archive(self.after, keys=self.keys)
        restored = self.root / "restored"
        restored.mkdir()
        with self.assertRaises(CredentialStorageError):
            install_archive(self.after, restored, mode=mode, keys=self.keys)
        with self.assertRaises(ValueError):
            install_archive(
                self.after,
                restored,
                mode="recovery" if mode == "maintenance" else "maintenance",
                keys=self.new,
            )
        self.assertFalse(any(restored.iterdir()))
        install_archive(self.after, restored, mode=mode, keys=self.new)
        with self.assertRaises(ValueError):
            install_archive(self.after, restored, mode=mode, keys=self.new)
        with deployment(restored, self.new) as app, app.app_context():
            self.assertEqual(User.query.one().auth_version, 1)
            self.assertFalse(GuestPass.query.one().is_active)
            self.assertEqual(DoorCommand.query.one().status, "revoked")
            self.assertTrue(LoginChallenge.query.one().consumed)
            self.assertEqual(DeviceSecuritySession.query.count(), 0)
            self.assertEqual(EntryAttempt.query.one().status, "revoked")
            self.assertEqual(AuthSession.query.one().status, "failed")
            self.assertTrue(UnlockToken.query.one().is_used)
            self.assertEqual(read_asset(db.session.get(MediaAsset, PHOTO)), CONTENT)
        return restored

    def test_planned_rotation_keeps_primary_factors_and_grants(self):
        self.populate()
        restored = self.cutover("maintenance")
        with deployment(restored, self.new) as app, app.app_context():
            self.assertEqual(app.test_client().get("/health/ready").status_code, 200)
            self.assertEqual(
                app.test_client().get("/api/account/session", headers=self.headers).status_code, 401
            )
            self.assertEqual(device_password("review_0"), self.secret)
            self.assertEqual(MFACredential.query.one().credential_data, self.totp)
            self.assertEqual(DeviceGrant.query.count(), 1)
            self.assertEqual(AlarmDelivery.query.filter_by(status="sending").count(), 2)

    def test_disaster_copy_cannot_restore_old_authority_even_after_release(self):
        self.populate()
        restored = self.cutover("recovery")
        with deployment(restored, self.new) as app:
            client = app.test_client()
            cli = app.test_cli_runner()
            release = ["release-recovery", "--reviewed"]
            self.assertEqual(cli.invoke(args=["init-db"]).exit_code, 0)
            self.assertEqual(client.get("/health/ready").status_code, 503)
            self.assertEqual(client.get("/health/live").status_code, 200)
            self.assertEqual(
                client.get("/api/account/session", headers=self.headers).status_code, 503
            )
            self.assertNotEqual(cli.invoke(args=release).exit_code, 0)
            password = secrets.token_hex(24)
            self.assertEqual(
                cli.invoke(
                    args=["recover-account", "--username", "review", "--reset-totp"],
                    input=f"{password}\n{password}\n",
                ).exit_code,
                0,
            )
            self.assertNotEqual(cli.invoke(args=["release-recovery"]).exit_code, 0)
            self.assertEqual(cli.invoke(args=release).exit_code, 0)
            self.assertNotEqual(cli.invoke(args=release).exit_code, 0)
            self.assertEqual(client.get("/health/ready").status_code, 200)
            self.assertEqual(
                client.get("/api/account/session", headers=self.headers).status_code, 401
            )
            with app.app_context():
                self.assertNotEqual(User.query.one().password_hash, RECOVERY_LOCK)
                self.assertEqual(DeviceProvisioning.query.filter_by(enabled=True).count(), 0)
                self.assertEqual(DeviceGrant.query.count(), 0)
                self.assertEqual(FaceEnrollmentRequest.query.count(), 0)
                self.assertEqual(
                    AlarmDelivery.query.filter_by(status="disabled", lease_id=None).count(), 2
                )
                self.assertFalse(MFACredential.query.one().is_active)
                self.assertNotEqual(MFACredential.query.one().credential_data, self.totp)
        with self.assertRaises(CredentialStorageError):
            rotate_archive(
                self.after, self.root / "bypass.zip", keys(), mode="maintenance", keys=self.new
            )

    def test_failed_second_read_and_key_reuse_never_publish(self):
        self.populate()
        for invalid in (self.keys, (self.new[1], self.keys[0]), ("x", self.new[1])):
            with self.assertRaises(ValueError):
                rotate_archive(self.before, self.after, invalid, mode="maintenance", keys=self.keys)
        with patch("backup.verify_archive", side_effect=OSError):
            with self.assertRaises(OSError):
                rotate_archive(
                    self.before, self.after, self.new, mode="maintenance", keys=self.keys
                )
        self.assertFalse(self.after.exists())
        self.assertEqual(self.before.read_bytes(), self.original)
        self.after.write_bytes(b"previous")
        with self.assertRaises(FileExistsError):
            rotate_archive(self.before, self.after, self.new, mode="maintenance", keys=self.keys)
        self.assertEqual(self.after.read_bytes(), b"previous")

    def test_empty_production_store_rejects_either_wrong_key_and_deleted_binding(self):
        for wrong in ((self.new[0], self.keys[1]), (self.keys[0], self.new[1])):
            with deployment(self.data, wrong) as app, app.app_context():
                self.assertEqual(app.test_client().get("/health/ready").status_code, 503)
                with self.assertRaises(CredentialStorageError):
                    upgrade_schema()
        with deployment(self.data, self.keys) as app, app.app_context():
            StorageBinding.query.delete()
            db.session.commit()
            with self.assertRaises(CredentialStorageError):
                upgrade_schema()

    def test_development_config_cannot_open_production_or_release_recovery(self):
        with deployment(self.data, self.keys) as production, production.app_context():
            seed(1, 60)
        dev = create_app(
            {
                "DEPLOYMENT_ENV": "development",
                "SECRET_KEY": self.keys[0],
                "JWT_SECRET_KEY": self.keys[1],
                "SQLALCHEMY_DATABASE_URI": "sqlite:///" + (self.data / "smart_lock.db").as_posix(),
                "AUTO_INIT_DB": False,
            }
        )
        with dev.app_context():
            self.addCleanup(db.engine.dispose)
        client, cli = dev.test_client(), dev.test_cli_runner()
        for held in (False, True):
            with deployment(self.data, self.keys) as app, app.app_context():
                db.session.get(StorageBinding, 1).quarantined = held
                db.session.commit()
            with self.subTest(held=held):
                self.assertEqual(client.get("/health/live").status_code, 200)
                self.assertEqual(client.get("/health/ready").status_code, 503)
                response = client.get("/api/account/session")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json["code"], "CREDENTIAL_STORAGE_UNAVAILABLE")
                for args in (["init-db"], ["ops-metrics"], ["release-recovery", "--reviewed"]):
                    self.assertIsInstance(cli.invoke(args=args).exception, CredentialStorageError)
        with deployment(self.data, self.keys) as app, app.app_context():
            self.assertTrue(db.session.get(StorageBinding, 1).quarantined)

    def test_missing_binding_marker_blocks_traffic_and_reinitialization(self):
        with deployment(self.data, self.keys) as app, app.app_context():
            db.session.delete(db.session.get(PortalMigration, BINDING_VERSION))
            db.session.commit()
            self.assertEqual(app.test_client().get("/health/ready").status_code, 503)
            self.assertEqual(app.test_client().get("/api/account/session").status_code, 503)
            with self.assertRaises(CredentialStorageError):
                upgrade_schema()

    def test_busy_store_fails_closed_then_recovers_without_request_replay(self):
        with deployment(self.data, self.keys) as app, app.app_context():
            client = app.test_client()
            with db.engine.connect() as connection:
                self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_keys").scalar(), 1)
                connection.exec_driver_sql("PRAGMA busy_timeout=30")
            with closing(sqlite3.connect(self.data / "smart_lock.db")) as blocker:
                blocker.execute("BEGIN EXCLUSIVE")
                with self.assertLogs(app.logger, level="WARNING") as logs:
                    result = client.post(
                        "/api/register",
                        json={"username": "private-user", "password": "never-log-this"},
                    )
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.json["code"], "DATABASE_BUSY")
                self.assertEqual(result.headers["Retry-After"], "1")
                self.assertNotIn("never-log-this", str(logs.output))
                self.assertEqual(client.get("/health/live").status_code, 200)
                self.assertEqual(client.get("/health/ready").status_code, 503)
            self.assertEqual(client.get("/health/ready").status_code, 200)
            self.assertEqual(User.query.count(), 0)

    def test_writer_exit_rolls_back_authorization_and_audit_together(self):
        with deployment(self.data, self.keys) as app, app.app_context():
            seed(2, 10)
        # Force dirty pages to disk and terminate only the child, without a clean close.
        writer = """
import os, sqlite3
db = sqlite3.connect("file:smart_lock.db?mode=rw", uri=True)
assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
db.execute("PRAGMA cache_size=10")
db.execute("PRAGMA synchronous=FULL")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE users SET auth_version=auth_version+1")
db.executemany("INSERT INTO access_logs(action,username) VALUES (?,?)",
               [("x"*4096, "writer-fixture")]*300)
os._exit(45)
"""
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", writer], cwd=self.data, timeout=30
        )
        self.assertEqual(result.returncode, 45)
        journal = self.data / "smart_lock.db-journal"
        self.assertGreater(journal.stat().st_size, 512)
        with deployment(self.data, self.keys) as app:
            self.assertEqual(app.test_client().get("/health/ready").status_code, 200)
            with app.app_context():
                self.assertEqual(User.query.one().auth_version, 0)
                self.assertEqual(
                    db.session.execute(
                        db.text("SELECT count(*) FROM access_logs WHERE username='writer-fixture'")
                    ).scalar(),
                    0,
                )
        self.assertFalse(journal.exists())
        check_database(self.data / "smart_lock.db")

    def test_capacity_limit_rolls_back_authority_without_disclosing_sql(self):
        with deployment(self.data, self.keys) as app:

            @app.post("/api/review-write")
            def synthetic_write():
                # max_page_count is per connection. Set it on the actual writer.
                connection = db.session.connection()
                pages = connection.exec_driver_sql("PRAGMA page_count").scalar()
                self.assertEqual(
                    connection.exec_driver_sql(f"PRAGMA max_page_count={pages}").scalar(), pages
                )
                db.session.execute(db.text("UPDATE users SET auth_version=auth_version+1"))
                db.session.execute(
                    db.text(
                        "INSERT INTO access_logs(action,username) VALUES (zeroblob(1048576),'full-fixture')"
                    )
                )
                db.session.commit()
                return {"ok": True}

            with app.app_context():
                seed(2, 10)
            with self.assertLogs(app.logger, level="WARNING") as logs:
                response = app.test_client().post("/api/review-write")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json["code"], "DATABASE_UNAVAILABLE")
            self.assertNotIn("Retry-After", response.headers)
            self.assertNotIn("full-fixture", response.text + str(logs.output))
            with app.app_context():
                self.assertEqual(User.query.one().auth_version, 0)
        check_database(self.data / "smart_lock.db")

    def test_pool_timeout_keeps_liveness_independent_of_database(self):
        with deployment(self.data, self.keys) as app, app.app_context():
            client = app.test_client()
            with (
                patch.object(db.engine, "connect", side_effect=PoolTimeout("synthetic timeout")),
                self.assertLogs(app.logger, level="WARNING"),
            ):
                response = client.get("/api/account/session")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json["code"], "DATABASE_BUSY")
                self.assertEqual(response.headers["Retry-After"], "1")
                self.assertEqual(client.get("/health/live").status_code, 200)
            self.assertEqual(client.get("/health/ready").status_code, 200)
