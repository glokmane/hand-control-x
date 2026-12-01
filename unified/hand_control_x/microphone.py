"""Shared 16 kHz PCM microphone for Vosk and subtitles."""
import queue
import sys
import threading
import time


RATE = 16000
SUBTITLE_BLOCK_MS = 32


def input_devices():
    import sounddevice as sd

    try:
        host_apis = sd.query_hostapis()
        devices = sd.query_devices()
    except sd.PortAudioError as exc:
        raise RuntimeError(f"Cannot list audio inputs: {exc}") from exc
    return {index: f"{' '.join(device['name'].split())} ({host_apis[device['hostapi']]['name']})"
            for index, device in enumerate(devices) if device["max_input_channels"]}


class Microphone(threading.Thread):
    def __init__(self, device=None, *, block_ms=250):
        super().__init__(daemon=True)
        self.device = device
        self.block_ms = block_ms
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

    def _input_format(self, sd):
        try:
            sd.check_input_settings(device=self.device, samplerate=RATE, channels=1, dtype="int16")
            return RATE, 1
        except sd.PortAudioError:
            info = sd.query_devices(self.device, kind="input")
            rate = round(info["default_samplerate"])
            try:
                sd.check_input_settings(device=self.device, samplerate=rate, channels=1, dtype="int16")
                return rate, 1
            except sd.PortAudioError:
                if info["max_input_channels"] < 2:
                    raise
                return rate, 2

    def _resampling_callback(self, rate, channels):
        from av import AudioFrame, AudioResampler

        layout = "mono" if channels == 1 else "stereo"
        resampler = AudioResampler(format="s16", layout="mono", rate=RATE)

        def capture(data, frames, timing, status):
            nonlocal resampler
            if status.input_overflow:
                resampler = AudioResampler(format="s16", layout="mono", rate=RATE)
            frame = AudioFrame(format="s16", layout=layout, samples=frames)
            frame.sample_rate = rate
            frame.planes[0].update(data)
            for block in resampler.resample(frame):
                self._capture(block.to_ndarray().tobytes(), block.samples, timing, status)
        return capture

    def run(self):
        if sys.platform != "win32":
            self._read_input()
            return
        import pythoncom

        # WASAPI opens the stream from this worker, which needs its own COM apartment.
        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        try:
            self._read_input()
        finally:
            pythoncom.CoUninitialize()

    def _read_input(self):
        while not self._stop_event.is_set():
            if not self._queues:
                self.status = "idle"
                self._wait(0.25)
                continue
            try:
                import sounddevice as sd

                rate, channels = self._input_format(sd)
                callback = self._capture if (rate, channels) == (RATE, 1) else self._resampling_callback(rate, channels)
                self._reopened = True
                started = time.monotonic()
                with sd.RawInputStream(device=self.device, samplerate=rate,
                                       blocksize=round(rate * self.block_ms / 1000),
                                       dtype="int16", channels=channels, callback=callback,
                                       latency="low" if self.block_ms == SUBTITLE_BLOCK_MS else None) as stream:
                    self.status = "on"
                    while self._queues and not self._stop_event.is_set():
                        if not stream.active or time.monotonic() - max(self._last, started) > 2:
                            raise RuntimeError("Input stream stalled")
                        self._wait(0.25)
            except Exception as exc:
                self.status = f"Микрофон недоступен: {exc}"
                self._wait(1)
