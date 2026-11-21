"""Software readiness cannot confuse a running process with configured face assets."""

import os
from pathlib import Path
import secrets
import sys
import unittest
from tempfile import TemporaryDirectory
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
            patch("template_store.load_templates", return_value={}),
        ):
            result = self.client.get("/health/ready")
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json, {"status": "ok", "scope": "enrollment", "enrolled": 0})

    def test_configured_software_does_not_assume_physical_camera_or_lock(self):
        with (
            patch("model_manifest.verify_models"),
            patch("anti_spoof.verify_pad_model"),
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


if __name__ == "__main__":
    unittest.main()
