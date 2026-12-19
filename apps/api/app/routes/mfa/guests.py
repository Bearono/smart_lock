"""Guests HTTP endpoints; registered on the shared MFA blueprint."""

from app.time_contract import timestamp as serialize_time
from flask import request, jsonify
from app.extensions import db
from app.guest_authority import valid_issuer
from app.routes.admin import admin_required
from app.authorization import revoke_guest
from app.validation import text_field
from app.models import AccessLog, GuestPass, UnlockToken, User
from flask_jwt_extended import get_jwt_identity
from datetime import datetime, timedelta
from sqlalchemy import case
import re
import secrets
import hashlib
from . import mfa_bp


@mfa_bp.route("/mfa/guest/create", methods=["POST"])
@admin_required
def create_guest_pass():
    """创建访客临时授权"""
    data = request.get_json() or {}
    device_id = text_field(data, "device_id", maximum=50)
    guest_name = data.get("guest_name")
    if isinstance(guest_name, str):
        guest_name = guest_name.strip() or None
    if guest_name is not None and (not isinstance(guest_name, str) or len(guest_name) > 80):
        return jsonify(msg="Invalid guest name"), 400
    valid_hours = data.get("valid_hours", 24)
    max_uses = data.get("max_uses", 1)

    username = get_jwt_identity()
    user = User.query.filter_by(username=username).first()
    if not valid_issuer(user, device_id):
        return jsonify(msg="An enabled door is required"), 403
    if (
        type(valid_hours) is not int
        or not 1 <= valid_hours <= 168
        or type(max_uses) is not int
        or not 1 <= max_uses <= 100
    ):
        return jsonify(msg="valid_hours must be 1-168 and max_uses 1-100"), 400

    # 生成授权码
    pass_code = secrets.token_urlsafe(16)
    pass_hash = hashlib.sha256(pass_code.encode()).hexdigest()

    guest_pass = GuestPass(
        pass_code=pass_hash,
        created_by=user.id,
        guest_name=guest_name,
        device_id=device_id,
        valid_from=datetime.now(),
        valid_until=datetime.now() + timedelta(hours=valid_hours),
        max_uses=max_uses,
    )
    db.session.add(guest_pass)
    db.session.add(AccessLog(action="GUEST_PASS_CREATED", username=username, device_id=device_id))
    db.session.commit()

    return jsonify(
        {
            "msg": "Guest pass created",
            "pass_code": pass_code,  # 明文返回给用户（仅此一次）
            "valid_until": serialize_time(guest_pass.valid_until),
            "max_uses": max_uses,
        }
    ), 200


@mfa_bp.route("/mfa/guest/verify", methods=["POST"])
def verify_guest_pass():
    """Reserve one visit. A retry of the same exchange can only recover that visit."""
    data = request.get_json() or {}
    pass_code = data.get("pass_code")
    if not isinstance(pass_code, str) or not pass_code:
        return jsonify(msg="pass_code is required"), 400
    exchange = data.get("exchange_id")
    if exchange is not None and (
        not isinstance(exchange, str) or not re.fullmatch(r"[a-f0-9]{32}", exchange)
    ):
        return jsonify(msg="Invalid exchange_id"), 400

    pass_hash = hashlib.sha256(pass_code.encode()).hexdigest()
    guest_pass = GuestPass.query.filter_by(pass_code=pass_hash, is_active=True).first()

    if not guest_pass:
        return jsonify({"msg": "Invalid pass code"}), 401
    owner = db.session.get(User, guest_pass.created_by)
    if not valid_issuer(owner, guest_pass.device_id):
        return jsonify(msg="Guest authorization revoked"), 403

    # 检查有效期
    now = datetime.now()
    if now < guest_pass.valid_from or now > guest_pass.valid_until:
        return jsonify({"msg": "Pass code expired"}), 401

    # The update serializes parallel reservations on the pass. An existing exchange
    # holds its original allowance even when the pass has no unreserved visits left.
    reservation = (
        hashlib.sha256(f"{pass_hash}:{exchange}".encode()).hexdigest() if exchange else None
    )
    existing = (
        UnlockToken.query.filter_by(guest_exchange_id=reservation).exists()
        if reservation
        else db.false()
    )
    claimed = GuestPass.query.filter(
        GuestPass.id == guest_pass.id,
        GuestPass.is_active.is_(True),
        GuestPass.valid_from <= now,
        GuestPass.valid_until > now,
        db.or_(GuestPass.used_count < GuestPass.max_uses, existing),
    ).update(
        {
            GuestPass.used_count: case(
                (existing, GuestPass.used_count), else_=GuestPass.used_count + 1
            )
        },
        synchronize_session=False,
    )
    if not claimed:
        db.session.rollback()
        return jsonify(msg="Pass code usage limit reached"), 401
    expiry = min(now + timedelta(seconds=60), guest_pass.valid_until)
    credential = (
        UnlockToken.query.filter_by(guest_exchange_id=reservation).with_for_update().first()
        if reservation
        else None
    )
    if credential is None:
        credential = UnlockToken(
            token=secrets.token_urlsafe(64),
            guest_exchange_id=reservation,
            user_id=guest_pass.created_by,
            request_id=f"guest_{guest_pass.id}",
            device_id=guest_pass.device_id,
            expires_at=expiry,
        )
        db.session.add(credential)
        db.session.add(
            AccessLog(
                action="GUEST_TOKEN_ISSUED",
                username=guest_pass.guest_name or "Guest",
                device_id=guest_pass.device_id,
            )
        )
    elif credential.is_used and not credential.command_id:
        db.session.rollback()
        return jsonify(msg="Guest authorization revoked"), 403
    elif not credential.is_used and credential.expires_at <= now:
        credential.token = secrets.token_urlsafe(64)
        credential.expires_at = expiry
    db.session.commit()

    return jsonify(
        {
            "msg": "Guest pass verified",
            "unlock_token": credential.token,
            "command_id": credential.command_id,
            "device_id": guest_pass.device_id,
            "expires_in": max(0, int((credential.expires_at - now).total_seconds())),
        }
    ), 200


@mfa_bp.route("/mfa/guest/list", methods=["GET"])
@admin_required
def list_guest_passes():
    passes = GuestPass.query.order_by(GuestPass.id.desc()).all()
    return jsonify([guest_pass.to_dict() for guest_pass in passes]), 200


@mfa_bp.route("/mfa/guest/revoke/<int:pass_id>", methods=["POST"])
@admin_required
def revoke_guest_pass(pass_id):
    """撤销访客授权"""
    username = get_jwt_identity()
    guest_pass = db.session.get(GuestPass, pass_id)
    if not guest_pass:
        return jsonify({"msg": "Pass not found"}), 404

    revoke_guest(guest_pass)
    db.session.add(
        AccessLog(action="GUEST_PASS_REVOKED", username=username, device_id=guest_pass.device_id)
    )
    db.session.commit()

    return jsonify({"msg": "Guest pass revoked"}), 200
