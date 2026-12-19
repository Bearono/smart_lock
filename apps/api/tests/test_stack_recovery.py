"""Restore two offline recovery points into empty directories using synthetic identities."""

from pathlib import Path
import secrets
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [
    str(ROOT / p) for p in ("apps/api", "deploy", "apps/lock_sim", "apps/device/cv/code")
]
from app import create_app, db
from app.entry_flow import permission_reason
from app.models import DeviceGrant, DeviceProvisioning, FaceEnrollment, User
from app.security_store import _cipher
from backup import backup, restore
from state import StateStore
from template_store import install_template, load_templates
from apps.device.enrollment import template_revision
from apps.device.command_executor import CommandExecutor


class StackRecoveryTests(unittest.TestCase):
    def test_restore_grants_templates_device_identity_and_simulator_at_each_recovery_point(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        source = folder / "working"
        backend = source / "backend"
        backend.mkdir(parents=True)
        pi = source / "pi"
        pi.mkdir()
        keys = source / "keys"
        keys.mkdir()
        for name in ("app_key", "jwt_key", "simulator_key"):
            (keys / name).write_text(secrets.token_hex(32))
        (pi / "device_key").write_text(secrets.token_hex(32))
        (pi / "simulator_key").write_bytes((keys / "simulator_key").read_bytes())
        filename = "lock.db"
        clock = [1000.0]
        sim = StateStore(source / "simulator" / filename, clock=lambda: clock[0])
        command = dict(id=secrets.token_hex(16), target_status="UNLOCKED", expires_at=1030)
        transmitter = Mock()
        transmitter.sync_lock.return_value = {"command": command}
        actuator = Mock(execution_mode="SIMULATED")
        actuator.set_state.side_effect = lambda target: sim.execute(command)
        actuator.read_state.side_effect = lambda: sim.read()["reported_status"]
        journal = Path("pi/state/executions.db")
        CommandExecutor(transmitter, actuator, source / journal, clock=lambda: clock[0]).run_once()
        actuator.set_state.assert_called_once_with("UNLOCKED")

        def app_at(root):
            return create_app(
                {
                    "TESTING": True,
                    "SECRET_KEY": (root / "keys/app_key").read_text(),
                    "JWT_SECRET_KEY": (root / "keys/jwt_key").read_text(),
                    "SQLALCHEMY_DATABASE_URI": "sqlite:///"
                    + (root / "backend/smart_lock.db").as_posix(),
                    "UPLOAD_FOLDER": str(root / "backend/captures"),
                }
            )

        for version in (1, 2):
            with self.subTest(recovery_point=version):
                # The second point has a replaced template, revoked grant and rotated device key.
                if version == 2:
                    (pi / "device_key").write_text(secrets.token_hex(32))
                    clock[0] += 6
                    sim.relock_if_due()
                vector = np.random.default_rng(version).normal(size=128)
                install_template("fixture", vector, pi / "templates", replace=version == 2)
                revision = template_revision(load_templates(pi / "templates")["fixture"])
                app = app_at(source)
                with app.app_context():
                    if version == 1:
                        user = User(
                            username="fixture",
                            role="user",
                            status="approved",
                            password_hash="unused",
                        )
                        db.session.add(user)
                        db.session.flush()
                        db.session.add(DeviceGrant(user_id=user.id, device_id="front"))
                        provision = DeviceProvisioning(
                            device_id="front", service_url="https://pi.invalid"
                        )
                        enrollment = FaceEnrollment(
                            user_id=user.id,
                            device_id="front",
                            status="registered",
                            template_name="fixture",
                        )
                        db.session.add_all([provision, enrollment])
                    else:
                        user = User.query.filter_by(username="fixture").one()
                        db.session.delete(db.session.get(DeviceGrant, (user.id, "front")))
                        provision = db.session.get(DeviceProvisioning, "front")
                        enrollment = db.session.get(FaceEnrollment, (user.id, "front"))
                    provision.encrypted_password = _cipher().encrypt(
                        (pi / "device_key").read_bytes()
                    )
                    enrollment.revision = revision
                    db.session.commit()
                    db.session.remove()
                    db.engine.dispose()
                archive = folder / f"point-{version}"
                archive.mkdir()
                backup(backend, archive / "backend.zip")
                with tarfile.open(archive / "peers.tar.gz", "w:gz") as bundle:
                    for member in ("pi", "keys", "simulator"):
                        bundle.add(source / member, arcname=member)

        for version in (1, 2):
            with self.subTest(restored_point=version):
                restored = folder / f"restored-{version}"
                archive = folder / f"point-{version}"
                restore(archive / "backend.zip", restored / "backend")
                with tarfile.open(archive / "peers.tar.gz") as bundle:
                    bundle.extractall(restored, filter="data")
                revision = template_revision(load_templates(restored / "pi/templates")["fixture"])
                with app_at(restored).app_context():
                    user = User.query.filter_by(username="fixture").one()
                    self.assertEqual(
                        permission_reason(user, "front", revision),
                        None if version == 1 else "ACCESS_DENIED",
                    )
                    secret = _cipher().decrypt(
                        db.session.get(DeviceProvisioning, "front").encrypted_password
                    )
                    self.assertEqual(secret, (restored / "pi/device_key").read_bytes())
                    db.session.remove()
                    db.engine.dispose()
                self.assertEqual(
                    (restored / "pi/simulator_key").read_bytes(),
                    (restored / "keys/simulator_key").read_bytes(),
                )
                restarted = StateStore(restored / "simulator" / filename, clock=lambda: 1006)
                self.assertEqual(restarted.read()["reported_status"], "LOCKED")
                self.assertEqual(restarted.read()["command_count"], 2)
                self.assertEqual(restarted.receipt(command["id"])["reported_status"], "UNLOCKED")
                after_restore = Mock(execution_mode="SIMULATED")
                CommandExecutor(
                    transmitter, after_restore, restored / journal, clock=lambda: 1006
                ).run_once()
                after_restore.set_state.assert_not_called()
