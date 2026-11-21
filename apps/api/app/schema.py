"""Explicit additive schema upgrades and readiness verification."""

from sqlalchemy import inspect, text
from app.extensions import db


def upgrade_schema():
    """Apply additive compatibility migrations; run offline before serving traffic."""
    inspector = inspect(db.engine)
    existing_tables = set(inspector.get_table_names())

    column_specs = {
        "face_recognition_logs": {"liveness_score": "FLOAT"},
        "device_security_sessions": {
            "protocol_version": "VARCHAR(20) NOT NULL DEFAULT 'SL-SEC-v2'",
            "confirmed": "BOOLEAN NOT NULL DEFAULT 1",
            "transcript": "BLOB",
        },
        "door_commands": {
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
        "unlock_tokens": {"device_id": "VARCHAR(50)", "command_id": "VARCHAR(32)"},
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
            "status": "VARCHAR(20) DEFAULT 'pending'",
            "handled_by": "VARCHAR(80)",
            "handled_at": "DATETIME",
        },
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
    db.session.commit()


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
