"""Admission attempts are independent of portal sessions and resident device bindings."""

from datetime import datetime, timezone
import hmac
import secrets
import time

from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import Conflict, Forbidden

from app.extensions import db
from app.models import (
    AccessLog,
    AlarmLog,
    Device,
    DeviceGrant,
    DeviceProvisioning,
    DoorCommand,
    MFACredential,
    User,
)


class EntryAttempt(db.Model):
    __tablename__ = "entry_attempts"
    __table_args__ = (
        db.Index("ix_entry_device_time_attempt", "device_id", "created_at", "attempt_id"),
        db.Index("ix_entry_user_time_attempt", "user_id", "created_at", "attempt_id", "device_id"),
    )
    device_id = db.Column(db.String(50), primary_key=True)
    attempt_id = db.Column(db.String(32), primary_key=True)
    nonce = db.Column(db.String(64), nullable=False)
    created_at = db.Column(db.Float, nullable=False, index=True)
    expires_at = db.Column(db.Float, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), index=True)
    revision = db.Column(db.String(64))
    status = db.Column(db.String(16), nullable=False, default="verifying")
    reason = db.Column(db.String(40))
    command_id = db.Column(db.String(32), db.ForeignKey("door_commands.id"), unique=True)
    user = db.relationship(User)
    command = db.relationship(DoorCommand)

    def result(self, now=None):
        now = time.time() if now is None else now
        status, reason = self.status, self.reason
        if status == "verifying" and self.expires_at <= now:
            status, reason = "expired", "CHALLENGE_EXPIRED"
        if self.command:
            status = self.command.status
            reason = self.command.failure_reason
            if status == "pending" and self.command.expires_at <= now:
                status = "expired"
        return {
            "attempt_id": self.attempt_id,
            "device_id": self.device_id,
            "username": self.user.username if self.user else None,
            "time": datetime.fromtimestamp(self.created_at, timezone.utc).isoformat(
                timespec="seconds"
            ),
            "status": status,
            "reason": reason,
            "command_id": self.command_id,
            "receipt_status": self.command.receipt_status if self.command else None,
            "executed_at": self.command.executed_at if self.command else None,
            "execution_mode": self.command.execution_mode if self.command else "UNKNOWN",
        }


def start_attempt(device_id, attempt_id):
    now = time.time()
    provision = db.session.get(DeviceProvisioning, device_id)
    if not provision or not provision.enabled:
        raise Forbidden("Device disabled")
    key = (device_id, attempt_id)
    attempt = db.session.get(EntryAttempt, key)
    if attempt is None:
        attempt = EntryAttempt(
            device_id=device_id,
            attempt_id=attempt_id,
            nonce=secrets.token_hex(24),
            created_at=now,
            expires_at=now + 20,
        )
        db.session.add(attempt)
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            attempt = db.session.get(EntryAttempt, key)
            if attempt is None:
                raise
    if attempt.expires_at <= now or attempt.status != "verifying":
        raise Conflict("Entry attempt already ended")
    return {
        "attempt_id": attempt.attempt_id,
        "nonce": attempt.nonce,
        "expires_at": attempt.expires_at,
    }


def permission_reason(user, device_id, revision):
    from app.models import FaceEnrollment

    if not user:
        return "FACE_UNKNOWN"
    enrollment = db.session.get(FaceEnrollment, (user.id, device_id))
    if not revision or not enrollment or revision != enrollment.revision:
        return "ENROLLMENT_INACTIVE"
    provision = db.session.get(DeviceProvisioning, device_id)
    if user.status != "approved" or not provision or not provision.enabled:
        return "ACCESS_DENIED"
    if not db.session.get(DeviceGrant, (user.id, device_id)):
        return "ACCESS_DENIED"
    if (
        db.session.query(MFACredential.id)
        .filter_by(
            user_id=user.id,
            device_id=device_id,
            credential_type="device",
            is_locked=True,
        )
        .first()
    ):
        return "ACCESS_DENIED"
    return None


SECURITY_DENIALS = ("FACE_UNKNOWN", "ACCESS_DENIED", "LIVENESS_FAILED", "ENROLLMENT_INACTIVE")
ALERT_INTERVAL = 300


def alert_repeated_denials(device_id, now):
    """At most one alert per door in a rolling five-minute interval."""
    from app.notifications import queue_alarm

    # Serialize per door, including distinct attempts handled by separate workers.
    DeviceProvisioning.query.filter_by(device_id=device_id).update(
        {DeviceProvisioning.enabled: DeviceProvisioning.enabled}, synchronize_session=False
    )
    since = now - ALERT_INTERVAL
    recent = (
        EntryAttempt.query.filter(
            EntryAttempt.device_id == device_id,
            EntryAttempt.status == "denied",
            EntryAttempt.created_at >= since,
            EntryAttempt.reason.in_(SECURITY_DENIALS),
        )
        .order_by(EntryAttempt.created_at.desc())
        .limit(3)
    )
    if len(recent.with_entities(EntryAttempt.attempt_id).all()) < 3:
        return
    exists = AlarmLog.query.filter(
        AlarmLog.device_id == device_id,
        AlarmLog.alarm_type == "ENTRY_DENIALS",
        AlarmLog.timestamp >= datetime.fromtimestamp(since),
    ).first()
    if not exists:
        alarm = AlarmLog(
            device_id=device_id,
            alarm_type="ENTRY_DENIALS",
            timestamp=datetime.fromtimestamp(now),
            message=f"门 {device_id} 在五分钟内发生多次通行认证失败",
        )
        db.session.add(alarm)
        queue_alarm(alarm)


def _score(value, minimum):
    return type(value) in (int, float) and minimum <= value <= 1


def finish_attempt(device_id, attempt_id, nonce, data):
    from app.door_commands import enqueue
    from app.models import FaceEnrollment

    now = time.time()
    attempt = db.session.get(EntryAttempt, (device_id, attempt_id))
    if not attempt or not hmac.compare_digest(attempt.nonce.encode(), nonce.encode()):
        raise Forbidden("Invalid entry challenge")
    # The compare-and-set and command insert share a transaction across workers.
    claimed = (
        EntryAttempt.query.filter_by(device_id=device_id, attempt_id=attempt_id, status="verifying")
        .filter(EntryAttempt.expires_at > now)
        .update({"status": "denied"}, synchronize_session=False)
    )
    db.session.refresh(attempt)
    if not claimed:
        return attempt.result(now)
    reason = data.get("reason")
    if reason is None:
        name = data.get("username")
        if (
            not isinstance(name, str)
            or not name
            or len(name) > 80
            or not _score(data.get("similarity"), 0.90)
        ):
            reason = "FACE_UNKNOWN"
        elif not _score(data.get("liveness"), 0.80):
            reason = "LIVENESS_FAILED"
        else:
            enrollment = FaceEnrollment.query.filter_by(
                device_id=device_id, template_name=name
            ).one_or_none()
            user = (
                db.session.get(User, enrollment.user_id)
                if enrollment
                else User.query.filter_by(username=name).one_or_none()
            )
            revision = data.get("revision")
            if user and not enrollment:
                enrollment = db.session.get(FaceEnrollment, (user.id, device_id))
                if enrollment and enrollment.template_name:
                    user = None
            reason = permission_reason(user, device_id, revision)
            if user and reason != "ENROLLMENT_INACTIVE":
                attempt.user_id = user.id
            if reason is None:
                device = Device.query.filter_by(device_id=device_id).one_or_none()
                if device is None:
                    device = Device(device_id=device_id)
                    db.session.add(device)
                device.status = "UNLOCKED"
                command = enqueue(device_id, "UNLOCKED", user.id)
                attempt.command_id = command.id
                attempt.revision = revision
                attempt.status = "pending"
                db.session.add(
                    AccessLog(
                        action="FACE_ENTRY",
                        username=user.username,
                        device_id=device_id,
                        command_id=command.id,
                    )
                )
    elif reason not in ("DEVICE_UNAVAILABLE", "MULTIPLE_FACES", "FACE_MISSING"):
        reason = "FACE_UNKNOWN"
    attempt.reason = reason
    if reason in SECURITY_DENIALS:
        alert_repeated_denials(device_id, now)
    db.session.commit()
    return attempt.result()
