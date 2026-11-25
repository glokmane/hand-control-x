"""Кодовые фразы, очередь команд и диктовка — без микрофона и действий Windows.

Адаптировано из тестов Windows-версии под пакет hand_control_x.voice.
"""
import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hand_control_x.voice import voice_browser as vb  # noqa: E402


class Recognizer:
    def __init__(self, text, confidence=1., final=True):
        self.text, self.confidence, self.final = text, confidence, final
        self.Reset = Mock()

    def AcceptWaveform(self, chunk):
        return self.final

    def Result(self):
        return json.dumps({'text': self.text, 'result': [
            {'word': w, 'conf': self.confidence} for w in self.text.split()]})

    def FinalResult(self):
        return self.Result()

    def PartialResult(self):
        return json.dumps({'partial': self.text})


class VoiceActivationTests(unittest.TestCase):
    def setUp(self):
        self.listener = vb.VoiceListener()
        self.executor = vb.VoiceExecutor(self.listener)
        self.executor.say = Mock()
        self.actions = Mock()
        ai_off = patch.object(vb.Config, 'AI_ENABLED', False)   # ИИ тестируется отдельно
        ai_off.start()
        self.addCleanup(ai_off.stop)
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

    def test_starts_asleep_and_only_name_wakes(self):
        for t in ('назад', 'выключи компьютер', 'напечатай привет', 'он сказал годжо сатору',
                  'годжо не слушай', 'саторуэль синий'):
            self.assertIsNone(self.say(t))
        self.executor.handle('назад')
        self.actions.assert_not_called()
        self.assertFalse(self.listener.commands_enabled)
        self.say('Сатору Годжо')
        self.say('назад')
        self.actions.assert_called_once_with('alt', 'left')
        self.say('Годжо Сатору')
        self.assertFalse(self.listener.commands_enabled)
        self.say('назад')
        self.assertEqual(self.actions.call_count, 1)

    def test_wake_name_is_recognized_with_asr_errors(self):
        for name in ('сатару годжа', 'сатору гожо', 'сатору джоджо', 'саторо годжо',
                     'прибыл годжо сатору', 'привет годжо сатору'):
            listener = vb.VoiceListener()
            listener.process(b'', Recognizer(name))
            self.assertTrue(listener.commands_enabled, name)
            self.assertTrue(listener.process(b'', Recognizer('назад')))
            listener.set_listening(False)

    def test_command_in_the_same_phrase_as_wake_name(self):
        result = self.say('Сатору Годжо, назад')
        self.assertTrue(self.listener.commands_enabled)
        self.assertEqual(result, 'назад')
        self.actions.assert_called_once_with('alt', 'left')

    def test_seal_phrase_disables_and_arrived_enables(self):
        self.say('сатору годжо')
        self.assertTrue(self.listener.commands_enabled)
        self.say('годжо сатору')
        self.assertFalse(self.listener.commands_enabled)
        self.say('годжо сатору')
        self.assertFalse(self.listener.commands_enabled, 'печать не включает голос')
        self.say('прибыл годжо сатору')
        self.assertTrue(self.listener.commands_enabled)
        self.say('привет, годжо сатору')
        self.assertTrue(self.listener.commands_enabled)
        self.say('годжа сатору')
        self.assertFalse(self.listener.commands_enabled, 'печать понимает ошибки распознавания')

    def test_legacy_computer_phrase_is_gone(self):
        self.say('Компьютер, слушай!')
        self.assertFalse(self.listener.commands_enabled)

    def test_english_wake_name_works(self):
        self.assertIsNone(self.say('so fresh'))
        self.say('Satoru Gojo')
        self.assertTrue(self.listener.commands_enabled)
        self.say('Gojo Satoru')
        self.assertFalse(self.listener.commands_enabled)
        self.say('sartori go joe')
        self.assertTrue(self.listener.commands_enabled, 'Vosk режет имя на части')
        self.say('go joe sartorial')
        self.assertFalse(self.listener.commands_enabled)

    def test_english_model_wins_on_mixed_phrase(self):
        listener = vb.VoiceListener()
        listener.set_listening(True)
        text = listener.process(b'', Recognizer('сафари', confidence=.49),
                                Recognizer('so fresh', confidence=1.0))
        self.assertEqual(text, 'so fresh')

    def test_confident_english_beats_russian_garbage(self):
        listener = vb.VoiceListener()
        listener.set_listening(True)
        text = listener.process(b'', Recognizer('все ч врубай др', confidence=.99),
                                Recognizer('search for weather', confidence=.92))
        self.assertEqual(text, 'search for weather')

    def test_wake_phrase_beats_confidence_in_fusion(self):
        listener = vb.VoiceListener()
        listener.set_listening(True)
        listener.process(b'', Recognizer('кончался освоил', confidence=.79),
                         Recognizer('go joe sartorial', confidence=.73))
        self.assertFalse(listener.commands_enabled, 'печать узнана английской моделью')

    def test_manual_toggle_enables_commands_without_name(self):
        self.listener.set_listening(True)
        self.assertTrue(self.listener.commands_enabled)
        self.say('назад')
        self.actions.assert_called_once_with('alt', 'left')

    def test_state_change_notifies_ai_toggle(self):
        seen = []
        self.listener.on_change = seen.append
        self.listener.set_listening(True)
        self.listener.set_listening(True)
        self.listener.set_listening(False)
        self.assertEqual(seen, [True, False])

    def test_silence_puts_voice_back_to_sleep(self):
        self.say('Сатору Годжо')
        self.listener.last_active -= vb.Config.VOICE_IDLE_SLEEP + 1
        result = self.listener.process(b'', Recognizer('назад'))
        self.assertEqual(result, vb.VOICE_SLEEP)
        self.assertFalse(self.listener.commands_enabled)
        self.actions.assert_not_called()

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


class EnglishCommandsTest(unittest.TestCase):
    """Английские команды разбираются локально, без медленного ИИ."""

    def assertCommand(self, phrase, arg, act=None, target=None):
        cmd = vb.parse(phrase)
        self.assertIsNotNone(cmd, phrase)
        _desc, got_target, got_act, got_arg = cmd
        self.assertEqual(got_arg, arg, phrase)
        if act is not None:
            self.assertIs(got_act, act, phrase)
        if target is not None:
            self.assertEqual(got_target, target, phrase)

    def test_open_site(self):
        for phrase in ('open youtube', 'open you tube', 'launch spotify', 'go to github'):
            cmd = vb.parse(phrase)
            self.assertIsNotNone(cmd, phrase)
            self.assertIs(cmd[2], vb.act_open_site, phrase)
        self.assertEqual(vb.parse('open youtube')[3], 'youtube')

    def test_search_strips_for(self):
        self.assertCommand('search for weather in moscow', 'weather in moscow', vb.act_search)
        self.assertCommand('search youtube funny cats', 'funny cats', vb.act_youtube)
        self.assertCommand('find on page login', 'login', vb.act_find_on_page)

    def test_click_and_type(self):
        self.assertCommand('click login', 'login', vb.act_click_text)
        self.assertCommand('type hello world', 'hello world', vb.act_type)

    def test_music_and_seek(self):
        self.assertCommand('next track', ('next', None), vb.act_music)
        self.assertCommand('pause the music', ('pause', None), vb.act_music)
        self.assertCommand("what's playing", ('what', None), vb.act_music)
        self.assertCommand('forward 30 seconds', ('seek', 30), vb.act_music)
        self.assertCommand('back 20 seconds', ('seek', -20), vb.act_music)
        self.assertCommand('restart track', ('restart', None), vb.act_music)

    def test_browser_navigation(self):
        for phrase in ('go back', 'scroll down', 'new tab', 'close tab', 'zoom in',
                       'full screen', 'downloads', 'select all', 'mute'):
            self.assertIsNotNone(vb.parse(phrase), phrase)

    def test_tab_by_number(self):
        self.assertCommand('tab two', 2, vb.act_tab, 'browser')

    def test_dpi(self):
        self.assertCommand('set dpi 1200', 1200, vb.act_dpi)
        self.assertCommand('dpi 800', 800, vb.act_dpi)

    def test_wake_with_english_rest(self):
        self.assertEqual(vb.wake_command('satoru gojo open youtube'), (True, 'open youtube'))
        self.assertIsNotNone(vb.parse('open youtube'))

    def test_unknown_goes_to_ai(self):
        for phrase in ('what is the weather today', 'saturate the picture a bit'):
            self.assertIsNone(vb.parse(phrase), phrase)


if __name__ == '__main__':
    unittest.main()
