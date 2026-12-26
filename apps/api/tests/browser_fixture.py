"""Disposable localhost-only fixture for manual browser acceptance, never production.

Run explicitly: python tests/browser_fixture.py. The database and images live in
a temporary directory and are removed when the process exits normally.
"""

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import signal
import sys

from flask import request
from werkzeug.serving import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import create_app, db, bcrypt
from app.models import AlarmLog, Device, DeviceGrant, DeviceProvisioning, User
from app.security_store import _cipher


@contextmanager
def browser_fixture(port=0):
    with TemporaryDirectory(prefix="smart-lock-browser-") as directory:
        app = create_app(
            {
                "TESTING": True,
                "BCRYPT_LOG_ROUNDS": 4,
                "RATE_LIMIT_ENABLED": False,
                "SECRET_KEY": "disposable-browser-test-app-key-000",
                "JWT_SECRET_KEY": "disposable-browser-test-jwt-key-000",
                "SQLALCHEMY_DATABASE_URI": "sqlite:///"
                + (Path(directory) / "fixture.db").as_posix(),
                "UPLOAD_FOLDER": str(Path(directory) / "captures"),
                "DEVICE_DISPATCH_REQUIRED": False,
                "ALLOW_DEMO_DEVICES": True,
            }
        )
        with app.app_context():
            user = User(
                username="qa_operator",
                status="approved",
                role="admin",
                password_hash=bcrypt.generate_password_hash("local-qa-password").decode(),
            )
            resident = User(
                username="qa_resident",
                status="approved",
                role="user",
                password_hash=bcrypt.generate_password_hash("local-qa-password").decode(),
            )
            db.session.add_all([user, resident])
            db.session.flush()
            db.session.add(DeviceGrant(user_id=resident.id, device_id="qa_front"))
            db.session.add_all(
                AlarmLog(device_id="qa_front", alarm_type="ENTRY_DENIALS", message=f"验收报警 {i}")
                for i in range(1, 22)
            )
            for device_id in ("qa_front", "qa_back"):
                db.session.add(
                    Device(device_id=device_id, is_online=True, last_update=datetime.now())
                )
                db.session.add(
                    DeviceProvisioning(
                        device_id=device_id,
                        enabled=True,
                        service_url="https://127.0.0.1:1",
                        encrypted_password=_cipher().encrypt(
                            b"local-fixture-only-device-password-12345"
                        ),
                    )
                )
            db.session.commit()

        @app.before_request
        def keep_fixture_devices_online():
            # This fixture has no device process to send heartbeats during manual review.
            if request.path == "/api/device/status":
                Device.query.update({"last_update": datetime.now(), "is_online": True})
                db.session.commit()

        # Match the loopback integration harness and drain request threads
        # before removing SQLite files, including when CI sends SIGTERM.
        try:
            with make_server("127.0.0.1", port, app, threaded=True) as server:
                server.daemon_threads = False
                yield server
        finally:
            with app.app_context():
                db.engine.dispose()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with browser_fixture(int(os.environ.get("SMARTLOCK_BROWSER_FIXTURE_PORT", "8000"))) as server:
        print(f"Browser fixture ready at http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
