"""Explicit operator actions; never create or promote users during web startup."""

from datetime import datetime
import json
import click
from flask.cli import with_appcontext
from app.extensions import db
from app.passwords import hash_password
from app.models import User


def register_commands(app):
    @app.cli.command("diagnose-camera")
    @click.argument("operation", type=click.Choice(("check", "capture")))
    @click.argument("device_id")
    @with_appcontext
    def diagnose_camera(operation, device_id):
        """Check sampling mode or capture one fresh diagnostic image."""
        from app.camera_capture import diagnostic_command

        try:
            result = diagnostic_command(operation, device_id)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        click.echo(json.dumps(result))

    @app.cli.command("recover-account")
    @click.option("--username", required=True)
    @click.password_option()
    @click.option("--reset-totp", is_flag=True, help="Require a fresh authenticator enrollment.")
    @with_appcontext
    def recover_account(username, password, reset_totp):
        from app.accounts import change_password
        from werkzeug.exceptions import BadRequest

        user = User.query.filter_by(username=username).first()
        if user is None:
            raise click.ClickException("User not found")
        try:
            change_password(user, password, actor="operator", reset_totp=reset_totp)
        except BadRequest as exc:
            raise click.ClickException(exc.description) from exc
        db.session.commit()
        click.echo(
            "Credentials updated; existing login and door capabilities revoked. Approval and role unchanged."
        )

    @app.cli.command("ops-metrics")
    @with_appcontext
    def ops_metrics():
        """Export an aggregate Prometheus snapshot to stdout."""
        from app.operating_metrics import prometheus_text

        click.echo(prometheus_text(), nl=False)

    @app.cli.command("audit-retention")
    @click.option("--older-than-days", type=click.IntRange(1, 365000), required=True)
    @click.option(
        "--fail-on-overdue", is_flag=True, help="Exit nonzero for overdue media or old records."
    )
    @with_appcontext
    def audit_retention(older_than_days, fail_on_overdue):
        """Count records and files requiring review without deleting anything."""
        from app.maintenance import retention_report

        report = retention_report(older_than_days)
        click.echo(json.dumps(report, sort_keys=True))
        if fail_on_overdue and any(report["overdue"].values()):
            raise click.ClickException("Retention review required")

    @app.cli.command("prune-media")
    @click.option("--older-than-days", type=click.IntRange(1, 365000), required=True)
    @click.option("--limit", type=click.IntRange(1, 10000), default=1000)
    @click.option(
        "--apply", is_flag=True, help="Delete matching media; omitted means preview only."
    )
    @with_appcontext
    def prune_media_command(older_than_days, limit, apply):
        from app.maintenance import prune_media

        count = prune_media(older_than_days, limit, apply)
        click.echo(f"{count} media assets {'deleted' if apply else 'eligible (preview only)'}")

    @app.cli.command("deliver-alarms")
    @click.option("--limit", type=click.IntRange(1, 100), default=20)
    @click.option("--watch", is_flag=True, help="Poll the durable queue every five seconds.")
    @with_appcontext
    def deliver_alarms(limit, watch):
        from app.notifications import deliver_pending
        import time

        while True:
            count = deliver_pending(limit)
            if count:
                click.echo(f"Processed {count} alarm deliveries")
            if not watch:
                return
            time.sleep(5)

    @app.cli.command("init-db")
    @with_appcontext
    def init_db():
        """Initialize or upgrade the schema once, before starting web workers."""
        from app.schema import upgrade_schema

        db.create_all()
        upgrade_schema()
        click.echo("Database initialized. Back up existing databases before upgrading.")

    @app.cli.command("create-admin")
    @click.option("--username", prompt=True)
    @click.password_option()
    @with_appcontext
    def create_admin(username, password):
        """Create a new administrator; existing accounts are never promoted."""
        from app.validation import validate_password, validate_username
        from werkzeug.exceptions import BadRequest

        try:
            validate_username(username)
            validate_password(password)
        except BadRequest as exc:
            raise click.ClickException(exc.description) from exc
        if User.query.filter_by(username=username).first():
            raise click.ClickException("Username already exists; no account was changed")
        db.session.add(
            User(
                username=username,
                password_hash=hash_password(password),
                role="admin",
                status="approved",
                approved_at=datetime.now(),
                approved_by="operator",
            )
        )
        db.session.commit()
        click.echo("Administrator created. First login requires TOTP enrollment.")

    @app.cli.command("provision-device")
    @click.option("--device-id", required=True)
    @click.option("--service-url", required=True)
    @click.password_option()
    @with_appcontext
    def provision_device(device_id, service_url, password):
        """Create or rotate a device secret; all its old sessions are invalidated."""
        from app.models import AccessLog, Device, DeviceProvisioning
        from app.provisioning import (
            validate_device_id,
            validate_service_url,
            revoke_device_capabilities,
        )
        from app.security_store import _cipher

        if not validate_device_id(device_id) or len(password.encode()) < 32:
            raise click.ClickException(
                "Use a valid device ID and an independent secret of at least 32 bytes"
            )
        try:
            service_url = validate_service_url(service_url)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        item = db.session.get(DeviceProvisioning, device_id)
        action = "DEVICE_PROVISIONED" if item is None else "DEVICE_SECRET_ROTATED"
        if not item:
            item = DeviceProvisioning(device_id=device_id)
            db.session.add(item)
        item.encrypted_password = _cipher().encrypt(password.encode())
        item.service_url, item.enabled = service_url, True
        if not Device.query.filter_by(device_id=device_id).first():
            db.session.add(Device(device_id=device_id))
        revoke_device_capabilities(device_id)
        db.session.add(AccessLog(username="operator", action=action, device_id=device_id))
        db.session.commit()
        click.echo(
            "Device provisioned. Install the same secret on this device only. "
            "Previous sessions, guest passes and pending door capabilities are revoked."
        )

    @app.cli.command("disable-device")
    @click.option("--device-id", required=True)
    @with_appcontext
    def disable_device(device_id):
        """Retire a device without deleting its audit history or user grants."""
        from app.models import AccessLog, DeviceProvisioning
        from app.provisioning import validate_device_id, revoke_device_capabilities

        if not validate_device_id(device_id):
            raise click.ClickException("Invalid device ID")
        item = db.session.get(DeviceProvisioning, device_id)
        if item is None:
            raise click.ClickException("Device is not provisioned")
        item.enabled = False
        revoke_device_capabilities(device_id)
        db.session.add(
            AccessLog(username="operator", action="DEVICE_DISABLED", device_id=device_id)
        )
        db.session.commit()
        click.echo(
            "Device disabled; sessions, guest passes and pending door capabilities revoked. "
            "Reprovision with a new secret to enable it again."
        )

    @app.cli.command("grant-device")
    @click.option("--username", required=True)
    @click.option("--device-id", required=True)
    @click.option("--revoke", is_flag=True)
    @with_appcontext
    def grant_device(username, device_id, revoke):
        """Grant/revoke device access; preserves existing security lockouts."""
        from app.access_management import set_device_grant

        user = User.query.filter_by(username=username).first()
        if user is None:
            raise click.ClickException("User not found")
        try:
            set_device_grant(user, device_id, granted=not revoke, actor="operator")
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
        db.session.commit()
        click.echo(
            "Device access revoked." if revoke else "Device access granted; user can now bind it."
        )
