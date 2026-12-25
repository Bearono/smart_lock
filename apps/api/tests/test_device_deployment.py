"""Device installation contracts using only temporary files and offline fixtures."""

import hashlib
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "deploy"))
import pi_native
import prepare_face_models


class DeviceDeploymentTests(unittest.TestCase):
    def test_verified_public_model_is_readable_after_install_or_repair(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            source.write_bytes(b"public fixture")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            manifest = {"model": (source.as_uri(), digest)}
            target = root / "install" / "model"
            with patch.object(prepare_face_models, "ALL_MODELS", manifest):
                prepare_face_models.prepare(target.parent)
                self.assertEqual(target.read_bytes(), source.read_bytes())
                if os.name == "posix":
                    self.assertEqual(target.stat().st_mode & 0o777, 0o644)
                    target.chmod(0o600)
                    prepare_face_models.prepare(target.parent)
                    self.assertEqual(target.stat().st_mode & 0o777, 0o644)
                target.write_bytes(b"invalid fixture")
                with self.assertRaises(ValueError):
                    prepare_face_models.prepare(target.parent)

    def test_runtime_check_uses_the_installed_interpreter(self):
        with TemporaryDirectory() as temp, patch.object(pi_native, "ROOT", Path(temp)):
            with self.assertRaisesRegex(RuntimeError, "prepare"):
                pi_native.check_runtime()
            python = Path(temp) / ".venv-pi/bin/python"
            python.parent.mkdir(parents=True)
            python.touch()
            with patch.object(pi_native.subprocess, "run") as run:
                pi_native.check_runtime()
            run.assert_called_once_with(
                [str(python), pi_native.__file__, "check-runtime"], check=True
            )

    def test_native_identity_preserves_legacy_pair_and_detects_partial_migration(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            tls = root / "deploy/tls"
            tls.mkdir(parents=True)
            self.assertEqual(
                pi_native.service_certificate(root), (tls / "device.crt", tls / "device.key")
            )
            (tls / "pi-native.key").touch()
            cert, key = pi_native.service_certificate(root)
            self.assertEqual((cert, key), (tls / "pi-native.crt", tls / "pi-native.key"))
            self.assertFalse(cert.exists())

    @unittest.skipUnless(os.name == "posix", "systemd installation requires POSIX")
    def test_installation_and_upgrade_each_restart_existing_service(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            for file in (
                ".venv-pi/bin/gunicorn",
                "deploy/.env",
                "deploy/tls/device.crt",
                "deploy/tls/device.key",
            ):
                path = root / file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch(mode=0o600)
            with (
                patch.object(pi_native, "ROOT", root),
                patch.object(pi_native.Path, "home", return_value=home),
                patch.object(pi_native.subprocess, "run") as run,
            ):
                pi_native.install_service()
                pi_native.install_service()
            unit = (home / ".config/systemd/user/smart-lock-device.service").read_text()
            self.assertIn(f"--certfile {root.resolve()}/deploy/tls/device.crt", unit)
            restart = call(
                ["systemctl", "--user", "restart", "smart-lock-device.service"], check=True
            )
            self.assertEqual(run.call_args_list.count(restart), 2)
