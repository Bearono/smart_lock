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


# The marker subquery always returns one row, even if the binding was lost.
# Read both in a single snapshot so a missing half cannot look like a new store.
_marker = select(
    select(PortalMigration.version)
    .where(PortalMigration.version == BINDING_VERSION)
    .exists()
    .label("registered")
).subquery()
_binding = (
    select(
        _marker.c.registered, StorageBinding.id, StorageBinding.proof, StorageBinding.quarantined
    )
    .select_from(_marker)
    .outerjoin(StorageBinding, StorageBinding.id == 1)
)


def _check_binding(row, *, initializing=False, allow_quarantine=False):
    production = current_app.config["DEPLOYMENT_ENV"] == "production"
    if row.id is None and not row.registered and (initializing or not production):
        return
    if row.id is None or not row.registered:
        raise CredentialStorageError("Incomplete storage binding, restore a verified backup")
    if not production:
        raise CredentialStorageError("Production storage requires production configuration")
    _validate(row.proof)
    if not allow_quarantine and row.quarantined is not False:
        raise CredentialStorageError("Offline recovery review required")


def require_binding(*, allow_quarantine=False):
    # Return the connection before a route uses separate admission or replay transactions.
    with db.engine.connect() as connection:
        row = connection.execute(_binding).one()
    _check_binding(row, allow_quarantine=allow_quarantine)


def check_existing_binding():
    row = db.session.execute(_binding).one()
    _check_binding(row, initializing=True, allow_quarantine=True)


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
