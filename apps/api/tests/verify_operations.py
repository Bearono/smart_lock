"""Exercise a private SQLite deployment, then restore it and repeat authenticated reads."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
import zipfile

import cv2
import numpy as np
import pyotp
from flask_jwt_extended import create_access_token

# The CLI owns its subprocess environment. Config otherwise opens secret files on import.
if __name__ == "__main__":
    for variable in (
        "SECRET_KEY_FILE",
        "JWT_SECRET_KEY_FILE",
        "SENDER_PASSWORD_FILE",
        "SECRET_KEY",
        "JWT_SECRET_KEY",
        "SENDER_PASSWORD",
        "DATABASE_URL",
        "SMART_LOCK_ALLOW_DEMO_DEVICES",
        "SMART_LOCK_ALLOW_PROTOCOL_V2",
        "SMART_LOCK_REQUIRE_FACE_PAD",
        "DEVICE_DISPATCH_REQUIRED",
        "ALLOW_LEGACY_SECURE_UPLOAD",
        "SMART_LOCK_SERVER_TIMEZONE",
    ):
        os.environ.pop(variable, None)

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / component) for component in ("apps/api", "deploy", "tools")]
from app import create_app, db
from app.credential_storage import CredentialStorageError
from app.maintenance import prune_media, retention_report
from app.media_storage import protect
from app.models import (
    AlarmDelivery,
    AlarmLog,
    AlarmTransition,
    Device,
    DeviceProvisioning,
    MediaAsset,
    MFACredential,
    User,
)
from app.schema import upgrade_schema
from app.security_store import _cipher
from backup import backup, restore, rotate_archive, verify_archive
from operations_load import require, run_load
from package_release import source_digest, source_hashes

PHOTO = "b" * 32 + ".jpg"
CONTENT = cv2.imencode(".jpg", np.zeros((48, 64, 3), dtype=np.uint8))[1].tobytes()


@contextmanager
def deployment(directory, keys, *, initialize=False):
    database = directory / "smart_lock.db"
    require(initialize or database.is_file(), "Restored database missing")
    app = create_app(
        {
            "DEPLOYMENT_ENV": "production",
            "SECRET_KEY": keys[0],
            "JWT_SECRET_KEY": keys[1],
            "SQLALCHEMY_DATABASE_URI": "sqlite:///" + database.as_posix(),
            "AUTO_INIT_DB": False,
            "UPLOAD_FOLDER": str(directory / "captures"),
            "SECURITY_REPORT_PATH": str(directory / "unmounted.json"),
            "SENDER_EMAIL": "",
            "RECEIVER_EMAIL": "",
            "SENDER_PASSWORD": "",
            "SMTP_SERVER": "",
            "SECURITY_SESSION_TTL": 300,
            "TRUST_PROXY": False,
            "ALLOW_PROTOCOL_V2": False,
            "FACE_PAD_REQUIRED": True,
            "ALLOW_DEMO_DEVICES": False,
            "ALLOW_LEGACY_SECURE_UPLOAD": False,
            "DEVICE_DISPATCH_REQUIRED": True,
        }
    )
    try:
        if initialize:
            with app.app_context():
                db.create_all()
                upgrade_schema()
        yield app
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()


def seed(workers, seconds):
    operator = User(username="review", role="admin", status="approved", password_hash="unused")
    db.session.add(operator)
    db.session.flush()
    db.session.add(
        MFACredential(
            user_id=operator.id,
            credential_type="totp",
            credential_data=pyotp.random_base32(),
            is_active=True,
        )
    )
    doors = []
    for index in range(workers):
        name = f"review_{index}"
        password = secrets.token_hex(32)
        db.session.add(Device(device_id=name))
        db.session.add(
            DeviceProvisioning(
                device_id=name,
                service_url="https://device.invalid",
                encrypted_password=_cipher().encrypt(password.encode()),
            )
        )
        alarm = AlarmLog(device_id=name, alarm_type="fixture")
        db.session.add(alarm)
        db.session.flush()
        db.session.add(AlarmDelivery(alarm_id=alarm.id, status="disabled"))
        doors.append((name, password, alarm.id))
    for name, age in (("a" * 32 + ".jpg", 45), (PHOTO, 1)):
        db.session.add(
            MediaAsset(
                filename=name,
                device_id=doors[0][0],
                created_at=datetime.now() - timedelta(days=age),
                encrypted_content=protect(CONTENT, name, doors[0][0]),
            )
        )
    db.session.commit()

    def session():
        token = create_access_token(
            identity=operator.username,
            additional_claims={"auth_version": 0, "assurance": "password_totp"},
            expires_delta=timedelta(seconds=seconds + 300),
        )
        return {"Authorization": "Bearer " + token}

    return doors, session(), session()


def verify_retention():
    before = retention_report(30)
    require(before["overdue"]["media"] == 1, "Retention audit mismatch")
    require(prune_media(30) == 1 and MediaAsset.query.count() == 2, "Preview changed data")
    require(prune_media(30, limit=1, apply=True) == 1, "Bounded media deletion failed")
    require(prune_media(30) == 0 and MediaAsset.query.count() == 1, "Retention did not converge")


def reject_damage(root, archive):
    damaged = root / "damaged.zip"
    with zipfile.ZipFile(archive) as source, zipfile.ZipFile(damaged, "x") as output:
        manifest = json.loads(source.read("manifest.json"))
        manifest["smart_lock.db"] = "0" * 64
        output.writestr("manifest.json", json.dumps(manifest))
        for item in manifest:
            with source.open(item) as reader, output.open(item, "w") as writer:
                while chunk := reader.read(1024 * 1024):
                    writer.write(chunk)
    target = root / "rejected"
    try:
        restore(damaged, target)
    except ValueError as error:
        require(
            "checksum mismatch" in str(error) and not any(target.iterdir()),
            "Damaged restore left partial data",
        )
    else:
        raise RuntimeError("Damaged backup accepted")


def recover(root, keys, headers, revoked, transitions, workers):
    source = root / "source"
    archive = root / "backup.zip"
    backup(source, archive, source / "captures")
    inspection = verify_archive(archive, keys=keys)
    require(
        inspection["records"]
        == {
            "users": 1,
            "credentials": 1,
            "devices": workers,
            "media": 1,
            "alarms": workers,
            "transitions": transitions,
        },
        "Restore counts diverged",
    )
    reject_damage(root, archive)
    try:
        verify_archive(archive, keys=(secrets.token_hex(32), keys[1]))
    except CredentialStorageError:
        pass
    else:
        raise RuntimeError("Wrong storage key accepted")
    next_keys = (secrets.token_hex(32), secrets.token_hex(32))
    quarantined = root / "quarantined.zip"
    result = rotate_archive(archive, quarantined, next_keys, mode="recovery", keys=keys)
    require(result["quarantined"] and result["records"] == inspection["records"], "Recovery drift")
    held = root / "held"
    restore(quarantined, held)
    with deployment(held, next_keys) as app:
        client = app.test_client()
        require(client.get("/health/live").status_code == 200, "Liveness failed")
        require(client.get("/health/ready").status_code == 503, "Recovery hold absent")
        require(
            client.get("/api/account/session", headers=headers).status_code == 503, "Hold bypass"
        )
        with app.app_context():
            require(
                not DeviceProvisioning.query.filter_by(enabled=True).count(),
                "Restored device enabled",
            )
    restored = root / "restored"
    restore(archive, restored)

    def digest(directory):
        with (directory / "smart_lock.db").open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").digest()

    require(digest(source) == digest(restored), "Restored database differs from source")
    with deployment(restored, keys) as app:
        client = app.test_client()
        require(client.get("/health/ready").status_code == 200, "Restored schema not ready")
        response = client.get("/api/account/session", headers=revoked)
        require(
            response.status_code == 401 and response.json["code"] == "LOGIN_REQUIRED",
            "Revoked session survived recovery",
        )
        photo = client.get("/api/media/" + PHOTO, headers=headers)
        require(photo.status_code == 200 and photo.data == CONTENT, "Restored media changed")
        with app.app_context():
            for alarm in AlarmLog.query.all():
                events = AlarmTransition.query.filter_by(alarm_id=alarm.id)
                require(
                    events.count() == alarm.revision
                    and events.order_by(AlarmTransition.revision.desc()).first().to_status
                    == alarm.status,
                    "Restored alarm history diverged",
                )
    return {
        **inspection,
        "archive_bytes": archive.stat().st_size,
        "checks": [
            "counts",
            "checksum_rejection",
            "wrong_key_rejection",
            "key_rotation",
            "quarantine",
            "disabled_devices",
            "database_match",
            "readiness",
            "revoked_session",
            "private_media",
            "history",
        ],
    }


def exercise(root, seconds, workers, limit_ms):
    source = root / "source"
    source.mkdir()
    keys = (secrets.token_hex(32), secrets.token_hex(32))
    database = source / "smart_lock.db"
    with deployment(source, keys, initialize=True) as app:
        with app.app_context():
            doors, headers, revoked = seed(workers, seconds)
            verify_retention()
        client = app.test_client()
        require(client.post("/api/logout", headers=revoked).status_code == 200, "Logout failed")
        before = database.stat().st_size
        load = run_load(app, headers, doors, seconds, limit_ms)
        with app.app_context():
            transitions = AlarmTransition.query.count()
            require(
                transitions == load["requests_by_operation"]["transition"]["requests"],
                "Transition count differs from committed requests",
            )
    load["initial_database_bytes"] = before
    load["final_database_bytes"] = database.stat().st_size
    recovery = recover(root, keys, headers, revoked, transitions, workers)
    return {
        "load": load,
        "recovery": recovery,
        "retention": ["audit", "preview", "bounded_apply", "recheck"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--p95-ms", type=int, default=1000)
    args = parser.parse_args()
    if not (3 <= args.seconds <= 86400 and 2 <= args.workers <= 12 and 1 <= args.p95_ms <= 60000):
        parser.error("Use 3–86400 seconds, 2–12 workers and 1–60000 ms")
    digest = source_digest(source_hashes())
    report = {
        "source_digest": digest,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "scope": "synthetic in-process Flask WSGI and SQLite, no network or hardware",
        "passed": False,
    }
    try:
        with TemporaryDirectory(prefix="menxu-operations-") as directory:
            report.update(
                exercise(Path(directory).resolve(), args.seconds, args.workers, args.p95_ms)
            )
        require(source_digest(source_hashes()) == digest, "Source changed during operations check")
        report["passed"] = report["load"]["passed"]
    finally:
        print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
