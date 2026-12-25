"""Signed on-device registration on disposable template storage."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask
import numpy as np
from smartlock_protocol.command_auth import sign

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "cv/code")]
from command_guard import register_command_guard
from enrollment import register_enrollment, template_revision
from template_store import read_template


class SupervisedEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch.dict(
                os.environ, {"SMART_LOCK_TEMPLATES_DIR": self.temp, "DEVICE_STATE_DIR": self.temp}
            )
        )
        self.app = Flask(__name__)
        self.key = "independent-device-test-password"
        sender = SimpleNamespace(device_password=self.key)
        register_command_guard(self.app, sender)
        self.active = register_enrollment(self.app, object(), Lock(), sender)
        self.client = self.app.test_client()
        self.data = {"username": "fixture", "attempt": "f" * 32}
        self.target = Path(self.temp) / "template_fixture.npy"

    def command(self, path, **extra):
        url = "/enrollment/" + path
        body, headers = sign(self.key, url, {**self.data, **extra})
        return self.client.post(url, data=body, headers=headers)

    def test_prepare_activates_once_and_refuses_unverified_update(self):
        self.assertEqual(self.client.post("/enrollment/prepare", json=self.data).status_code, 401)
        vector = np.random.default_rng(21).normal(size=128).astype(np.float32)
        with patch("enrollment.capture_candidate", return_value=vector) as reader:
            prepare = self.command("prepare")
            self.assertEqual(prepare.status_code, 200, prepare.json)
            revision = prepare.json["revision"]
            self.assertTrue(self.active())
            self.assertEqual(self.command("prepare").json["revision"], revision)
            reader.assert_called_once()
        self.assertFalse(self.target.exists())
        self.assertEqual(self.command("activate", revision="a" * 64).status_code, 409)
        self.assertEqual(self.command("activate", revision=revision).json["revision"], revision)
        self.assertFalse(self.active())
        self.assertEqual(template_revision(read_template(self.target)), revision)
        self.assertEqual(self.command("activate", revision=revision).json["revision"], revision)
        self.assertEqual(self.command("inspect").json["revision"], revision)
        old = self.target.read_bytes()
        with patch("enrollment.capture_candidate", side_effect=ValueError("multiple faces")):
            self.assertEqual(self.command("prepare").status_code, 422)
        self.assertEqual(self.target.read_bytes(), old)

    def test_expiry_discards_prepared_sample_even_without_activation(self):
        with (
            patch("enrollment.time") as clock,
            patch("enrollment.capture_candidate", return_value=np.ones(128)),
        ):
            clock.monotonic.return_value = 10
            revision = self.command("prepare").json["revision"]
            self.assertTrue(self.active())
            clock.monotonic.return_value = 70
            self.assertFalse(self.active())
            self.assertEqual(self.command("activate", revision=revision).status_code, 409)
            self.assertFalse(self.target.exists())

    def test_inference_finishing_after_capture_budget_never_stages_a_template(self):
        # Three valid samples; the final inference finishes after the request's time budget.
        camera = Mock()
        frames = [
            SimpleNamespace(sequence=n, image=np.full((16, 16, 3), n, dtype=np.uint8))
            for n in range(1, 4)
        ]
        app = Flask("slow_enrollment")
        sender = SimpleNamespace(device_password=self.key)
        register_command_guard(app, sender)
        active = register_enrollment(app, camera, Lock(), sender)
        self.client = app.test_client()
        detector = Mock()
        detector.detect.return_value = [object()]
        with (
            patch.object(camera, "latest", return_value=None),
            patch.object(camera, "next_after", side_effect=frames),
            patch("enrollment.time", monotonic=Mock(side_effect=[0, 0, 1, 2, 25])),
            patch("recognize._get_detector", return_value=detector),
            patch("anti_spoof.score_frame", return_value=0.99),
            patch("face_detector.compute_embeddings", return_value=[{"embedding": np.ones(128)}]),
        ):
            self.assertEqual(self.command("prepare").status_code, 422)
        self.assertFalse(active())
        self.assertFalse(self.target.exists())
