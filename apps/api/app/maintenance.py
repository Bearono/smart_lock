"""Explicit bounded media retention; preview by default, no background deletion."""

from datetime import datetime, timedelta
from app.media_storage import legacy_files, legacy_path

from app.extensions import db
from app.models import (
    AccessLog,
    AlarmLog,
    AlarmTransition,
    FaceRecognitionLog,
    GuestPass,
    MediaAsset,
)


def retention_report(older_than_days):
    """Screen one policy threshold across categories without reading message or image bodies."""
    from app.entry_flow import EntryAttempt

    if not 1 <= older_than_days <= 365000:
        raise ValueError("Invalid retention window")
    cutoff = datetime.now() - timedelta(days=older_than_days)
    epoch = cutoff.timestamp()
    timestamps = {
        "media": MediaAsset.created_at,
        "alarms": AlarmLog.timestamp,
        "alarm_history": AlarmTransition.changed_at,
        "access": AccessLog.timestamp,
        "face_recognition": FaceRecognitionLog.timestamp,
        "expired_guest_passes": GuestPass.valid_until,
    }
    overdue = {
        key: db.session.query(column).filter(column < cutoff).count()
        for key, column in timestamps.items()
    }
    overdue["entry_attempts"] = EntryAttempt.query.filter(EntryAttempt.created_at < epoch).count()
    overdue["legacy_orphans"] = 0
    duplicates = 0
    for path in legacy_files():
        row = (
            db.session.query(MediaAsset.encrypted_content.is_not(None))
            .filter_by(filename=path.name)
            .first()
        )
        if row is None:
            overdue["legacy_orphans"] += int(path.stat().st_mtime < epoch)
        elif row[0]:
            duplicates += 1
    return {
        "older_than_days": older_than_days,
        "overdue": overdue,
        "legacy_copies": duplicates,
        "undated": {
            key: db.session.query(column).filter(column.is_(None)).count()
            for key, column in timestamps.items()
            if column.nullable
        },
    }


def remove_media(assets):
    """Remove only matching media references while preserving event and audit rows."""
    from app.media_storage import read_asset

    files = []
    paths = []
    for asset in assets:
        path = legacy_path(asset.filename)
        if path.exists():
            if not path.is_file():
                raise ValueError("Invalid legacy media path")
            if asset.encrypted_content is not None:
                previous = path.read_bytes()
                if previous != asset.encrypted_content and previous != read_asset(asset):
                    raise ValueError("Legacy snapshot differs from its database copy")
                db.session.expire(asset, ["encrypted_content"])
            files.append(path)
        paths.append("/api/media/" + asset.filename)
    for offset in range(0, len(paths), 500):
        for model in (AlarmLog, FaceRecognitionLog):
            model.query.filter(model.snapshot_path.in_(paths[offset : offset + 500])).update(
                {"snapshot_path": None}, synchronize_session=False
            )
    for asset in assets:
        db.session.delete(asset)
    db.session.commit()
    for path in files:
        path.unlink(missing_ok=True)


def prune_media(older_than_days, limit=1000, apply=False):
    if not 1 <= older_than_days <= 365000 or not 1 <= limit <= 10000:
        raise ValueError("Retention must be positive and limit between 1 and 10000")
    cutoff = datetime.now() - timedelta(days=older_than_days)
    assets = (
        MediaAsset.query.filter(MediaAsset.created_at < cutoff)
        .order_by(MediaAsset.created_at, MediaAsset.filename)
        .limit(limit)
        .all()
    )
    orphans = []
    for path in legacy_files():
        if len(assets) + len(orphans) >= limit:
            break
        if (
            path.stat().st_mtime < cutoff.timestamp()
            and db.session.get(MediaAsset, path.name) is None
        ):
            orphans.append(path)
    count = len(assets) + len(orphans)
    if not apply:
        return count
    # Validate the whole batch before changing the database or touching old files.
    if assets:
        remove_media(assets)
    for path in orphans:
        path.unlink(missing_ok=True)
    return count
