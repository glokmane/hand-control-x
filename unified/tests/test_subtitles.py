import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np

from hand_control_x.microphone import Microphone
from hand_control_x.subtitles import Archive, Models, Profile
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
