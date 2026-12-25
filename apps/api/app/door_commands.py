"""Short-lived commands replace indefinite desired unlock state."""

import math
import time
import uuid
from datetime import datetime
from dataclasses import dataclass
from app.extensions import db
from app.models import DoorCommand, GuestPass, User
from app.door_auth import device_binding

COMMAND_TTL_SECONDS = 30
TARGET_STATES = frozenset({"LOCKED", "UNLOCKED"})


@dataclass(frozen=True)
class Acknowledgement:
    message: str
    status_code: int


def revoke_pending(device_id, user_id=None):
    """Revoke commands in the caller's transaction, including before re-granting."""
    query = DoorCommand.query.filter_by(device_id=device_id, status="pending")
    if user_id is not None:
        query = query.filter_by(user_id=user_id)
    return query.update({"status": "revoked"}, synchronize_session="fetch")


def refresh(command, now=None):
    """Persist pending-state invalidation without overwriting terminal outcomes.

    The caller owns the transaction. All command read/ack paths use this policy.
    """
    if command.status != "pending":
        return command
    now = time.time() if now is None else now
    state = None
    if command.expires_at <= now:
        state = "expired"
    else:
        user = db.session.get(User, command.user_id) if command.user_id else None
        if command.guest_pass_id is not None:
            from app.guest_authority import valid_issuer

            guest = db.session.get(GuestPass, command.guest_pass_id)
            if (
                not guest
                or not valid_issuer(user, command.device_id)
                or guest.created_by != command.user_id
                or guest.device_id != command.device_id
                or not guest.is_active
                or not guest.valid_from <= datetime.fromtimestamp(now) < guest.valid_until
            ):
                state = "revoked"
        else:
            from app.entry_flow import EntryAttempt, permission_reason

            attempt = EntryAttempt.query.filter_by(command_id=command.id).first()
            if attempt:
                if permission_reason(user, command.device_id, attempt.revision):
                    state = "revoked"
            else:
                binding = device_binding(command.user_id, command.device_id) if user else None
                if (
                    not user
                    or user.status != "approved"
                    or not binding
                    or (command.target_status == "UNLOCKED" and binding.is_locked)
                ):
                    state = "revoked"
    if state:
        DoorCommand.query.filter_by(id=command.id, status="pending").update(
            {"status": state}, synchronize_session=False
        )
        db.session.refresh(command)
    return command


def enqueue(device_id, target_status, user_id, *, guest_pass=None):
    """Create a command only while its authority is live, after the caller's claim."""
    if target_status not in TARGET_STATES:
        raise ValueError("Invalid command target status")
    now = time.time()
    expires = now + COMMAND_TTL_SECONDS
    if guest_pass is not None:
        # A device may poll just before the visit ends and actuate later.
        expires = min(expires, guest_pass.valid_until.timestamp())
        if expires <= now:
            return None
    DoorCommand.query.filter_by(device_id=device_id, status="pending").update(
        {"status": db.case((DoorCommand.expires_at <= now, "expired"), else_="superseded")},
        synchronize_session="fetch",
    )
    command = DoorCommand(
        id=uuid.uuid4().hex,
        device_id=device_id,
        target_status=target_status,
        user_id=user_id,
        created_at=now,
        expires_at=expires,
        status="pending",
        guest_pass_id=guest_pass.id if guest_pass is not None else None,
    )
    db.session.add(command)
    return command


def current(device_id):
    now = time.time()
    DoorCommand.query.filter(
        DoorCommand.device_id == device_id,
        DoorCommand.status == "pending",
        DoorCommand.expires_at <= now,
    ).update({"status": "expired"})
    command = (
        DoorCommand.query.filter_by(device_id=device_id, status="pending")
        .order_by(DoorCommand.created_at.desc())
        .first()
    )
    return command if command and refresh(command, now).status == "pending" else None


def acknowledge(
    command,
    status,
    reported_status,
    failure_reason=None,
    execution_mode="UNKNOWN",
    executed_at=None,
):
    """Validate and atomically record a receipt; identical receipts are idempotent."""
    if not isinstance(status, str) or status not in ("executed", "failed", "unconfirmed"):
        return Acknowledgement("Invalid command acknowledgement", 400)
    if reported_status not in ("LOCKED", "UNLOCKED", "UNKNOWN", None):
        return Acknowledgement("Invalid observed state", 400)
    if execution_mode not in ("PHYSICAL", "SIMULATED", "UNKNOWN"):
        return Acknowledgement("Invalid execution mode", 400)
    if failure_reason is not None and (
        not isinstance(failure_reason, str)
        or failure_reason
        not in {
            "ACTUATOR_UNAVAILABLE",
            "FEEDBACK_MISMATCH",
            "ACTUATION_FAILED",
            "COMMAND_INTERRUPTED",
        }
    ):
        return Acknowledgement("Invalid failure reason", 400)
    if status == "unconfirmed" and (
        failure_reason != "COMMAND_INTERRUPTED" or executed_at is not None
    ):
        return Acknowledgement("Unconfirmed execution requires an unknown execution time", 400)
    if status == "executed" and failure_reason is not None:
        return Acknowledgement("Successful receipt cannot contain a failure reason", 400)
    if status == "executed" and reported_status != command.target_status:
        return Acknowledgement("Sensor state does not confirm the command target", 400)
    if executed_at is not None and (
        type(executed_at) not in (int, float)
        or (type(executed_at) is float and not math.isfinite(executed_at))
    ):
        return Acknowledgement("Invalid execution timestamp", 400)
    now = time.time()

    def previous_receipt():
        recorded = command.receipt_status or command.status
        if recorded not in ("executed", "failed", "unconfirmed"):
            return None
        same = (
            status == recorded
            and command.failure_reason == failure_reason
            and (command.execution_mode or "UNKNOWN") == execution_mode
            and (
                command.receipt_status is None
                or (
                    command.executed_at == executed_at
                    and command.reported_status == reported_status
                )
            )
        )
        return (
            Acknowledgement("Acknowledgement already recorded", 200)
            if same
            else Acknowledgement("Conflicting receipt", 409)
        )

    already = previous_receipt()
    if already:
        return already
    if executed_at is not None and not (
        command.created_at <= executed_at < command.expires_at and executed_at <= now + 5
    ):
        return Acknowledgement("Execution outside command lifetime", 400)
    refresh(command, now)
    # Legacy devices lack an execution time. Their successes are admissible only
    # while the original authorization is live. A failure cannot grant access.
    eligible = ["pending"]
    if executed_at is not None or status in ("failed", "unconfirmed"):
        eligible.extend(("expired", "revoked", "superseded"))
    changed = DoorCommand.query.filter(
        DoorCommand.id == command.id,
        DoorCommand.status.in_(eligible),
        DoorCommand.receipt_status.is_(None),
    ).update(
        {
            "status": db.case(
                (DoorCommand.status.in_(("revoked", "superseded")), DoorCommand.status),
                else_=status,
            ),
            "receipt_status": status,
            "reported_status": reported_status,
            "executed_at": executed_at,
            "acknowledged_at": now,
            "failure_reason": failure_reason,
            "execution_mode": execution_mode,
        },
        synchronize_session=False,
    )
    db.session.refresh(command)
    if changed:
        return Acknowledgement("Acknowledgement recorded", 200)
    return previous_receipt() or Acknowledgement("Command expired, revoked or superseded", 409)
