"""Database gauges shared by all web workers. No user-controlled names or labels."""

from collections import Counter
from datetime import datetime

from sqlalchemy import case, func

from app.extensions import db
from app.models import AlarmDelivery, AlarmLog, Device, DoorCommand, MediaAsset
from app.notifications import MAX_ATTEMPTS


def count_if(condition):
    return func.count(case((condition, 1)))


def samples(now):
    epoch = now.timestamp()
    yield "observation_timestamp_seconds", "Collection time on the server.", int(epoch)
    connections = Counter(
        device.connection_state(enabled=enabled, now=now)
        for device, enabled in Device.status_query().yield_per(100)
    )
    for state in ("online", "offline", "never_seen", "clock_skew", "disabled"):
        yield (
            f"devices_{state}",
            f"Devices with connection state {state}.",
            connections[state.upper()],
        )

    pending, unclaimed, oldest = (
        db.session.query(
            func.count(), count_if(AlarmLog.acknowledged_at.is_(None)), func.min(AlarmLog.timestamp)
        )
        .filter(AlarmLog.status == "pending")
        .one()
    )
    age = max(0, int((now - oldest).total_seconds())) if oldest else 0
    yield "alarms_pending", "Alarms still awaiting resolution.", pending
    yield "alarms_unacknowledged", "Pending alarms without an acknowledgement.", unclaimed
    yield "oldest_pending_alarm_age_seconds", "Age of oldest pending alarm or zero.", age

    due = AlarmDelivery.next_attempt_at <= epoch
    waiting = AlarmDelivery.status == "pending"
    leased = AlarmDelivery.status == "sending"
    expired = leased & due
    retryable = AlarmDelivery.attempts < MAX_ATTEMPTS
    ready, delayed, busy, abandoned, failed = (
        db.session.query(
            count_if(waiting & due & retryable),
            count_if(waiting & ~due),
            count_if(leased & ~due),
            count_if(expired & retryable),
            count_if((AlarmDelivery.status == "failed") | (due & (waiting | leased) & ~retryable)),
        )
        .filter(AlarmDelivery.status.in_(("pending", "sending", "failed")))
        .one()
    )
    yield "mail_ready", "Queued deliveries ready for a worker.", ready
    yield "mail_delayed", "Deliveries waiting for a retry deadline.", delayed
    yield "mail_sending", "Deliveries with an active worker lease.", busy
    yield "mail_abandoned", "Expired worker leases eligible for another attempt.", abandoned
    yield "mail_failed", "Retained failed or exhausted deliveries.", failed

    live = DoorCommand.expires_at > epoch
    active, overdue = (
        db.session.query(count_if(live), count_if(~live))
        .filter(DoorCommand.status == "pending")
        .one()
    )
    yield "commands_pending", "Pending commands within their lifetime.", active
    yield "commands_overdue", "Expired commands still marked pending in storage.", overdue
    # Use server receipt time, even for late receipts on revoked commands.
    received = DoorCommand.acknowledged_at
    duration = received - DoorCommand.created_at
    count, errors, maximum = (
        db.session.query(
            func.count(),
            count_if(DoorCommand.receipt_status.in_(("failed", "unconfirmed"))),
            func.max(case((duration >= 0, duration))),
        )
        .filter(received > epoch - 300, received <= epoch)
        .one()
    )
    yield "receipts_5m", "Command receipts in the last five minutes.", count
    yield "receipt_errors_5m", "Failed or unconfirmed receipts in the last five minutes.", errors
    yield (
        "max_receipt_delay_5m_seconds",
        "Longest nonnegative issue to receipt delay or zero.",
        round(maximum or 0, 3),
    )
    yield "media_assets", "Registered private snapshots.", MediaAsset.query.count()


def snapshot():
    return {name: value for name, _, value in samples(datetime.now())}


def prometheus_text():
    lines = []
    for name, help_text, value in samples(datetime.now()):
        key = "smartlock_" + name
        lines.extend((f"# HELP {key} {help_text}", f"# TYPE {key} gauge", f"{key} {value}"))
    return "\n".join(lines) + "\n"
