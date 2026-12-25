"""One camera owner per worker. Frames are transient and readers never reopen the camera."""

from dataclasses import dataclass
import logging
from threading import Condition, Event, Thread
import time


@dataclass(frozen=True)
class Frame:
    sequence: int
    captured_at: float
    monotonic: float
    image: object


class CameraFeed:
    def __init__(self, source, interval=0.2):
        self.source = source
        self.interval = interval
        self._frame = None
        self._sequence = 0
        self._ready = Condition()
        self._stop = Event()
        self._thread = None

    def _run(self):
        while not self._stop.is_set():
            try:
                image = self.source.capture_frame()
            except Exception:
                logging.getLogger(__name__).exception("Camera unavailable, retrying capture")
                image = None
            with self._ready:
                if self._stop.is_set():
                    return
                self._sequence += 1
                self._frame = (
                    Frame(self._sequence, time.time(), time.monotonic(), image)
                    if image is not None
                    else None
                )
                self._ready.notify_all()
            self._stop.wait(self.interval if image is not None else 1.0)

    def _fresh_frame(self):
        frame = self._frame
        return frame if frame and time.monotonic() - frame.monotonic <= 2.0 else None

    def latest(self):
        with self._ready:
            return self._fresh_frame()

    def next_after(self, sequence, timeout=3.0):
        with self._ready:

            def ready():
                frame = self._fresh_frame()
                return self._stop.is_set() or (frame is not None and frame.sequence > sequence)

            if self._ready.wait_for(ready, timeout) and not self._stop.is_set():
                return self._frame
            return None

    def cursor(self):
        with self._ready:
            return self._sequence

    def capture_frame(self):
        frame = self.latest()
        return frame.image if frame else None

    def start(self):
        if self._thread is None:
            self._thread = Thread(target=self._run, name="device-camera", daemon=True)
            self._thread.start()

    def close(self):
        with self._ready:
            self._stop.set()
            self._frame = None
            self._ready.notify_all()
        if self._thread:
            self._thread.join(timeout=self.source.capture_timeout + 1)
        self.source.close()
