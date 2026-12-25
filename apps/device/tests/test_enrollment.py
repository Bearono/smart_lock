"""Hardware-free tests using real NumPy, filesystem and device inference boundaries."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cv/code"))
import paths
import template_store as store
import model_manifest


class EnrollmentTests(unittest.TestCase):
    def test_roundoff_cannot_push_identical_embeddings_out_of_range(self):
        from recognize import cosine_similarity

        rng = np.random.default_rng(42)
        for _ in range(100):
            vector = rng.normal(size=128).astype(np.float32)
            self.assertLessEqual(cosine_similarity(vector, vector), 1.0)
            self.assertGreaterEqual(cosine_similarity(vector, -vector), -1.0)

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.directory = Path(self.tmp.name)
        self.vector = np.ones(128, dtype=np.float32)

    def tearDown(self):
        self.tmp.cleanup()

    def test_tools_and_inference_use_same_configurable_paths(self):
        with patch.dict(os.environ, {"SMART_LOCK_TEMPLATES_DIR": str(self.directory)}):
            self.assertEqual(paths.templates_dir(), self.directory)
            store.install_template("家人", self.vector)
            self.assertEqual(set(store.load_templates()), {"家人"})

    def test_invalid_vectors_and_identity_paths_are_rejected(self):
        for vector in (
            np.ones(127),
            np.ones(128, dtype=np.complex64),
            np.zeros(128),
            np.full(128, np.nan),
            np.full(128, np.inf),
            ["x"] * 128,
        ):
            with self.subTest(shape=str(np.asarray(vector).shape)), self.assertRaises(ValueError):
                store.install_template("alice", vector, self.directory)
        for name in ("../alice", "a/b", "a\\b", ".", "", "a\x00b", "😀" * 61):
            with self.subTest(name=name), self.assertRaises(ValueError):
                store.install_template(name, self.vector, self.directory)
        self.assertFalse(list(self.directory.iterdir()))

    def test_existing_template_requires_explicit_replacement(self):
        path = store.install_template("alice", self.vector, self.directory)
        original = path.read_bytes()
        with self.assertRaises(FileExistsError):
            store.install_template("alice", np.arange(128), self.directory)
        self.assertEqual(path.read_bytes(), original)
        store.install_template("alice", np.arange(128), self.directory, replace=True)
        self.assertFalse(np.array_equal(store.read_template(path), store.normalize(self.vector)))
        self.assertEqual(len(list(self.directory.iterdir())), 1)

    def test_invalid_and_pickle_templates_fail_explicitly(self):
        path = self.directory / "template_alice.npy"
        np.save(path, np.array([{"payload": "object"}], dtype=object))
        with self.assertRaises(ValueError):
            store.load_templates(self.directory)

    def test_remove_preserves_other_accounts(self):
        for username in ("alice", "bob"):
            store.install_template(username, self.vector, self.directory)
        store.remove_template("alice", self.directory)
        self.assertEqual(set(store.load_templates(self.directory)), {"bob"})

    def test_cli_install_validate_and_remove(self):
        source = self.directory / "vector.npy"
        np.save(source, self.vector)
        target = self.directory / "installed"
        cli = Path(__file__).resolve().parents[1] / "manage_templates.py"

        def run(*args):
            return subprocess.run(
                [sys.executable, str(cli), "--directory", str(target), *args],
                capture_output=True,
                text=True,
                timeout=20,
            )

        self.assertNotEqual(run("validate").returncode, 0)
        self.assertEqual(
            run("install", "--username", "alice", "--vector", str(source)).returncode, 0
        )
        self.assertEqual(run("validate").returncode, 0)
        self.assertNotEqual(
            run("install", "--username", "alice", "--vector", str(source)).returncode, 0
        )
        self.assertEqual(run("remove", "--username", "alice").returncode, 0)
        self.assertNotEqual(run("validate").returncode, 0)

    def test_model_missing_and_tampered_fail_checksums(self):
        with self.assertRaises(ValueError):
            model_manifest.verify_models(self.directory)
        for name in model_manifest.MODELS:
            (self.directory / name).write_bytes(b"untrusted model")
        with self.assertRaisesRegex(ValueError, "checksum"):
            model_manifest.verify_models(self.directory)

    def test_symlink_cannot_replace_or_escape_template_store(self):
        source = store.install_template("bob", self.vector, self.directory)
        target = self.directory / "template_alice.npy"
        target.symlink_to(source)
        with self.assertRaises(ValueError):
            store.install_template("alice", self.vector, self.directory, replace=True)
        with self.assertRaises(ValueError):
            store.remove_template("alice", self.directory)
        with self.assertRaises(ValueError):
            store.load_templates(self.directory)
        self.assertTrue(source.is_file())

    def test_cache_switch_does_not_reuse_other_directory(self):
        import recognize

        first, second = self.directory / "first", self.directory / "second"
        store.install_template("alice", self.vector, first)
        store.install_template("bob", self.vector, second)
        recognize._templates_cache = None
        self.assertEqual(set(recognize._get_templates(str(first))), {"alice"})
        self.assertEqual(set(recognize._get_templates(str(second))), {"bob"})

    def test_single_detection_supplies_both_checks_on_the_same_frame(self):
        import recognize

        detector = Mock()
        faces = [{"box": {"x1": 0, "y1": 0, "width": 30, "height": 30}}]
        detector.detect.return_value = faces
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        with (
            patch.object(recognize, "_get_detector", return_value=detector),
            patch.object(recognize, "_get_templates", return_value={"alice": self.vector}),
            patch.object(
                recognize, "compute_embeddings", return_value=[{"embedding": self.vector}]
            ) as embed,
            patch("anti_spoof._pad_box", return_value=None) as pad_box,
            patch("anti_spoof.verify_pad_model", return_value=self.directory / "fixture.onnx"),
        ):
            result = recognize.recognize_entry_frame(image)
            detector.detect.assert_called_once_with(image)
            pad_box.assert_called_once()
            self.assertEqual(result["username"], "alice")
            self.assertEqual(result["liveness"], 0.0)
            for count, reason in [(2, "MULTIPLE_FACES"), (0, "FACE_MISSING")]:
                detector.detect.return_value = faces * count
                self.assertEqual(recognize.recognize_entry_frame(image), {"reason": reason})
            embed.assert_called_once()
            pad_box.assert_called_once()

    def test_invalid_detector_and_template_outputs_fail_before_matching(self):
        from face_detector import DnnFaceDetector

        detector = DnnFaceDetector.__new__(DnnFaceDetector)
        detector.conf_threshold = 0.5
        detector.net = Mock()
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        for raw in [np.zeros((1, 1, 1, 6)), np.full((1, 1, 1, 7), np.nan), np.ones((1, 1, 1, 7))]:
            detector.net.forward.return_value = raw
            with self.assertRaises(ValueError):
                detector.detect(image)
        empty = self.directory / "template_empty.npy"
        empty.touch()
        with self.assertRaises(ValueError):
            store.read_template(empty)

    def test_detector_cache_tracks_requested_threshold_and_model_directory(self):
        import recognize

        with (
            patch.object(recognize, "_detector_cache", None),
            patch.object(
                recognize,
                "DnnFaceDetector",
                side_effect=lambda **kwargs: Mock(**kwargs),
            ) as build,
        ):
            first = recognize._get_detector(0.8)
            self.assertIs(first, recognize._get_detector(0.8))
            second = recognize._get_detector(0.5)
            self.assertIsNot(first, second)
            with patch.dict(os.environ, SMART_LOCK_MODELS_DIR=str(self.directory / "模型")):
                third = recognize._get_detector(0.5)
                self.assertIsNot(second, third)
                self.assertEqual(third.model_dir, str((self.directory / "模型").resolve()))
            self.assertEqual(build.call_count, 3)

    def test_device_never_downloads_missing_production_models(self):
        import face_detector

        with (
            patch.dict(os.environ, SMART_LOCK_ENV="production"),
            patch("urllib.request.urlopen") as download,
            self.assertRaisesRegex(RuntimeError, "preinstalled"),
        ):
            face_detector.DnnFaceDetector(model_dir=self.directory)
        download.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_model_install_rejects_incomplete_files_and_allows_retry(self):
        source = self.directory / "fixture"
        source.write_bytes(b"partial")
        manifest = {"model": (source.as_uri(), hashlib.sha256(b"complete").hexdigest())}
        destination = self.directory / "models"
        with self.assertRaisesRegex(ValueError, "checksum"):
            model_manifest.install_model_files(destination, manifest)
        self.assertEqual(list(destination.iterdir()), [])
        source.write_bytes(b"complete")
        with (
            patch.object(model_manifest, "MAX_MODEL_BYTES", 5),
            self.assertRaisesRegex(ValueError, "size limit"),
        ):
            model_manifest.install_model_files(destination, manifest)
        self.assertEqual(list(destination.iterdir()), [])
        model_manifest.install_model_files(destination, manifest)
        model_manifest.verify_model_files(destination, manifest)
        self.assertEqual((destination / "model").read_bytes(), b"complete")

    def test_multiple_faces_cannot_choose_one_for_authentication(self):
        import recognize

        store.install_template("alice", self.vector, self.directory)
        detector = Mock()
        detector.detect.return_value = [{}, {}]
        with (
            patch.object(recognize, "_get_detector", return_value=detector),
            patch.object(recognize, "compute_embeddings") as embeddings,
        ):
            self.assertEqual(
                recognize.recognize(np.zeros((32, 32, 3), dtype=np.uint8), str(self.directory)),
                (None, 0.0),
            )
            embeddings.assert_not_called()


if __name__ == "__main__":
    unittest.main()
