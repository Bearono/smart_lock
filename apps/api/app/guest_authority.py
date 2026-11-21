"""An approved administrator issues visitor passes for enabled doors."""

from app.extensions import db
from app.models import DeviceProvisioning


def valid_issuer(user, device_id):
    if not user or user.role != "admin" or user.status != "approved":
        return False
    provision = db.session.get(DeviceProvisioning, device_id)
    return bool(provision and provision.enabled)
