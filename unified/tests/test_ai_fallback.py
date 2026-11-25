"""Модели без tool calling (gemma3n): запрос повторяется без инструментов."""
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hand_control_x.voice import ai_assistant as ai  # noqa: E402


class Resp:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class NoToolFallbackTests(unittest.TestCase):
    def setUp(self):
        ai.NO_TOOL_MODELS.clear()

    def test_retries_without_tools_and_remembers(self):
        bodies = []

        def fake_urlopen(req, timeout):
            body = json.loads(req.data)
            bodies.append(body)
            if "tools" in body:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {},
                    io.BytesIO(b'{"error":{"message":"model does not support tools"}}'))
            return Resp({"choices": [{"message": {"role": "assistant", "content": "четыре"}}]})

        with patch.object(ai.urllib.request, "urlopen", side_effect=fake_urlopen):
            data = ai.AIAssistant._request("http://localhost:11434/v1", "gemma3n:e4b", "ollama", [])
            answer = data["choices"][0]["message"]["content"]
            ai.AIAssistant._request("http://localhost:11434/v1", "gemma3n:e4b", "ollama", [])

        self.assertEqual(answer, "четыре")
        self.assertIn("tools", bodies[0])
        self.assertNotIn("tools", bodies[1])
        self.assertEqual(len(bodies), 3)
        self.assertNotIn("tools", bodies[2], "повторный запрос сразу идёт без инструментов")


if __name__ == "__main__":
    unittest.main()
