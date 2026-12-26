"""Read a restored current-schema database without migrations or service startup."""

from sqlalchemy.orm import undefer

from app.database import require_binding
from app.extensions import db
from app.media_storage import read_asset
from app.models import (
    AlarmLog,
    AlarmTransition,
    DeviceProvisioning,
    MediaAsset,
    MFACredential,
    User,
)
from app.schema import verify_schema
from app.security_store import _cipher


def validate_records(*, initial_binding=False):
    verify_schema()
    if not initial_binding:
        require_binding(allow_quarantine=True)
    counts = {
        "users": User.query.count(),
        "alarms": AlarmLog.query.count(),
        "transitions": AlarmTransition.query.count(),
        "credentials": 0,
        "devices": 0,
        "media": 0,
    }
    # Loading the mapped credential column authenticates it via EncryptedCredential.
    for (credential,) in db.session.query(MFACredential.credential_data).yield_per(100):
        if credential is None:
            raise ValueError("Missing credential")
        counts["credentials"] += 1
    cipher = _cipher()
    for (secret,) in db.session.query(DeviceProvisioning.encrypted_password).yield_per(100):
        cipher.decrypt(secret)
        counts["devices"] += 1
    for asset in MediaAsset.query.options(undefer(MediaAsset.encrypted_content)).yield_per(1):
        if not read_asset(asset):
            raise ValueError("Empty snapshot")
        counts["media"] += 1
    return counts
