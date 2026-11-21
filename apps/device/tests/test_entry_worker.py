"""Occupancy and acquisition checks independent of a CSI camera or models."""

from pathlib import Path
import sys
import unittest
from tempfile import TemporaryDirectory
from threading import Lock
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from automatic_entry import EntryWorker
from live_camera import Frame


class EntryWorkerTests(unittest.TestCase):
    def setUp(self):
        self.frames, self.transmitter, self.recognize = Mock(), Mock(), Mock()
        self.transmitter.entry_challenge.return_value = {"nonce": "fixture"}
        self.transmitter.entry_result.return_value = {"command_id": "fixture"}
        self.frames.cursor.return_value = 10
        self.frames.next_after.return_value = Frame(12, 2.0, 2.0, 1)
        self.recognize.return_value = "resident", 0.99, 0.9, "template-revision"
        self.gate = Lock()
        self.worker = EntryWorker(
            self.frames, self.transmitter, self.gate, lambda frame: frame, self.recognize
        )

    def observe(self, faces, now):
        self.worker.observe(Frame(int(now * 10), now, now, faces))

    def test_one_challenge_per_appearance_and_evidence_captured_after_challenge(self):
        self.observe(1, 1)
        self.observe(1, 8)
        self.observe(0, 9)
        self.observe(1, 9.2)
        self.assertEqual(self.transmitter.entry_result.call_count, 1)
        self.frames.next_after.assert_called_once_with(11)
        self.observe(0, 10)
        self.observe(0, 11)
        self.observe(1, 12)
        self.assertEqual(self.transmitter.entry_result.call_count, 2)

    def test_registration_suspends_admission_and_camera_loss_does_not_rearm(self):
        with self.gate:
            self.observe(1, 1)
        self.worker.observe(None)
        self.observe(1, 3)
        self.transmitter.entry_challenge.assert_not_called()
        self.observe(0, 4)
        self.observe(0, 5)
        self.observe(2, 6)
        self.recognize.assert_not_called()
        self.assertEqual(
            self.transmitter.entry_result.call_args.args[-1], {"reason": "MULTIPLE_FACES"}
        )

    def test_worker_restart_during_same_appearance_requires_an_observed_departure(self):
        with TemporaryDirectory() as folder:
            state_dir = Path(folder)
            with patch.object(self.worker, "_run"):
                self.worker.start(state_dir)
            self.observe(1, 1)
            self.worker.stop()
            worker = EntryWorker(self.frames, self.transmitter, self.gate, int, self.recognize)
            with patch.object(worker, "_run"):
                worker.start(state_dir)
            self.worker = worker
            self.worker.observe(None)
            self.observe(1, 4)
            self.assertEqual(self.transmitter.entry_result.call_count, 1)
            self.observe(0, 5)
            self.observe(0, 6)
            self.observe(1, 7)
            self.assertEqual(self.transmitter.entry_result.call_count, 2)
            self.worker.stop()
