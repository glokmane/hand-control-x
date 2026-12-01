"""Live subtitles and offline WAV transcription for AIR MOUSE X."""
import argparse
from collections import deque
from dataclasses import asdict, dataclass, replace
from functools import cached_property
from html import escape
import json
import os
from pathlib import Path
import queue
import re
import sys
import threading
import time

import numpy as np

from .microphone import RATE

LANGUAGES = {"ru": "rus_Cyrl", "en": "eng_Latn", "zh": "zho_Hans"}
FRAME = 512


@dataclass(frozen=True)
class Cue:
    id: int
    start_ms: int
    end_ms: int
    source: str
    confidence: float
    raw: str
    corrected: str
    target: str
    translation: str


class Profile:
    def __init__(self, path=None):
        data = json.loads(Path(path).read_text(encoding="utf-8-sig")) if path else {}
        self.topic = " ".join(data.get(key, "") for key in ("title", "description")).strip()
        self.terms = data.get("terms", [])

    def correct(self, text, language):
        aliases = {}
        for term in self.terms:
            canonical = term.get("names", {}).get(language)
            if not canonical:
                continue
            variants = (canonical, *term.get("aliases", {}).get(language, ()))
            aliases.update((variant.casefold(), canonical) for variant in variants if variant)
        if not aliases:
            return text
        pattern = "|".join(re.escape(key) for key in sorted(aliases, key=len, reverse=True))
        if language != "zh":
            pattern = rf"(?<!\w)(?:{pattern})(?!\w)"
        return re.sub(pattern, lambda match: aliases.get(match[0].casefold(), match[0]), text, flags=re.IGNORECASE)

    def apply_translation_terms(self, text, source_text, source, target):
        for term in self.terms:
            names = term.get("names", {})
            original, expected = names.get(source), names.get(target)
            if not original or not expected or original.casefold() not in source_text.casefold():
                continue
            candidates = [original, *term.get("aliases", {}).get(target, ())]
            for candidate in filter(None, candidates):
                pattern = re.escape(candidate)
                if target != "zh":
                    pattern = rf"(?<!\w){pattern}(?!\w)"
                text = re.sub(pattern, lambda _: expected, text, flags=re.IGNORECASE)
        return text


def live_whisper_class(base, max_frames=640):
    class LiveWhisper(base):
        language_encoding = None
        detecting = False

        def detect_language(self, audio=None, features=None, **options):
            if audio is None or features is not None or options:
                return super().detect_language(audio=audio, features=features, **options)
            # Use the same mel frames that transcribe() sends to the encoder.
            features = self.feature_extractor(audio)[..., :-1]
            self.detecting = True
            try:
                return super().detect_language(features=features)
            finally:
                self.detecting = False

        def encode(self, features):
            # Faster Whisper pads to 30 seconds. Keep the whole signal and
            # skip most of the zero padding for the short live phrases.
            if features.shape[-1] > max_frames and not np.any(features[..., max_frames:]):
                features = features[..., :max_frames]
            cached, self.language_encoding = self.language_encoding, None
            if cached is not None and np.array_equal(cached[0], features):
                return cached[1]
            encoded = super().encode(features)
            if self.detecting:
                self.language_encoding = (features.copy(), encoded)
            return encoded

    return LiveWhisper


class Models:
    def __init__(self, profile, *, realtime=False, use_pytorch=False, speech_model=None):
        self.profile = profile
        self.realtime = realtime
        self.speech_model = speech_model or ("base" if realtime else "small")
        self.allow_small_fallback = realtime and speech_model is None
        self.int8 = None
        if realtime and not use_pytorch:
            from .slide_translation import Int8Models, local_int8_directory

            if directory := local_int8_directory():
                self.int8 = Int8Models(directory, profile, workers=2)
                self.cache_version = self.int8.cache_version
        self.last_language = None
        self.context = deque(maxlen=3)
        self.next_id = 1
        self.translation_error = None
        self._translation_lock = threading.Lock()

    @cached_property
    def whisper(self):
        from faster_whisper import WhisperModel
        from huggingface_hub.errors import HfHubHTTPError

        threads = min(6, max(1, (os.cpu_count() or 2) // 2))
        settings = {"device": "cpu", "compute_type": "int8", "cpu_threads": threads}
        if not self.realtime:
            return WhisperModel(self.speech_model, **settings)
        try:
            model = live_whisper_class(WhisperModel, 640 if self.speech_model == "base" else 720)
            whisper = model(self.speech_model, **settings)
        except (OSError, HfHubHTTPError) as exc:
            if not self.allow_small_fallback:
                raise
            print(f"Whisper base unavailable, using local small: {exc}", file=sys.stderr)
            self.speech_model = "small"
            whisper = live_whisper_class(WhisperModel, 720)("small", local_files_only=True, **settings)
        warmup, _ = whisper.transcribe(np.zeros(RATE, dtype=np.float32), language="en", beam_size=1,
                                       temperature=0.0, without_timestamps=True)
        for _ in warmup:
            pass
        return whisper

    @cached_property
    def translator(self):
        import torch
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

        torch.set_num_threads(min(torch.get_num_threads(), 4))

        name = "facebook/nllb-200-distilled-600M"
        tokenizer = AutoTokenizer.from_pretrained(name, src_lang=LANGUAGES["en"])
        model = AutoModelForSeq2SeqLM.from_pretrained(name, use_safetensors=False).eval()
        # The decoder projects every token onto the full NLLB vocabulary.
        # Quantizing that projection reduces CPU latency on compatible builds.
        head = model.lm_head
        try:
            head.qconfig = torch.ao.quantization.default_dynamic_qconfig
            model.lm_head = torch.ao.nn.quantized.dynamic.Linear.from_float(head)
        except (AttributeError, RuntimeError, NotImplementedError):
            pass
        return tokenizer, model

    def warm_translation(self):
        with self._translation_lock:
            try:
                self._load_translation()
            except Exception as exc:
                self.translation_error = exc

    def _load_translation(self):
        if self.int8 is not None:
            try:
                self.int8.load()
                return
            except Exception as exc:
                print(f"CTranslate2 unavailable, using PyTorch: {exc}", file=sys.stderr)
                self.int8 = None
        _ = self.translator

    def reset_context(self):
        self.last_language = None
        self.context.clear()

    def translate(self, text, source, target):
        if source == target or source not in LANGUAGES:
            return text
        with self._translation_lock:
            if self.translation_error is not None:
                raise RuntimeError(str(self.translation_error))
            self._load_translation()
            int8 = self.int8
            if int8 is None:
                return self._translate_pytorch(text, source, target)
        return int8.translate(text, source, target)

    def _translate_pytorch(self, text, source, target):
        import torch

        tokenizer, model = self.translator
        tokenizer.src_lang = LANGUAGES[source]
        inputs = tokenizer(text, return_tensors="pt")
        token = tokenizer.convert_tokens_to_ids(LANGUAGES[target])
        with torch.inference_mode():
            limit = min(192, max(32, 4 * inputs.input_ids.shape[-1]))
            output = model.generate(**inputs, forced_bos_token_id=token, max_new_tokens=limit)
        text_translated = tokenizer.decode(output[0], skip_special_tokens=True)
        return self.profile.apply_translation_terms(text_translated, text, source, target)

    def recognize(self, audio, offset, source, target, report):
        detected = source
        confidence = 1.0
        if not detected:
            detected, confidence, _ = self.whisper.detect_language(audio)
            if self.last_language and confidence < 0.65:
                detected = self.last_language
        if detected != self.last_language:
            self.context.clear()
        terms = ", ".join(
            term.get("names", {}).get(detected, "") for term in self.profile.terms
        ).strip(", ")
        prompt = " ".join([self.profile.topic[:200], *self.context])[-600:].strip()
        live_options = {}
        if self.realtime:
            live_options = {"temperature": 0.0, "without_timestamps": self.speech_model == "base"}
        segments, _ = self.whisper.transcribe(
            audio, language=detected, task="transcribe", beam_size=3,
            initial_prompt=prompt or None, hotwords=terms[:300] or None,
            condition_on_previous_text=False, **live_options,
        )
        for segment in segments:
            raw = segment.text.strip()
            if not raw:
                continue
            corrected = self.profile.correct(" ".join(raw.split()), detected)
            self.last_language = detected
            self.context.append(corrected[-160:])
            try:
                translated = self.translate(corrected, detected, target)
                report("" if detected in LANGUAGES else f"Язык {detected} вне списка перевода")
            except Exception as exc:
                translated = corrected
                report(f"Ошибка перевода: {exc}")
            length = len(audio) / RATE
            start = min(length, max(0, segment.start))
            end = min(length, max(start, segment.end))
            yield Cue(self.next_id, round(1000 * (offset / RATE + start)),
                      round(1000 * (offset / RATE + end)), detected,
                      confidence, raw, corrected, target, translated)
            self.next_id += 1


class PhraseDetector:
    def __init__(self, *, realtime=False):
        from silero_vad import VADIterator, load_silero_vad

        self.vad = VADIterator(load_silero_vad(onnx=True), sampling_rate=RATE,
                               min_silence_duration_ms=160 if realtime else 500, speech_pad_ms=150)
        self.max_samples = (6 if realtime else 7) * RATE
        self.reset()

    def reset(self):
        self.vad.reset_states()
        self.tail = np.empty(0, dtype=np.float32)
        self.preroll = deque(maxlen=7)
        self.blocks = []
        self.start = 0
        self.speech_end = 0

    def feed(self, audio, offset):
        offset -= len(self.tail)
        audio = np.concatenate((self.tail, audio))
        end = len(audio) - len(audio) % FRAME
        self.tail = audio[end:].copy()
        for index in range(0, end, FRAME):
            block = audio[index:index + FRAME]
            self.preroll.append(block)
            event = self.vad(block) or {}
            if self.blocks:
                self.blocks.append(block)
            elif "start" in event:
                self.blocks = list(self.preroll)
                self.start = offset + index - (len(self.blocks) - 1) * FRAME
            if self.blocks and ("end" in event or len(self.blocks) * FRAME >= self.max_samples):
                capped = "end" not in event
                data = np.concatenate(self.blocks)
                start = self.start
                block_end = offset + index + FRAME
                self.speech_end = block_end
                if not capped:
                    trailing = self.vad.current_sample - event["end"] + self.vad.speech_pad_samples
                    self.speech_end = max(start, block_end - round(trailing))
                self.blocks = []
                self.preroll.clear()
                if capped:
                    self.vad.reset_states()
                yield start, data

    def finish(self):
        if self.blocks:
            return self.start, np.concatenate([*self.blocks, self.tail])
        return None


def timestamp(ms, separator):
    seconds, millis = divmod(ms, 1000)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    return f"{hours:02d}:{minute:02d}:{second:02d}{separator}{millis:03d}"


class Archive:
    def __init__(self, path, show_original=False):
        self.path = Path(path)
        self.show_original = show_original
        self.separator = {".srt": ",", ".vtt": "."}[self.path.suffix.lower()]
        self.last_end = 0
        with self.path.open("x", encoding="utf-8") as stream:
            if self.separator == ".":
                stream.write("WEBVTT\n\n")

    def write(self, cue):
        start = max(cue.start_ms, self.last_end)
        self.last_end = max(start + 1, cue.end_ms)
        times = f"{timestamp(start, self.separator)} --> {timestamp(self.last_end, self.separator)}"
        lines = cue_text(cue, self.show_original).replace("-->", "→")
        if self.separator == ".":
            lines = escape(lines, quote=False)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(f"{cue.id}\n{times}\n{lines}\n\n")


def cue_text(cue, show_original):
    if show_original and cue.corrected != cue.translation:
        return f"{cue.translation}\n{cue.corrected}"
    return cue.translation


class LiveSubtitles:
    def __init__(self, microphone, options, models=None):
        self.microphone = microphone
        self.options = options
        self.models = models
        self.settings = (options.subtitle_source, options.subtitle_target)
        self.enabled = options.subtitles
        self.generation = 0
        self.status = ""
        self.latest = None
        self.cutoff = 0.0
        self.latencies = deque(maxlen=1000)
        self.ready_for_slides = threading.Event()
        self.ready_for_slides.set()
        self._events = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._worker = None

    def change(self, *, enabled=None, source=None, target=None):
        if enabled is not None:
            self.enabled = enabled
        self.settings = (source or self.settings[0], target or self.settings[1])
        self.cutoff = time.monotonic()
        self.generation += 1
        self.latest = None
        if self.enabled and (self._worker is None or not self._worker.is_alive()):
            self.status = "Загрузка моделей субтитров…"
            self._worker = threading.Thread(target=self._run, daemon=True)
            self._worker.start()

    def stop(self):
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=1.0)
        if self.latencies:
            median, p95 = np.percentile(self.latencies, [50, 95])
            print(f"Задержка субтитров (с), реплик: {len(self.latencies)}, p50={median:.2f}, p95={p95:.2f}")

    def text(self):
        try:
            generation, cue, message, ended = self._events.get_nowait()
        except queue.Empty:
            pass
        else:
            if self.enabled and generation == self.generation:
                self.latencies.append(max(0, time.monotonic() - ended))
                duration = max(2.5, min(8.0, len(cue.translation) / 13))
                self.latest = (time.monotonic() + duration, cue, message)
        if not self.enabled:
            return "", ""
        if self.latest and time.monotonic() < self.latest[0]:
            _, cue, message = self.latest
            return cue_text(cue, self.options.subtitle_original), message
        return "", self.status or f"Субтитры · {self.settings[0]} → {self.settings[1]}"

    def _publish(self, event):
        try:
            self._events.put_nowait(event)
        except queue.Full:
            try:
                self._events.get_nowait()
            except queue.Empty:
                pass
            self._events.put_nowait(event)

    def _run(self):
        inbox = None
        try:
            models = self.models if self.models is not None else Models(
                Profile(self.options.subtitle_profile), realtime=True,
                speech_model=getattr(self.options, "subtitle_model", None),
            )
            detector = PhraseDetector(realtime=True)
            _ = models.whisper
            if self.settings[0] != self.settings[1]:
                models.warm_translation()
            archive = None
            if self.options.subtitle_export:
                archive = Archive(self.options.subtitle_export, self.options.subtitle_original)
            expected = origin = None
            generation = -1
            while not self._stop.is_set():
                if not self.enabled:
                    if inbox is not None:
                        self.microphone.unsubscribe(inbox)
                        inbox = None
                    self._stop.wait(0.1)
                    continue
                if inbox is None:
                    inbox = self.microphone.subscribe(75)
                if generation != self.generation:
                    generation = self.generation
                    detector.reset()
                    models.reset_context()
                    expected = None
                try:
                    captured, sample, pcm = inbox.get(timeout=0.2)
                except queue.Empty:
                    self.status = "" if self.microphone.status == "on" else self.microphone.status
                    continue
                if origin is None:
                    origin = sample
                self.status = ""
                if sample != expected:
                    detector.reset()
                expected = sample + len(pcm) // 2
                if captured < self.cutoff or time.monotonic() - captured > 3:
                    detector.reset()
                    continue
                source, target = self.settings
                audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
                for offset, phrase in detector.feed(audio, sample - origin):
                    if self._stop.is_set() or generation != self.generation:
                        break
                    messages = []
                    self.ready_for_slides.clear()
                    try:
                        for cue in models.recognize(phrase, offset, None if source == "auto" else source,
                                                    target, messages.append):
                            if self._stop.is_set() or generation != self.generation:
                                break
                            ended = captured - (expected - origin - detector.speech_end) / RATE
                            self._publish((generation, cue, messages[-1], ended))
                            if archive is not None:
                                if models.speech_model == "base":
                                    end_ms = round(1000 * detector.speech_end / RATE)
                                    cue = replace(cue, end_ms=max(cue.start_ms, end_ms))
                                archive.write(cue)
                    except Exception as exc:
                        self.status = f"Ошибка субтитров: {exc}"
                    finally:
                        self.ready_for_slides.set()
        except ImportError as exc:
            self.status = f"Установите зависимости через AIR MOUSE X Subtitles.bat: {exc}"
        except Exception as exc:
            self.status = f"Субтитры недоступны: {exc}"
        finally:
            if inbox is not None:
                self.microphone.unsubscribe(inbox)


def add_options(parser):
    parser.add_argument("--subtitle-source", choices=("auto", *LANGUAGES), default="auto")
    parser.add_argument("--subtitle-target", choices=LANGUAGES, default="en")
    parser.add_argument("--subtitle-model", choices=("base", "small"),
                        help="Whisper model (live default: base; WAV default: small)")
    parser.add_argument("--subtitle-profile", type=Path)
    parser.add_argument("--subtitle-original", action="store_true")
    parser.add_argument("--subtitle-export", type=Path)


def main():
    parser = argparse.ArgumentParser(description="Распознавание и перевод записи WAV")
    parser.add_argument("wav", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="Файл JSON с репликами и замерами")
    add_options(parser)
    args = parser.parse_args()
    validate_export(parser, args.subtitle_export)
    validate_paths(parser, args.wav, args.output, args.subtitle_profile, args.subtitle_export)

    from faster_whisper.audio import decode_audio

    started = time.perf_counter()
    models = Models(Profile(args.subtitle_profile), speech_model=args.subtitle_model)
    detector = PhraseDetector()
    _ = models.whisper
    if args.subtitle_source != args.subtitle_target:
        models.warm_translation()
    loading = time.perf_counter() - started
    audio = decode_audio(str(args.wav), sampling_rate=RATE)
    archive = Archive(args.subtitle_export, args.subtitle_original) if args.subtitle_export else None
    messages, results, timings = [], [], []
    phrases = list(detector.feed(audio, 0))
    if tail := detector.finish():
        phrases.append(tail)
    for offset, phrase in phrases:
        started = time.perf_counter()
        for cue in models.recognize(phrase, offset, None if args.subtitle_source == "auto" else args.subtitle_source,
                                    args.subtitle_target, messages.append):
            results.append(asdict(cue))
            if archive:
                archive.write(cue)
        timings.append(round(time.perf_counter() - started, 3))
    args.output.write_text(json.dumps({"loading_seconds": round(loading, 3), "phrase_seconds": timings,
                                      "cues": results, "messages": list(dict.fromkeys(filter(None, messages)))},
                                     ensure_ascii=False, indent=2), encoding="utf-8")


def validate_paths(parser, *paths):
    paths = [path.resolve() for path in paths if path is not None]
    if len(paths) != len(set(paths)):
        parser.error("Пути входных и выходных файлов должны различаться.")


def validate_export(parser, path):
    if path is not None and path.suffix.lower() not in (".srt", ".vtt"):
        parser.error("Для экспорта используйте .srt или .vtt.")
    if path is not None and path.exists():
        parser.error("Укажите новый путь экспорта. Файл уже существует.")


if __name__ == "__main__":
    main()
