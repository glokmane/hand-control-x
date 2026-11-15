"""Кодовые фразы, очередь команд и диктовка — без микрофона и действий Windows."""
import json
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'WIN' / 'hand_control'))
import voice_browser as vb


class Recognizer:
    def __init__(self, text, confidence=1., final=True):
        self.text, self.confidence, self.final = text, confidence, final
        self.Reset = Mock()

    def AcceptWaveform(self, chunk):
        return self.final

    def Result(self):
        return json.dumps({'text': self.text, 'result': [
            {'word': w, 'conf': self.confidence} for w in self.text.split()]})

    def PartialResult(self):
        return json.dumps({'partial': self.text})


class VoiceActivationTests(unittest.TestCase):
    def setUp(self):
        self.listener = vb.VoiceListener()
        self.executor = vb.VoiceExecutor(self.listener)
        self.executor.say = Mock()
        self.actions = Mock()
        for owner, name, kwargs in (
            (vb.pyautogui, 'hotkey', {'side_effect': self.actions}),
            (vb.pyautogui, 'press', {'side_effect': self.actions}),
            (vb, 'paste', {'side_effect': self.actions}),
            (vb.webbrowser, 'open', {'side_effect': self.actions}),
            (vb, 'focus_browser', {'return_value': True}),
        ):
            p = patch.object(owner, name, **kwargs)
            p.start()
            self.addCleanup(p.stop)

    def say(self, text):
        result = self.listener.process(b'', Recognizer(text))
        if result:
            self.executor.handle(result, self.listener.generation)
        return result

    def test_starts_asleep_and_only_exact_code_phrase_wakes(self):
        for t in ('назад', 'выключи компьютер', 'напечатай привет', 'он сказал компьютер слушай',
                  'компьютер не слушай', 'компьютер слушай найди дом'):
            self.assertIsNone(self.say(t))
        self.executor.handle('назад')
        self.actions.assert_not_called()
        self.assertFalse(self.listener.commands_enabled)
        self.say('Компьютер, слушай!')
        self.say('назад')
        self.actions.assert_called_once_with('alt', 'left')
        self.say('компьютер молчи')
        self.assertFalse(self.listener.commands_enabled)
        self.say('назад')
        self.assertEqual(self.actions.call_count, 1)

    def test_sleep_cancels_dictation_confirmation_and_dpi(self):
        self.say(vb.VOICE_WAKE)
        self.executor.dictation = True
        self.executor.await_dpi_until = time.time() + 60
        dangerous_action = Mock()
        self.executor.pending_confirm = (dangerous_action, time.time() + 60)
        self.say(vb.VOICE_SLEEP)
        self.assertFalse(self.executor.dictation)
        self.assertIsNone(self.executor.pending_confirm)
        self.assertEqual(self.executor.await_dpi_until, 0.)
        self.say('ввод')
        self.say(vb.VOICE_WAKE)
        self.say('да')
        self.actions.assert_not_called()
        dangerous_action.assert_not_called()

    def test_stale_queue_cannot_replay_after_reactivation(self):
        self.say(vb.VOICE_WAKE)
        old = self.listener.generation
        self.listener.texts.put((old, 'назад'))
        self.say(vb.VOICE_SLEEP)
        self.assertTrue(self.listener.texts.empty())
        self.say(vb.VOICE_WAKE)
        self.executor.handle('назад', old)
        self.actions.assert_not_called()
        self.say('назад')
        self.actions.assert_called_once()

    def test_sleep_while_waiting_for_browser_cancels_action(self):
        self.say(vb.VOICE_WAKE)
        def deactivate():
            self.listener.set_listening(False)
            return False
        with patch.object(vb, 'focus_browser', side_effect=deactivate):
            self.say('найди дом')
        self.actions.assert_not_called()

    def test_dictation_waiting_for_focus_cannot_paste_after_sleep(self):
        self.say(vb.VOICE_WAKE)
        self.executor.dictation = True
        with patch.object(vb, 'active_title', return_value='Hand Control'), \
             patch.object(vb, 'focus_browser', side_effect=lambda: self.listener.set_listening(False)):
            self.say('привет мир')
        self.actions.assert_not_called()

    def test_partial_speech_and_tts_do_not_toggle(self):
        rec = Recognizer(vb.VOICE_WAKE, final=False)
        self.assertIsNone(self.listener.process(b'', rec))
        self.assertFalse(self.listener.commands_enabled)
        self.assertEqual(self.listener.partial, '')
        self.listener.ignore_until = time.time() + 20
        rec = Recognizer(vb.VOICE_WAKE)
        self.assertIsNone(self.listener.process(b'', rec))
        rec.Reset.assert_called_once()
        self.listener.ignore_until = 0
        self.assertIsNone(self.listener.process(b'', Recognizer(vb.VOICE_WAKE, confidence=.1)))
        self.assertFalse(self.listener.commands_enabled)

    def test_repeated_wake_does_not_toggle_off(self):
        self.say(vb.VOICE_WAKE)
        epoch = self.listener.generation
        self.say(vb.VOICE_WAKE)
        self.assertEqual(self.listener.generation, epoch)
        self.assertTrue(self.listener.commands_enabled)


if __name__ == '__main__':
    unittest.main()
