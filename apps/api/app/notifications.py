"""Transactional alarm outbox with bounded retries and expiring worker leases.

SMTP has no exactly-once guarantee: a crash after sending can produce a duplicate.
Alarm records remain authoritative even when email is disabled or exhausted.
"""

from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
import logging
import smtplib
import ssl
import time
import uuid

from flask import current_app

from app.extensions import db
from app.models import AlarmDelivery, AlarmLog

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
LEASE_SECONDS = 120


def queue_alarm(alarm):
    db.session.flush()
    enabled = all(
        current_app.config.get(name) for name in ("SMTP_SERVER", "SENDER_EMAIL", "RECEIVER_EMAIL")
    ) and bool(
        current_app.config.get("MAIL_CREDENTIAL_CONFIGURED")
        or current_app.config.get("SENDER_PASSWORD")
    )
    db.session.add(AlarmDelivery(alarm_id=alarm.id, status="pending" if enabled else "disabled"))


def validate_transport():
    """Check local settings before reserving a single delivery attempt."""
    config = current_app.config
    if not all(
        isinstance(config.get(key), str) and config[key].strip()
        for key in ("SMTP_SERVER", "SENDER_EMAIL", "RECEIVER_EMAIL", "SENDER_PASSWORD")
    ):
        raise ValueError("Incomplete mail settings")
    if type(config.get("SMTP_PORT")) is not int or not 1 <= config["SMTP_PORT"] <= 65535:
        raise ValueError("Invalid mail port")
    for key in ("SENDER_EMAIL", "RECEIVER_EMAIL"):
        value = config[key]
        try:
            address = Address(addr_spec=value)
        except (ValueError, HeaderParseError, IndexError) as error:
            raise ValueError("Invalid mailbox") from error
        if not address.domain or not address.username or address.addr_spec != value:
            raise ValueError("A single mailbox is required")


def send_alarm(alarm):
    config = current_app.config
    message = EmailMessage()
    message["Subject"] = f"门序 · SmartLock 报警 #{alarm.id} · {alarm.alarm_type}"
    message["From"] = config["SENDER_EMAIL"]
    message["To"] = config["RECEIVER_EMAIL"]
    message.set_content(f"Time: {alarm.timestamp}\n{alarm.message}")
    with smtplib.SMTP_SSL(
        config["SMTP_SERVER"],
        config["SMTP_PORT"],
        timeout=10,
        context=ssl.create_default_context(cafile=config.get("SMTP_CA_FILE")),
    ) as smtp:
        smtp.login(config["SENDER_EMAIL"], config["SENDER_PASSWORD"])
        smtp.send_message(message)


def deliver_pending(limit=20, sender=None, *, progress=None):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Delivery batch size must be between 1 and 100")
    if sender is None:
        validate_transport()
        sender = send_alarm
    now = time.time()
    # Idle workers should not compete with door events for SQLite's only writer.
    due = AlarmDelivery.query.filter(
        AlarmDelivery.status.in_(["pending", "sending"]),
        AlarmDelivery.next_attempt_at <= now,
    )
    if not db.session.query(due.exists()).scalar():
        db.session.rollback()
        return 0
    # Attempts are reserved before network I/O. An expired final lease is
    # exhausted even if its worker crashed before recording an outcome.
    due.filter(AlarmDelivery.attempts >= MAX_ATTEMPTS).update(
        {"status": "failed", "lease_id": None}, synchronize_session=False
    )
    db.session.commit()
    candidates = (
        due.order_by(AlarmDelivery.next_attempt_at, AlarmDelivery.alarm_id).limit(limit).all()
    )
    ids = [delivery.alarm_id for delivery in candidates]
    db.session.rollback()
    processed = 0
    for alarm_id in ids:
        lease_id = uuid.uuid4().hex
        claimed = AlarmDelivery.query.filter(
            AlarmDelivery.alarm_id == alarm_id,
            AlarmDelivery.status.in_(["pending", "sending"]),
            AlarmDelivery.next_attempt_at <= time.time(),
            AlarmDelivery.attempts < MAX_ATTEMPTS,
        ).update(
            {
                "status": "sending",
                "lease_id": lease_id,
                "attempts": AlarmDelivery.attempts + 1,
                "next_attempt_at": time.time() + LEASE_SECONDS,
            },
            synchronize_session=False,
        )
        db.session.commit()
        if not claimed:
            continue
        delivery = db.session.get(AlarmDelivery, alarm_id)
        attempts = delivery.attempts
        alarm = db.session.get(AlarmLog, alarm_id)
        # Detach the payload and release the read transaction before SMTP I/O.
        if alarm is not None:
            db.session.expunge(alarm)
        db.session.rollback()
        try:
            if alarm is None:
                raise ValueError("Alarm payload no longer exists")
            sender(alarm)
            status = "sent"
        except Exception as error:
            # SMTP replies can echo recipient addresses and message content.
            logger.error(
                "Alarm %s delivery attempt %s failed (%s)", alarm_id, attempts, type(error).__name__
            )
            status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
        AlarmDelivery.query.filter_by(alarm_id=alarm_id, lease_id=lease_id).update(
            {
                "status": status,
                "attempts": attempts,
                "lease_id": None,
                "next_attempt_at": time.time() + min(3600, 30 * 2**attempts),
            },
            synchronize_session=False,
        )
        db.session.commit()
        processed += 1
        if progress is not None:
            progress()
    return processed
