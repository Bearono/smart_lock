"""Read the historical device credential only for legacy command records."""

from flask import current_app
from app.extensions import db
from app.models import MFACredential, DeviceGrant, DeviceProvisioning


def device_binding(user_id, device_id):
    if not device_id:
        return None
    provision = db.session.get(DeviceProvisioning, device_id)
    if (provision is not None and not provision.enabled) or (
        provision is None and not current_app.config["ALLOW_DEMO_DEVICES"]
    ):
        return None
    if not DeviceGrant.query.filter_by(user_id=user_id, device_id=device_id).first():
        return None
    return (
        MFACredential.query.filter_by(
            user_id=user_id, credential_type="device", device_id=device_id, is_active=True
        )
        .order_by(MFACredential.is_locked.desc(), MFACredential.id.asc())
        .first()
    )
