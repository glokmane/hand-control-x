"""ИИ-ассистент: безопасные пути, провайдеры, вызов инструментов, голосовая передача фраз."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hand_control_x.voice import ai_assistant as aa
import hand_control_x.voice.voice_browser as vb


def local_settings(**extra):
    settings = {"enabled": True, "provider": "local",
                "cloud": {"model": "m", "api_key_env": "TEST_AI_KEY", "base_url": "https://cloud/v1"},
                "local": {"model": "lm", "base_url": "http://localhost:11434/v1", "api_key": "ollama"},
                "max_steps": 8, "speak_responses": False}
    settings.update(extra)
    return settings


class PathTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        # Временная папка Windows лежит внутри AppData, поэтому appdata снимаем с блок-листа
        blocked = patch.object(aa.AIAssistant, "BLOCKED_PARTS",
                               {"windows", "program files", "$recycle.bin"})
        blocked.start()
        self.addCleanup(blocked.stop)
        env = {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        home = patch.object(Path, "home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)

    def test_relative_names_go_to_desktop(self):
        self.assertEqual(aa.AIAssistant._safe_path("заметки"), self.home / "Desktop" / "заметки")

    def test_tilde_and_absolute_paths_inside_home(self):
        documents = self.home / "Documents"
        documents.mkdir()
        self.assertEqual(aa.AIAssistant._safe_path("~/Documents/отчёт"), documents / "отчёт")
        self.assertEqual(aa.AIAssistant._safe_path(str(documents)), documents)

    def test_blocked_and_foreign_paths_are_rejected(self):
        for raw in ("C:/Windows/system32", "C:/Program Files/Ollama", ""):
            with self.assertRaises(ValueError, msg=str(raw)):
                aa.AIAssistant._safe_path(str(raw))
        with self.assertRaises(ValueError):
            aa.AIAssistant._safe_path("~/../outside_home")
        with patch.object(aa.AIAssistant, "BLOCKED_PARTS", {"appdata"}):
            with self.assertRaises(ValueError):
                aa.AIAssistant._safe_path(str(self.home / "AppData" / "x"))


class ProviderTests(unittest.TestCase):
    def assistant(self, settings):
        with patch.object(aa, "_load_settings", return_value=settings):
            return aa.AIAssistant()

    def test_auto_uses_cloud_key_then_falls_back_to_local(self):
        settings = local_settings(provider="auto")
        with patch.dict(os.environ, {"TEST_AI_KEY": "sk-1"}):
            self.assertEqual([c[0] for c in self.assistant(settings)._provider_configs()],
                             ["cloud", "local"])
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual([c[0] for c in self.assistant(settings)._provider_configs()],
                             ["local"])

    def test_cloud_without_key_is_an_error(self):
        assistant = self.assistant(local_settings(provider="cloud"))
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(RuntimeError):
            assistant._provider_configs()


class ToolTests(unittest.TestCase):
    def test_tool_loop_creates_file_and_returns_answer(self):
        home = Path(tempfile.mkdtemp())
        calls = [
            {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [{
                "id": "c1", "type": "function",
                "function": {"name": "create_text_file",
                             "arguments": json.dumps({"path": "заметка", "content": "привет"})}}]}}]},
            {"choices": [{"message": {"role": "assistant", "content": "Заметка создана."}}]},
        ]
        with patch.object(aa, "_load_settings", return_value=local_settings()), \
             patch.object(aa.AIAssistant, "BLOCKED_PARTS", {"windows", "program files"}), \
             patch.object(Path, "home", return_value=home), \
             patch.object(aa.AIAssistant, "_request", side_effect=calls) as request:
            assistant = aa.AIAssistant()
            answer = assistant.ask("создай заметку")
        self.assertEqual(answer, "Заметка создана.")
        self.assertEqual(request.call_count, 2)
        self.assertEqual((home / "Desktop" / "заметка.txt").read_text(encoding="utf-8"), "привет")
        self.assertEqual(len(assistant.history), 2)

    def test_tool_errors_are_reported_to_model_and_unknown_tools_blocked(self):
        with patch.object(aa, "_load_settings", return_value=local_settings()):
            assistant = aa.AIAssistant()
        with self.assertRaises(ValueError):
            assistant._run_tool("run_shell", {"cmd": "dir"})
        with self.assertRaises(ValueError):
            assistant._run_tool("set_volume", {"percent": 150})


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.listener = vb.VoiceListener()
        self.listener.set_listening(True)
        self.executor = vb.VoiceExecutor(self.listener)
        self.executor.say = Mock()

    def wait_answer(self, text, timeout=3.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if any(call.args and call.args[0] == text for call in self.executor.say.call_args_list):
                return True
            time.sleep(0.01)
        return False

    def test_unknown_phrase_runs_ai_and_releases_lock(self):
        fake = Mock()
        fake.ask.return_value = "Ответ ассистента"
        with patch.object(vb.Config, "AI_ENABLED", True), \
             patch.object(aa, "AIAssistant", return_value=fake), \
             patch.object(aa, "_load_settings", return_value={"speak_responses": False}):
            self.executor.handle("расскажи анекдот про кота")
            self.assertTrue(self.wait_answer("Ответ ассистента"))
            deadline = time.time() + 2.0
            while self.executor.ai_busy.locked() and time.time() < deadline:
                time.sleep(0.01)
            self.assertFalse(self.executor.ai_busy.locked())
            self.executor.handle("а теперь про собаку")
            self.assertEqual(fake.ask.call_count, 2)
        fake.ask.assert_any_call("расскажи анекдот про кота")

    def test_ai_errors_are_shown_and_ai_off_keeps_old_reply(self):
        fake = Mock()
        fake.ask.side_effect = RuntimeError("нет связи")
        with patch.object(vb.Config, "AI_ENABLED", True), \
             patch.object(aa, "AIAssistant", return_value=fake), \
             patch.object(aa, "_load_settings", return_value={"speak_responses": False}):
            self.executor.handle("расскажи анекдот про кота")
            self.assertTrue(self.wait_answer("AI: нет связи"))
        with patch.object(vb.Config, "AI_ENABLED", False):
            self.executor.handle("расскажи анекдот про кота")
            self.assertIn("не команда", self.executor.say.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
