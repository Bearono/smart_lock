from datetime import datetime
import ipaddress

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from app.extensions import db
from app.models import Device, DeviceSecuritySession
from app.secure_payload import decrypt_secure_payload
from app.permissions import current_user, permitted_devices, require_device


device_bp = Blueprint("device", __name__)


@device_bp.route("/heartbeat", methods=["POST"])
def heartbeat():
    packet = request.get_json() or {}
    data = decrypt_secure_payload(packet)
    device_id = data.get("device_id")
    if not device_id:
        return jsonify({"msg": "device_id is required"}), 400
    battery = data.get("battery")
    if battery is not None and (type(battery) is not int or not 0 <= battery <= 100):
        return jsonify(msg="Battery must be an integer from 0 to 100"), 400
    if data.get("lock_status") not in (None, "LOCKED", "UNLOCKED", "UNKNOWN"):
        return jsonify(msg="Invalid reported lock status"), 400
    if data.get("camera_status") not in (None, "ONLINE", "OFFLINE", "ERROR", "UNKNOWN"):
        return jsonify(msg="Invalid camera status"), 400
    if data.get("actuator_status") not in (None, "AVAILABLE", "UNAVAILABLE", "ERROR", "UNKNOWN"):
        return jsonify(msg="Invalid actuator status"), 400
    if data.get("execution_mode") not in (None, "PHYSICAL", "SIMULATED", "UNKNOWN"):
        return jsonify(msg="Invalid execution mode"), 400
    if data.get("actuator_status") in ("UNAVAILABLE", "ERROR") and data.get("lock_status") in (
        "LOCKED",
        "UNLOCKED",
    ):
        return jsonify(msg="Unavailable actuator cannot confirm a lock state"), 400
    address = data.get("ip") or request.remote_addr
    if not isinstance(address, str):
        return jsonify(msg="Invalid device IP address"), 400
    try:
        address = str(ipaddress.ip_address(address))
    except ValueError:
        return jsonify(msg="Invalid device IP address"), 400

    device = Device.query.filter_by(device_id=device_id).first()
    if not device:
        device = Device(device_id=device_id)
        db.session.add(device)

    device.reported_status = data.get("lock_status") or "UNKNOWN"
    device.battery = battery
    device.camera_status = data.get("camera_status") or "UNKNOWN"
    device.actuator_status = data.get("actuator_status") or "UNKNOWN"
    device.execution_mode = data.get("execution_mode") or "UNKNOWN"

    device.ip_address = address
    device.is_online = True
    device.last_update = datetime.now()
    # Serialize with disable/rotation on the device row. The envelope may have
    # been accepted before the operator revoked the session.
    db.session.flush()
    session = (
        DeviceSecuritySession.query.with_entities(DeviceSecuritySession.id)
        .filter_by(id=packet["header"]["session_id"], device_id=device_id)
        .with_for_update()
        .first()
    )
    if session is None:
        db.session.rollback()
        return jsonify(msg="Device session revoked", code="SECURITY_SESSION_INVALID"), 401
    snapshot = device.to_dict(enabled=True, now=device.last_update)
    db.session.commit()

    return jsonify(msg="Heartbeat received", device=snapshot), 200


@device_bp.route("/status", methods=["GET"])
@jwt_required()
def get_device_status():
    device_id = request.args.get("device_id")
    query = Device.status_query()
    user = current_user()
    if user.role != "admin":
        query = query.filter(Device.device_id.in_(permitted_devices(user)))
    if device_id:
        require_device(device_id)
        query = query.filter(Device.device_id == device_id)

    devices = query.order_by(Device.device_id.asc()).all()

    if device_id and not devices:
        return jsonify({"msg": "Device not found"}), 404

    now = datetime.now()
    data = [
        device.to_dict(enabled=enabled, now=now, include_network=user.role == "admin")
        for device, enabled in devices
    ]
    if device_id:
        return jsonify(data[0]), 200
    return jsonify(data), 200
