"""Connection policy and a production storage-key check independent of user records."""

import hashlib
import hmac

from flask import current_app
from sqlalchemy import event, select

from app.credential_storage import CredentialStorageError, decrypt, encrypt
from app.extensions import db
from app.models import PortalMigration, StorageBinding

BINDING_VERSION = "storage-key-v1"


def configure_engine(engine):
    if engine.dialect.name != "sqlite":
        return

    @event.listens_for(engine, "connect")
    def sqlite_constraints(connection, _record):
        # SQLite applies this to each connection, including independent receipt transactions.
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute("PRAGMA secure_delete = ON")
        finally:
            cursor.close()


def binding_value(jwt_key):
    return BINDING_VERSION + "/" + hashlib.sha256(jwt_key.encode()).hexdigest()


def _validate(proof):
    expected = binding_value(current_app.config["JWT_SECRET_KEY"])
    if not isinstance(proof, str) or not hmac.compare_digest(
        decrypt(proof).encode(), expected.encode()
    ):
        raise CredentialStorageError("Missing or invalid storage binding")


def require_binding(*, allow_quarantine=False):
    if current_app.config["DEPLOYMENT_ENV"] == "production":
        # Return the connection before a route uses separate admission or replay transactions.
        with db.engine.connect() as connection:
            row = connection.execute(
                select(StorageBinding.proof, StorageBinding.quarantined).where(
                    StorageBinding.id == 1
                )
            ).one_or_none()
        _validate(row.proof if row else None)
        if not allow_quarantine and row.quarantined:
            raise CredentialStorageError("Offline recovery review required")


def check_existing_binding():
    row = db.session.get(StorageBinding, 1)
    if row is not None:
        _validate(row.proof)
    elif db.session.get(PortalMigration, BINDING_VERSION):
        raise CredentialStorageError("Missing storage binding, restore a verified backup")


def bind_storage():
    """On first production upgrade validate all pre-existing ciphertext before binding."""
    if current_app.config["DEPLOYMENT_ENV"] != "production":
        return
    if db.session.get(StorageBinding, 1) is None:
        from app.restore_validation import validate_records

        db.session.flush()
        validate_records(initial_binding=True)
        value = binding_value(current_app.config["JWT_SECRET_KEY"])
        db.session.add(StorageBinding(id=1, proof=encrypt(value)))
        db.session.add(PortalMigration(version=BINDING_VERSION))
    if db.engine.dialect.name == "sqlite":
        if db.session.execute(db.text("PRAGMA foreign_key_check")).first():
            raise ValueError("Foreign key violations require offline review")
