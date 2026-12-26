"""Invalidate derived capabilities in the same transaction as their authority.

Callers own commit/rollback. Re-approving or rebinding must never revive an old
login, authentication challenge, guest pass, token or queued door command.
"""

from sqlalchemy import func
from app.extensions import db

from app.models import (
    AuthSession,
    DeviceGrant,
    DoorCommand,
    FaceEnrollment,
    FaceEnrollmentRequest,
    MFACredential,
    AccessLog,
    GuestPass,
    LoginChallenge,
    UnlockToken,
    User,
)


def revoke_access(user_id: int, device_id: str | None = None) -> None:
    enrollments = FaceEnrollment.query.filter_by(user_id=user_id)
    if device_id is not None:
        enrollments = enrollments.filter_by(device_id=device_id)
    enrollments.filter(FaceEnrollment.status.in_(["capturing", "activating"])).update(
        {"status": "failed", "attempt": None, "candidate": None}, synchronize_session="fetch"
    )
    for model in (AuthSession, UnlockToken, DoorCommand):
        query = model.query.filter_by(user_id=user_id)
        if device_id is not None:
            query = query.filter_by(device_id=device_id)
            if model is DoorCommand:
                query = query.filter(DoorCommand.guest_pass_id.is_(None))
            if model is UnlockToken:
                query = query.filter(UnlockToken.request_id.not_like("guest!_%", escape="!"))
        if model is AuthSession:
            query.filter(
                model.status.in_(["pending", "processing", "face_verified", "totp_required"])
            ).update({"status": "failed"}, synchronize_session="fetch")
        elif model is UnlockToken:
            query.update({"is_used": True}, synchronize_session="fetch")
        else:
            query.filter_by(status="pending").update(
                {"status": "revoked"}, synchronize_session="fetch"
            )
    if device_id is None:
        GuestPass.query.filter_by(created_by=user_id).update(
            {"is_active": False}, synchronize_session="fetch"
        )
        LoginChallenge.query.filter_by(user_id=user_id).update(
            {"consumed": True}, synchronize_session="fetch"
        )
        User.query.filter_by(id=user_id).update(
            {User.auth_version: func.coalesce(User.auth_version, 0) + 1},
            synchronize_session="fetch",
        )


def reject_access(user, actor):
    """Remove the resident's primary grants as well as outstanding capabilities."""
    revoke_access(user.id)
    grants = DeviceGrant.query.filter_by(user_id=user.id)
    for grant in grants:
        db.session.add(
            AccessLog(
                username=actor,
                device_id=grant.device_id,
                action=f"REVOKE:{user.username}:{grant.device_id}",
            )
        )
    grants.delete(synchronize_session="fetch")
    MFACredential.query.filter_by(user_id=user.id, credential_type="device").update(
        {"is_active": False}, synchronize_session="fetch"
    )
    FaceEnrollmentRequest.query.filter_by(user_id=user.id).delete(synchronize_session="fetch")
    FaceEnrollment.query.filter_by(user_id=user.id, status="requested").update(
        {"status": "failed", "attempt": None, "candidate": None}, synchronize_session="fetch"
    )


def revoke_guest(guest_pass: GuestPass) -> None:
    guest_pass.is_active = False
    UnlockToken.query.filter_by(request_id=f"guest_{guest_pass.id}").update(
        {"is_used": True}, synchronize_session="fetch"
    )
    DoorCommand.query.filter_by(guest_pass_id=guest_pass.id, status="pending").update(
        {"status": "revoked"}, synchronize_session="fetch"
    )
