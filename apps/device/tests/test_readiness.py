"""Software readiness cannot confuse a running process with configured face assets."""

import os
from pathlib import Path
import runpy
import secrets
import sys
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cv/code"))


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(
            os.environ,
            {
                "SMART_LOCK_ENV": "production",
                "BACKEND_URL": "https://backend.invalid",
                "SMART_LOCK_DEVICE_PASSWORD": secrets.token_hex(32),
            },
        )
        self.env.start()
        from app import app

        self.client = app.test_client()

    def tearDown(self):
        self.env.stop()

    def test_missing_or_tampered_models_are_not_ready(self):
        with patch("model_manifest.verify_models", side_effect=ValueError("unverified model")):
            result = self.client.get("/health/ready")
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json["reason"], "face_assets_invalid")

    def test_verified_models_with_empty_templates_accept_first_enrollment(self):
        with (
            patch("model_manifest.verify_models"),
            patch("anti_spoof.verify_pad_model"),
            patch("face_embedding.load_models"),
            patch("template_store.load_templates", return_value={}),
        ):
            result = self.client.get("/health/ready")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json, {"status": "ok", "scope": "enrollment", "enrolled": 0})

    def test_configured_software_does_not_assume_physical_camera_or_lock(self):
        with (
            patch("model_manifest.verify_models"),
            patch("anti_spoof.verify_pad_model"),
            patch("face_embedding.load_models"),
            patch("template_store.load_templates", return_value={"fixture": object()}),
            patch(
                "app.camera.capture_frame",
                side_effect=AssertionError("readiness must not access camera"),
            ),
        ):
            result = self.client.get("/health/ready")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json, {"scope": "software", "status": "ok"})

    def test_missing_pad_model_prevents_production_readiness(self):
        with (
            patch("model_manifest.verify_models"),
            patch("anti_spoof.verify_pad_model", side_effect=ValueError("missing PAD model")),
        ):
            result = self.client.get("/health/ready")
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json["reason"], "face_assets_invalid")

    def test_dlib_models_must_be_loadable_even_before_first_enrollment(self):
        for error in (FileNotFoundError(), ValueError("checksum"), RuntimeError("invalid model")):
            with (
                self.subTest(error=error),
                patch("model_manifest.verify_models"),
                patch("anti_spoof.verify_pad_model"),
                patch("face_embedding.load_models", side_effect=error),
                patch("template_store.load_templates", return_value={}),
            ):
                self.assertEqual(self.client.get("/health/ready").status_code, 503)

    def signed_post(self, endpoint):
        from app import transmitter
        from smartlock_protocol.command_auth import sign

        data, headers = sign(transmitter.device_password, endpoint, {})
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"DEVICE_STATE_DIR": folder}):
            return self.client.post(endpoint, data=data, headers=headers)

    def test_preview_requires_verified_command_and_uses_current_memory_frame(self):
        import numpy as np
        import time
        from live_camera import Frame

        frame = Frame(77, time.time(), time.monotonic(), np.zeros((32, 32, 3), dtype=np.uint8))
        self.assertEqual(self.client.post("/entry/preview", json={}).status_code, 401)
        with patch("app.camera.latest", return_value=frame):
            result = self.signed_post("/entry/preview")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.mimetype, "image/jpeg")
            self.assertEqual(result.headers["X-Frame-Sequence"], "77")
            self.assertTrue(result.cache_control.no_store)
        with patch("app.camera.latest", return_value=None):
            self.assertEqual(self.signed_post("/entry/preview").status_code, 503)

    def test_obsolete_remote_challenge_has_no_capture_or_upload_handler(self):
        self.assertEqual(self.signed_post("/auth_challenge").status_code, 404)

    def test_shutter_skips_cached_and_in_flight_images_and_never_uploads_on_timeout(self):
        with (
            patch("app.camera.cursor", return_value=100),
            patch(
                "app.camera.next_after", side_effect=[None, SimpleNamespace(image=b"fresh")]
            ) as capture,
            patch("app.transmitter.upload_image", return_value={"http_status": 200}) as upload,
        ):
            self.assertEqual(self.signed_post("/capture_and_send").status_code, 503)
            upload.assert_not_called()
            self.assertEqual(self.signed_post("/capture_and_send").status_code, 200)
            capture.assert_called_with(101)
            upload.assert_called_once_with(b"fresh")

    def test_only_a_paused_worker_can_use_the_diagnostic_shutter(self):
        from app import app

        for setting, stage, status in (
            ("automatic", "waiting", 409),
            ("diagnostic", "waiting", 409),
            ("diagnostic", "diagnostic", 200),
        ):
            with (
                self.subTest(setting=setting, stage=stage),
                patch.dict(app.config, {"ENTRY_MODE": setting}),
                patch("app.entry_worker.stage", stage),
                patch(
                    "app.camera.next_after", return_value=SimpleNamespace(image=b"fixture")
                ) as capture,
                patch("app.transmitter.upload_image", return_value={"http_status": 200}),
            ):
                self.assertEqual(self.signed_post("/diagnostics/capture").status_code, status)
                self.assertEqual(capture.called, status == 200)

    def test_diagnostic_startup_never_connects_the_actuator_or_starts_face_recognition(self):
        from app import app, camera, transmitter
        from automatic_entry import EntryWorker
        from command_executor import ActuatorUnavailableError
        from threading import Lock

        worker = SimpleNamespace()
        entry = EntryWorker(camera, transmitter, Lock(), None, None)
        boot = runpy.run_path(str(Path(__file__).resolve().parents[1] / "gunicorn.conf.py"))
        with (
            TemporaryDirectory() as folder,
            patch.dict(os.environ, {"DEVICE_STATE_DIR": folder}),
            patch.dict(app.config, {"ENTRY_MODE": "diagnostic"}),
            patch.dict(app.extensions),
            patch("app.entry_worker", entry),
            patch.object(camera, "start"),
            patch("remote_actuator.configured_actuator") as real_actuator,
            patch("runtime.CommandWorker.start") as start_commands,
            patch("runtime.HeartbeatWorker.start"),
        ):
            boot["post_worker_init"](worker)
            real_actuator.assert_not_called()
            start_commands.assert_not_called()
            self.assertIsNone(entry.thread)
            self.assertEqual(self.signed_post("/entry/status").json["stage"], "diagnostic")
            with self.assertRaises(ActuatorUnavailableError):
                worker.device_commands.executor.actuator.set_state("UNLOCKED")


if __name__ == "__main__":
    unittest.main()
