"""Единая конфигурация Air Mouse X — лучшие параметры всех трёх версий."""

import os
import sys

os.environ.setdefault("MPLCONFIGDIR", os.path.join(os.environ.get("TMP", "/tmp"), "matplotlib_cache"))


class Config:
    # --- ПЛАТФОРМА ---
    IS_MAC = sys.platform == "darwin"
    IS_LINUX = sys.platform.startswith("linux")
    IS_WIN = sys.platform.startswith("win")

    # --- КАМЕРА ---
    CAMERA_INDEX = 0
    CAM_WIDTH = 640
    CAM_HEIGHT = 480
    UI_SCALE = 1.25                   # интерфейс крупнее, но окно влезает в экран 1536 px
    DISPLAY_MAX_FPS = 140             # мягкий предел частоты отрисовки окна
    PANELS_HZ = 25                    # частота перерисовки боковых панелей
    TARGET_FPS = 30
    FLIP_HORIZONTAL = True

    # --- NEURAL (MediaPipe Tasks API) ---
    NUM_HANDS = 4                     # видим все руки, свою выбираем сами
    MIN_DETECTION_CONF = 0.6
    MIN_PRESENCE_CONF = 0.65
    MIN_TRACKING_CONF = 0.65
    LANDMARK_SMOOTHING = 0.65         # временное сглаживание точек (macOS/Linux)
    HAND_LOST_GRACE_FRAMES = 3        # буфер удержания руки при смазе

    # --- РЕЖИМ ТРЕКИНГА (Linux: fast/slow) ---
    TRACKING_MODE = "fast"            # 'fast' | 'slow' (валидация от чужой руки)
    MAX_HAND_JUMP_DIST_FRAME = 0.14   # скачок центра >14% кадра = чужая рука
    MAX_HAND_JUMP_SPEED = 1.8         # норм. ед/с
    SLOW_MODE_STABILITY_FRAMES = 4

    # --- КУРСОР (движок Windows) ---
    DPI_DEFAULT = 1000                # настоящий DPI: 1 дюйм руки = DPI пикселей
    DPI_MIN, DPI_MAX = 400, 2500
    CURSOR_HZ = 120                   # вывод 30–144 Гц независимо от камеры
    PREDICTION_MS = 60                # прогноз 60 мс; 0 — выключить
    PREDICTION_MAX_LEAD = 45.0        # предел прогноза в пикселях
    EURO_MIN_CUTOFF, EURO_BETA = 0.5, 0.1
    DEADBAND = 0.011                  # залипание в покое (в долях ладони)
    REST_SPEED, REST_TIME = 0.18, 0.15
    WARMUP = 0.2
    PALM_DEPTH_SMOOTH = 0.1
    RELOCK_AFTER = 2.0
    INCH = 0.0254
    CLICK_REWIND = 0.12               # отмотка курсора к началу щипка
    PINCH_APPROACH = 0.7
    DRAG_START_M = 0.012              # 1.2 см при зажатой кнопке -> drag
    DEBOUNCE_FRAMES = 2
    FREEZE_ON_CLICK_MS = 100

    # --- ЩИПКИ (калибруются; ползунок "дистанция клика" масштабирует) ---
    PINCH3D_ON, PINCH3D_OFF = 0.30, 0.45
    STRAIGHT_MAX_BEND = 70
    TOUCH_SCALE_DEFAULT = 1.0         # множитель порогов щипка
    TOUCH_SCALE_MIN, TOUCH_SCALE_MAX = 0.5, 2.0

    # --- СКРОЛЛ (V-джойстик) ---
    SCROLL_DEADZONE = 0.25
    SCROLL_RATE = 2000                # единиц колеса/с на "ладонь" отклонения
    SCROLL_RATE_MIN, SCROLL_RATE_MAX = 500, 6000

    # --- ДВУРУЧНЫЕ ЖЕСТЫ ---
    PARTNER_SCALE = 0.45
    PARTNER_DIST = 7.0
    ZOOM_STEP = 0.08
    SWIPE_DIST, SWIPE_SPEED = 1.5, 2.5
    SWIPE_COOLDOWN = 1.0

    # --- КАЛИБРОВКА ---
    CALIB_PREP, CALIB_REC = 1.5, 2.0
    CALIB_MIN_FRAMES = 15

    # --- 3D-ГЛУБИНА (движок macOS) ---
    REFERENCE_DEPTH_CM = 50.0
    DEPTH_OPTIMAL_MIN = 32.0
    DEPTH_OPTIMAL_MAX = 78.0
    Z_PUSH_VELOCITY_TH = -40.0        # см/с на камеру -> воздушный клик
    AUTO_DPI_DEPTH_COMP = True        # компенсация чувствительности по глубине
    Z_PUSH_CLICK_ENABLED = True
    SHOW_DEPTH_RADAR = True

    # --- ПАНЕЛИ И HUD ---
    SHOW_HUD = True
    SHOW_LANDMARKS = True
    SHOW_ACTIVE_ZONE = True
    SHOW_SIDEBAR = True
    SIDEBAR_WIDTH = 280               # macOS-панель "DEPTH & ANALOG DECK"
    SHOW_GESTURES_PANEL = True
    GESTURES_PANEL_WIDTH = 270

    # --- АКТИВНАЯ ЗОНА ---
    BOX_LEFT, BOX_TOP = 0.15, 0.15
    BOX_RIGHT, BOX_BOTTOM = 0.85, 0.85

    # --- ГОЛОС ---
    VOICE_ENABLED = True
    VOICE_WAKE = "сатору годжо"
    VOICE_SLEEP = "годжо сатору"
    VOICE_IDLE_SLEEP = 60.0  # секунд тишины до автоперехода в сон

    # --- ИИ-АССИСТЕНТ (из Windows-версии: фразы, не понятые локальным парсером) ---
    AI_ENABLED = True

    # --- МОДЕЛИ ---
    HAND_MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
                      "hand_landmarker/float16/latest/hand_landmarker.task")
    VOSK_MODEL_URL = ("https://alphacephei.com/vosk/models/"
                      "vosk-model-small-ru-0.22.zip")
