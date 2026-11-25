"""Собирает три версии AIR MOUSE X: release/windows, release/macos, release/linux.

Код общий (пакет hand_control_x), отличаются требования, лаунчер и README.
Модель руки hand_landmarker.task копируется внутрь пакета. Запуск:

    python tools/build_release.py
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "release"

IGNORED = shutil.ignore_patterns("__pycache__", "*.pyc", "ai_settings.json")

LAUNCHER_RUN = """from hand_control_x.main import main

main()
"""

WINDOWS_BAT = """@echo off
chcp 65001 >nul
cd /d "%~dp0"
setlocal
set "PYTHONUTF8=1"
set "PY=.venv\\Scripts\\python.exe"
"%PY%" -c "import sys; raise SystemExit(not (sys.version_info[:2] == (3, 12)))" >nul 2>&1
if errorlevel 1 (
  set "PY=.venv-win312\\Scripts\\python.exe"
  ".venv-win312\\Scripts\\python.exe" -c "import sys; raise SystemExit(not (sys.version_info[:2] == (3, 12)))" >nul 2>&1
  if errorlevel 1 (
    py -3.12 -m venv .venv-win312 2>nul || uv venv --allow-existing --seed --python 3.12 .venv-win312 || goto failed
  )
)
"%PY%" -c "import cv2, mediapipe, sounddevice" >nul 2>&1 || call :install requirements.txt || goto failed
if defined AIR_MOUSE_SUBTITLES (
  "%PY%" -c "import av, faster_whisper, silero_vad, transformers, sentencepiece, PySide6; assert int(av.__version__.split(chr(46))[0]) < 17" >nul 2>&1 || call :install requirements-subtitles.txt || goto failed
)
"%PY%" -m hand_control_x %*
if errorlevel 1 goto failed
exit /b 0
:install
where uv >nul 2>&1
if not errorlevel 1 (
  uv pip install --python "%PY%" -r "%~1"
  exit /b
)
"%PY%" -m pip install -r "%~1"
exit /b
:failed
echo AIR MOUSE X could not start. Check the error above.
pause
exit /b 1
"""

WINDOWS_SUBTITLES_BAT = """@echo off
setlocal
set AIR_MOUSE_SUBTITLES=1
call "%~dp0AIR MOUSE X.bat" --subtitles %*
"""

WINDOWS_BUILD_EXE = """@echo off
chcp 65001 >nul
cd /d "%~dp0"
call .venv\\Scripts\\activate.bat
python -m pip install pyinstaller
pyinstaller --noconfirm --clean --windowed --name "AIR MOUSE X" ^
  --add-data "hand_control_x\\hand_landmarker.task;hand_control_x" ^
  --collect-all mediapipe ^
  run_app.py
echo Готово: dist\\AIR MOUSE X\\AIR MOUSE X.exe
pause
"""

MAC_COMMAND = """#!/bin/bash
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
python -c "import cv2, mediapipe" >/dev/null 2>&1 || pip install -r requirements.txt
python -m hand_control_x
"""

LINUX_SH = """#!/bin/sh
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
. .venv/bin/activate
python -c "import cv2, mediapipe" >/dev/null 2>&1 || pip install -r requirements.txt
python -m hand_control_x
"""

REQUIREMENTS = {
    "windows": """opencv-python>=4.8
mediapipe>=0.10.9
numpy>=1.24
pyautogui>=0.9.54
Pillow>=9.0
sounddevice>=0.4.6
vosk>=0.3.45
pyperclip>=1.8
pygetwindow>=0.0.9
pycaw>=20230407
comtypes>=1.2
pywin32>=306
winrt-Windows.Media.Control>=2.1.0
""",
    "macos": """opencv-python>=4.8
mediapipe>=0.10.9
numpy>=1.24
pyautogui>=0.9.54
Pillow>=9.0
sounddevice>=0.4.6
vosk>=0.3.45
pyperclip>=1.8
pyobjc-framework-Quartz>=9.0
""",
    "linux": """opencv-python>=4.8
mediapipe>=0.10.9
numpy>=1.24
pyautogui>=0.9.54
Pillow>=9.0
sounddevice>=0.4.6
vosk>=0.3.45
pyperclip>=1.8
pynput>=1.7.6
python-xlib>=0.33
""",
}

README = {
    "windows": """# AIR MOUSE X — Windows

Управление курсором, кликами, скроллом и окнами жестами руки через веб-камеру.
Визуал — как в macOS-версии. Голос (Vosk, офлайн) и ИИ-ассистент — по фразе «Сатору Годжо»; «Годжо Сатору» — выключение.

## Запуск

1. Установите Python 3.12 с python.org (галочка «Add python.exe to PATH»).
2. Двойной клик по **`AIR MOUSE X.bat`** — он подготовит виртуальное окружение и поставит зависимости.
3. Разрешите приложению доступ к камере и микрофону в параметрах Windows.

Сборка EXE (необязательно): **`build_exe.bat`** → `dist\\AIR MOUSE X\\AIR MOUSE X.exe`.

## Голос

Скажите **«Сатору Годжо»** или **«прибыл Годжо Сатору»** — голос и ИИ включатся (можно
сразу с командой: «Сатору Годжо, открой ютуб»). **«Годжо Сатору»** выключает (печать);
после минуты тишины засыпает сам.
Модель Vosk (~45 МБ) скачается при первом запуске. ИИ: `OPENAI_API_KEY` или Ollama
(`hand_control_x\\voice\\ai_settings.json`, пример — `ai_settings.example.json`).

## Клавиши

[P] пауза · [L] своя рука · [K] калибровка · [G] панель жестов · [Q]/Esc выход.
Колесо мыши над правой панелью — DPI и порог щипка. Тумблер «Прогноз» — предсказание
движения курсора на 60 мс.

Настройки: `%USERPROFILE%\\.air_mouse_x.json`.
""",
    "macos": """# AIR MOUSE X — macOS

Управление курсором, кликами, скроллом и окнами жестами руки через веб-камеру.
Визуал родной, macOS-версии. Голос (Vosk, офлайн) и ИИ — по фразе «Сатору Годжо».

## Запуск

1. Установите Python 3.10–3.12 (python.org) и PortAudio: `brew install portaudio`.
2. В Терминале: `chmod +x "AIR MOUSE X.command"`.
3. Двойной клик по **`AIR MOUSE X.command`** — создаст `.venv` и поставит зависимости.
4. При первом запуске macOS спросит доступ к **камере** и **микрофону** — разрешите
   для Терминала (или для приложения, из которого запускаете). Системные настройки →
   Конфиденциальность и безопасность → Камера / Микрофон.
5. Управление мышью: Системные настройки → Конфиденциальность → Универсальный доступ →
   добавьте Терминал.

Если файл не запускается из-за карантина: `xattr -dr com.apple.quarantine .`.

## Голос

Скажите **«Сатору Годжо»** или **«прибыл Годжо Сатору»** — голос и ИИ включатся,
**«Годжо Сатору»** — выключатся.
Модель Vosk скачается сама. ИИ: ключ OpenAI или локальная Ollama — см. `voice/ai_settings.example.json`.

## Клавиши

[P] пауза · [L] своя рука · [K] калибровка · [G] панель жестов · [Q]/Esc выход.
Колесо над правой панелью — DPI и порог. Тумблер «Прогноз» — предсказание 60 мс.

Настройки: `~/.air_mouse_x.json`.
""",
    "linux": """# AIR MOUSE X — Linux

Управление курсором, кликами, скроллом и окнами жестами руки через веб-камеру.
Визуал — как в macOS-версии, камера ищется автоматически (`/dev/video*`, hot-plug).

## Запуск

1. Зависимости системы: `sudo apt install python3-venv python3-tk portaudio19-dev
   libgl1 libglib2.0-0 scrot` (для Fedora: `python3-tkinter portaudio-devel`).
2. `chmod +x air-mouse-x.sh`
3. `./air-mouse-x.sh` — скрипт создаст `.venv` и поставит зависимости.

Wayland: глобальное перемещение мыши ограничено — используйте X11-сессию.
Пользователь должен иметь доступ к `/dev/video0` (группа `video`).

## Голос

Скажите **«Сатору Годжо»** или **«прибыл Годжо Сатору»** — голос и ИИ включатся,
**«Годжо Сатору»** — выключатся.
Модель Vosk скачается сама. ИИ: ключ OpenAI или Ollama — `voice/ai_settings.example.json`.

## Клавиши

[P] пауза · [L] своя рука · [K] калибровка · [G] панель жестов · [Q]/Esc выход.
Колесо над правой панелью — DPI и порог. Тумблер «Прогноз» — предсказание 60 мс.

Настройки: `~/.air_mouse_x.json`.
""",
}


def build_os(name: str):
    target = RELEASE / name
    target.mkdir(parents=True, exist_ok=True)
    # Корень не удаляем: на Windows его может держать открытый проводник.
    for child in target.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(ROOT / "hand_control_x", target / "hand_control_x", ignore=IGNORED)
    shutil.copy2(ROOT / "hand_control.py", target / "hand_control.py")
    (target / "run_app.py").write_text(LAUNCHER_RUN, encoding="utf-8")
    (target / "requirements.txt").write_text(REQUIREMENTS[name], encoding="utf-8")
    (target / "README.md").write_text(README[name], encoding="utf-8")

    if name == "windows":
        shutil.copy2(ROOT / "requirements-subtitles.txt", target / "requirements-subtitles.txt")
        shutil.copy2(ROOT / "subtitle-profile.example.json", target / "subtitle-profile.example.json")
        (target / "AIR MOUSE X Subtitles.bat").write_bytes(
            WINDOWS_SUBTITLES_BAT.replace("\n", "\r\n").encode("utf-8"))
        with (target / "README.md").open("a", encoding="utf-8") as stream:
            stream.write((ROOT / "SUBTITLES.md").read_text(encoding="utf-8"))
        (target / "AIR MOUSE X.bat").write_bytes(WINDOWS_BAT.replace("\n", "\r\n").encode("utf-8"))
        (target / "build_exe.bat").write_bytes(
            WINDOWS_BUILD_EXE.replace("\n", "\r\n").encode("utf-8"))
    elif name == "macos":
        (target / "AIR MOUSE X.command").write_text(MAC_COMMAND, encoding="utf-8")
    else:
        (target / "air-mouse-x.sh").write_text(LINUX_SH, encoding="utf-8")
    return target


def main():
    RELEASE.mkdir(exist_ok=True)
    for name in ("windows", "macos", "linux"):
        target = build_os(name)
        size = sum(f.stat().st_size for f in target.rglob("*") if f.is_file()) / 1024 / 1024
        print(f"{name}: {target} ({size:.1f} МБ)")


if __name__ == "__main__":
    main()
