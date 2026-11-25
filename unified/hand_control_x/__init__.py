# Copyright (c) 2026 Hand Control X authors. All rights reserved.
# Proprietary and confidential — see LICENSE. Do not redistribute.
"""AIR MOUSE X — единая версия управления курсором жестами (Windows + Linux + macOS).

Структура:
  main.py            - входная точка (камера + HUD + панели)
  gesture_engine.py  - ядро жестов: DPI-курсор Windows + глубина/Z-Push macOS + slow-mode Linux
  cursor_engine.py   - предсказатель курсора (120 Гц), match_hands
  mouse_controller.py- мышь: Quartz (macOS) / pynput (Linux) / pyautogui
  depth_engine.py    - 3D-глубина руки (solvePnP), зоны, Z-Push, радар
  hand_detector.py   - MediaPipe Tasks API + HandData
  hand_lock.py       - своя/чужая рука в кадре
  two_hands.py       - зум, перенос окна, переключение столов двумя руками
  calibration.py     - мастер калибровки жестов
  hud_renderer.py    - HUD в стиле macOS
  side_panel.py      - аналоговая панель (DPI, дистанция, радар глубины)
  gestures_panel.py  - справка по жестам (слева)
  camera_stream.py   - камера с автопоиском и переподключением
  voice/             - голосовые команды (Vosk, офлайн; Windows: система и Я.Музыка)
  games/             - дартс, дуэль джедаев, эмоции (импортируют пакет как `hand_control`)
"""
from .common import (CONNECTIONS, FINGERS, FINGER_JOINTS, INDEX_TIP, MIDDLE_MCP, MIDDLE_TIP,
                     MODEL_PATH, PALM_POINTS, PINKY_TIP, PINCH_OFF, PINCH_ON, RING_TIP, THUMB_TIP,
                     WRIST, bend, d3, dist, ensure_model, extended, palm_center, palm_size,
                     px_per_meter, quantile, straight)
from .config import Config

__version__ = "1.0.0"

__all__ = ["Config", "CONNECTIONS", "FINGERS", "FINGER_JOINTS", "INDEX_TIP", "MIDDLE_MCP",
           "MIDDLE_TIP", "MODEL_PATH", "PALM_POINTS", "PINKY_TIP", "PINCH_OFF", "PINCH_ON",
           "RING_TIP", "THUMB_TIP", "WRIST", "bend", "d3", "dist", "ensure_model", "extended",
           "palm_center", "palm_size", "px_per_meter", "quantile", "straight"]
