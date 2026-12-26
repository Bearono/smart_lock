"""Offline backup/restore. Stop all writers first; restore only into an empty directory."""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import os
import re
from contextlib import closing, contextmanager
import zipfile


def check_database(path):
    # SQLite treats an empty file as a new database, even for integrity_check.
    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError("Expected a nonempty regular database")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Database integrity check failed")
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Database foreign key check failed")


def legacy_captures(database):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(media_assets)")}
        if not columns:
            return None  # Pre-registry databases cannot identify unreferenced captures.
        query = "SELECT filename FROM media_assets"
        if "encrypted_content" in columns:
            query += " WHERE encrypted_content IS NULL"
        names = {row[0] for row in connection.execute(query)}
        if any(
            not isinstance(name, str) or not re.fullmatch(r"[a-f0-9]{32}\.jpg", name)
            for name in names
        ):
            raise ValueError("Invalid legacy capture reference")
        return names


def backup(source, archive, captures=None):
    if Path(archive).is_symlink():
        raise ValueError("Unsafe archive destination")
    source, archive = Path(source).resolve(), Path(archive).resolve()
    check_database(source / "smart_lock.db")
    if archive.is_relative_to(source):
        raise ValueError("Backup archive must be outside the data directory")
    if archive.exists():
        raise FileExistsError(archive)
    directory = Path(captures or os.environ.get("UPLOAD_FOLDER") or source / "captures").resolve()
    referenced = legacy_captures(source / "smart_lock.db")
    if referenced and not directory.is_relative_to(source):
        raise ValueError("Legacy capture files must be inside the backed-up data directory")
    with tempfile.TemporaryDirectory(prefix=".smart-lock-backup-", dir=archive.parent) as temp:
        staged = Path(temp) / "backup.zip"
        write_backup(staged, source, directory, referenced)
        staged.chmod(0o600)
        with zipfile.ZipFile(staged) as completed:
            if completed.testzip() is not None:
                raise ValueError("Backup archive integrity check failed")
        _publish(staged, archive)


def _publish(staged, archive):
    if os.name == "nt":
        staged.rename(archive)
    else:
        os.link(staged, archive)  # Refuses to replace a file created during verification.


def validate_name(name):
    if (
        not isinstance(name, str)
        or name.casefold() == "manifest.json"
        or "\\" in name
        or ":" in name
        or any(part in ("", ".", "..") for part in name.split("/"))
    ):
        raise ValueError("Unsafe or reserved backup path")


def write_backup(staged, source, directory, referenced):
    manifest = {}
    with zipfile.ZipFile(staged, "x", compression=zipfile.ZIP_DEFLATED) as output:
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise ValueError("Symlinks are not supported in data backups")
            if path.is_file():
                if (
                    path.parent == directory
                    and referenced is not None
                    and re.fullmatch(r"[0-9a-f]{32}\.jpg", path.name)
                    and path.name not in referenced
                ):
                    continue
                name = path.relative_to(source).as_posix()
                validate_name(name)
                digest = hashlib.sha256()
                with path.open("rb") as handle, output.open(name, "w", force_zip64=True) as entry:
                    while block := handle.read(1024 * 1024):
                        digest.update(block)
                        entry.write(block)
                manifest[name] = digest.hexdigest()
        if referenced and any(not (directory / name).is_file() for name in referenced):
            raise ValueError("Referenced legacy capture file missing; backup is incomplete")
        output.writestr("manifest.json", json.dumps(manifest, sort_keys=True))


def restore(archive, target):
    if Path(target).is_symlink():
        raise ValueError("Restore target cannot be a symbolic link")
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise ValueError("Restore requires an empty directory; existing data is never overwritten")
    # Validate the database as well as checksums before exposing restored files.
    with tempfile.TemporaryDirectory(prefix=".smart-lock-restore-", dir=target.parent) as staging:
        stage = Path(staging).resolve()
        if stage.parent != target.parent:
            raise ValueError("Restore staging must remain beside the target")
        _extract_verified(archive, stage)
        check_database(stage / "smart_lock.db")
        # rmdir refuses if another writer populated the target in the meantime.
        target.rmdir()
        try:
            os.replace(stage, target)
        except OSError:
            target.mkdir(exist_ok=True)
            raise


def _unique_entries(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate backup manifest entries")
    return result


def _extract_verified(archive, target):
    with zipfile.ZipFile(archive) as source:
        names = source.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate backup entries")
        manifest = json.loads(source.read("manifest.json"), object_pairs_hook=_unique_entries)
        if not isinstance(manifest, dict) or "smart_lock.db" not in manifest:
            raise ValueError("Invalid backup manifest")
        if set(names) != set(manifest) | {"manifest.json"}:
            raise ValueError("Archive contents do not match manifest")
        for name, digest in manifest.items():
            validate_name(name)
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Invalid backup checksum")
            path = (target / name).resolve()
            if not path.is_relative_to(target) or path == target:
                raise ValueError("Unsafe backup path")
            # Only the private staging directory is touched until every entry
            # and the SQLite database have passed verification.
            path.parent.mkdir(parents=True, exist_ok=True)
            actual = hashlib.sha256()
            with source.open(name) as handle, path.open("xb") as output:
                while block := handle.read(1024 * 1024):
                    actual.update(block)
                    output.write(block)
            if actual.hexdigest() != digest:
                raise ValueError("Backup checksum mismatch")


@contextmanager
def _storage(data, keys, *, writable=False):
    from app import create_app, db

    mode = "rw" if writable else "ro"
    uri = (data / "smart_lock.db").as_uri()
    config = {
        "DEPLOYMENT_ENV": "production",
        "AUTO_INIT_DB": False,
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{uri}?mode={mode}&uri=true",
        "UPLOAD_FOLDER": str(data / "captures"),
    }
    if keys is not None:
        config["SECRET_KEY"], config["JWT_SECRET_KEY"] = keys
    app = create_app(config)
    with app.app_context():
        try:
            yield
        finally:
            db.session.remove()
            db.engine.dispose()


def verify_archive(archive, *, keys=None):
    """Exercise a current release with production storage checks on a private temporary copy."""
    from app.restore_validation import validate_records

    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="smart-lock-recovery-") as directory:
        data = Path(directory).resolve() / "data"
        restore(archive, data)
        restored = time.monotonic()
        with _storage(data, keys):
            counts = validate_records()
    return {
        "records": counts,
        "restore_seconds": round(restored - start, 4),
        "total_seconds": round(time.monotonic() - start, 4),
    }


def rotate_archive(archive, output, next_keys, *, mode, keys=None):
    """Only publish a new archive after a second, read-only restore with the new keys."""
    from app.restore_validation import validate_records
    from app.storage_rotation import rotate_copy

    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix=".cutover-", dir=output.parent) as work:
        data = Path(work).resolve() / "data"
        restore(archive, data)
        if any(path.name != "smart_lock.db" for path in data.iterdir()):
            raise ValueError(
                "Rotation requires an offline database with no sidecars or stray files"
            )
        with _storage(data, keys, writable=True):
            before = validate_records()
            rotate_copy(next_keys, mode=mode)
        staged = data.parent / "rotated.zip"
        backup(data, staged, captures=data / "captures")
        verified = verify_archive(staged, keys=next_keys)
        if verified["records"] != before:
            raise ValueError("Cutover record counts changed")
        _publish(staged, output)
    return {"mode": mode, "quarantined": mode == "recovery", "records": before}


def install_archive(archive, target, *, mode, keys=None):
    """Install a rotated, verified single-file store into a new empty volume."""
    from app.models import AccessLog, StorageBinding
    from app.restore_validation import validate_records

    directory = Path(target)
    if directory.is_symlink() or not directory.is_dir() or any(directory.iterdir()):
        raise ValueError("Installation requires a new empty volume")
    action = {"recovery": "RECOVERY_QUARANTINED", "maintenance": "STORAGE_KEYS_ROTATED"}[mode]
    directory = directory.resolve()
    with tempfile.TemporaryDirectory(prefix=".install-", dir=directory) as work:
        data = Path(work).resolve() / "data"
        restore(archive, data)
        if any(path.name != "smart_lock.db" for path in data.iterdir()):
            raise ValueError("Only a single, offline database can be installed")
        with _storage(data, keys):
            records = validate_records()
            held = StorageBinding.query.one().quarantined
            event = AccessLog.query.order_by(AccessLog.id.desc()).first()
            if held != (mode == "recovery") or not event or event.action != action:
                raise ValueError("Expected a freshly rotated archive for the selected mode")
        database = data / "smart_lock.db"
        database.chmod(0o600)
        if any(path != Path(work) for path in directory.iterdir()):
            raise ValueError("Target volume changed during installation")
        _publish(database, directory / database.name)
    return {"mode": mode, "quarantined": held, "records": records}


def _read_keys(directory):
    paths = [directory / name for name in ("app_key", "jwt_key")]
    if directory.is_symlink() or any(path.is_symlink() or not path.is_file() for path in paths):
        raise ValueError("Expected two regular key files")
    return tuple(path.read_text(encoding="utf8").strip() for path in paths)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["backup", "restore", "verify", "rotate", "install"])
    parser.add_argument("archive")
    parser.add_argument("--data", default="/data")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--next-secrets", type=Path)
    parser.add_argument("--mode", choices=["maintenance", "recovery"])
    args = parser.parse_args()
    rotation = (args.output, args.next_secrets, args.mode)
    if args.operation == "rotate" and not all(rotation):
        parser.error("rotate requires --output, --next-secrets and --mode")
    if args.operation == "install":
        if args.output or args.next_secrets or not args.mode:
            parser.error("install requires --mode and the current key files")
    elif args.operation != "rotate" and any(rotation):
        parser.error("cutover options require rotate")
    if args.operation in ("verify", "rotate", "install"):
        # In the backend container app is installed beside this script.
        import sys

        source = Path(__file__).resolve().parents[1] / "apps/api"
        if source.is_dir():
            sys.path.insert(0, str(source))
        try:
            if args.operation == "verify":
                result = verify_archive(args.archive)
            elif args.operation == "install":
                result = install_archive(args.archive, args.data, mode=args.mode)
            else:
                result = rotate_archive(
                    args.archive, args.output, _read_keys(args.next_secrets), mode=args.mode
                )
        except Exception as error:
            raise SystemExit(
                f"Recovery rejected ({type(error).__name__}). Check archive, version and keys."
            ) from None
        print(json.dumps(result, sort_keys=True))
    else:
        if args.operation == "backup":
            backup(args.data, args.archive)
        else:
            restore(args.archive, args.data)
        print("Backup integrity verified. Keep application secrets in a separate protected backup.")
