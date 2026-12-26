"""Explicit additive schema upgrades and readiness verification."""

from sqlalchemy import inspect, text
from sqlalchemy.schema import CreateIndex
from app.extensions import db


def upgrade_schema():
    """Apply additive compatibility migrations; run offline before serving traffic."""
    from app.database import check_existing_binding

    inspector = inspect(db.engine)
    if inspector.has_table("storage_binding"):
        check_existing_binding()
    existing_tables = set(inspector.get_table_names())

    column_specs = {
        "face_recognition_logs": {"liveness_score": "FLOAT"},
        "device_security_sessions": {
            "protocol_version": "VARCHAR(20) NOT NULL DEFAULT 'SL-SEC-v2'",
            "confirmed": "BOOLEAN NOT NULL DEFAULT 1",
            "transcript": "BLOB",
        },
        "media_assets": {
            "encrypted_content": "LONGBLOB"
            if db.engine.dialect.name in ("mysql", "mariadb")
            else "BLOB"
        },
        "door_commands": {
            "executed_at": "DOUBLE PRECISION",
            "receipt_status": "VARCHAR(20)",
            "reported_status": "VARCHAR(20)",
            "user_id": "INTEGER",
            "guest_pass_id": "INTEGER",
            "failure_reason": "VARCHAR(40)",
            "execution_mode": "VARCHAR(20) NOT NULL DEFAULT 'UNKNOWN'",
        },
        # Existing unbound sessions/tokens/passes remain unusable after migration.
        "auth_sessions": {
            "device_id": "VARCHAR(50)",
            "requires_totp": "BOOLEAN DEFAULT 0",
        },
        "unlock_tokens": {
            "device_id": "VARCHAR(50)",
            "command_id": "VARCHAR(32)",
            "guest_exchange_id": "VARCHAR(64)",
        },
        "guest_passes": {"device_id": "VARCHAR(50)"},
        "devices": {
            "display_name": "VARCHAR(60)",
            "reported_status": "VARCHAR(20) DEFAULT 'UNKNOWN'",
            "camera_status": "VARCHAR(20) DEFAULT 'UNKNOWN'",
            "actuator_status": "VARCHAR(20) DEFAULT 'UNKNOWN'",
            "execution_mode": "VARCHAR(20) NOT NULL DEFAULT 'UNKNOWN'",
            "ip_address": "VARCHAR(45)",
            "is_online": "BOOLEAN DEFAULT 0",
        },
        "access_logs": {"device_id": "VARCHAR(50)", "command_id": "VARCHAR(32)"},
        "alarm_logs": {
            "device_id": "VARCHAR(50)",
            "status": "VARCHAR(20) DEFAULT 'pending'",
            "revision": "INTEGER NOT NULL DEFAULT 0",
            "acknowledged_by": "VARCHAR(80)",
            "acknowledged_at": "DATETIME",
            "handled_by": "VARCHAR(80)",
            "handled_at": "DATETIME",
        },
        "alarm_transitions": {"event": "VARCHAR(20) NOT NULL DEFAULT 'status'"},
        "mfa_credentials": {
            "last_totp_counter": "BIGINT NOT NULL DEFAULT -1",
            "failed_attempts": "INTEGER DEFAULT 0",
            "is_locked": "BOOLEAN DEFAULT 0",
        },
        # Legacy users without approval state require an explicit operator review.
        "users": {
            "auth_version": "INTEGER NOT NULL DEFAULT 0",
            "role": "VARCHAR(20) DEFAULT 'user'",
            "status": "VARCHAR(20) DEFAULT 'pending'",
            "created_at": "DATETIME",
            "approved_at": "DATETIME",
            "approved_by": "VARCHAR(80)",
        },
    }

    for table_name, columns in column_specs.items():
        if table_name not in existing_tables:
            continue
        existing_columns = {column["name"] for column in inspector.get_columns(table_name)}
        for column_name, ddl in columns.items():
            if column_name not in existing_columns:
                db.session.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {ddl}"))
    for table_name in (
        "unlock_tokens",
        "alarm_logs",
        "alarm_deliveries",
        "access_logs",
        "door_commands",
        "entry_attempts",
    ):
        if table_name in existing_tables:
            for index in db.metadata.tables[table_name].indexes:
                if db.engine.dialect.name == "sqlite":
                    db.session.execute(CreateIndex(index, if_not_exists=True))
                else:
                    index.create(db.session.connection(), checkfirst=True)
    if "mfa_credentials" in existing_tables:
        if db.engine.dialect.name in ("mysql", "mariadb"):
            db.session.execute(
                text("ALTER TABLE mfa_credentials MODIFY credential_data TEXT NOT NULL")
            )
        from app.credential_storage import migrate_credentials

        migrate_credentials()
    if "media_assets" in existing_tables:
        from app.media_storage import migrate_media

        migrate_media()
    migrate_portal_authority()
    migrate_rejected_grants()
    from app.database import bind_storage

    bind_storage()
    db.session.commit()
    if "media_assets" in existing_tables:
        from app.media_storage import clean_legacy_files

        clean_legacy_files()


def migrate_rejected_grants():
    from app.authorization import reject_access
    from app.models import (
        AccessLog,
        DeviceGrant,
        FaceEnrollment,
        FaceEnrollmentRequest,
        PortalMigration,
        User,
    )
    from app.access_management import set_device_grant
    from app.provisioning import validate_device_id

    version = "revoked-grants-v2"
    if db.session.get(PortalMigration, version):
        return
    if db.engine.dialect.name in ("mysql", "mariadb"):
        db.session.execute(text("ALTER TABLE access_logs MODIFY action VARCHAR(160)"))
    # Older audit strings were truncated at 100 chars. Never guess a truncated door.
    for log in AccessLog.query.filter(
        AccessLog.device_id.is_(None),
        db.or_(AccessLog.action.like("GRANT:%"), AccessLog.action.like("REVOKE:%")),
    ).yield_per(100):
        parts = log.action.split(":")
        if len(parts) == 3 and len(log.action) < 100 and validate_device_id(parts[2]):
            log.device_id = parts[2]
    for user in User.query.filter_by(status="rejected", role="user"):
        reject_access(user, "migration")
    # Repair legacy accounts already reapproved before this release. A grant
    # survives only if the audit trail shows an explicit regrant after rejection.
    for user in User.query.filter_by(status="approved", role="user"):
        last_reject = (
            AccessLog.query.filter_by(action=f"ADMIN_REJECT_USER_{user.username}")
            .order_by(AccessLog.id.desc())
            .first()
        )
        if last_reject:
            if last_reject.timestamp is not None:
                FaceEnrollmentRequest.query.filter(
                    FaceEnrollmentRequest.user_id == user.id,
                    FaceEnrollmentRequest.requested_at <= last_reject.timestamp,
                ).delete(synchronize_session=False)
                FaceEnrollment.query.filter(
                    FaceEnrollment.user_id == user.id,
                    FaceEnrollment.status == "requested",
                    FaceEnrollment.updated_at <= last_reject.timestamp,
                ).update(
                    {"status": "failed", "attempt": None, "candidate": None},
                    synchronize_session=False,
                )
            for grant in DeviceGrant.query.filter_by(user_id=user.id).all():
                later_grant = AccessLog.query.filter(
                    AccessLog.id > last_reject.id,
                    AccessLog.action == f"GRANT:{user.username}:{grant.device_id}",
                ).first()
                if not later_grant:
                    set_device_grant(user, grant.device_id, granted=False, actor="migration")
    db.session.add(PortalMigration(version=version))


def migrate_portal_authority():
    from app.models import (
        AuthSession,
        DoorCommand,
        GuestPass,
        LoginChallenge,
        PortalMigration,
        UnlockToken,
        User,
    )

    version = "role-workspaces-v1"
    if db.session.get(PortalMigration, version):
        return
    LoginChallenge.query.filter_by(consumed=False).update({"consumed": True})
    AuthSession.query.filter(
        AuthSession.status.in_(["pending", "processing", "face_verified", "totp_required"])
    ).update({"status": "failed"})
    UnlockToken.query.filter(UnlockToken.request_id.not_like("guest!_%", escape="!")).update(
        {"is_used": True}, synchronize_session=False
    )
    resident_passes = GuestPass.query.filter(
        GuestPass.created_by.in_(db.select(User.id).where(User.role != "admin"))
    )
    resident_passes.update({"is_active": False}, synchronize_session=False)
    DoorCommand.query.filter(
        DoorCommand.status == "pending",
        db.or_(
            DoorCommand.guest_pass_id.is_(None),
            DoorCommand.guest_pass_id.in_(
                db.select(GuestPass.id).where(GuestPass.is_active.is_(False))
            ),
        ),
    ).update({"status": "revoked"}, synchronize_session=False)
    db.session.add(PortalMigration(version=version))


def verify_schema():
    """Check every mapped column without reading application records."""
    for table in db.metadata.sorted_tables:
        db.session.execute(table.select().limit(0))
