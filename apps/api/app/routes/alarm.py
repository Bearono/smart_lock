from datetime import datetime

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity

from app.extensions import db
from app.models import AlarmLog, AlarmDelivery
from app.notifications import queue_alarm
from app.validation import pagination
from .admin import admin_required


alarm_bp = Blueprint("alarm", __name__)
ALARM_STATES = ("pending", "resolved", "ignored")


@alarm_bp.route("/api/trigger_alarm", methods=["POST"])
@admin_required
def trigger_alarm():
    data = request.get_json() or {}
    alarm_type = data.get("type", "未知异常")
    message = data.get("message", "检测到异常")
    if (
        not isinstance(alarm_type, str)
        or not alarm_type.strip()
        or any(ord(char) < 32 for char in alarm_type)
        or not 1 <= len(alarm_type) <= 50
        or not isinstance(message, str)
        or len(message) > 200
    ):
        return jsonify(msg="Invalid alarm type or message"), 400

    new_alarm = AlarmLog(
        alarm_type=alarm_type,
        message=message,
        status="pending",
    )
    db.session.add(new_alarm)
    queue_alarm(new_alarm)
    db.session.commit()

    return jsonify(status="success", snapshot=None), 200


@alarm_bp.route("/api/alarms", methods=["GET"])
@admin_required
def get_alarms():
    status = request.args.get("status")
    page, limit = pagination(request.args, size_key="limit")

    query = AlarmLog.query
    if status:
        query = query.filter_by(status=status)

    total = query.count()
    logs = (
        query.order_by(AlarmLog.timestamp.desc(), AlarmLog.id.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    deliveries = {
        item.alarm_id: item.status
        for item in AlarmDelivery.query.filter(
            AlarmDelivery.alarm_id.in_([log.id for log in logs])
        ).all()
    }
    response = jsonify(
        [dict(log.to_dict(), email_status=deliveries.get(log.id, "untracked")) for log in logs]
    )
    response.headers["X-Total-Count"] = str(total)
    return response


@alarm_bp.route("/api/alarms/<int:alarm_id>", methods=["PATCH"])
@admin_required
def update_alarm(alarm_id):
    data = request.get_json() or {}
    status = data.get("status")
    expected = data.get("expected_status")
    if status not in ALARM_STATES or ("expected_status" in data and expected not in ALARM_STATES):
        return jsonify({"msg": "status must be pending, resolved or ignored"}), 400

    alarm = db.session.get(AlarmLog, alarm_id)
    if not alarm:
        return jsonify({"msg": "Alarm not found"}), 404

    if expected is not None and alarm.status != expected:
        return jsonify(msg="Alarm status changed", code="ALARM_CHANGED"), 409
    if alarm.status == status:
        return jsonify(alarm.to_dict()), 200
    # A second operator may have handled this alarm since the dialog was opened.
    changed = AlarmLog.query.filter_by(id=alarm_id, status=alarm.status).update(
        {
            "status": status,
            "handled_by": None if status == "pending" else get_jwt_identity(),
            "handled_at": None if status == "pending" else datetime.now(),
        },
        synchronize_session=False,
    )
    if not changed:
        db.session.rollback()
        return jsonify(msg="Alarm status changed", code="ALARM_CHANGED"), 409
    db.session.commit()

    return jsonify(alarm.to_dict()), 200
