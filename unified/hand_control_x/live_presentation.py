"""Capture a running presentation or an explicit screen region on Windows."""
import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import signal
from pathlib import Path
import sys
from threading import Event
from time import monotonic, perf_counter_ns
from types import SimpleNamespace

from .microphone import Microphone, SUBTITLE_BLOCK_MS, input_devices
from .presentation import (SlideCache, SlideJob, Transition, elapsed_ms, split_marker,
                           translate_block, translate_slide)
from .slide_capture import PowerPointSource, ScreenSource, SlideText, Tesseract
from .subtitles import LANGUAGES, LiveSubtitles, Models, Profile


class Latest:
    """One in-flight item and at most one replacement waiting for it."""
    def __init__(self, worker):
        self.worker = worker
        self.pending = self.active = None

    def replace(self, revision, action):
        self.pending = revision, action
        self.start()

    def start(self):
        if self.active is None and self.pending is not None:
            revision, action = self.pending
            self.pending = None
            self.active = revision, self.worker.submit(action)

    def poll(self, current, done, failed):
        if self.active is not None:
            revision, future = self.active
            if future.done():
                self.active = None
                if revision == current:
                    error = future.exception()
                    if error is None:
                        done(revision, future.result())
                    else:
                        failed(error)
        self.start()


def live(args, latency=None):
    from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal, Slot

    speech = None
    if args.capture_only:
        app = QCoreApplication([])
    else:
        from PySide6.QtWidgets import QApplication

        from .presentation_display import PresentationDisplay

        models = Models(Profile(args.profile), realtime=True,
                        use_pytorch=getattr(args, "translation_backend", "auto") == "pytorch",
                        speech_model=getattr(args, "speech_model", None))
        cache = SlideCache(models, models.profile)
        speech_display = None
        if args.speech:
            device_name = "Микрофон Windows по умолчанию"
            if args.microphone is not None:
                device_name = input_devices().get(args.microphone)
                if device_name is None:
                    raise RuntimeError(f"Audio input {args.microphone} unavailable. Use --list-microphones.")
            microphone = Microphone(args.microphone, block_ms=SUBTITLE_BLOCK_MS)
            options = SimpleNamespace(subtitles=False, subtitle_source=args.speech_source,
                                      subtitle_target=args.speech_target, subtitle_original=args.speech_original,
                                      subtitle_profile=args.profile, subtitle_export=None)
            speech = LiveSubtitles(microphone, options, models=models)
            speech_display = device_name, args.speech_target
        app = QApplication([])
        display = PresentationDisplay(app, args.targets, args.screens,
                                      painted=latency.painted if latency else None,
                                      preview_overlay=args.preview_overlay, speech=speech_display)
        if speech is not None:
            speech_timer = QTimer()
            speech_timer.setTimerType(Qt.TimerType.PreciseTimer)
            speech_timer.timeout.connect(lambda: display.speech.render(*speech.text()))

            def disable_speech():
                speech_timer.stop()
                speech.change(enabled=False)
                microphone.stop()

            display.speech.closed.connect(disable_speech)
            display.preview.closed.connect(app.quit)

    transition = Transition()
    cancel = Event()
    started = 0
    exit_code = 0
    source = PowerPointSource() if args.powerpoint else ScreenSource(args.region, args.hwnd)
    ocr = None
    prefetch = deque()
    prefetch_after = 0.0

    class Frames(QObject):
        ready = Signal(object)

        @Slot(object)
        def render(self, frame):
            accepted = transition.publish(frame.revision, lambda: display.render(frame))
            if latency and not accepted:
                latency.rejected_frames += 1

    frames = Frames()
    frames.ready.connect(frames.render, Qt.ConnectionType.QueuedConnection)

    def failure(exc):
        nonlocal exit_code
        exit_code = 1
        print(str(exc), file=sys.stderr, flush=True)
        app.quit()

    def invalidate():
        nonlocal cancel, started
        cancel.set()
        cancel = Event()
        started = perf_counter_ns()
        ocr_jobs.pending = translations.pending = None
        prefetch.clear()
        revision = transition.begin()
        if not args.capture_only:
            display.clear()
        if latency:
            latency.begin(revision, started)
        return revision

    def extracted(revision, blocks):
        text_ready = perf_counter_ns()
        payload = {"event": "captured", "revision": revision, "source": args.source, "blocks": blocks,
                   "capture_ms": elapsed_ms(started, text_ready)}
        if latency:
            latency.row.update(capture_ms=payload["capture_ms"], blocks=len(blocks))
        try:
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        except UnicodeEncodeError:
            print(json.dumps(payload), flush=True)
        if not args.capture_only and blocks:
            job = SlideJob(revision, "live", blocks, args.targets, None, started,
                           text_ready, source=args.source)
            prepared = cache.prepared(job)
            if latency:
                latency.row["cache"] = "hit" if prepared else "miss"
            if prepared:
                for frame in prepared:
                    frames.render(frame)
                report_translation(revision, {"model_calls": 0, "model_ms": 0, "cache_hit": True})
                return
            operation = cancel

            def wait_for_speech():
                if speech is not None:
                    while not operation.is_set() and not speech.ready_for_slides.wait(0.016):
                        pass
                return not operation.is_set()

            translations.replace(revision, lambda: translate_slide(
                job, models, cache, frames.ready.emit, obsolete=operation.is_set, can_start=wait_for_speech
            ))

    def recognize(image):
        nonlocal ocr
        if ocr is None:
            ocr = Tesseract(args.source, args.tesseract, args.tessdata)
        return ocr.recognize(image)

    def captured(revision, content: SlideText):
        nonlocal started
        if content.observed_ns is not None:
            started = content.observed_ns
        if latency:
            path = "ocr" if content.image is not None else "direct" if content.blocks else "idle"
            latency.row.update(path=path, started_ns=started)
        if content.image is not None:
            ocr_jobs.replace(revision, lambda: recognize(content.image))
        else:
            extracted(revision, content.blocks)

    targets = tuple(target for target in dict.fromkeys(args.targets) if target != args.source)

    def report_translation(revision, stats):
        if stats is not None:
            if latency:
                latency.row["translation"] = stats
            print(json.dumps({"event": "translated", "revision": revision, **stats}), flush=True)

    def prepare_neighbor():
        nonlocal prefetch_after
        if (args.capture_only or not targets or not isinstance(source, PowerPointSource)
                or translations.active is not None or translations.pending is not None
                or (speech is not None and not speech.ready_for_slides.is_set())
                or ocr_jobs.active is not None or monotonic() < prefetch_after):
            return
        if not prefetch:
            prefetch.extend((split_marker(block)[1], target)
                            for block in source.prefetch_blocks() for target in targets)
        if prefetch:
            text, target = prefetch.popleft()
            def prepare_block():
                translate_block(models, cache, text, args.source, target)

            translations.replace(transition.revision, prepare_block)
        else:
            prefetch_after = monotonic() + 0.15

    def tick():
        try:
            source.poll(invalidate, captured)
            ocr_jobs.poll(transition.revision, extracted, failure)
            translations.poll(transition.revision, report_translation, failure)
            prepare_neighbor()
        except Exception as exc:
            failure(exc)

    try:
        with ThreadPoolExecutor(max_workers=1) as ocr_worker, ThreadPoolExecutor(max_workers=1) as translation_worker:
            ocr_jobs = Latest(ocr_worker)
            translations = Latest(translation_worker)
            if not args.capture_only and targets:
                translations.replace(transition.revision, models.warm_translation)
            timer = QTimer()
            timer.timeout.connect(tick)
            timer.start(25)
            old_handler = signal.signal(signal.SIGINT, lambda *_: app.quit())
            try:
                if speech is not None:
                    microphone.start()
                    speech.change(enabled=True)
                    speech_timer.start(16)
                app.exec()
            finally:
                signal.signal(signal.SIGINT, old_handler)
                timer.stop()
                cancel.set()
                if speech is not None:
                    disable_speech()
                    speech.stop()
                    if microphone.ident is not None:
                        microphone.join(timeout=1)
                if latency:
                    latency.finish("stop")
                    latency.write({"event": "session_end", "rejected_stale_frames": latency.rejected_frames,
                                   "stale_paints": latency.stale_paints})
    finally:
        if isinstance(source, PowerPointSource):
            source.close()
    return exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    capture = parser.add_mutually_exclusive_group(required=True)
    capture.add_argument("--powerpoint", action="store_true", help="Attach to an open PowerPoint slide show")
    capture.add_argument("--region", nargs=4, type=int, metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"))
    capture.add_argument("--hwnd", type=lambda value: int(value, 0), help="Window handle, decimal or 0x hex")
    capture.add_argument("--list-screens", action="store_true", help="List monitors and their projection IDs")
    capture.add_argument("--list-microphones", action="store_true", help="List input devices and their numeric IDs")
    parser.add_argument("--capture-only", action="store_true", help="Write captured text as JSON Lines")
    parser.add_argument("--source", choices=LANGUAGES, default="en")
    parser.add_argument("--targets", nargs=2, choices=LANGUAGES, default=("ru", "zh"))
    parser.add_argument("--screens", nargs=2, metavar=("FIRST_ID", "SECOND_ID"),
                        help="Project --targets in order on two extended monitors from --list-screens")
    parser.add_argument("--preview-overlay", nargs=4, type=int, metavar=("X", "Y", "WIDTH", "HEIGHT"),
                        help="Pin the preview at the given Qt logical coordinates without taking focus")
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--tesseract", type=Path)
    parser.add_argument("--tessdata", type=Path)
    parser.add_argument("--latency-log", type=Path, help="Write per-slide Qt paint timings to a new JSONL file")
    parser.add_argument("--translation-backend", choices=("auto", "pytorch"), default="auto",
                        help="Use local CTranslate2 INT8 weights if available, or force PyTorch")
    parser.add_argument("--speech", action="store_true", help="Open a separate live microphone translation window")
    parser.add_argument("--microphone", type=int, metavar="ID", help="Input from --list-microphones (Windows default if omitted)")
    parser.add_argument("--speech-source", choices=("auto", *LANGUAGES), default="auto")
    parser.add_argument("--speech-model", choices=("base", "small"), help="Faster Whisper model (default: base)")
    parser.add_argument("--speech-target", choices=LANGUAGES, default="zh",
                        help="Speech translation language (default: zh)")
    parser.add_argument("--speech-original", action="store_true", help="Show the original under the speech translation")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Live presentation capture requires Windows")
    if args.region and (args.region[0] >= args.region[2] or args.region[1] >= args.region[3]):
        parser.error("--region requires LEFT < RIGHT and TOP < BOTTOM")
    listing = args.list_screens or args.list_microphones
    if args.screens and (args.capture_only or listing):
        parser.error("--screens requires live translation")
    if args.latency_log and (args.capture_only or listing):
        parser.error("--latency-log requires live translation")
    if args.screens and args.screens[0] == args.screens[1]:
        parser.error("--screens requires two distinct monitor IDs")
    if args.preview_overlay and (args.screens or args.capture_only or listing):
        parser.error("--preview-overlay requires preview mode")
    if args.preview_overlay and min(args.preview_overlay[2:]) <= 0:
        parser.error("--preview-overlay requires positive WIDTH and HEIGHT")
    if args.speech and (args.screens or args.capture_only or listing):
        parser.error("--speech requires preview mode with one presentation window")
    if args.microphone is not None and (not args.speech or args.microphone < 0):
        parser.error("--microphone requires --speech and a nonnegative input ID")
    if args.speech and args.preview_overlay and args.preview_overlay[2] <= 16:
        parser.error("--preview-overlay is too narrow for two windows")
    try:
        if args.list_microphones:
            for index, name in input_devices().items():
                try:
                    print(f"{index:>3}  {name}")
                except UnicodeEncodeError:
                    print(f"{index:>3}  {ascii(name)}")
            return 0
        if args.list_screens:
            from .presentation_display import list_screens

            return list_screens()
        with args.latency_log.open("x", encoding="utf-8") if args.latency_log else nullcontext() as stream:
            if stream is None:
                return live(args)
            from .presentation_latency import LatencyLog

            return live(args, LatencyLog(stream, args.source, args.targets, args.screens or "preview"))
    except (RuntimeError, ImportError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
