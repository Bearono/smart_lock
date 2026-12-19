"""Offline image benchmarks terminate even when every candidate is unreadable."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cv/code"))
from bench_recognize import _iter_frames


class BenchmarkInputTests(unittest.TestCase):
    def test_empty_invalid_and_mixed_directories(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            with self.assertRaisesRegex(RuntimeError, "没有图片"):
                list(_iter_frames("dir", directory, 3))
            (path / "blank.jpg").write_bytes(b"not an image")
            with self.assertRaisesRegex(RuntimeError, "没有可解码"):
                list(_iter_frames("dir", directory, 3))
            valid = np.zeros((4, 8, 3), dtype=np.uint8)
            (path / "valid.png").write_bytes(cv2.imencode(".png", valid)[1].tobytes())
            self.assertEqual(
                [f.shape for f in _iter_frames("dir", directory, 3)], [valid.shape] * 3
            )
