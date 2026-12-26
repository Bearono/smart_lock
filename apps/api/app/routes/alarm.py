from datetime import datetime, timezone

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity

from app.extensions import db
from app.models import AlarmDelivery, AlarmLog, AlarmTransition
from app.provisioning import validate_device_id
from app.notifications import MAX_ATTEMPTS, queue_alarm
from app.validation import pagination, valid_row_id
from .admin import admin_required


alarm_bp = Blueprint("alarm", __name__)
HISTORY_SIZE = 10
ALARM_STATES = ("pending", "resolved", "ignored")
DELIVERY_STATES = ("pending", "sending", "sent", "failed", "disabled")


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


def alarm_payload(alarm, delivery):
    # A sending lease (or the value left after success) is not a scheduled retry.
    retry_at = None
    if (
        delivery
        and delivery.status == "pending"
        and 0 < delivery.attempts < MAX_ATTEMPTS
        and delivery.next_attempt_at > 0
    ):
        retry_at = datetime.fromtimestamp(delivery.next_attempt_at, timezone.utc).isoformat(
            timespec="seconds"
        )
    return dict(
        alarm.to_dict(),
        email_status=delivery.status if delivery else "untracked",
        email_attempts=delivery.attempts if delivery else None,
        email_max_attempts=MAX_ATTEMPTS if delivery else None,
        email_retry_at=retry_at,
    )


@alarm_bp.route("/api/alarms", methods=["GET"])
@admin_required
def get_alarms():
    status = request.args.get("status")
    page, limit = pagination(request.args, size_key="limit")

    query = db.session.query(AlarmLog, AlarmDelivery).outerjoin(
        AlarmDelivery, AlarmDelivery.alarm_id == AlarmLog.id
    )
    acknowledged = request.args.get("acknowledged")
    if acknowledged is not None:
        if acknowledged not in ("true", "false"):
            return jsonify(msg="Invalid acknowledgement filter"), 400
        query = query.filter(
            AlarmLog.acknowledged_at.is_not(None)
            if acknowledged == "true"
            else AlarmLog.acknowledged_at.is_(None)
        )
    delivery = request.args.get("email_status")
    if delivery == "untracked":
        query = query.filter(AlarmDelivery.alarm_id.is_(None))
    elif delivery is not None:
        if delivery not in DELIVERY_STATES:
            return jsonify(msg="Invalid email status"), 400
        query = query.filter(AlarmDelivery.status == delivery)
    if status:
        if status not in ALARM_STATES:
            return jsonify(msg="Invalid alarm status"), 400
        query = query.filter(AlarmLog.status == status)
    device_id = request.args.get("device_id")
    if device_id is not None:
        if not validate_device_id(device_id):
            return jsonify(msg="Invalid device ID"), 400
        query = query.filter(AlarmLog.device_id == device_id)

    total = query.count()
    logs = (
        query.order_by(AlarmLog.timestamp.desc(), AlarmLog.id.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    response = jsonify([alarm_payload(log, delivery) for log, delivery in logs])
    response.headers["X-Total-Count"] = str(total)
    return response


@alarm_bp.route("/api/alarms/<int:alarm_id>/history", methods=["GET"])
@admin_required
def alarm_history(alarm_id):
    if db.session.get(AlarmLog, alarm_id) is None:
        return jsonify(msg="Alarm not found"), 404
    query = AlarmTransition.query.filter_by(alarm_id=alarm_id)
    # A cursor keeps older pages stable when another operator appends an event.
    if "before" in request.args:
        before = request.args.get("before", type=int)
        if not valid_row_id(before):
            return jsonify(msg="Invalid history cursor"), 400
        query = query.filter(AlarmTransition.revision < before)
    rows = query.order_by(AlarmTransition.revision.desc()).limit(HISTORY_SIZE + 1).all()
    return jsonify(
        items=[row.to_dict() for row in rows[:HISTORY_SIZE]],
        next_before=rows[HISTORY_SIZE - 1].revision if len(rows) > HISTORY_SIZE else None,
    )


def alarm_conflict():
    return jsonify(msg="Alarm status changed", code="ALARM_CHANGED"), 409


@alarm_bp.route("/api/alarms/<int:alarm_id>", methods=["PATCH"])
@admin_required
def update_alarm(alarm_id):
    data = request.get_json() or {}
    status = data.get("status")
    expected = data.get("expected_status")
    acknowledge = data.get("action") == "acknowledge"
    if ("action" in data and not acknowledge) or (acknowledge and "status" in data):
        return jsonify(msg="Invalid alarm action"), 400
    if (not acknowledge and status not in ALARM_STATES) or (
        "expected_status" in data and expected not in ALARM_STATES
    ):
        return jsonify(msg="status must be pending, resolved or ignored"), 400
    revision = data.get("expected_revision")
    if (acknowledge or "expected_revision" in data) and (
        type(revision) is not int or not 0 <= revision < 2**63
    ):
        return jsonify(msg="Invalid alarm revision"), 400
    note = data.get("note", "")
    if not isinstance(note, str) or len(note) > 200 or (note and not note.isprintable()):
        return jsonify(msg="Invalid alarm note"), 400

    alarm = db.session.get(AlarmLog, alarm_id)
    if not alarm:
        return jsonify(msg="Alarm not found"), 404
    if (expected is not None and alarm.status != expected) or (
        revision is not None and alarm.revision != revision
    ):
        return alarm_conflict()
    actor = get_jwt_identity()
    now = datetime.now()
    previous = alarm.status
    version = alarm.revision
    values = {"revision": version + 1}
    if acknowledge:
        if previous != "pending" or alarm.acknowledged_at is not None:
            return alarm_conflict()
        status = previous
        values.update(acknowledged_by=actor, acknowledged_at=now)
    else:
        if previous == status:
            return jsonify(alarm_payload(alarm, db.session.get(AlarmDelivery, alarm_id))), 200
        values.update(status=status, handled_by=actor, handled_at=now)
        # Reopening begins a new round of triage. The prior sign-off remains in history.
        if status == "pending":
            values.update(
                handled_by=None, handled_at=None, acknowledged_by=None, acknowledged_at=None
            )

    changed = AlarmLog.query.filter_by(id=alarm_id, status=previous, revision=version).update(
        values, synchronize_session="fetch"
    )
    if not changed:
        db.session.rollback()
        return alarm_conflict()

    db.session.add(
        AlarmTransition(
            alarm_id=alarm_id,
            revision=version + 1,
            event="acknowledge" if acknowledge else "status",
            from_status=previous,
            to_status=status,
            actor=actor,
            changed_at=now,
            note=note.strip() or None,
        )
    )
    result = alarm_payload(alarm, db.session.get(AlarmDelivery, alarm_id))
    db.session.commit()
    return jsonify(result), 200
