"""Bindings HTTP endpoints; registered on the shared MFA blueprint."""

from flask import request, jsonify
from app.extensions import db
from app.routes.admin import admin_required
from app.validation import text_field
from app.models import AccessLog, MFACredential, User
from flask_jwt_extended import get_jwt_identity
from . import mfa_bp


@mfa_bp.route("/mfa/admin/device/unlock", methods=["POST"])
@admin_required
def admin_unlock_device():
    """管理员介入：解除特定用户的设备锁定"""
    admin_name = get_jwt_identity()
    data = request.get_json() or {}
    target_username = text_field(data, "target_username", maximum=80)

    target_user = User.query.filter_by(username=target_username).first()
    if not target_user:
        return jsonify({"msg": "Target user not found"}), 404

    device_creds = MFACredential.query.filter_by(
        user_id=target_user.id, credential_type="device"
    ).all()

    if not device_creds:
        return jsonify({"msg": "No device bound to this user"}), 404

    # 执行解锁
    for device_cred in device_creds:
        device_cred.failed_attempts = 0
        device_cred.is_locked = False
    log = AccessLog(action=f"ADMIN_UNLOCK_DEVICE_FOR_{target_username}", username=admin_name)
    db.session.add(log)
    db.session.commit()

    return jsonify({"msg": f"Device for {target_username} has been successfully unlocked."}), 200
