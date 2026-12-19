"""Explicit bounded media retention; preview by default, no background deletion."""

from datetime import datetime, timedelta
from app.media_storage import legacy_files, legacy_path

from app.extensions import db
from app.models import MediaAsset


def prune_media(older_than_days, limit=1000, apply=False):
    if older_than_days < 1 or not 1 <= limit <= 10000:
        raise ValueError("Retention must be positive and limit between 1 and 10000")
    cutoff = datetime.now() - timedelta(days=older_than_days)
    assets = (
        db.session.query(MediaAsset, MediaAsset.encrypted_content.is_(None))
        .filter(MediaAsset.created_at < cutoff)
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
    legacy = [legacy_path(asset.filename) for asset, on_disk in assets if on_disk]
    for asset, _ in assets:
        db.session.delete(asset)
    db.session.commit()
    for path in legacy + orphans:
        path.unlink(missing_ok=True)
    return count
