# Copyright (c) 2026 Hand Control X authors. All rights reserved.
"""ИИ-ассистент (из Windows-версии): голосовые фразы, которые не понял локальный парсер.

Облако: OpenAI-совместимый Chat Completions API.
Локально: Ollama (OpenAI-совместимый адрес /v1).
Дополнительные пакеты не нужны — только стандартная библиотека.

Инструменты — жёсткий allowlist; произвольный Python/shell модель запускать не может.
"""
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import quote_plus, urlparse

SETTINGS_FILE = Path(__file__).with_name("ai_settings.json")
MAX_STEPS = 6
TIMEOUT = 120        # локальные модели на слабом железе обрабатывают запрос с инструментами до ~1 минуты
NO_TOOL_MODELS = set()   # (base_url, model), которым Ollama не даёт tools - повторяем без инструментов


def _load_settings():
    defaults = {
        "enabled": True,
        "provider": "auto",
        "cloud": {"model": "deepseek-chat", "api_key": "", "api_key_env": "DEEPSEEK_API_KEY",
                  "base_url": "https://api.deepseek.com/v1"},
        "local": {"model": "qwen3:8b", "base_url": "http://localhost:11434/v1",
                  "api_key": "ollama"},
        "max_steps": 8, "speak_responses": True
    }
    try:
        user = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        for key, value in user.items():
            if isinstance(value, dict) and isinstance(defaults.get(key), dict):
                defaults[key].update(value)
            else:
                defaults[key] = value
    except (OSError, ValueError):
        pass
    return defaults


def _is_win():
    return sys.platform.startswith("win")


def _open_path(path):
    if _is_win():
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


TOOLS = [
    {"type": "function", "function": {"name": "launch_app",
     "description": "Запустить приложение Windows по его названию, например Блокнот, калькулятор, Telegram или VS Code.",
     "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                    "required": ["name"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "set_volume",
     "description": "Установить системную громкость Windows от 0 до 100 процентов.",
     "parameters": {"type": "object", "properties": {"percent": {"type": "integer", "minimum": 0, "maximum": 100}},
                    "required": ["percent"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "set_brightness",
     "description": "Установить яркость встроенного экрана ноутбука от 0 до 100 процентов.",
     "parameters": {"type": "object", "properties": {"percent": {"type": "integer", "minimum": 0, "maximum": 100}},
                    "required": ["percent"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "browser_search",
     "description": "Открыть поиск Google в браузере по запросу.",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                    "required": ["query"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "open_website",
     "description": "Открыть сайт в браузере. Передавай обычный домен или URL.",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}},
                    "required": ["url"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "type_text",
     "description": "Напечатать переданный пользователем текст в активном окне. Не использовать для паролей и секретов.",
     "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                    "required": ["text"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "active_window",
     "description": "Узнать заголовок активного окна Windows.",
     "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {"name": "media_control",
     "description": "Управлять Яндекс Музыкой: play, pause, next, prev, what, restart.",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["play", "pause", "next", "prev", "what", "restart"]}},
         "required": ["action"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "create_folder",
     "description": "Создать папку. Путь можно дать как ~/Desktop/имя, ~/Documents/имя или просто имя (создастся на рабочем столе). Промежуточные папки создаются автоматически. Можно создавать несколько папок за несколько вызовов.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "open_folder",
     "description": "Открыть папку в проводнике по пути (~/Desktop, ~/Documents и т.п.).",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "list_folder",
     "description": "Показать содержимое папки: до 50 файлов и папок с пометкой [папка].",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"], "additionalProperties": False}}},
    {"type": "function", "function": {"name": "create_text_file",
     "description": "Создать текстовый файл с содержимым, например заметку или скрипт. Кодировка UTF-8.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "content": {"type": "string"}},
         "required": ["path"], "additionalProperties": False}}},
]


class AIAssistant:
    def __init__(self, feedback=None, speak=None):
        self.settings = _load_settings()
        self.feedback = feedback or (lambda message, ok=True: print(message))
        self.speak = speak
        self.history = []
        self.lock = threading.Lock()

    BLOCKED_PARTS = {"windows", "program files", "program files (x86)",
                     "$recycle.bin", "appdata", "system volume information"}

    @classmethod
    def _safe_path(cls, raw):
        """Путь только внутри профиля пользователя. Относительное имя -> рабочий стол."""
        if not raw or len(raw) > 300:
            raise ValueError("Пустой или слишком длинный путь")
        p = Path(os.path.expanduser(str(raw).strip().strip('"').strip("'")))
        if not p.is_absolute():
            p = Path.home() / "Desktop" / p
        p = p.resolve()
        home = Path.home().resolve()
        if home not in p.parents and p != home:
            raise ValueError("Разрешены только папки внутри профиля пользователя")
        if {part.lower() for part in p.parts} & cls.BLOCKED_PARTS:
            raise ValueError("Эта системная папка недоступна")
        return p

    def _provider_configs(self):
        mode = self.settings.get("provider", "auto").lower()
        cloud = self.settings["cloud"]
        local = self.settings["local"]
        choices = []
        if mode in ("auto", "cloud"):
            key = (cloud.get("api_key")
                   or os.environ.get(cloud.get("api_key_env", "OPENAI_API_KEY"), ""))
            if key:
                choices.append(("cloud", cloud.get("base_url", "https://api.deepseek.com/v1"),
                                cloud.get("model", "deepseek-chat"), key))
            elif mode == "cloud":
                raise RuntimeError("Не задан API-ключ: cloud.api_key в ai_settings.json "
                                   "или переменная окружения " +
                                   cloud.get("api_key_env", "DEEPSEEK_API_KEY"))
        if mode in ("auto", "local"):
            choices.append(("local", local.get("base_url", "http://localhost:11434/v1"),
                            local.get("model", "qwen3:8b"), local.get("api_key", "ollama")))
        if mode not in ("auto", "cloud", "local"):
            raise RuntimeError("provider должен быть auto, cloud или local")
        return choices

    @staticmethod
    def _request(base_url, model, api_key, messages):
        url = base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + api_key}
        key = (base_url, model)

        def send(payload):
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                         headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))

        payload = {"model": model, "messages": messages, "temperature": 0.2}
        if key not in NO_TOOL_MODELS:  # модели без tool calling (например gemma3n) - только диалог
            payload.update({"tools": TOOLS, "tool_choice": "auto"})
        try:
            try:
                return send(payload)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:1000]
                if exc.code == 400 and "does not support tools" in detail.lower():
                    NO_TOOL_MODELS.add(key)
                    payload.pop("tools", None)
                    payload.pop("tool_choice", None)
                    return send(payload)
                raise RuntimeError(f"LLM HTTP {exc.code}: {detail}") from exc
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"LLM HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise RuntimeError(f"Не удалось связаться с LLM: {exc}") from exc

    def _run_tool(self, name, args):
        # Все инструменты — allowlist. Произвольный Python или shell от модели не запускается.
        if name == "launch_app":
            app = str(args["name"]).strip()[:100]
            if not app:
                raise ValueError("Не указано приложение")
            if not _is_win():
                raise ValueError("Запуск приложений доступен только в Windows")
            from . import voice_windows
            result = voice_windows.act_launch(app, None)
            return str(result or f"Запускаю {app}")
        if name == "set_volume":
            value = int(args["percent"])
            if not 0 <= value <= 100:
                raise ValueError("Громкость должна быть от 0 до 100")
            if not _is_win():
                raise ValueError("Управление громкостью доступно только в Windows")
            from . import voice_windows
            voice_windows.set_volume(value)
            return f"Громкость установлена на {value}%"
        if name == "set_brightness":
            value = int(args["percent"])
            if not 0 <= value <= 100:
                raise ValueError("Яркость должна быть от 0 до 100")
            if not _is_win():
                raise ValueError("Управление яркостью доступно только в Windows")
            from . import voice_windows
            current = voice_windows.get_brightness()
            if current is None:
                return "Яркость доступна только на встроенном экране ноутбука"
            voice_windows.set_brightness(value)
            return f"Яркость установлена на {value}%"
        if name == "browser_search":
            query = str(args["query"]).strip()[:500]
            if not query:
                raise ValueError("Пустой поисковый запрос")
            webbrowser.open("https://www.google.com/search?q=" + quote_plus(query))
            return f"Открыл поиск: {query}"
        if name == "open_website":
            raw = str(args["url"]).strip()[:500]
            candidate = raw if "://" in raw else "https://" + raw
            parsed = urlparse(candidate)
            if parsed.scheme not in ("http", "https") or not parsed.netloc or " " in candidate:
                raise ValueError("Разрешены только корректные HTTP/HTTPS адреса")
            webbrowser.open(candidate)
            return f"Открыл сайт {candidate}"
        if name == "type_text":
            value = str(args["text"])[:3000]
            import pyperclip
            import pyautogui
            pyperclip.copy(value)
            pyautogui.hotkey("ctrl", "v")
            return f"Вставил текст ({len(value)} символов)"
        if name == "active_window":
            if not _is_win():
                raise ValueError("Заголовок окна доступен только в Windows")
            import pygetwindow
            window = pygetwindow.getActiveWindow()
            return "Активное окно: " + (window.title if window else "не определено")
        if name == "media_control":
            action = str(args["action"])
            if not _is_win():
                raise ValueError("Управление Яндекс Музыкой доступно только в Windows")
            from .yandex_music import YandexMusic
            ok, message = YandexMusic().command(action)
            if not ok:
                raise RuntimeError(message)
            return message
        if name in ("create_folder", "open_folder", "list_folder", "create_text_file"):
            path = self._safe_path(args.get("path"))
            if name == "create_folder":
                path.mkdir(parents=True, exist_ok=True)
                return f"Папка создана: {path}"
            if name == "open_folder":
                if not path.is_dir():
                    raise ValueError(f"Папки нет: {path}")
                _open_path(path)
                return f"Открываю папку: {path}"
            if name == "list_folder":
                if not path.is_dir():
                    raise ValueError(f"Папки нет: {path}")
                items = sorted(path.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
                if not items:
                    return f"Папка пуста: {path}"
                lines = [f"[папка] {x.name}" if x.is_dir() else x.name for x in items[:50]]
                more = f"\n... и ещё {len(items) - 50}" if len(items) > 50 else ""
                return f"{path}:\n" + "\n".join(lines) + more
            content = str(args.get("content") or "")[:20000]
            if path.suffix.lower() not in (".txt", ".md", ".csv", ".json", ".py", ".log"):
                path = path.with_suffix(".txt")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            return f"Файл создан: {path} ({len(content)} символов)"
        raise ValueError(f"Инструмент не разрешён: {name}")

    def ask(self, user_text):
        if not self.settings.get("enabled", True):
            return "AI отключён в настройках."
        with self.lock:
            messages = [{
                "role": "system",
                "content": (
                    "Ты голосовой помощник Hand Control X. Понимай русский, английский и смешанную "
                    "речь с переключением языков внутри фразы (например, «я so fresh»). Отвечай "
                    "на языке пользователя; если речь смешанная — по-русски. Кратко. "
                    "Для действий используй только предоставленные инструменты. Не утверждай, что "
                    "действие выполнено, пока инструмент не вернул успех. Если запрос неоднозначен, "
                    "задай уточняющий вопрос. Не проси пароли. Не выполняй опасные операции: "
                    "удаление файлов, выключение/перезагрузка ПК, отправка сообщений и покупки. "
                    "Для работы с файлами есть инструменты create_folder, open_folder, "
                    "list_folder, create_text_file - используй только их и только внутри "
                    "профиля пользователя. Удаление файлов, переименование системных папок "
                    "и форматирование запрещены. Не придумывай результаты."
                )
            }]
            messages.extend(self.history[-12:])
            messages.append({"role": "user", "content": str(user_text)[:2000]})
            errors = []
            for provider, base, model, key in self._provider_configs():
                try:
                    provider_messages = list(messages)
                    for _ in range(max(1, min(int(self.settings.get("max_steps", MAX_STEPS)), 8))):
                        data = self._request(base, model, key, provider_messages)
                        choice = data["choices"][0]["message"]
                        provider_messages.append(choice)
                        calls = choice.get("tool_calls") or []
                        if not calls:
                            answer = choice.get("content") or "Готово."
                            self.history.extend([
                                {"role": "user", "content": str(user_text)[:2000]},
                                {"role": "assistant", "content": answer}
                            ])
                            self.history = self.history[-20:]
                            return answer
                        for call in calls:
                            fn = call.get("function", {})
                            name = fn.get("name", "")
                            try:
                                args = json.loads(fn.get("arguments") or "{}")
                                result = self._run_tool(name, args)
                                tool_result = {"ok": True, "result": result}
                            except Exception as exc:
                                tool_result = {"ok": False, "error": str(exc)}
                            provider_messages.append({
                                "role": "tool", "tool_call_id": call["id"],
                                "content": json.dumps(tool_result, ensure_ascii=False)
                            })
                    return "Остановил выполнение: достигнут лимит шагов. Уточни задачу."
                except Exception as exc:
                    errors.append(f"{provider}: {exc}")
                    if self.settings.get("provider") != "auto":
                        break
            raise RuntimeError("Не удалось выполнить запрос. " + " | ".join(errors))
