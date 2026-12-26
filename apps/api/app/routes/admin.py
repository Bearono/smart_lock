"""管理员相关接口：用户审批列表、批准/驳回。"""

from datetime import datetime
from functools import wraps

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required, get_jwt_identity

from app.extensions import db
from app.models import AccessLog, Device, DeviceGrant, MFACredential, User
from app.validation import text_field
from app.authorization import reject_access
from app.authenticators import lock_account
from app.access_management import set_device_grant


admin_bp = Blueprint("admin", __name__)


def admin_required(fn):
    """要求当前 JWT 身份是 role='admin' 的用户。"""

    @wraps(fn)
    @jwt_required()
    def wrapper(*args, **kwargs):
        username = get_jwt_identity()
        user = User.query.filter_by(username=username).first()
        if not user or user.role != "admin":
            return jsonify({"msg": "Admin privilege required"}), 403
        return fn(*args, **kwargs)

    return wrapper


@admin_bp.route("/devices/<device_id>/name", methods=["PUT"])
@admin_required
def rename_device(device_id):
    device, enabled = Device.status_query().filter(Device.device_id == device_id).first_or_404()
    device.display_name = text_field(request.get_json() or {}, "display_name", maximum=60)
    db.session.add(
        AccessLog(action="DEVICE_RENAMED", username=get_jwt_identity(), device_id=device_id)
    )
    db.session.commit()
    return jsonify(device.to_dict(enabled=enabled, now=datetime.now())), 200


@admin_bp.route("/security/evidence", methods=["GET"])
@admin_required
def security_evidence():
    from app.security_evidence import evidence

    return jsonify(evidence()), 200


@admin_bp.route("/users/<int:user_id>/devices", methods=["GET"])
@admin_required
def user_devices(user_id):
    if db.session.get(User, user_id) is None:
        return jsonify(msg="User not found"), 404
    grants = DeviceGrant.query.filter_by(user_id=user_id).order_by(DeviceGrant.device_id).all()
    locked = (
        db.session.query(MFACredential.id)
        .filter_by(user_id=user_id, credential_type="device", is_locked=True)
        .first()
        is not None
    )
    return jsonify(device_ids=[grant.device_id for grant in grants], has_locked_binding=locked), 200


@admin_bp.route("/users/<int:user_id>/devices/<device_id>", methods=["PUT"])
@admin_required
def update_device_grant(user_id, device_id):
    target = db.session.get(User, user_id)
    if target is None:
        return jsonify(msg="User not found"), 404
    granted = (request.get_json() or {}).get("granted")
    if type(granted) is not bool:
        return jsonify(msg="granted must be a boolean"), 400
    try:
        set_device_grant(target, device_id, granted=granted, actor=get_jwt_identity())
    except ValueError as exc:
        return jsonify(msg=str(exc)), 400
    db.session.commit()
    return jsonify(msg="Device access granted" if granted else "Device access revoked"), 200


@admin_bp.route("/users", methods=["GET"])
@admin_required
def list_users():
    """列出全部用户，支持按 status 过滤。"""
    status_filter = request.args.get("status")
    query = User.query
    if status_filter:
        query = query.filter_by(status=status_filter)
    users = query.order_by(User.id.desc()).all()
    return jsonify([u.to_dict() for u in users]), 200


@admin_bp.route("/users/pending", methods=["GET"])
@admin_required
def list_pending_users():
    """快捷接口：仅返回待审批用户。"""
    users = User.query.filter_by(status="pending").order_by(User.id.asc()).all()
    return jsonify([u.to_dict() for u in users]), 200


@admin_bp.route("/users/<int:user_id>/approve", methods=["POST"])
@admin_required
def approve_user(user_id):
    return review_user(user_id, "approved")


@admin_bp.route("/users/<int:user_id>/reject", methods=["POST"])
@admin_required
def reject_user(user_id):
    return review_user(user_id, "rejected")


def review_user(user_id, decision):
    """Serialize review with grant changes. A repeated decision has no side effects."""
    data = request.get_json() if request.is_json else {}
    expected = data.get("expected_status")
    if "expected_status" in data and expected not in ("approved", "rejected", "pending"):
        return jsonify(msg="Invalid expected status"), 400
    lock_account(user_id)
    target = db.session.get(User, user_id, populate_existing=True)
    if not target:
        return jsonify(msg="User not found"), 404
    approving = decision == "approved"
    if target.role == "admin":
        message = "Admin account does not need approval" if approving else "Cannot reject an admin"
        return jsonify(msg=message), 400
    if expected and target.status != expected:
        return jsonify(msg="Account status changed", code="ACCOUNT_CHANGED"), 409

    if target.status != decision:
        actor = get_jwt_identity()
        target.status = decision
        if not approving:
            reject_access(target, actor)
        target.approved_at = datetime.now() if approving else None
        target.approved_by = actor
        action = "APPROVE" if approving else "REJECT"
        db.session.add(AccessLog(action=f"ADMIN_{action}_USER_{target.username}", username=actor))
    db.session.commit()
    return jsonify(msg=f"User {decision}", user=target.to_dict()), 200
