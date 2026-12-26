from contextlib import ExitStack
from contextlib import closing
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app, db
from sqlalchemy import inspect


class MigrationTests(unittest.TestCase):
    def test_offline_backup_restores_precutover_roles_grants_and_history_byte_for_byte(self):
        root = Path(__file__).resolve().parents[3]
        spec = importlib.util.spec_from_file_location("cutover_backup", root / "deploy/backup.py")
        backup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(backup)
        with TemporaryDirectory() as directory:
            work = Path(directory)
            source = work / "before"
            source.mkdir()
            old = source / "smart_lock.db"
            with closing(sqlite3.connect(old)) as con, con:
                con.executescript("""
                    CREATE TABLE users(id INTEGER PRIMARY KEY,username TEXT,password_hash TEXT,role TEXT,status TEXT);
                    INSERT INTO users VALUES(1,'operator','unused','admin','approved'),(2,'resident','unused','user','approved');
                    CREATE TABLE device_grants(user_id INTEGER,device_id TEXT,PRIMARY KEY(user_id,device_id));
                    INSERT INTO device_grants VALUES(2,'entrance');
                    CREATE TABLE access_logs(id INTEGER PRIMARY KEY,timestamp DATETIME,action TEXT,username TEXT);
                    INSERT INTO access_logs VALUES(1,'2026-01-01 01:02:03','previous entry','resident');
                    CREATE TABLE guest_passes(id INTEGER PRIMARY KEY,created_by INTEGER,pass_code TEXT,guest_name TEXT,valid_from DATETIME,valid_until DATETIME,max_uses INTEGER, used_count INTEGER,is_active BOOLEAN, created_at DATETIME);
                    INSERT INTO guest_passes(id,created_by,pass_code,is_active) VALUES(1,1,'admin-fixture',1),(2,2,'resident-fixture',1);
                """)
            archive = work / "previous.zip"
            backup.backup(source, archive)
            upgraded = work / "upgraded"
            backup.restore(archive, upgraded)
            app = create_app(
                {
                    "TESTING": True,
                    "SQLALCHEMY_DATABASE_URI": "sqlite:///"
                    + (upgraded / "smart_lock.db").as_posix(),
                }
            )
            with app.app_context():
                db.session.remove()
                db.engine.dispose()
            with closing(sqlite3.connect(upgraded / "smart_lock.db")) as con:
                self.assertEqual(
                    con.execute("SELECT id,role FROM users ORDER BY id").fetchall(),
                    [(1, "admin"), (2, "user")],
                )
                self.assertEqual(
                    con.execute("SELECT * FROM device_grants").fetchall(), [(2, "entrance")]
                )
                self.assertEqual(
                    con.execute("SELECT action FROM access_logs").fetchone(), ("previous entry",)
                )
                self.assertEqual(
                    con.execute("SELECT is_active FROM guest_passes ORDER BY id").fetchall(),
                    [(1,), (0,)],
                )
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM face_enrollments").fetchone(), (0,)
                )
            rollback = work / "rollback"
            backup.restore(archive, rollback)
            self.assertEqual((rollback / "smart_lock.db").read_bytes(), old.read_bytes())

    def test_existing_tables_receive_polling_and_pagination_indexes_once(self):
        from app.schema import upgrade_schema

        app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://"})
        with app.app_context():
            expected = {
                "door_commands": {
                    "ix_command_device_status_created",
                    "ix_command_status_expires",
                    "ix_command_receipt_time",
                },
                "alarm_deliveries": {"ix_delivery_status_next"},
                "entry_attempts": {"ix_entry_device_time_attempt", "ix_entry_user_time_attempt"},
                "alarm_logs": {"ix_alarm_status_time_id", "ix_alarm_device_time_id"},
            }
            for table, names in expected.items():
                for index in db.metadata.tables[table].indexes:
                    if index.name in names:
                        index.drop(db.session.connection())
            db.session.commit()
            upgrade_schema()
            upgrade_schema()
            for table, names in expected.items():
                found = {item["name"] for item in inspect(db.engine).get_indexes(table)}
                self.assertTrue(names <= found)
            db.session.remove()
            db.engine.dispose()

    def test_existing_transition_rows_remain_status_events(self):
        from app.models import AlarmTransition
        from app.schema import upgrade_schema

        app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://"})
        with app.app_context():
            self.addCleanup(db.engine.dispose)
            db.session.execute(db.text("ALTER TABLE alarm_transitions DROP COLUMN event"))
            db.session.execute(
                db.text("""
                INSERT INTO alarm_logs(id, alarm_type, revision, status) VALUES (1,'legacy',1,'resolved')
            """)
            )
            db.session.execute(
                db.text("""
                INSERT INTO alarm_transitions(alarm_id,revision,from_status,to_status,actor,changed_at)
                VALUES(1,1,'pending','resolved','old-operator','2026-01-01 00:00:00')
            """)
            )
            db.session.commit()
            upgrade_schema()
            upgrade_schema()
            transition = AlarmTransition.query.one()
            self.assertEqual((transition.event, transition.actor), ("status", "old-operator"))

    def test_old_schema_is_upgraded_without_assigning_legacy_permissions(self):
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            path = Path(directory) / "legacy.db"
            with sqlite3.connect(path) as connection:
                # The new security fields did not exist in the prior schema.
                connection.executescript("""
                    CREATE TABLE alarm_logs(id INTEGER PRIMARY KEY, timestamp DATETIME, alarm_type TEXT,
                        message TEXT, snapshot_path TEXT, status TEXT, handled_by TEXT);
                    INSERT INTO alarm_logs(id,alarm_type,status,handled_by)
                        VALUES(1,'legacy','resolved','old-operator');
                    CREATE TABLE auth_sessions (id INTEGER PRIMARY KEY, request_id VARCHAR(64),
                        user_id INTEGER, nonce VARCHAR(64), status VARCHAR(20), device_verified BOOLEAN,
                        face_verified BOOLEAN, totp_verified BOOLEAN, face_user_id VARCHAR(50),
                        similarity_score FLOAT, created_at DATETIME, expires_at DATETIME);
                    CREATE TABLE unlock_tokens (id INTEGER PRIMARY KEY, token VARCHAR(128),
                        user_id INTEGER, request_id VARCHAR(64), is_used BOOLEAN, created_at DATETIME,
                        expires_at DATETIME);
                    CREATE TABLE guest_passes (id INTEGER PRIMARY KEY, pass_code VARCHAR(128),
                        created_by INTEGER, guest_name VARCHAR(80), valid_from DATETIME, valid_until DATETIME,
                        max_uses INTEGER, used_count INTEGER, is_active BOOLEAN, created_at DATETIME);
                    INSERT INTO unlock_tokens (id, token, user_id, request_id, is_used, expires_at)
                        VALUES (1, 'legacy-token', 1, 'legacy-request', 0, '2099-01-01 00:00:00');
                """)
            connection.close()
            config = {
                "TESTING": True,
                "BCRYPT_LOG_ROUNDS": 4,
                "SQLALCHEMY_DATABASE_URI": "sqlite:///" + path.as_posix(),
            }
            for _ in range(2):
                app = create_app(config)
                with app.app_context():
                    cleanup.callback(db.engine.dispose)
                    inspector = inspect(db.engine)
                    for table in ("auth_sessions", "unlock_tokens", "guest_passes"):
                        self.assertIn(
                            "device_id", {column["name"] for column in inspector.get_columns(table)}
                        )
                    from app.models import AlarmLog, AlarmTransition, UnlockToken

                    alarm = db.session.get(AlarmLog, 1)
                    self.assertIsNone(alarm.acknowledged_by)
                    self.assertIsNone(alarm.acknowledged_at)
                    self.assertEqual((alarm.revision, alarm.handled_by), (0, "old-operator"))
                    self.assertEqual(AlarmTransition.query.count(), 0)

                    token = db.session.get(UnlockToken, 1)
                    self.assertIsNone(token.device_id)
                    self.assertTrue(token.is_used)
                result = app.test_client().post(
                    "/api/lock/unlock-token/verify",
                    json={"unlock_token": "legacy-token", "device_id": "door_01"},
                )
                self.assertEqual(result.status_code, 401, result.json)
                with app.app_context():
                    db.session.remove()
                    db.engine.dispose()


if __name__ == "__main__":
    unittest.main()
