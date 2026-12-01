# Copyright (c) 2026 Hand Control X authors. All rights reserved.
# Proprietary and confidential — see LICENSE. Do not redistribute.
"""AIR MOUSE X — единая версия управления курсором жестами (Windows + Linux + macOS).

Лучшее из трёх версий:
  * Windows: настоящая DPI-семантика (1 дюйм руки = DPI пикселей), предсказатель курсора
    (120 Гц, 60 мс вперёд), откат при клике, V-джойстик скролла, HandLock и две руки,
    калибровка, голосовые команды (Vosk, офлайн) и мини-игры;
  * macOS: 3D-глубина руки (solvePnP), воздушный клик Z-Push, авто-DPI по расстоянию,
    и визуал: тёмный HUD, аналоговая панель, радар глубины;
  * Linux: автоопределение камеры с переподключением, защита от "чужой руки" (slow mode).

Клавиши: [P] пауза  [L] своя рука  [K] калибровка  [G] панель жестов  [Q]/[Esc] выход
"""
import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from .calibration import Calibration
from .camera_stream import create_camera
from .common import ensure_model, put_text
from .config import Config
from .depth_engine import DepthEngine
from .gesture_engine import Controller
from .gestures_panel import GesturesPanel
from .hand_detector import HandDetector
from .hud_renderer import HudRenderer
from .pipeline import GesturePipeline
from .side_panel import SidePanel
from .two_hands import TwoHands

WINDOW_NAME = "AIR MOUSE X"
COMPOSE_BG = (18, 18, 22)


_canvas = None


_disp_buf = None


def display_scale(img):
    """Окно показывает интерфейс крупнее: текст глаже, без «лесенки».

    Буфер переиспользуется: cv2.resize с аллокацией стоил ~3 мс на кадр,
    с готовым dst - около 1.4 мс (CUBIC).
    """
    global _disp_buf
    s = Config.UI_SCALE
    if not s or s == 1.0:
        return img
    w, h = int(round(img.shape[1] * s)), int(round(img.shape[0] * s))
    if _disp_buf is None or _disp_buf.shape[0] != h or _disp_buf.shape[1] != w:
        _disp_buf = np.empty((h, w, 3), np.uint8)
    return cv2.resize(img, (w, h), dst=_disp_buf, interpolation=cv2.INTER_CUBIC)


_shown_size = [None]


def show_scaled(canvas):
    """Показ канваса с масштабом; окно подгоняем под картинку, иначе OpenCV
    сам сжимает увеличенный кадр и FPS падает."""
    img = display_scale(canvas)
    size = (img.shape[1], img.shape[0])
    if _shown_size[0] != size:
        _shown_size[0] = size
        cv2.resizeWindow(WINDOW_NAME, size[0], size[1])
    cv2.imshow(WINDOW_NAME, img)


def compose_frame(frame, gpanel_img, spanel_img):
    """Кадр камеры + панель жестов слева + аналоговая панель справа.

    Буфер окна переиспользуется: раньше np.full на каждый кадр стоил ~2 мс.
    """
    global _canvas
    h = max(frame.shape[0], gpanel_img.shape[0], spanel_img.shape[0])
    w = gpanel_img.shape[1] + frame.shape[1] + spanel_img.shape[1]
    if _canvas is None or _canvas.shape[0] != h or _canvas.shape[1] != w:
        _canvas = np.full((h, w, 3), COMPOSE_BG, np.uint8)
    _canvas[:gpanel_img.shape[0], :gpanel_img.shape[1]] = gpanel_img
    _canvas[:frame.shape[0], gpanel_img.shape[1]:gpanel_img.shape[1] + frame.shape[1]] = frame
    _canvas[:spanel_img.shape[0], -spanel_img.shape[1]:] = spanel_img
    return _canvas


def main(argv=None):
    from .microphone import Microphone, SUBTITLE_BLOCK_MS
    from .subtitles import LANGUAGES, LiveSubtitles, add_options, validate_export, validate_paths
    from .subtitle_display import Obs, Overlay, hud as subtitles_on_canvas

    parser = argparse.ArgumentParser(description="AIR MOUSE X")
    add_options(parser)
    parser.add_argument("--subtitles", action="store_true")
    parser.add_argument("--subtitle-overlay", type=int, metavar="MONITOR")
    parser.add_argument("--subtitle-obs", type=Path, metavar="TXT")
    options = parser.parse_args(argv)
    validate_export(parser, options.subtitle_export)
    validate_paths(parser, options.subtitle_profile, options.subtitle_export, options.subtitle_obs)
    options.subtitles |= bool(options.subtitle_overlay is not None or
                              options.subtitle_export or options.subtitle_obs)
    overlay = None
    if options.subtitle_overlay is not None:
        try:
            overlay = Overlay(options.subtitle_overlay)
        except (ImportError, ValueError) as exc:
            parser.error(str(exc))

    ensure_model()
    print(__doc__.splitlines()[0])
    print("Клавиши: [P] пауза  [L] своя рука  [K] калибровка  [G] панель жестов  [Q]/[Esc] выход")

    cam = create_camera().start()
    detector = HandDetector()
    ctrl = Controller()
    ctrl.start_cursor()
    calib = Calibration()
    two = TwoHands()
    hud = HudRenderer()
    side = SidePanel(ctrl)
    panel = GesturesPanel()
    depth = DepthEngine()

    # Детекция и жесты - в отдельном потоке: окно рисуется с частотой камеры.
    pipeline = GesturePipeline(detector, ctrl, calib, two)
    pipeline.start()

    # --- голос: необязательная часть (Vosk + микрофон) ---
    microphone = Microphone(block_ms=SUBTITLE_BLOCK_MS if options.subtitles else 250)
    microphone.start()
    subtitles = LiveSubtitles(microphone, options)
    obs = Obs(options.subtitle_obs) if options.subtitle_obs else None
    subtitles.change(enabled=options.subtitles)
    print("Субтитры: [U] вкл/выкл, [I] язык речи, [O] язык перевода, [J] оригинал")

    def show_frame(canvas, video_x, video_width):
        text, status = subtitles.text()
        if overlay:
            overlay.show(text, status)
        if obs:
            obs.show(text)
            status = " · ".join(filter(None, (status, obs.error)))
        subtitles_on_canvas(canvas[:, video_x:video_x + video_width], text, status)
        show_scaled(canvas)

    def subtitle_key(key):
        def next_value(current, values):
            return values[(values.index(current) + 1) % len(values)]

        if key == ord("u"):
            subtitles.change(enabled=not subtitles.enabled)
        elif key == ord("i"):
            subtitles.change(source=next_value(subtitles.settings[0], ("auto", *LANGUAGES)))
        elif key == ord("o"):
            subtitles.change(target=next_value(subtitles.settings[1], tuple(LANGUAGES)))
        elif key == ord("j"):
            options.subtitle_original = not options.subtitle_original

    listener = executor = None
    if Config.VOICE_ENABLED:
        try:
            from .voice import VoiceExecutor, VoiceListener
            listener = VoiceListener(microphone)
            listener.on_change = ctrl.mirror_ai   # фразы/тишина -> тумблер «ИИ»
            ctrl.on_ai_change = listener.set_listening  # тумблер -> голос
            listener.set_listening(ctrl.ai_on)    # состояние из прошлой сессии
            listener.start()
            executor = VoiceExecutor(listener, controller=ctrl)
            executor.start()
        except Exception as e:
            print("Голосовые команды недоступны:", e)

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
    layout = {"side_x": Config.GESTURES_PANEL_WIDTH + 640, "panel_h": 480,
              "canvas_w": 640, "canvas_h": 480}

    def on_mouse(event, x, y, flags, param):
        if Config.SHOW_SIDEBAR and layout.get("panel_h"):
            try:
                # окно показывает увеличенный канвас - координаты пересчитываем обратно
                sx, sy = Config.UI_SCALE or 1.0, Config.UI_SCALE or 1.0
                try:
                    _wx, _wy, dw, dh = cv2.getWindowImageRect(WINDOW_NAME)
                    if dw > 0 and dh > 0:
                        sx, sy = dw / layout["canvas_w"], dh / layout["canvas_h"]
                except Exception:
                    pass
                side.handle_mouse_event(event, int(x / sx) - layout["side_x"], int(y / sy),
                                        flags, layout["panel_h"])
            except Exception as e:
                # исключение в cv2-колбэке роняет процесс - UI не должен убивать приложение
                print("UI event error:", e)

    cv2.setMouseCallback(WINDOW_NAME, on_mouse)

    fps, fps_alpha, last_t = 30.0, 0.08, time.time()
    paused = False
    running = True
    last_panel_t = 0.0
    gpanel_img = spanel_img = None

    try:
        while running:
            ok, frame = cam.read()
            now = time.time()
            fps = fps + fps_alpha * ((1.0 / max(now - last_t, 1e-3)) - fps)
            last_t = now
            if not ok or frame is None:
                splash = np.zeros((480, 640, 3), np.uint8)
                put_text(splash, [("Нет камеры - ищу снова...", 20, (0, 230, 255)),
                                  ("Подключите веб-камеру или дождитесь переподключения", 14, (200, 200, 200))])
                canvas = compose_frame(splash, np.full((480, panel.width, 3), COMPOSE_BG, np.uint8),
                                       np.full((480, Config.SIDEBAR_WIDTH, 3), COMPOSE_BG, np.uint8))
                show_frame(canvas, panel.width, splash.shape[1])
                key = cv2.waitKey(30) & 0xFF
                subtitle_key(key)
                if key in (ord("q"), 27):
                    break
                if cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1:
                    break
                continue

            frame = cv2.flip(frame, 1)
            h, w = frame.shape[:2]
            aspect = w / h
            _t0 = time.perf_counter()

            # Распознавание не ждёт рендер: поток берёт самый свежий кадр.
            pipeline.submit(frame.copy(), now, aspect)
            state = pipeline.snapshot()
            gesture = state["gesture"]
            observations, mine_i, partner_i = state["hands"], state["mine"], state["partner"]

            if ctrl.calibration_requested and not calib.active:
                ctrl.calibration_requested = False
                calib = Calibration()
                pipeline.calib = calib

            # --- HUD (визуал macOS) ---
            if Config.SHOW_HUD:
                hud.render(frame, gesture, observations, mine_i, partner_i, ctrl, fps,
                           touch=ctrl.touch, det_fps=state["det_fps"])
            if calib.active:
                calib.overlay(frame, now)
            if listener is not None and executor is not None:
                from .voice import draw_voice_overlay
                draw_voice_overlay(frame, listener, executor)

            # --- боковые панели (числовые индикаторы: 25 Гц достаточно) ---
            if gpanel_img is None or now - last_panel_t >= 1.0 / Config.PANELS_HZ:
                last_panel_t = now
                radar_img = depth.render_3d_radar(ctrl.depth_data) if Config.SHOW_DEPTH_RADAR else None
                spanel_img = side.render(h, radar_img)
                if Config.SHOW_GESTURES_PANEL:
                    gpanel_img = panel.image(h, gesture, ctrl)
                else:
                    gpanel_img = np.full((h, panel.width, 3), COMPOSE_BG, np.uint8)
            canvas = compose_frame(frame, gpanel_img, spanel_img)
            layout["side_x"] = gpanel_img.shape[1] + frame.shape[1]
            layout["panel_h"] = canvas.shape[0]
            layout["canvas_w"], layout["canvas_h"] = canvas.shape[1], canvas.shape[0]
            show_frame(canvas, gpanel_img.shape[1], frame.shape[1])
            if cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1:
                running = False  # окно закрыли крестиком

            key = cv2.pollKey() & 0xFF
            subtitle_key(key)
            if key in (ord("q"), 27):
                running = False
            elif key == ord("p"):
                paused = not paused
                (ctrl.resume() if not paused else ctrl.pause())
            elif key == ord("l"):
                pipeline.request_relock()
            elif key == ord("k"):
                if not calib.active:
                    calib = Calibration()
                    pipeline.calib = calib
                else:
                    calib.cancel(now)
            elif key == ord("g"):
                Config.SHOW_GESTURES_PANEL = not Config.SHOW_GESTURES_PANEL

            # мягкий предел частоты: выше 140 Гц нет смысла, а CPU греется
            _budget = 1.0 / Config.DISPLAY_MAX_FPS - (time.perf_counter() - _t0)
            if _budget > 0.001:
                time.sleep(_budget)
    finally:
        microphone.stop()
        subtitles.stop()
        microphone.join(timeout=1)
        if obs:
            obs.close()
        if overlay:
            overlay.close()
        pipeline.stop()
        pipeline.join(timeout=1.5)
        try:
            ctrl.stop_cursor()
            ctrl.release()
        except Exception:
            pass
        cam.release()
        detector.close()
        if listener is not None:
            listener.running = False
        if executor is not None:
            executor.running = False
        cv2.destroyAllWindows()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main()
