"""Единый движок жестов Air Mouse X.

Лучшее из трёх версий:
- Windows: относительная DPI-семантика курсора (1 дюйм руки = DPI пикселей), поток вывода
  120 Гц, CursorPredictor с прогнозом 60 мс, залипание в покое (stick), отмотка курсора
  при клике (rewind), V-джойстик скролла, щипки с гистерезисом и дебаунсом
- macOS:  движок глубины (solvePnP), воздушный клик Z-Push, автокомпенсация DPI по глубине
- Linux: режим slow с валидацией "та ли это рука" (защита от перехвата чужой рукой)
"""
import json
import math
import threading
import time
from collections import deque
from functools import wraps
from pathlib import Path
from typing import Optional

from .common import (FINGER_JOINTS, PALM_POINTS, THUMB_TIP, INDEX_TIP, MIDDLE_TIP, RING_TIP, PINKY_TIP,
                     bend, d3, px_per_meter)
from .config import Config
from .cursor_engine import CursorPredictor, valid_landmarks
from .depth_engine import DepthEngine, HandDepthData
from .filter import OneEuro
from .mouse_controller import MouseController

SETTINGS_PATH = Path.home() / ".air_mouse_x.json"


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_setting(key, value):
    settings = load_settings()
    settings[key] = value
    try:
        SETTINGS_PATH.write_text(json.dumps(settings, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def cursor_locked(method):
    """Клик, голосовая пауза и поток курсора не могут изменить мышь одновременно."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.cursor_mutex:
            return method(self, *args, **kwargs)
    return wrapped


class Controller:
    def __init__(self, mouse: Optional[MouseController] = None,
                 depth: Optional[DepthEngine] = None):
        self.cursor_mutex = threading.RLock()
        self.cursor_stop = threading.Event()
        self.cursor_thread = None
        self.cursor_error = None
        self.cursor_hz = 0.0
        self.tracking_hz = 0.0
        self.mouse = mouse or MouseController()
        self.dpi = int(load_settings().get("dpi", Config.DPI_DEFAULT))
        self.paused = False
        self.touch_scale = float(load_settings().get("touch_scale", Config.TOUCH_SCALE_DEFAULT))
        self.scroll_rate = int(load_settings().get("scroll_rate", Config.SCROLL_RATE))
        self.slow_mode = load_settings().get("slow_mode", Config.TRACKING_MODE == "slow")

        from .hand_lock import HandLock
        self.lock = HandLock()

        self.cur_x, self.cur_y = self.mouse.position()
        self.last_set = (int(self.cur_x), int(self.cur_y))
        self.motion = CursorPredictor(self.last_set, Config.PREDICTION_MS / 1000.0,
                                      Config.PREDICTION_MAX_LEAD)
        self.prediction_on = bool(load_settings().get("prediction_on", True))
        if not self.prediction_on:
            self.motion.horizon = 0.0
        # мастер-состояние голоса/ИИ; голосовой модуль зеркалит его через mirror_ai
        self.ai_on = bool(load_settings().get("ai_on", False))
        self.on_ai_change = None
        self.hist = deque(maxlen=max(40, int(Config.CURSOR_HZ * 0.6)))
        self.px_per_m = None
        self.pinch_dist = None                   # для подсказки на экране
        self.touch = None                        # расстояния большой-палец для индикаторов HUD
        self._now = 0.0
        self.calibration_requested = False
        self.relock_requested = False
        self.missing_since = None
        self.pinch_rearm = False
        self.apply_calibration(load_settings().get("calibration", {}))
        self._reset_state()

        # --- глубина (macOS) ---
        self.depth = depth or DepthEngine(Config.CAM_WIDTH, Config.CAM_HEIGHT,
                                          Config.REFERENCE_DEPTH_CM, Config.Z_PUSH_VELOCITY_TH,
                                          Config.DEPTH_OPTIMAL_MIN, Config.DEPTH_OPTIMAL_MAX)
        self.depth.auto_dpi_depth_comp = load_settings().get("auto_dpi_depth_comp",
                                                             Config.AUTO_DPI_DEPTH_COMP)
        self.depth.z_push_enabled = load_settings().get("z_push_click", Config.Z_PUSH_CLICK_ENABLED)
        self.depth_data: Optional[HandDepthData] = None

        # --- валидация руки (Linux slow mode) ---
        self.prev_palm_center_norm = None
        self.prev_palm_time = None
        self.is_hand_rejected = False
        self.stable_frames_count = 0

    # ---------------- калибровка и настройки ----------------

    def apply_calibration(self, cal):
        """Пороги жестов: из калибровки под конкретную руку, без неё - значения по умолчанию."""
        self.pinch_on = cal.get("pinch_on", Config.PINCH3D_ON)
        self.pinch_off = cal.get("pinch_off", Config.PINCH3D_OFF)
        self.max_bend = cal.get("max_bend", Config.STRAIGHT_MAX_BEND)
        self.deadband = cal.get("deadband", Config.DEADBAND)
        self.rest_speed = cal.get("rest_speed", Config.REST_SPEED)

    @cursor_locked
    def save_calibration(self, cal):
        self.apply_calibration(cal)
        save_setting("calibration", cal)

    def _reset_state(self):
        self.fx, self.fy = OneEuro(), OneEuro()
        self.prev = self.out = None
        self.motion_bias, self.stick_t = (0.0, 0.0), None
        self.resting, self.slow_since, self.start_t = True, 0.0, 0.0
        self.pinch = self.prev_pinch = None
        self.finger_up = {}
        self._cand, self._cand_count, self._cand_since = None, 0, 0.0
        self.left_down = self.frozen = False
        self.drag_acc = 0.0
        self.freeze_until = 0.0
        self.scroll_anchor, self.scroll_acc = None, 0.0

    @cursor_locked
    def release(self):
        self.freeze_cursor()
        if self.left_down:
            self.mouse.stop_drag()
        self._reset_state()
        self.hist.clear()
        self.px_per_m = None

    @cursor_locked
    def relock(self):
        self.release()
        self.lock.reset()

    def request_relock(self):
        """Сброс треков отложен в поток детекции: HandLock не должен меняться под pick()."""
        self.relock_requested = True

    @cursor_locked
    def lost_hand(self, t):
        """Короткий пропуск кадра: остановить мышь, сохранив калибровку масштаба."""
        since = t if self.missing_since is None else self.missing_since
        self.freeze_cursor()
        if self.left_down:
            self.mouse.stop_drag()
        self.left_down = self.frozen = False
        self.pinch = self.prev_pinch = self._cand = None
        self._cand_count = 0
        self.prev = self.scroll_anchor = None
        self.hist.clear()
        self.pinch_rearm = True
        if t - since > 0.12:
            self.release()
        self.missing_since = since

    # ---------------- голосовые / панельные настройки ----------------

    @cursor_locked
    def set_dpi(self, dpi):
        self.release()
        self.dpi = int(max(Config.DPI_MIN, min(Config.DPI_MAX, dpi)))
        save_setting("dpi", self.dpi)

    @cursor_locked
    def set_touch_scale(self, scale):
        self.touch_scale = max(Config.TOUCH_SCALE_MIN, min(Config.TOUCH_SCALE_MAX, scale))
        save_setting("touch_scale", self.touch_scale)

    @cursor_locked
    def set_scroll_rate(self, rate):
        self.scroll_rate = int(max(Config.SCROLL_RATE_MIN, min(Config.SCROLL_RATE_MAX, rate)))
        save_setting("scroll_rate", self.scroll_rate)

    @cursor_locked
    def set_slow_mode(self, on: bool):
        self.slow_mode = on
        self.prev_palm_center_norm = None
        self.is_hand_rejected = False
        save_setting("slow_mode", on)

    @cursor_locked
    def set_auto_dpi_depth(self, on: bool):
        self.depth.auto_dpi_depth_comp = on
        save_setting("auto_dpi_depth_comp", on)

    @cursor_locked
    def set_z_push(self, on: bool):
        self.depth.z_push_enabled = on
        save_setting("z_push_click", on)

    @cursor_locked
    def set_prediction(self, on: bool):
        """Прогноз движения курсора: 60 мс вперёд при включении, чистое сглаживание при выключении."""
        self.prediction_on = on
        self.motion.horizon = Config.PREDICTION_MS / 1000.0 if on else 0.0
        self.motion.max_lead = Config.PREDICTION_MAX_LEAD if on else 0.0
        save_setting("prediction_on", on)

    def set_ai(self, on: bool):
        """Мастер-тумблер: ON - голос и ИИ слушают сразу, OFF - не слушают даже имя."""
        on = bool(on)
        if on == self.ai_on:
            return
        self.ai_on = on
        save_setting("ai_on", on)
        if self.on_ai_change is not None:
            self.on_ai_change(on)

    def mirror_ai(self, on: bool):
        """Состояние пришло из голосового модуля (фраза/тишина) - обновляем тумблер."""
        self.ai_on = bool(on)
        save_setting("ai_on", self.ai_on)

    @cursor_locked
    def pause(self):
        self.paused = True
        self.release()

    @cursor_locked
    def resume(self):
        self.paused = False

    # ---------------- поток курсора (120 Гц) ----------------

    def start_cursor(self):
        self.cursor_stop.clear()
        self.cursor_thread = threading.Thread(target=self._cursor_loop, name="cursor-output", daemon=True)
        self.cursor_thread.start()

    def stop_cursor(self):
        self.cursor_stop.set()
        if self.cursor_thread is not None:
            self.cursor_thread.join(timeout=1)
            self.cursor_thread = None

    def _cursor_loop(self):
        period = 1 / max(30, min(144, Config.CURSOR_HZ))
        deadline = started = time.monotonic()
        ticks = 0
        timer = None
        try:
            # Windows иначе может округлять короткий сон до ~15.6 мс
            import ctypes
            if hasattr(ctypes, "windll") and ctypes.windll.winmm.timeBeginPeriod(1) == 0:
                timer = ctypes.windll.winmm
            while not self.cursor_stop.is_set():
                with self.cursor_mutex:
                    now = time.monotonic()
                    if self.paused or self.calibration_requested:
                        self.freeze_cursor()
                    else:
                        self.render_cursor(now)
                ticks += 1
                if now - started >= 1:
                    self.cursor_hz, ticks, started = ticks / (now - started), 0, now
                deadline = max(deadline + period, time.monotonic())
                self.cursor_stop.wait(max(0, deadline - time.monotonic()))
        except Exception as error:
            self.cursor_error = error
            self.cursor_stop.set()
        finally:
            if timer is not None:
                timer.timeEndPeriod(1)

    def freeze_cursor(self):
        """Отменяет прогноз и недоигранное движение при клике, кулаке или потере руки."""
        self.cur_x, self.cur_y = self.mouse.position()
        self.last_set = (int(self.cur_x), int(self.cur_y))
        self.motion.reset(self.last_set)

    def render_cursor(self, now):
        actual = self.mouse.position()
        if math.dist(actual, self.last_set) > 3:
            self.freeze_cursor()
            self.hist.clear()
            return
        x, y = self.motion.advance(now)
        target = (int(round(max(0, min(self.mouse.screen_width - 1, x)))),
                  int(round(max(0, min(self.mouse.screen_height - 1, y)))))
        if target != self.last_set:
            self.mouse.move_to(*target)
            self.last_set = target
        self.hist.append((now, *target, self.pinch_dist))

    def move(self, dx, dy, t):
        actual = self.mouse.position()
        if math.dist(actual, self.last_set) > 3:  # двигали обычной мышью - продолжаем оттуда
            self.freeze_cursor()
            self.hist.clear()
        self.cur_x = max(0.0, min(self.mouse.screen_width - 1.0, self.cur_x + dx))
        self.cur_y = max(0.0, min(self.mouse.screen_height - 1.0, self.cur_y + dy))
        target = (int(round(self.cur_x)), int(round(self.cur_y)))
        if self.cursor_thread is not None:
            self.motion.submit((self.cur_x, self.cur_y), t,
                               predict=not self.resting and self.pinch is None and self._cand is None)
            return
        if target != self.last_set:
            self.mouse.move_to(*target)
            self.last_set = target
        self.hist.append((t, self.cur_x, self.cur_y, self.pinch_dist))

    def rewind(self, t):
        """Вернуть курсор туда, где он был до начала щипка: пальцы, сходясь, слегка дёргают руку."""
        when = self._cand_since - Config.CLICK_REWIND
        approach = next((h[0] for h in reversed(self.hist)
                         if h[3] is not None and h[3] > Config.PINCH_APPROACH), None)
        if approach is not None:
            when = min(when, approach)
        when = max(when, t - 0.4)
        past = next((h for h in reversed(self.hist) if h[0] <= when),
                    self.hist[0] if self.hist else None)
        if past:
            self.cur_x, self.cur_y = past[1], past[2]
            self.last_set = (int(round(self.cur_x)), int(round(self.cur_y)))
            self.mouse.move_to(*self.last_set)
        self.freeze_cursor()

    # ---------------- щипки ----------------

    def detect_pinch(self, w, palm, up):
        """Какой палец касается большого ('index'/'middle'/'ring'/None), с защитой от мигания."""
        tips = {"index": INDEX_TIP, "middle": MIDDLE_TIP, "ring": RING_TIP, "pinky": PINKY_TIP}
        d = {f: d3(w[THUMB_TIP], w[tip]) / palm for f, tip in tips.items()}
        self.touch = d
        self.pinch_dist = min(d[f] for f in ("index", "middle", "ring"))
        scale = self.touch_scale
        pinch_on, pinch_off = self.pinch_on * scale, self.pinch_off * scale
        if self.pinch_rearm:
            if self.pinch_dist >= pinch_off:
                self.pinch_rearm = False
            else:
                return None
        if self.pinch and d[self.pinch] < pinch_off:
            raw = self.pinch                       # уже зажатый щипок держим до порога отпускания
        else:
            # начать щипок можно только с поднятыми остальными пальцами - не путается с кулаком
            allowed = {"index": up["middle"] or up["ring"] or up["pinky"],
                       "middle": up["index"] or up["ring"] or up["pinky"],
                       "ring": up["index"] and up["middle"] and up["pinky"]}
            ok = {f: d[f] for f in allowed if allowed[f]}
            best = min(ok, key=ok.get) if ok else None
            raw = best if best and ok[best] < pinch_on else None
        if raw == self._cand:
            self._cand_count += 1
        else:
            self._cand, self._cand_count, self._cand_since = raw, 1, self._now
        if self._cand_count >= Config.DEBOUNCE_FRAMES and self._now - self._cand_since >= 0.025:
            self.pinch = self._cand
        return self.pinch

    # ---------------- главный цикл кадра ----------------

    def _slow_mode_check(self, t):
        """Linux-валидация: резкий скачок центра ладони = чужая рука."""
        palm_norm_x = self._palm_norm[0]
        palm_norm_y = self._palm_norm[1]
        jump = 0.0
        if not self.slow_mode:
            self.is_hand_rejected = False
            self.prev_palm_center_norm = (palm_norm_x, palm_norm_y)
            self.prev_palm_time = t
            return False
        if self.prev_palm_center_norm is not None:
            dx = palm_norm_x - self.prev_palm_center_norm[0]
            dy = palm_norm_y - self.prev_palm_center_norm[1]
            jump = math.hypot(dx, dy)
            dt = max(1e-4, t - (self.prev_palm_time or t))
            speed = jump / dt
            is_dist_excess = jump > Config.MAX_HAND_JUMP_DIST_FRAME
            is_speed_excess = dt >= 0.015 and speed > Config.MAX_HAND_JUMP_SPEED
            if is_dist_excess or is_speed_excess:
                self.is_hand_rejected = True
                self.stable_frames_count = 0
                if self.left_down:
                    self.mouse.stop_drag()
                    self.left_down = self.frozen = False
                self.prev_palm_center_norm = (palm_norm_x, palm_norm_y)
                self.prev_palm_time = t
                self._last_jump = jump
                return True
            self.stable_frames_count += 1
            if self.stable_frames_count >= Config.SLOW_MODE_STABILITY_FRAMES:
                self.is_hand_rejected = False
        else:
            self.stable_frames_count = 1
            self.is_hand_rejected = False
        self.prev_palm_center_norm = (palm_norm_x, palm_norm_y)
        self.prev_palm_time = t
        self._last_jump = jump
        return self.is_hand_rejected

    @cursor_locked
    def update(self, lm, wlm, t, frame_size, landmarks_px=None, palm_scale_px=None):
        """Ориентиры своей руки -> действие мыши, возвращает название жеста."""
        if self.paused:
            self.release()
            return "PAUSED"
        if not valid_landmarks(lm, wlm, frame_size):
            self.release()
            return "HAND UNCERTAIN"
        fw, fh = frame_size
        self._now = t
        w = [(p.x, p.y, p.z) for p in wlm]
        palm3 = d3(w[0], w[9]) or 1e-6
        up = {}
        for f in FINGER_JOINTS:
            was_up = self.finger_up.get(f)
            margin = 8 if was_up is True else -8 if was_up is False else 0
            up[f] = bend(w, f) < self.max_bend + margin
        self.finger_up = up
        pinch = self.detect_pinch(w, palm3, up)
        started = pinch is not None and pinch != self.prev_pinch
        self.prev_pinch = pinch

        img = [(p.x * fw, p.y * fh) for p in lm]
        ratio = px_per_meter(lm, w, frame_size)
        self.px_per_m = ratio if self.px_per_m is None else self.px_per_m + Config.PALM_DEPTH_SMOOTH * (ratio - self.px_per_m)

        # --- глубина: solvePnP, зоны, Z-Push, автокомпенсация DPI ---
        self._palm_norm = (sum(lm[i].x for i in PALM_POINTS) / 5, sum(lm[i].y for i in PALM_POINTS) / 5)
        if landmarks_px is not None and palm_scale_px is not None:
            self.depth_data = self.depth.estimate(landmarks_px, palm_scale_px)
        z_comp = self.depth_data.z_comp_multiplier if self.depth_data is not None else 1.0

        # --- валидация "та ли это рука" (slow mode) ---
        if self._slow_mode_check(t):
            self.release()
            return "REJECTED_HAND"

        cx = sum(img[i][0] for i in PALM_POINTS) / 5         # центр ладони почти не смещается при щипке
        cy = sum(img[i][1] for i in PALM_POINTS) / 5
        if self.missing_since is not None and t - self.missing_since <= 0.12:
            self.fx, self.fy = OneEuro(), OneEuro()
            self.out, self.prev = (cx, cy), None
            self.resting, self.slow_since, self.start_t = True, t, t - Config.WARMUP
        self.missing_since = None
        fx, fy = self.fx(cx, t), self.fy(cy, t)
        fx, fy = self.stick(fx, fy, t, palm3 * self.px_per_m)
        ddx, ddy = (fx - self.prev[0], fy - self.prev[1]) if self.prev else (0.0, 0.0)
        if t - self.start_t < Config.WARMUP:
            ddx = ddy = 0.0
        self.prev = (fx, fy)
        gain = self.dpi / Config.INCH / self.px_per_m * z_comp   # пикселей экрана на пиксель кадра
        dx, dy = ddx * gain, ddy * gain
        moved_m = math.hypot(ddx, ddy) / self.px_per_m

        # --- воздушный клик Z-Push (macOS) ---
        if (self.depth_data is not None and self.depth_data.is_z_push
                and pinch is None and self._cand is None):
            self.freeze_cursor()
            if self.left_down:
                self.mouse.stop_drag()
                self.left_down = self.frozen = False
            self.rewind(t)
            self.mouse.left_click()
            self.freeze_until = t + 0.3
            return "Z-PUSH CLICK"

        if pinch == "ring":
            self.freeze_cursor()
            if self.left_down:
                self.mouse.stop_drag()
                self.left_down = self.frozen = False
            if started:
                self.rewind(t)
                self.mouse.double_click()
                self.freeze_until = t + 0.3
            return "DOUBLE CLICK"

        if pinch is None and not any(up.values()):
            self.freeze_cursor()
            if self.left_down:
                self.mouse.stop_drag()
                self.left_down = self.frozen = False
            self.scroll_anchor = None
            return "CLUTCH"                                 # кулак: "подняли мышь"

        if pinch is None and up["index"] and up["middle"] and not up["ring"] and not up["pinky"]:
            self.freeze_cursor()
            return self.scroll(fy, palm3 * self.px_per_m, t)
        self.scroll_anchor = None

        gesture = "MOVE"
        if pinch == "index" and not self.left_down:
            self.rewind(t)
            self.mouse.start_drag()
            self.left_down, self.frozen, self.drag_acc = True, True, 0.0
        elif pinch != "index" and self.left_down:
            self.freeze_cursor()
            self.mouse.stop_drag()
            self.left_down = self.frozen = False
            self.freeze_until = t + 0.1
        if pinch == "middle" and started:
            self.rewind(t)
            self.mouse.right_click()
            self.freeze_until = t + 0.3
        if self.left_down:
            # пока рука почти не двигается, курсор стоит - клик попадает точно в цель;
            # повели руку дальше порога - начинается перетаскивание
            if self.frozen:
                self.drag_acc += moved_m
                self.frozen = self.drag_acc < Config.DRAG_START_M
            gesture = "CLICK" if self.frozen else "DRAG"
        elif pinch == "middle":
            gesture = "RIGHT CLICK"
        if self.frozen or t < self.freeze_until:
            self.freeze_cursor()
            return gesture
        if self._cand is not None and self.pinch is None:
            self.freeze_cursor()              # ждём подтверждение щипка, не предсказываем клик
            return "PINCH?"
        self.move(dx, dy, t)
        return gesture

    def stick(self, x, y, t, palm_px):
        """Залипание в покое: неподвижная рука не дрожит курсором, движение - без потерь."""
        speed = math.hypot(self.fx.dx or 0.0, self.fy.dx or 0.0) / max(palm_px, 1e-6)
        dt = max(0.0, t - self.stick_t) if self.stick_t is not None else 0.0
        self.stick_t = t
        if self.out is None:
            self.start_t = t
        if t - self.start_t < Config.WARMUP:
            # рука только появилась: фильтр ещё сходится - точку покоя ставим, когда он успокоится
            self.out, self.resting, self.slow_since = (x, y), True, t
            self.motion_bias = (0.0, 0.0)
        elif self.resting:
            if math.dist((x, y), self.out) > self.deadband * palm_px:
                self.motion_bias = (x - self.out[0], y - self.out[1])
                self.resting, self.slow_since = False, t
        else:
            decay = math.exp(-dt / 0.035)
            self.motion_bias = tuple(v * decay for v in self.motion_bias)
            self.out = (x - self.motion_bias[0], y - self.motion_bias[1])
            if speed > self.rest_speed:
                self.slow_since = t
            elif t - self.slow_since > Config.REST_TIME:
                self.resting = True
        return self.out

    def scroll(self, y, palm_px, t):
        """V-джойстик: скорость прокрутки зависит от того, насколько рука выше/ниже исходной точки."""
        if self.scroll_anchor is None:
            self.scroll_anchor, self.scroll_t, self.scroll_acc = y, t, 0.0
            return "SCROLL"
        dt, self.scroll_t = t - self.scroll_t, t
        off = (self.scroll_anchor - y) / max(palm_px, 1e-6)
        excess = max(0.0, abs(off) - Config.SCROLL_DEADZONE)
        self.scroll_acc += math.copysign(excess, off) * self.scroll_rate * dt
        amount = int(self.scroll_acc)
        if amount:
            self.mouse.scroll(amount)
            self.scroll_acc -= amount
        return "SCROLL " + ("UP" if off > Config.SCROLL_DEADZONE
                            else "DOWN" if off < -Config.SCROLL_DEADZONE else "")

    # ---------------- рабочие столы (двуручный взмах) ----------------

    def desktop_swipe(self, to_next: bool):
        """Переключение виртуального рабочего стола: платформенные комбинации."""
        import pyautogui
        try:
            if Config.IS_WIN:
                pyautogui.hotkey("winleft", "ctrl", "right" if to_next else "left")
            elif Config.IS_MAC:
                pyautogui.hotkey("ctrl", "right" if to_next else "left")
            else:  # GNOME / большинство сред
                pyautogui.hotkey("ctrl", "alt", "right" if to_next else "left")
        except Exception:
            pass
