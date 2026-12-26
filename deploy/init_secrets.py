"""Generate persistent local Compose secrets once; never print or replace them."""

from pathlib import Path
import argparse
import os
import secrets

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--directory", type=Path, help="Create a new, separate key directory")
args = parser.parse_args()
root = args.directory or Path(__file__).resolve().parent / "secrets"
root.mkdir(mode=0o700, exist_ok=args.directory is None)
if root.is_symlink() or not root.is_dir():
    raise SystemExit("Unsafe secret directory")
if os.name != "nt":
    root.chmod(0o700)
for name in ("app_key", "jwt_key"):
    path = root / name
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.stat().st_size < 32:
            raise SystemExit(
                "Existing secret is invalid. Review it without overwriting it."
            ) from None
        continue
    with os.fdopen(descriptor, "w") as output:
        output.write(secrets.token_hex(32))
    # The enclosing host directory is private; the container's unprivileged UID needs read access.
    path.chmod(0o444)
print("Persistent secrets are ready. Keep them in a separate protected backup.")
