"""Versioned authenticated media files, bound to their asset and device identity."""

import hashlib
import os
from pathlib import Path
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import current_app

from app.credential_storage import CredentialStorageError

MAGIC = b"SLMEDIA1\0"


def _key(root=None):
    if root is None:
        root = current_app.config["SECRET_KEY"]
    root = root.encode() if isinstance(root, str) else root
    return hashlib.sha256(b"smart-lock-private-media-v1\0" + root).digest()


def protect(content, filename, device_id, *, root=None):
    nonce = os.urandom(12)
    aad = f"SLMEDIA1\0{filename}\0{device_id}".encode()
    return MAGIC + nonce + AESGCM(_key(root)).encrypt(nonce, content, aad)


def unprotect(content, filename, device_id):
    if not content.startswith(MAGIC):
        if current_app.config["DEPLOYMENT_ENV"] != "production":
            return content
        raise CredentialStorageError("Media migration required")
    nonce = content[len(MAGIC) : len(MAGIC) + 12]
    aad = f"SLMEDIA1\0{filename}\0{device_id}".encode()
    try:
        return AESGCM(_key()).decrypt(nonce, content[len(MAGIC) + 12 :], aad)
    except (InvalidTag, ValueError) as exc:
        raise CredentialStorageError("Media storage authentication failed") from exc


def legacy_directory():
    root = Path(current_app.config["UPLOAD_FOLDER"])
    if root.is_symlink() or (root.exists() and not root.is_dir()):
        raise ValueError("Invalid legacy storage directory")
    return root.resolve()


def legacy_path(filename):
    if not re.fullmatch(r"[a-f0-9]{32}\.jpg", filename):
        raise ValueError("Unexpected media filename; manual review required")
    root = legacy_directory()
    path = root / filename
    if path.is_symlink() or path.resolve().parent != root:
        raise ValueError("Media path escapes configured storage")
    return path


def read_asset(asset):
    ciphertext = asset.encrypted_content
    if ciphertext is None:
        ciphertext = legacy_path(asset.filename).read_bytes()
    return unprotect(ciphertext, asset.filename, asset.device_id)


def migrate_media():
    """Import old files while keeping originals until the database commit succeeds."""
    from app.models import MediaAsset
    from app.extensions import db

    for asset in MediaAsset.query.filter(MediaAsset.encrypted_content.is_(None)).yield_per(50):
        path = legacy_path(asset.filename)
        if not path.is_file():
            raise ValueError(
                f"Referenced legacy snapshot missing; restore its media directory: {asset.filename}"
            )
        content = path.read_bytes()
        if content.startswith(MAGIC):
            unprotect(content, asset.filename, asset.device_id)
            asset.encrypted_content = content
        else:
            asset.encrypted_content = protect(content, asset.filename, asset.device_id)
        db.session.flush()


def legacy_files():
    root = legacy_directory()
    if root.is_dir():
        for path in root.iterdir():
            if re.fullmatch(r"[a-f0-9]{32}\.jpg", path.name):
                file = legacy_path(path.name)
                if not file.is_file():
                    raise ValueError("Invalid legacy media file")
                yield file


def clean_legacy_files():
    """After commit, remove only verified copies of assets in this database."""
    from app.models import MediaAsset
    from app.extensions import db

    for path in legacy_files():
        asset = db.session.get(MediaAsset, path.name)
        if asset is None or asset.encrypted_content is None:
            continue
        previous = path.read_bytes()
        content = asset.encrypted_content
        if previous == content or previous == unprotect(content, asset.filename, asset.device_id):
            path.unlink(missing_ok=True)
        else:
            raise ValueError("Legacy snapshot differs from its database copy")
