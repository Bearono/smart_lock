"""Cross-platform workspace entry point; use the project's Python environment."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent

SCRIPTS = {
    "check": "tools/check_repository.py",
    "check-compose": "tools/check_compose.py",
    "verify": "tools/verify.py",
    "verify-release": "tools/verify_release.py",
    "verify-operations": "apps/api/tests/verify_operations.py",
    "verify-browser": "apps/api/tests/verify_browser.py",
    "verify-docker": "tools/verify_docker.py",
    "stack": "deploy/stack.py",
    "rehearse": "apps/api/tests/rehearsal.py",
    "android-build": "apps/android/build_sdk.py",
    "android-test": "apps/android/test_jvm.py",
    "package": "tools/package_release.py",
}
WEB_ACTIONS = {"web-dev": "serve", "web-build": "build", "web-test": "test"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=sorted([*SCRIPTS, *WEB_ACTIONS]))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    extra = args.arguments
    if args.command in SCRIPTS:
        command = [sys.executable, str(ROOT / SCRIPTS[args.command]), *extra]
    else:
        npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm")
        if not npm:
            parser.error("Install the Node version declared by apps/web/package.json")
        action = WEB_ACTIONS[args.command]
        command = [npm, "--prefix", str(ROOT / "apps/web"), "run", action]
        if extra:
            command += ["--", *extra]
    return subprocess.call(command, cwd=ROOT)


if __name__ == "__main__":
    raise SystemExit(main())
