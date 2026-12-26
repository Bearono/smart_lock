"""Build the Web client and exercise it against a fresh loopback-only API."""

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread

from browser_fixture import browser_fixture

WEB = Path(__file__).resolve().parents[2] / "web"


def main():
    node = shutil.which("node")
    if not node:
        raise SystemExit("Install Node.js and the browser dependencies in apps/web first.")
    with browser_fixture() as server, TemporaryDirectory(prefix="menxu-web-") as out:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            return subprocess.run(
                [node, "tests/browser/run.cjs", out],
                cwd=WEB,
                env=dict(
                    os.environ,
                    SMARTLOCK_BROWSER_FIXTURE_PORT=str(server.server_port),
                    ISOLATED_BACKEND_FIXTURE="1",
                    VITE_API_BASE="",
                ),
            ).returncode
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    raise SystemExit(main())
