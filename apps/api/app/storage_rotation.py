"""Offline cutover for a private working copy. Never run against a serving database."""

import pyotp
from sqlalchemy import func, select, text

from app.extensions import db
from app.credential_storage import encrypt
from app.database import binding_value, require_binding
from app.entry_flow import EntryAttempt
from app.media_storage import protect, unprotect
from app.models import (
    AccessLog,
    AlarmDelivery,
    AuthSession,
    Device,
    DeviceGrant,
    DeviceProvisioning,
    DeviceSecuritySession,
    DoorCommand,
    FaceEnrollment,
    FaceEnrollmentRequest,
    GuestPass,
    LoginChallenge,
    MediaAsset,
    MFACredential,
    SecureMessageReceipt,
    StorageBinding,
    UnlockToken,
    User,
)
from app.security_store import _cipher
from app.passwords import RECOVERY_LOCK


def _rows(model, key, size):
    """Finish each SELECT before writing the same table. Keep at most one image in memory."""
    cursor = None
    while True:
        query = select(model).order_by(key).limit(size)
        if cursor is not None:
            query = query.where(key > cursor)
        rows = db.session.scalars(query).all()
        if not rows:
            return
        cursor = getattr(rows[-1], key.key)
        yield from rows
        db.session.flush()


def _rewrap(root, recovery):
    # Use raw text for the destination column. The ORM type would encrypt again with the old key.
    for credential in _rows(MFACredential, MFACredential.id, 100):
        reset = credential.credential_type == "totp" and (recovery or not credential.is_active)
        clear = pyotp.random_base32() if reset else credential.credential_data
        db.session.execute(
            text(
                "UPDATE mfa_credentials SET credential_data=:value, "
                "created_at=CASE WHEN :reset THEN NULL ELSE created_at END WHERE id=:id"
            ),
            {"value": encrypt(clear, root=root), "id": credential.id, "reset": reset},
        )
    source, target = _cipher(), _cipher(root=root)
    for device in _rows(DeviceProvisioning, DeviceProvisioning.device_id, 100):
        device.encrypted_password = target.encrypt(source.decrypt(device.encrypted_password))
    for asset in _rows(MediaAsset, MediaAsset.filename, 1):
        if asset.encrypted_content is None:
            raise ValueError("Import legacy media before rotation")
        content = unprotect(asset.encrypted_content, asset.filename, asset.device_id)
        asset.encrypted_content = protect(content, asset.filename, asset.device_id, root=root)


def _revoke():
    User.query.update({User.auth_version: func.coalesce(User.auth_version, 0) + 1})
    DeviceSecuritySession.query.delete()
    SecureMessageReceipt.query.delete()
    LoginChallenge.query.filter_by(consumed=False).update({"consumed": True})
    GuestPass.query.filter_by(is_active=True).update({"is_active": False})
    UnlockToken.query.filter_by(is_used=False).update({"is_used": True})
    DoorCommand.query.filter_by(status="pending").update({"status": "revoked"})
    EntryAttempt.query.filter_by(status="verifying").update(
        {"status": "revoked", "reason": "DEVICE_UNAVAILABLE"}
    )
    AuthSession.query.filter(
        AuthSession.status.in_(("pending", "processing", "face_verified", "totp_required"))
    ).update({"status": "failed"})
    FaceEnrollment.query.filter(FaceEnrollment.status.in_(("capturing", "activating"))).update(
        {"status": "failed", "candidate": None, "attempt": None}
    )
    Device.query.update(
        {
            "is_online": False,
            "ip_address": None,
            "last_update": None,
            "reported_status": "UNKNOWN",
            "actuator_status": "UNKNOWN",
            "camera_status": "UNKNOWN",
            "execution_mode": "UNKNOWN",
        }
    )


def rotate_copy(keys, *, mode):
    from flask import current_app

    require_binding()
    if mode not in ("maintenance", "recovery"):
        raise ValueError("An explicit cutover mode is required")
    root, jwt = keys
    if any(
        not isinstance(key, str) or len(key.encode()) < 32 or key.strip() != key for key in keys
    ):
        raise ValueError("Two fresh secrets of at least 32 bytes are required")
    if (
        len({root, jwt, current_app.config["SECRET_KEY"], current_app.config["JWT_SECRET_KEY"]})
        != 4
    ):
        raise ValueError("Never reuse a current or replacement key")
    recovery = mode == "recovery"
    _rewrap(root, recovery)
    _revoke()
    if recovery:
        # An old snapshot cannot establish whose account was still approved at the incident.
        User.query.update({"password_hash": RECOVERY_LOCK})
        MFACredential.query.update({"is_active": False})
        FaceEnrollment.query.update(
            {"status": "failed", "candidate": None, "attempt": None, "revision": None}
        )
        FaceEnrollmentRequest.query.delete()
        DeviceGrant.query.delete()
        DeviceProvisioning.query.update({"enabled": False})
        AlarmDelivery.query.filter(AlarmDelivery.status.in_(("pending", "sending"))).update(
            {"status": "disabled", "lease_id": None}
        )
    binding = db.session.get(StorageBinding, 1)
    binding.proof = encrypt(binding_value(jwt), root=root)
    binding.quarantined = recovery
    action = "RECOVERY_QUARANTINED" if recovery else "STORAGE_KEYS_ROTATED"
    db.session.add(AccessLog(username="operator", action=action))
    db.session.commit()
