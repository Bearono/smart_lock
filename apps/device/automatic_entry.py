"""Use a single short-lived challenge for a continuous appearance at the door."""

import logging
import uuid
from threading import Event, Thread


class EntryWorker:
    def __init__(self, frames, transmitter, gate, count_faces, recognize):
        self.frames = frames
        self.transmitter = transmitter
        self.gate = gate
        self.count_faces = count_faces
        self.recognize = recognize
        self.occupied = False
        self.empty_since = None
        self.stage = "waiting"
        self.occupancy_file = None
        self.enrollment_active = lambda: False
        self.stop_event = Event()
        self.thread = None

    def _occupied(self):
        if self.occupancy_file and not self.occupied:
            self.occupancy_file.touch(mode=0o600)
        self.occupied = True
        self.empty_since = None

    def observe(self, frame):
        if frame is None:
            self.empty_since = None
            self.stage = "offline"
            return
        if not self.gate.acquire(blocking=False):
            self._occupied()
            self.stage = "enrolling"
            return
        try:
            if self.enrollment_active():
                self._occupied()
                self.stage = "enrolling"
                return
            count = self.count_faces(frame.image)
            if count == 0:
                if self.empty_since is None:
                    self.empty_since = frame.monotonic
                if frame.monotonic - self.empty_since >= 1.0:
                    if self.occupied and self.occupancy_file:
                        self.occupancy_file.unlink(missing_ok=True)
                    self.occupied = False
                    self.stage = "waiting"
                return
            self.empty_since = None
            if self.occupied:
                return
            self._occupied()
            self.stage = "verifying"
            self._verify(count)
        finally:
            self.gate.release()

    def _verify(self, count):
        attempt_id = uuid.uuid4().hex
        challenge = self.transmitter.entry_challenge(attempt_id)
        # Skip the capture already in flight when the challenge arrived.
        frame = self.frames.next_after(self.frames.cursor() + 1)
        outcome = {}
        if frame is None:
            outcome["reason"] = "DEVICE_UNAVAILABLE"
        elif count > 1:
            outcome["reason"] = "MULTIPLE_FACES"
        else:
            checked = self.count_faces(frame.image)
            if checked != 1:
                outcome["reason"] = "MULTIPLE_FACES" if checked else "FACE_MISSING"
            else:
                name, similarity, liveness, revision = self.recognize(frame.image)
                outcome.update(
                    username=name, similarity=similarity, liveness=liveness, revision=revision
                )
        result = self.transmitter.entry_result(attempt_id, challenge["nonce"], outcome)
        self.stage = "authorized" if result.get("command_id") else "denied"

    def _run(self):
        sequence = 0
        while not self.stop_event.is_set():
            frame = self.frames.next_after(sequence, timeout=1)
            if frame:
                sequence = frame.sequence
            try:
                self.observe(frame)
            except Exception:
                self.empty_since = None
                self.stage = "unavailable"
                logging.getLogger(__name__).exception("Entry verification unavailable")
                self.stop_event.wait(1.0)
            self.stop_event.wait(0.15)

    def start(self, state_dir):
        state_dir.mkdir(parents=True, exist_ok=True)
        self.occupancy_file = state_dir / "entry-occupied"
        self.occupied = self.occupancy_file.exists()
        self.thread = Thread(target=self._run, name="device-entry", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
