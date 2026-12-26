"""Memory-hard new password hashes, with in-transaction upgrade of legacy bcrypt."""

from werkzeug.security import generate_password_hash, check_password_hash
from threading import BoundedSemaphore
from app.extensions import bcrypt, db
from app.models import User

RECOVERY_LOCK = "!recovery-required!"
METHOD = "scrypt:131072:8:1"
# Each scrypt operation needs roughly 128 MiB. Bound it per worker so the two
# production workers fit the 512 MiB container even with concurrent HTTP requests.
_scrypt_slot = BoundedSemaphore(1)


def hash_password(password):
    with _scrypt_slot:
        return generate_password_hash(password, method=METHOD, salt_length=16)


def verify_password(user, password):
    if not user or not isinstance(password, str) or not password or len(password.encode()) > 72:
        return False
    old = user.password_hash
    if old == RECOVERY_LOCK:
        return False
    try:
        if old.startswith(("$2a$", "$2b$", "$2y$")):
            valid = bcrypt.check_password_hash(old, password)
        else:
            with _scrypt_slot:
                valid = check_password_hash(old, password)
    except (ValueError, TypeError):
        return False
    if not valid:
        return False
    upgraded = hash_password(password) if not old.startswith(METHOD + "$") else None
    # Check after the slow hash operation and hold the row through the login or
    # password change. A concurrent reset must win over a stale hash upgrade.
    matched = User.query.filter_by(
        id=user.id, auth_version=user.auth_version, password_hash=old
    ).update({User.auth_version: User.auth_version}, synchronize_session=False)
    if not matched:
        return False
    db.session.refresh(user)
    if upgraded is not None:
        user.password_hash = upgraded
    return True
