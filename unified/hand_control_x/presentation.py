"""Measure the presentation path using scripted slides and two Qt preview windows."""

import argparse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from importlib.metadata import version
import json
import math
from pathlib import Path
import platform
import re
from statistics import median
from threading import Lock
from time import perf_counter_ns

from .subtitles import Models, Profile


SLIDES = {
    "short": (
        "Gesture control",
        "Set the refresh rate to 120 Hz.",
    ),
    "dense": (
        "Deploying the gesture control system",
        "Connect the camera and choose a bright room. Keep both hands in view during calibration.",
        "Use a refresh rate of 120 Hz for pointer tracking. The presentation display can run at 60 Hz.",
        "After the test, record the launch time, the number of dropped updates, and the latency on both displays.",
    ),
}
ROUTES = (("ru", "ru"), ("ru", "zh"))


class Transition:
    """A visit to a slide has its own revision, even when slide content matches."""

    def __init__(self):
        self.revision = 0

    def begin(self):
        self.revision += 1
        return self.revision

    def publish(self, revision, render):
        if revision != self.revision:
            return False
        render()
        return True


@dataclass(frozen=True)
class SlideJob:
    revision: int
    sample: str
    blocks: tuple[str, ...]
    route: tuple[str, str]
    cache_hit: bool | None
    event_ns: int
    text_ns: int
    source: str = "en"


@dataclass(frozen=True)
class PreviewFrame:
    revision: int
    screen: int
    blocks: tuple[str, ...]
    complete: bool
    ready_ns: int


def elapsed_ms(start, end):
    return round((end - start) / 1e6, 3)


def warm_models(profile, ct2_model=None):
    started = perf_counter_ns()
    glossary = Profile(profile)
    if ct2_model is not None:
        from .slide_translation import Int8Models

        models = Int8Models(ct2_model, glossary)
    else:
        models = Models(glossary)
        _ = models.translator
    loaded = perf_counter_ns()
    for target in ("ru", "zh"):
        models.translate("Presentation ready.", "en", target)
    return models, {
        "load_ms": elapsed_ms(started, loaded),
        "first_inference_per_language_total_ms": elapsed_ms(loaded, perf_counter_ns()),
    }


class SlideCache:
    """The UI can read a prepared slide while the worker translates another block."""
    def __init__(self, model, profile):
        self.scope = (getattr(model, "cache_version", "nllb-600m-pytorch-v1"),
                      json.dumps(profile.terms, ensure_ascii=False, sort_keys=True))
        self.entries = OrderedDict()
        self.lock = Lock()

    def get(self, key):
        with self.lock:
            if key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key]
        return None

    def __setitem__(self, key, value):
        with self.lock:
            self.entries[key] = value
            if len(self.entries) > 4096:
                self.entries.popitem(last=False)

    def prepared(self, job):
        """Return one complete frame per screen if every block is cached."""
        frames = []
        with self.lock:
            for screen, target in enumerate(job.route):
                result = []
                for block in job.blocks:
                    prefix, text = split_marker(block)
                    if target != job.source:
                        key = (self.scope, job.source, target, text)
                        text = self.entries.get(key)
                        if text is None:
                            return ()
                        self.entries.move_to_end(key)
                    result.append(prefix + text)
                frames.append(PreviewFrame(job.revision, screen, tuple(result), True, perf_counter_ns()))
        return frames


def split_marker(block):
    marker = re.match(r"(?:• |[0-9]+\. )", block)
    prefix = marker[0] if marker else ""
    return prefix, block[len(prefix):]


def translate_block(models, cache, text, source, target, can_start=lambda: True):
    if source == target:
        return text, 0, 0
    key = (getattr(cache, "scope", None), source, target, text)
    cached = cache.get(key)
    if cached is not None:
        return cached, 0, 0
    if not can_start():
        return None
    started = perf_counter_ns()
    translated = models.translate(text, source, target)
    spent = perf_counter_ns() - started
    if not translated.strip():
        raise RuntimeError(f"Empty translation ({source} → {target})")
    cache[key] = translated
    return translated, 1, spent


def translate_slide(job, models, cache, emit, obsolete=lambda: False, can_start=lambda: True):
    started = perf_counter_ns()
    if job.cache_hit is False:
        cache.clear()  # A cold cache with a warm model, controlled per sample.
    translated = {target: [] for target in job.route}
    model_calls = 0
    translation_ns = 0

    for index, block in enumerate(job.blocks):
        prefix, text = split_marker(block)
        for target, blocks in translated.items():
            if obsolete():
                return None
            result = translate_block(models, cache, text, job.source, target, can_start)
            if result is None or obsolete():
                return None
            translated_text, calls, spent = result
            model_calls += calls
            translation_ns += spent
            blocks.append(prefix + translated_text)
            ready = perf_counter_ns()
            for screen, language in enumerate(job.route):
                if language == target:
                    emit(PreviewFrame(job.revision, screen, tuple(blocks),
                                      index == len(job.blocks) - 1, ready))

    return {
        "translation_start_ms": elapsed_ms(job.event_ns, started),
        "queue_ms": elapsed_ms(job.text_ns, started),
        "model_ms": elapsed_ms(0, translation_ns),
        "model_calls": model_calls,
    }


def summarize(samples):
    summary = []
    for name in SLIDES:
        for route in ROUTES:
            for cache_hit in (False, True):
                rows = [row for row in samples if (row["sample"], tuple(row["route"]), row["cache_hit"])
                        == (name, route, cache_hit)]
                metrics = {}
                for phase in ("first_block_ms", "full_slide_ms"):
                    values = sorted(row[phase] for row in rows)
                    metrics[phase] = {
                        "p50": round(median(values), 3),
                        "p95": values[math.ceil(len(values) * 0.95) - 1],
                    }
                summary.append({"sample": name, "route": route, "cache_hit": cache_hit,
                                "samples": len(rows), **metrics})
    return summary


def benchmark(runs, profile, ct2_model=None):
    from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer, Signal, Slot
    from PySide6.QtWidgets import QApplication, QLabel

    class Preview(QLabel):
        def __init__(self, painted):
            super().__init__()
            self.frame = None
            self.painted = painted
            self.resize(640, 360)
            self.setTextFormat(Qt.TextFormat.PlainText)
            self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            self.setWordWrap(True)
            self.setMargin(16)

        def clear_frame(self):
            self.frame = None
            self.clear()

        def render_frame(self, frame):
            self.frame = frame
            self.setText("\n\n".join(frame.blocks))
            self.repaint()

        def paintEvent(self, event):
            super().paintEvent(event)
            if self.frame is not None:
                self.painted(self.frame, perf_counter_ns())

    class Probe(QObject):
        ready = Signal(object)
        finished = Signal(object)

        def __init__(self):
            super().__init__()
            self.transition = Transition()
            self.ready.connect(self.render, Qt.ConnectionType.QueuedConnection)
            self.finished.connect(self.worker_finished, Qt.ConnectionType.QueuedConnection)
            self.previews = [Preview(self.painted) for _ in ROUTES[0]]
            for window in self.previews:
                window.show()

        @Slot(object)
        def render(self, frame):
            self.transition.publish(frame.revision, lambda: self.previews[frame.screen].render_frame(frame))

        def painted(self, frame, timestamp):
            if frame.revision != self.transition.revision:
                return
            stats = self.screens[frame.screen]
            mark = {"ready_ms": elapsed_ms(self.job.event_ns, frame.ready_ns),
                    "painted_ms": elapsed_ms(self.job.event_ns, timestamp)}
            stats.setdefault("first", mark)
            if frame.complete:
                stats.setdefault("full", mark)
            self.check_complete()

        @Slot(object)
        def worker_finished(self, outcome):
            self.outcome = outcome
            if isinstance(outcome, Exception):
                self.loop.quit()
            else:
                self.check_complete()
                if not self.complete:
                    self.paint_timeout.start(5000)

        def check_complete(self):
            if self.outcome is not None and all("full" in screen for screen in self.screens):
                self.complete = True
                self.loop.quit()

        def measure(self, executor, models, cache, name, route, cache_hit):
            received = perf_counter_ns()
            revision = self.transition.begin()
            blocks = SLIDES[name]
            self.job = SlideJob(revision, name, blocks, route, cache_hit, received, perf_counter_ns())
            self.screens = [{"language": language} for language in route]
            self.outcome = None
            self.complete = False
            self.loop = QEventLoop()
            self.paint_timeout = QTimer()
            self.paint_timeout.setSingleShot(True)
            self.paint_timeout.timeout.connect(self.loop.quit)
            for window in self.previews:
                window.clear_frame()

            future = executor.submit(translate_slide, self.job, models, cache, self.ready.emit)

            def finish(done):
                error = done.exception()
                self.finished.emit(error if error is not None else done.result())

            future.add_done_callback(finish)
            self.loop.exec()
            self.paint_timeout.stop()
            if isinstance(self.outcome, Exception):
                raise self.outcome
            if not self.complete:
                raise RuntimeError(f"Missing Qt paint event for revision {revision}")

            return {"revision": revision, "sample": name, "route": route, "cache_hit": cache_hit,
                    "text_ready_ms": elapsed_ms(received, self.job.text_ns), **self.outcome,
                    "first_block_ms": max(s["first"]["painted_ms"] for s in self.screens),
                    "full_slide_ms": max(s["full"]["painted_ms"] for s in self.screens),
                    "screens": self.screens}

    app = QApplication(["AIR MOUSE X presentation baseline", "-platform", "offscreen"])
    probe = Probe()
    samples = []
    cache = {}
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            models, warmup = executor.submit(warm_models, profile, ct2_model).result()
            for sample in SLIDES:
                for route in ROUTES:
                    for _ in range(runs):
                        for cache_hit in (False, True):
                            samples.append(probe.measure(executor, models, cache, sample, route, cache_hit))
    finally:
        for window in probe.previews:
            window.close()
        app.processEvents()

    return {"platform": platform.platform(), "processor": platform.processor(),
            "python": platform.python_version(), "torch": version("torch"),
            "transformers": version("transformers"), "pyside6": version("PySide6-Essentials"),
            "model": "facebook/nllb-200-distilled-600M", "source_language": "en",
            "source": "scripted text", "output": "two offscreen Qt paint events",
            "runs_per_case": runs, "warmup": warmup,
            "backend": "ctranslate2-int8" if ct2_model else "pytorch",
            "slides": SLIDES, "summary": summarize(samples), "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5, help="Repetitions per combination (default: 5)")
    parser.add_argument("--profile", type=Path, help="Existing subtitle glossary JSON")
    parser.add_argument("--ct2-model", type=Path, help="Converted CTranslate2 model directory")
    parser.add_argument("--output", required=True, type=Path, help="New JSON file for the baseline")
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    if args.output.exists():
        parser.error("--output must be a new file")
    report = benchmark(args.runs, args.profile, args.ct2_model)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(f"{len(report['samples'])} measured transitions: {args.output}")


if __name__ == "__main__":
    main()
