from app.routes.admin import admin_required
from app.time_contract import timestamp as serialize_time
from datetime import datetime

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from app.extensions import db
from app.models import AccessLog, Device, UnlockToken, User, GuestPass
from app.guest_authority import valid_issuer
from app.secure_payload import decrypt_secure_payload
from app.permissions import require_device, current_user
from app.door_commands import acknowledge, enqueue, refresh, current as current_command
from app.models import DoorCommand
from app.security_store import load_session
from smartlock_protocol.v2 import SecureResponse
from app.validation import pagination, text_field, valid_row_id

lock_bp = Blueprint("lock", __name__)


@lock_bp.route("/status", methods=["GET"])
@jwt_required()
def get_status():
    device_id = request.args.get("device_id", "door_01")
    require_device(device_id)
    device = Device.query.filter_by(device_id=device_id).first_or_404()
    return jsonify(
        {
            "device_id": device.device_id,
            "status": device.status,
            "reported_status": device.reported_status,
            "execution_mode": device.execution_mode,
            "battery": device.battery,
            "last_update": serialize_time(device.last_update) if device.last_update else None,
        }
    ), 200


@lock_bp.route("/unlock-token/verify", methods=["POST"])
def verify_unlock_token():
    data = request.get_json() or {}
    token = data.get("unlock_token")
    device_id = data.get("device_id")

    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= 128
        or not isinstance(device_id, str)
        or not 1 <= len(device_id) <= 50
    ):
        return jsonify({"msg": "unlock_token and device_id are required"}), 400

    unlock_token = UnlockToken.query.filter_by(token=token).first()
    if not unlock_token:
        return jsonify({"msg": "Invalid unlock token"}), 401
    if unlock_token.is_used:
        return jsonify(msg="Unlock token already used", code="UNLOCK_TOKEN_USED"), 401
    if unlock_token.expires_at <= datetime.now():
        return jsonify(msg="Unlock token expired", code="UNLOCK_TOKEN_EXPIRED"), 401
    if not unlock_token.device_id or unlock_token.device_id != device_id:
        return jsonify(msg="Unlock token is not valid for this device"), 403
    user = db.session.get(User, unlock_token.user_id)
    request_id = unlock_token.request_id or ""
    guest_id = request_id.removeprefix("guest_")
    if (
        not request_id.startswith("guest_")
        or not guest_id.isdecimal()
        or not valid_row_id(int(guest_id))
        or not valid_issuer(user, device_id)
    ):
        return jsonify(msg="Visitor authorization required"), 403
    guest_pass = db.session.get(GuestPass, int(guest_id))
    if (
        not guest_pass
        or guest_pass.created_by != user.id
        or guest_pass.device_id != device_id
        or not guest_pass.is_active
        or not guest_pass.valid_from <= datetime.now() < guest_pass.valid_until
    ):
        return jsonify(msg="Guest authorization revoked or expired"), 403

    # Consume and update desired state in one transaction. Exactly one request wins.
    claimed = UnlockToken.query.filter(
        UnlockToken.id == unlock_token.id,
        UnlockToken.token == token,
        UnlockToken.is_used.is_(False),
        UnlockToken.expires_at > datetime.now(),
        UnlockToken.device_id == device_id,
    ).update({UnlockToken.is_used: True}, synchronize_session=False)
    if not claimed:
        db.session.rollback()
        return jsonify(msg="Unlock token already used or expired"), 409

    command = enqueue(device_id, "UNLOCKED", user.id, guest_pass=guest_pass)
    if command is None:
        db.session.rollback()
        return jsonify(msg="Guest authorization revoked or expired"), 403
    device = Device.query.filter_by(device_id=device_id).first()
    if not device:
        device = Device(device_id=device_id)
        db.session.add(device)
    device.status = "UNLOCKED"
    unlock_token.command_id = command.id

    db.session.add(
        AccessLog(
            action="TOKEN_UNLOCK",
            username=user.username if user else "Unknown",
            device_id=device_id,
            command_id=command.id,
        )
    )
    db.session.commit()

    return jsonify(
        {
            "msg": "Unlock token accepted",
            "command_id": command.id,
            "command_expires_at": command.expires_at,
            "device_id": device.device_id,
            "new_status": device.status,
            "command_accepted": True,
            "hardware_confirmed": False,
        }
    ), 200


@lock_bp.route("/sync", methods=["POST"])
def hardware_sync():
    packet = request.get_json() or {}
    data = decrypt_secure_payload(packet)
    device_id = data.get("device_id")
    if not device_id:
        return jsonify({"msg": "device_id is required"}), 400

    device = Device.query.filter_by(device_id=device_id).first()
    if not device:
        return jsonify({"msg": "Device not found"}), 404

    command = current_command(device_id)
    body = {"command": None}
    if command:
        body["command"] = dict(
            id=command.id, target_status=command.target_status, expires_at=command.expires_at
        )
    db.session.commit()
    session = load_session(packet["header"]["session_id"])
    return jsonify(SecureResponse.sign(session, packet["header"], "/api/lock/sync", body)), 200


@lock_bp.route("/ack", methods=["POST"])
def acknowledge_command():
    data = decrypt_secure_payload(request.get_json() or {})
    command_id = data.get("command_id")
    if not isinstance(command_id, str) or not command_id or len(command_id) > 64:
        return jsonify(msg="A valid command_id is required"), 400
    command = db.session.get(DoorCommand, command_id)
    if not command or command.device_id != data.get("device_id"):
        return jsonify(msg="Command not found", command_id=command_id, receipt_accepted=False), 404
    result = acknowledge(
        command,
        data.get("status"),
        data.get("reported_status"),
        data.get("failure_reason"),
        data.get("execution_mode", "UNKNOWN"),
        data.get("executed_at"),
    )
    db.session.commit()
    return jsonify(
        msg=result.message, command_id=command_id, receipt_accepted=result.status_code == 200
    ), result.status_code


@lock_bp.route("/commands/<command_id>")
@jwt_required()
def command_status(command_id):
    command = db.session.get(DoorCommand, command_id)
    if not command:
        return jsonify(msg="Command not found"), 404
    user = current_user()
    if user.role != "admin" and (command.user_id != user.id or command.guest_pass_id is not None):
        return jsonify(msg="Command not found"), 404
    return command_response(command)


@lock_bp.route("/command-status", methods=["POST"])
def capability_command_status():
    """Read only the outcome of a consumed bearer token; never enqueue a retry."""
    data = request.get_json() or {}
    token = text_field(data, "unlock_token")
    device_id = text_field(data, "device_id", maximum=50)
    capability = UnlockToken.query.filter_by(token=token, device_id=device_id).first()
    if not capability or not capability.command_id:
        return jsonify(
            msg="No accepted command for this credential", code="NO_ACCEPTED_COMMAND"
        ), 404
    command = db.session.get(DoorCommand, capability.command_id)
    if not command:
        return jsonify(msg="Command not found"), 404
    return command_response(command)


def command_response(command):
    """Expose one consistent snapshot to both authorized command readers."""
    refresh(command)
    db.session.commit()
    status = command.status
    return jsonify(
        id=command.id,
        device_id=command.device_id,
        status=status,
        expires_at=command.expires_at,
        execution_mode=command.execution_mode,
        execution_confirmed=status == "executed",
        hardware_confirmed=status == "executed" and command.execution_mode == "PHYSICAL",
        simulation_confirmed=status == "executed" and command.execution_mode == "SIMULATED",
        failure_reason=command.failure_reason,
        receipt_status=command.receipt_status,
        reported_status=command.reported_status,
        executed_at=command.executed_at,
        acknowledged_at=command.acknowledged_at,
    ), 200


@lock_bp.route("/history", methods=["GET"])
@admin_required
def get_history():
    page, per_page = pagination(request.args)

    query = AccessLog.query
    device_id = request.args.get("device_id")
    if device_id:
        require_device(device_id)
        query = query.filter_by(device_id=device_id)
    logs_pagination = query.order_by(AccessLog.id.desc()).paginate(
        page=page,
        per_page=per_page,
        error_out=False,
    )

    results = [
        {
            "id": log.id,
            "username": log.username,
            "action": log.action,
            "device_id": log.device_id,
            "command_id": log.command_id,
            "timestamp": serialize_time(log.timestamp),
        }
        for log in logs_pagination.items
    ]

    return jsonify(
        {
            "total": logs_pagination.total,
            "pages": logs_pagination.pages,
            "current_page": logs_pagination.page,
            "data": results,
        }
    ), 200
