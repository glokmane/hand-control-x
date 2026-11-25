"""Shared 16 kHz PCM microphone for Vosk and subtitles."""
import queue
import threading
import time


RATE = 16000

class Microphone(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self._queues = ()
        self._sample = 0
        self._last = 0.0
        self._reopened = False
        self.status = "idle"

    def subscribe(self, size):
        inbox = queue.Queue(maxsize=size)
        with self._lock:
            self._queues += (inbox,)
        self._wake.set()
        return inbox

    def unsubscribe(self, inbox):
        with self._lock:
            self._queues = tuple(q for q in self._queues if q is not inbox)
        self._wake.set()

    def stop(self):
        self._stop_event.set()
        self._wake.set()

    def _capture(self, data, frames, timing, status):
        now = time.monotonic()
        if self._last and (self._reopened or status.input_overflow):
            self._sample += max(1, round((now - self._last) * RATE) - frames)
        self._reopened = False
        self._last = now
        packet = (now, self._sample, bytes(data))
        self._sample += frames
        for inbox in self._queues:
            try:
                inbox.put_nowait(packet)
            except queue.Full:
                try:
                    inbox.get_nowait()
                except queue.Empty:
                    pass
                inbox.put_nowait(packet)

    def _wait(self, seconds):
        self._wake.wait(seconds)
        self._wake.clear()

    def run(self):
        while not self._stop_event.is_set():
            if not self._queues:
                self.status = "idle"
                self._wait(0.25)
                continue
            try:
                import sounddevice as sd

                self._reopened = True
                started = time.monotonic()
                with sd.RawInputStream(samplerate=RATE, blocksize=4000, dtype="int16",
                                       channels=1, callback=self._capture) as stream:
                    self.status = "on"
                    while self._queues and not self._stop_event.is_set():
                        if not stream.active or time.monotonic() - max(self._last, started) > 2:
                            raise RuntimeError("Input stream stalled")
                        self._wait(0.25)
            except Exception as exc:
                self.status = f"Микрофон недоступен: {exc}"
                self._wait(1)
