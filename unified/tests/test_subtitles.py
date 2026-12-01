import tempfile
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from hand_control_x.microphone import Microphone
from hand_control_x.subtitles import Archive, Models, Profile, live_whisper_class
from hand_control_x.subtitle_display import hud


class SubtitleTest(unittest.TestCase):
    def test_fanout_discards_old_only_for_slow_subscriber(self):
        microphone = Microphone()
        slow = microphone.subscribe(1)
        fast = microphone.subscribe(2)
        status = SimpleNamespace(input_overflow=False)
        microphone._capture(b"\x01\x00", 1, None, status)
        microphone._capture(b"\x02\x00", 1, None, status)
        self.assertEqual(slow.get_nowait()[1:], (1, b"\x02\x00"))
        self.assertEqual(fast.get_nowait()[1:], (0, b"\x01\x00"))

    @unittest.skipUnless(find_spec("av"), "PyAV is an optional speech dependency")
    def test_native_stereo_input_becomes_contiguous_mono_16khz(self):
        microphone = Microphone(9)
        inbox = microphone.subscribe(4)
        capture = microphone._resampling_callback(48000, 2)
        status = SimpleNamespace(input_overflow=False)
        for _ in range(2):
            capture(bytes(12000 * 2 * 2), 12000, None, status)
        _, first, initial_pcm = inbox.get_nowait()
        _, second, pcm = inbox.get_nowait()
        self.assertEqual(second - first, len(initial_pcm) // 2)
        self.assertEqual(len(pcm), 4000 * 2)

    def test_correction_translation_offsets_export_and_hud(self):
        profile = Profile()
        profile.terms = [{
            "names": {"ru": "MediaPipe", "zh": "MediaPipe"},
            "aliases": {"ru": ["медиа пайп"], "zh": ["媒体管道"]},
        }]
        models = Models(profile)
        models.whisper = SimpleNamespace(
            detect_language=lambda _: ("ru", 0.99, [("ru", 0.99)]),
            transcribe=lambda *_args, **_kwargs: (
                [SimpleNamespace(text="медиа пайп, 120 Гц", start=0.1, end=1.2)], None
            ),
        )
        models.translate = lambda text, source, target: profile.apply_translation_terms(
            "媒体管道，120赫兹", text, source, target
        )
        messages = []
        [cue] = models.recognize(np.zeros(16000), 32000, None, "zh", messages.append)
        self.assertEqual((cue.source, cue.start_ms, cue.end_ms), ("ru", 2100, 3000))
        self.assertEqual(cue.corrected, "MediaPipe, 120 Гц")
        self.assertEqual(cue.translation, "MediaPipe，120赫兹")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "out.vtt"
            Archive(path, True).write(cue)
            self.assertIn("00:00:02.100 --> 00:00:03.000", path.read_text(encoding="utf-8"))
        image = np.zeros((240, 320, 3), dtype=np.uint8)
        self.assertTrue(hud(image, cue.translation, "").any())

    def test_live_translation_uses_local_int8_and_falls_back_when_loading_fails(self):
        profile = Profile()
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            "os.environ", {"LOCALAPPDATA": folder}
        ):
            model_path = Path(folder) / "AIR-MOUSE-X" / "nllb-600m-ct2-int8"
            model_path.mkdir(parents=True)
            for name in ("config.json", "model.bin", "shared_vocabulary.json", "tokenizer.json"):
                (model_path / name).touch()
            live = Models(profile, realtime=True)
            self.assertEqual(live.int8.directory, model_path)
            self.assertIsNone(Models(profile, realtime=True, use_pytorch=True).int8)
            live.int8.load = Mock(side_effect=RuntimeError("broken model"))
            live.translator = object()
            with patch("sys.stderr"):
                live.warm_translation()
            self.assertIsNone(live.int8)
            self.assertIsNone(live.translation_error)

    def test_live_whisper_reuses_encoding_only_for_matching_features(self):
        class Whisper:
            feature_extractor = staticmethod(lambda audio: audio)
            encode = Mock(side_effect=lambda *_: object())

            def detect_language(self, *, features):
                return self.encode(features)

        model = live_whisper_class(Whisper, max_frames=2)()
        features = np.array([[1.0, 2.0, 3.0]], dtype=np.float32)
        encoded = model.detect_language(audio=features)
        self.assertIs(model.encode(np.pad(features[:, :-1], ((0, 0), (0, 3)))), encoded)
        Whisper.encode.assert_called_once()
        encoded = model.detect_language(audio=features)
        self.assertIsNot(model.encode(features), encoded)
        np.testing.assert_array_equal(Whisper.encode.call_args.args[0], features)
        self.assertEqual(Whisper.encode.call_count, 3)
