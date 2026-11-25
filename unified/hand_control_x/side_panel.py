"""Боковая панель "DEPTH & ANALOG DECK" - визуал macOS-версии + ползунки Linux.

Регуляторы: DPI (настоящий, 400-2500), дистанция клика (масштаб порогов щипка 0.5x-2.0x),
живой датчик зазора пальцев, секция 3D-глубины с радаром, переключатели
Авто-DPI / Z-Push / Slow-режим / Прогноз, мастер-тумблер «ИИ-ассистент» (голос),
пресеты и сброс. Настройки пишутся через Controller.

Производительность: статика панели (фон, карточки, подписи, деления) рисуется один раз
на высоту окна и копируется буфером; текст - через спрайт-кэш common.draw_label.
"""
import time
from typing import Optional

import cv2
import numpy as np

from .common import draw_label
from .config import Config


def _round_rect(img, x1, y1, x2, y2, color, radius, thickness=-1):
    """Скруглённый прямоугольник: cv2 не умеет, собираем из линий и дуг."""
    r = max(0, min(int(radius), (x2 - x1) // 2, (y2 - y1) // 2))
    if thickness < 0:
        cv2.rectangle(img, (x1 + r, y1), (x2 - r, y2), color, -1)
        cv2.rectangle(img, (x1, y1 + r), (x2, y2 - r), color, -1)
        for cx in (x1 + r, x2 - r):
            for cy in (y1 + r, y2 - r):
                cv2.circle(img, (cx, cy), r, color, -1, cv2.LINE_AA)
        return
    cv2.line(img, (x1 + r, y1), (x2 - r, y1), color, thickness, cv2.LINE_AA)
    cv2.line(img, (x1 + r, y2), (x2 - r, y2), color, thickness, cv2.LINE_AA)
    cv2.line(img, (x1, y1 + r), (x1, y2 - r), color, thickness, cv2.LINE_AA)
    cv2.line(img, (x2, y1 + r), (x2, y2 - r), color, thickness, cv2.LINE_AA)
    cv2.ellipse(img, (x1 + r, y1 + r), (r, r), 180, 0, 90, color, thickness, cv2.LINE_AA)
    cv2.ellipse(img, (x2 - r, y1 + r), (r, r), 270, 0, 90, color, thickness, cv2.LINE_AA)
    cv2.ellipse(img, (x1 + r, y2 - r), (r, r), 90, 0, 90, color, thickness, cv2.LINE_AA)
    cv2.ellipse(img, (x2 - r, y2 - r), (r, r), 0, 0, 90, color, thickness, cv2.LINE_AA)


def _gradient(width: int, start, end) -> np.ndarray:
    t = np.linspace(0.0, 1.0, max(1, width), dtype=np.float32)[:, None]
    arr = np.array(start, np.float32) * (1 - t) + np.array(end, np.float32) * t
    return arr.astype(np.uint8)[None, :, :]


def _wheel_delta(flags: int) -> float:
    """Шаг колеса в "щелчках" (120 единиц). Не во всех сборках OpenCV есть getMouseWheelDelta."""
    getter = getattr(cv2, "getMouseWheelDelta", None)
    if getter is not None:
        try:
            return getter(flags) / 120.0
        except Exception:
            pass
    d = (flags >> 16) & 0xFFFF
    if d >= 0x8000:
        d -= 0x10000
    return d / 120.0


class SidePanel:
    def __init__(self, ctrl, panel_w: int = Config.SIDEBAR_WIDTH):
        self.ctrl = ctrl
        self.panel_w = panel_w

        self.dpi_min, self.dpi_max = Config.DPI_MIN, Config.DPI_MAX
        self.scale_min, self.scale_max = Config.TOUCH_SCALE_MIN, Config.TOUCH_SCALE_MAX

        self.active_slider: Optional[str] = None
        self.is_dragging = False

        self.status_msg = "Система активна"
        self.status_time = time.time()

        # Палитра BGR (macOS)
        self.COLOR_BG_TOP = (27, 29, 35)
        self.COLOR_BG_BOTTOM = (16, 18, 22)
        self.COLOR_CARD = (25, 28, 34)
        self.COLOR_CARD_BORDER = (43, 48, 58)
        self.COLOR_PANEL_BORDER = (48, 54, 66)
        self.COLOR_CYAN = (255, 205, 10)
        self.COLOR_EMERALD = (80, 230, 120)
        self.COLOR_WHITE = (245, 246, 250)
        self.COLOR_GRAY = (138, 145, 160)
        self.COLOR_MUTED = (96, 104, 118)
        self.COLOR_TRACK = (11, 13, 17)
        self.COLOR_TRACK_BORDER = (52, 58, 70)
        self.COLOR_CHIP = (34, 38, 47)
        self.COLOR_CHIP_BORDER = (56, 62, 76)

        self.dpi_presets = [("600", 600), ("1000", 1000), ("1500", 1500), ("2000", 2000)]
        self.dist_presets = [("Плотное", 0.7), ("Норма", 1.0), ("Лёгкое", 1.4)]

        self._base_cache = {}
        self._grad_cache = {}
        self._mask_cache = {}

    # ---------------- раскладка ----------------

    def _get_layout(self, height: int):
        s = max(0.85, height / 480.0)

        def Y(v):
            return int(v * s)

        return {
            "scale": s,
            "card_x1": 10, "card_x2": self.panel_w - 10,
            "x1": 22, "x2": self.panel_w - 22,
            "track_x1": 22, "track_x2": self.panel_w - 22, "track_w": self.panel_w - 44,
            "card1": (10, Y(54), self.panel_w - 10, Y(138)),
            "dpi_title_y": Y(60), "dpi_value_y": Y(57),
            "dpi_y": Y(82), "dpi_h": max(8, Y(10)),
            "dpi_ticks_y": Y(94),
            "dpi_presets_y": Y(106), "chip_h": max(14, Y(18)),
            "card2": (10, Y(146), self.panel_w - 10, Y(264)),
            "dist_title_y": Y(152), "dist_value_y": Y(149),
            "dist_y": Y(174), "dist_h": max(8, Y(10)),
            "dist_ticks_y": Y(186),
            "dist_presets_y": Y(198),
            "live_label_y": Y(224),
            "live_y": Y(236), "live_h": max(10, Y(12)),
            "card3": (10, Y(270), self.panel_w - 10, Y(360)),
            "depth_title_y": Y(276), "depth_value_y": Y(273),
            "radar_y": Y(292), "radar_h": Y(60),
            "toggle1_y": Y(368), "toggle2_y": Y(390), "toggle3_y": Y(412),
            "toggle_h": max(16, Y(20)),
            "reset_y": Y(436), "reset_h": max(16, Y(20)),
            "hint_y": Y(458),
        }

    # ---------------- мышь ----------------

    def handle_mouse_event(self, event: int, x: int, y: int, flags: int, panel_h: int) -> bool:
        layout = self._get_layout(panel_h)
        track_x1, track_w = layout["track_x1"], layout["track_w"]
        changed = False
        ctrl = self.ctrl

        def pos_to(rel_widget) -> float:
            return max(0.0, min(1.0, (x - track_x1) / float(track_w)))

        if event == cv2.EVENT_MOUSEMOVE:
            if self.is_dragging and self.active_slider:
                rel_x = pos_to(None)
                if self.active_slider == "dpi":
                    ctrl.set_dpi(self.dpi_min + rel_x * (self.dpi_max - self.dpi_min))
                elif self.active_slider == "dist":
                    ctrl.set_touch_scale(self.scale_min + rel_x * (self.scale_max - self.scale_min))
                changed = True

        elif event == cv2.EVENT_MOUSEWHEEL:
            delta = _wheel_delta(flags)
            if layout["dpi_y"] - 14 <= y <= layout["dpi_y"] + 24 and 0 <= x <= self.panel_w:
                step = 50 if delta > 0 else -50
                ctrl.set_dpi(ctrl.dpi + step)
                self._flash(f"DPI: {ctrl.dpi}")
                changed = True
            elif layout["dist_y"] - 14 <= y <= layout["dist_y"] + 24 and 0 <= x <= self.panel_w:
                step = 0.05 if delta > 0 else -0.05
                ctrl.set_touch_scale(ctrl.touch_scale + step)
                self._flash(f"Порог: {ctrl.touch_scale:.2f}x")
                changed = True

        elif event == cv2.EVENT_LBUTTONDOWN:
            dpi_y, dist_y = layout["dpi_y"], layout["dist_y"]
            if dpi_y - 9 <= y <= dpi_y + 17:
                self.active_slider, self.is_dragging = "dpi", True
                ctrl.set_dpi(self.dpi_min + pos_to(None) * (self.dpi_max - self.dpi_min))
                changed = True
            elif dist_y - 9 <= y <= dist_y + 17:
                self.active_slider, self.is_dragging = "dist", True
                ctrl.set_touch_scale(self.scale_min + pos_to(None) * (self.scale_max - self.scale_min))
                changed = True

            dpi_py, dist_py, chip_h = (layout["dpi_presets_y"], layout["dist_presets_y"],
                                       layout["chip_h"])
            if dpi_py <= y <= dpi_py + chip_h:
                chip_w = (track_w - 18) // 4
                for i, (_label, val) in enumerate(self.dpi_presets):
                    bx = track_x1 + i * (chip_w + 6)
                    if bx <= x <= bx + chip_w:
                        ctrl.set_dpi(val)
                        self._flash(f"DPI: {val}")
                        changed = True
                        break
            elif dist_py <= y <= dist_py + chip_h:
                chip_w = (track_w - 12) // 3
                for i, (_label, val) in enumerate(self.dist_presets):
                    bx = track_x1 + i * (chip_w + 6)
                    if bx <= x <= bx + chip_w:
                        ctrl.set_touch_scale(val)
                        self._flash(f"Порог: {val:.2f}x")
                        changed = True
                        break

            for row_y, actions in (
                    (layout["toggle1_y"], ("auto_dpi", "z_push")),
                    (layout["toggle2_y"], ("slow", "predict")),
                    (layout["toggle3_y"], ("ai",))):
                if row_y <= y <= row_y + layout["toggle_h"]:
                    toggle_w = (track_w - 8) // 2
                    if len(actions) == 1:
                        which = actions[0] if track_x1 <= x <= track_x1 + track_w else None
                    elif track_x1 <= x <= track_x1 + toggle_w:
                        which = actions[0]
                    elif track_x1 + toggle_w + 8 <= x <= track_x1 + track_w:
                        which = actions[1]
                    else:
                        which = None
                    if which == "auto_dpi":
                        ctrl.set_auto_dpi_depth(not ctrl.depth.auto_dpi_depth_comp)
                        changed = True
                    elif which == "z_push":
                        ctrl.set_z_push(not ctrl.depth.z_push_enabled)
                        changed = True
                    elif which == "slow":
                        ctrl.set_slow_mode(not ctrl.slow_mode)
                        changed = True
                    elif which == "predict":
                        ctrl.set_prediction(not ctrl.prediction_on)
                        changed = True
                    elif which == "ai":
                        ctrl.set_ai(not ctrl.ai_on)
                        self._flash(f"ИИ: {'включён' if ctrl.ai_on else 'выключен'}")
                        changed = True

            reset_y, reset_h = layout["reset_y"], layout["reset_h"]
            if reset_y <= y <= reset_y + reset_h and track_x1 <= x <= track_x1 + track_w:
                ctrl.set_dpi(Config.DPI_DEFAULT)
                ctrl.set_touch_scale(Config.TOUCH_SCALE_DEFAULT)
                ctrl.set_scroll_rate(Config.SCROLL_RATE)
                ctrl.set_auto_dpi_depth(True)
                ctrl.set_z_push(True)
                ctrl.set_slow_mode(False)
                ctrl.set_prediction(True)
                self._flash("Сброс к умолчанию")
                changed = True

        elif event == cv2.EVENT_LBUTTONUP:
            if self.is_dragging:
                self.is_dragging = False
                self.active_slider = None
                changed = True

        return changed

    def _flash(self, msg: str):
        self.status_msg, self.status_time = msg, time.time()

    # ---------------- статика панели ----------------

    def _base(self, height: int) -> np.ndarray:
        base = self._base_cache.get(height)
        if base is not None:
            return base
        img = np.empty((height, self.panel_w, 3), np.uint8)
        t = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
        ramp = np.array(self.COLOR_BG_TOP, np.float32) * (1 - t) + \
            np.array(self.COLOR_BG_BOTTOM, np.float32) * t
        img[:] = ramp[:, None, :]
        layout = self._get_layout(height)
        s = layout["scale"]
        x1, x2, tx1, tx2 = layout["x1"], layout["x2"], layout["track_x1"], layout["track_x2"]
        track_w = layout["track_w"]

        cv2.line(img, (0, 0), (0, height), self.COLOR_PANEL_BORDER, 2)

        # шапка
        draw_label(img, "AIR MOUSE X", (x1, int(12 * s)), 17, self.COLOR_CYAN)
        draw_label(img, "DEPTH & ANALOG DECK", (x1, int(33 * s)), 11, self.COLOR_MUTED)
        cv2.line(img, (x1, int(48 * s)), (x2, int(48 * s)), self.COLOR_CARD_BORDER, 1)

        # карточки и подписи секций
        for card_y1, card_y2 in ((layout["card1"][1], layout["card1"][3]),
                                 (layout["card2"][1], layout["card2"][3]),
                                 (layout["card3"][1], layout["card3"][3])):
            _round_rect(img, 10, card_y1, self.panel_w - 10, card_y2, self.COLOR_CARD, 10)
            _round_rect(img, 10, card_y1, self.panel_w - 10, card_y2, self.COLOR_CARD_BORDER, 10, 1)
        draw_label(img, "DPI ЧУВСТВИТЕЛЬНОСТЬ", (x1, layout["dpi_title_y"]), 12, self.COLOR_WHITE)
        draw_label(img, "ДИСТАНЦИЯ КЛИКА", (x1, layout["dist_title_y"]), 12, self.COLOR_WHITE)
        draw_label(img, "3D ДИСТАНЦИЯ (DEPTH)", (x1, layout["depth_title_y"]), 12, self.COLOR_WHITE)

        # дорожки ползунков: углубление + светлая кромка
        for y, h in ((layout["dpi_y"], layout["dpi_h"]), (layout["dist_y"], layout["dist_h"])):
            _round_rect(img, tx1, y, tx2, y + h, self.COLOR_TRACK, h // 2)
            _round_rect(img, tx1, y, tx2, y + h, self.COLOR_TRACK_BORDER, h // 2, 1)
            cv2.line(img, (tx1 + 4, y + 1), (tx2 - 4, y + 1), (7, 8, 10), 1)

        # деления и подписи
        for values, y_track, y_ticks, lo, hi in (
                ((400, 1000, 1600, 2500), layout["dpi_y"], layout["dpi_ticks_y"],
                 self.dpi_min, self.dpi_max),
                ((0.5, 1.0, 1.5, 2.0), layout["dist_y"], layout["dist_ticks_y"],
                 self.scale_min, self.scale_max)):
            for val in values:
                tx = tx1 + int((val - lo) / (hi - lo) * track_w)
                cv2.line(img, (tx, y_track + layout["dpi_h"] + 2), (tx, y_track + layout["dpi_h"] + 5),
                         (104, 112, 126), 1, cv2.LINE_AA)
                label = f"{val:g}" if isinstance(val, float) else str(val)
                draw_label(img, label, (tx, y_ticks), 10, self.COLOR_MUTED, anchor="center")

        # чипы пресетов (подсветка выбранного - динамическая)
        chip_h = layout["chip_h"]
        dpi_chip_w = (track_w - 18) // 4
        for i, (label, _val) in enumerate(self.dpi_presets):
            bx = tx1 + i * (dpi_chip_w + 6)
            _round_rect(img, bx, layout["dpi_presets_y"], bx + dpi_chip_w,
                        layout["dpi_presets_y"] + chip_h, self.COLOR_CHIP, 7)
            _round_rect(img, bx, layout["dpi_presets_y"], bx + dpi_chip_w,
                        layout["dpi_presets_y"] + chip_h, self.COLOR_CHIP_BORDER, 7, 1)
            draw_label(img, label, (bx + dpi_chip_w // 2, layout["dpi_presets_y"] + 2),
                       10, self.COLOR_GRAY, anchor="center")
        dist_chip_w = (track_w - 12) // 3
        for i, (label, _val) in enumerate(self.dist_presets):
            bx = tx1 + i * (dist_chip_w + 6)
            _round_rect(img, bx, layout["dist_presets_y"], bx + dist_chip_w,
                        layout["dist_presets_y"] + chip_h, self.COLOR_CHIP, 7)
            _round_rect(img, bx, layout["dist_presets_y"], bx + dist_chip_w,
                        layout["dist_presets_y"] + chip_h, self.COLOR_CHIP_BORDER, 7, 1)
            draw_label(img, label, (bx + dist_chip_w // 2, layout["dist_presets_y"] + 2),
                       10, self.COLOR_GRAY, anchor="center")

        # живой датчик зазора: пустая дорожка
        live_y, live_h = layout["live_y"], layout["live_h"]
        draw_label(img, "ЗАЗОР ПАЛЬЦЕВ", (x1, layout["live_label_y"]), 9, self.COLOR_MUTED)
        _round_rect(img, tx1, live_y, tx2, live_y + live_h, (13, 15, 19), live_h // 2)
        _round_rect(img, tx1, live_y, tx2, live_y + live_h, self.COLOR_TRACK_BORDER, live_h // 2, 1)

        # сброс
        reset_y, reset_h = layout["reset_y"], layout["reset_h"]
        _round_rect(img, tx1, reset_y, tx2, reset_y + reset_h, (36, 40, 49), reset_h // 2)
        _round_rect(img, tx1, reset_y, tx2, reset_y + reset_h, (62, 68, 82), reset_h // 2, 1)
        draw_label(img, "СБРОС ПО УМОЛЧАНИЮ", (tx1 + track_w // 2, reset_y + 3), 11,
                   (226, 230, 238), anchor="center")

        if len(self._base_cache) > 6:
            self._base_cache.clear()
        self._base_cache[height] = img
        return img

    def _grad(self, key, width, start, end):
        grad = self._grad_cache.get(key)
        if grad is None or grad.shape[1] != width:
            grad = _gradient(width, start, end)
            self._grad_cache[key] = grad
        return grad

    def _track_mask(self, width: int, h: int) -> np.ndarray:
        """Маска скруглённой дорожки: заливка градиентом не залезает в углы."""
        key = (width, h)
        mask = self._mask_cache.get(key)
        if mask is None:
            shape = np.zeros((h, width), np.uint8)
            _round_rect(shape, 0, 0, width - 1, h - 1, 255, max(1, h // 2))
            mask = shape.astype(bool)
            self._mask_cache[key] = mask
        return mask

    # ---------------- динамика ----------------

    def _knob(self, img, cx, cy, accent, active):
        r = 9
        cv2.circle(img, (cx + 1, cy + 2), r + 1, (8, 9, 12), -1, cv2.LINE_AA)
        if active:
            cv2.circle(img, (cx, cy), r + 4, tuple(int(c * 0.7) for c in accent), 1, cv2.LINE_AA)
        cv2.circle(img, (cx, cy), r, (98, 106, 124) if active else (72, 78, 92), -1, cv2.LINE_AA)
        cv2.circle(img, (cx, cy), r, accent, 2, cv2.LINE_AA)
        cv2.ellipse(img, (cx, cy), (r - 3, r - 3), 180, 0, 180, (170, 178, 194), 1, cv2.LINE_AA)
        cv2.line(img, (cx, cy - 3), (cx, cy + 3), (255, 255, 255) if active else accent, 2, cv2.LINE_AA)

    def _fill_track(self, panel, tx1, y, h, track_w, fill_w, grad):
        """Заливка дорожки по маске скругления (углы не пачкаются)."""
        h, fill_w = int(h), int(fill_w)
        if fill_w <= 0 or h <= 0:
            return
        mask = self._track_mask(track_w, h)[:, :fill_w]
        region = panel[y:y + h, tx1:tx1 + fill_w]
        region[mask] = np.broadcast_to(grad[:, :fill_w], (h, fill_w, 3))[mask]

    def _slider(self, panel, layout, y, h, t, colors, active):
        """colors: (ключ градиента, акцент, начало градиента, конец градиента)."""
        key, accent, start, end = colors
        tx1, track_w = layout["track_x1"], layout["track_w"]
        y, h = int(y), int(h)
        knob_x = tx1 + int(t * track_w)
        fill_w = max(0, knob_x - tx1)
        grad = self._grad(key, track_w, start, end)
        self._fill_track(panel, tx1, y, h, track_w, fill_w, grad)
        self._knob(panel, knob_x, y + h // 2, accent, active)
        return knob_x

    def _toggle(self, panel, layout, x, y, w, label, state, accent):
        h = layout["toggle_h"]
        bg = (28, 40, 34) if state else (30, 34, 42)
        border = accent if state else self.COLOR_CHIP_BORDER
        _round_rect(panel, x, y, x + w, y + h, bg, h // 2)
        _round_rect(panel, x, y, x + w, y + h, border, h // 2, 1)
        dot_c = accent if state else (78, 84, 98)
        cv2.circle(panel, (x + 12, y + h // 2), 3, dot_c, -1, cv2.LINE_AA)
        if state:
            cv2.circle(panel, (x + 12, y + h // 2), 5, accent, 1, cv2.LINE_AA)
        draw_label(panel, label, (x + w // 2 + 4, y + 3), 10,
                   self.COLOR_WHITE if state else self.COLOR_GRAY, anchor="center")

    def render(self, height: int, radar_img: Optional[np.ndarray] = None) -> np.ndarray:
        ctrl = self.ctrl
        panel = self._base(height).copy()
        layout = self._get_layout(height)
        s = layout["scale"]
        tx1, tx2, track_w = layout["track_x1"], layout["track_x2"], layout["track_w"]

        # DPI
        dpi = ctrl.dpi
        draw_label(panel, str(dpi), (tx2, layout["dpi_value_y"]), 15, self.COLOR_CYAN, anchor="right")
        t_dpi = (dpi - self.dpi_min) / (self.dpi_max - self.dpi_min)
        knob_x = self._slider(panel, layout, layout["dpi_y"], layout["dpi_h"], t_dpi,
                              ("dpi", self.COLOR_CYAN, (150, 118, 8), self.COLOR_CYAN),
                              self.active_slider == "dpi")
        chip_h = layout["chip_h"]
        dpi_chip_w = (track_w - 18) // 4
        for i, (label, val) in enumerate(self.dpi_presets):
            if abs(dpi - val) < 25:
                bx = tx1 + i * (dpi_chip_w + 6)
                _round_rect(panel, bx, layout["dpi_presets_y"], bx + dpi_chip_w,
                            layout["dpi_presets_y"] + chip_h, (44, 56, 70), 7)
                _round_rect(panel, bx, layout["dpi_presets_y"], bx + dpi_chip_w,
                            layout["dpi_presets_y"] + chip_h, self.COLOR_CYAN, 7, 1)
                draw_label(panel, label, (bx + dpi_chip_w // 2, layout["dpi_presets_y"] + 2),
                           10, self.COLOR_WHITE, anchor="center")
        if self.active_slider == "dpi" and self.is_dragging:
            self._bubble(panel, layout, knob_x, layout["dpi_y"], str(dpi))

        # дистанция клика
        tscale = ctrl.touch_scale
        draw_label(panel, f"Порог: {tscale:.2f}x", (tx2, layout["dist_value_y"]), 14,
                   self.COLOR_EMERALD, anchor="right")
        t_dist = (tscale - self.scale_min) / (self.scale_max - self.scale_min)
        knob_dx = self._slider(panel, layout, layout["dist_y"], layout["dist_h"], t_dist,
                               ("dist", self.COLOR_EMERALD, (26, 116, 58), self.COLOR_EMERALD),
                               self.active_slider == "dist")
        dist_chip_w = (track_w - 12) // 3
        for i, (label, val) in enumerate(self.dist_presets):
            if abs(tscale - val) < 0.05:
                bx = tx1 + i * (dist_chip_w + 6)
                _round_rect(panel, bx, layout["dist_presets_y"], bx + dist_chip_w,
                            layout["dist_presets_y"] + chip_h, (34, 58, 42), 7)
                _round_rect(panel, bx, layout["dist_presets_y"], bx + dist_chip_w,
                            layout["dist_presets_y"] + chip_h, self.COLOR_EMERALD, 7, 1)
                draw_label(panel, label, (bx + dist_chip_w // 2, layout["dist_presets_y"] + 2),
                           10, self.COLOR_WHITE, anchor="center")
        if self.active_slider == "dist" and self.is_dragging:
            self._bubble(panel, layout, knob_dx, layout["dist_y"], f"{tscale:.2f}x")

        # живой зазор
        live_y, live_h = layout["live_y"], layout["live_h"]
        live_dist = ctrl.pinch_dist if ctrl.pinch_dist is not None else 0.6
        live_clamped = max(0.0, min(0.75, live_dist))
        marker_x = tx1 + int(live_clamped / 0.75 * track_w)
        pressed = live_dist <= ctrl.pinch_on * tscale
        if pressed:
            grad = self._grad("live_on", track_w, (46, 170, 88), (110, 245, 150))
            status_text, st_col = f"НАЖАТО {live_dist:.2f}", self.COLOR_WHITE
        else:
            grad = self._grad("live_off", track_w, (58, 66, 82), (92, 102, 120))
            status_text, st_col = f"{live_dist:.2f}", (186, 194, 208)
        self._fill_track(panel, tx1, live_y, live_h, track_w, marker_x - tx1, grad)
        cv2.line(panel, (marker_x, live_y - 2), (marker_x, live_y + live_h + 2),
                 (255, 255, 255), 2, cv2.LINE_AA)
        th_x = tx1 + int(min(1.0, (ctrl.pinch_on * tscale) / 0.75) * track_w)
        cv2.line(panel, (th_x, live_y - 2), (th_x, live_y + live_h + 2), (0, 220, 255), 1,
                 cv2.LINE_AA)
        cv2.line(panel, (th_x - 3, live_y - 4), (th_x + 3, live_y - 4), (0, 220, 255), 1)
        draw_label(panel, status_text, (tx2, layout["live_label_y"]), 9, st_col, anchor="right")

        # 3D-глубина
        depth_data = ctrl.depth_data
        depth_str = f"{depth_data.z_cm:.1f} см" if depth_data else "Поиск руки…"
        z_col = self.COLOR_EMERALD if (depth_data and depth_data.depth_zone == "optimal") \
            else self.COLOR_CYAN
        draw_label(panel, depth_str, (tx2, layout["depth_value_y"]), 14, z_col, anchor="right")
        radar_y, radar_h = layout["radar_y"], layout["radar_h"]
        if radar_img is not None:
            panel[radar_y:radar_y + radar_h, tx1:tx2] = cv2.resize(radar_img, (track_w, radar_h))
            _round_rect(panel, tx1 - 1, radar_y - 1, tx2 + 1, radar_y + radar_h + 1,
                        self.COLOR_CARD_BORDER, 6, 1)
        else:
            _round_rect(panel, tx1, radar_y, tx2, radar_y + radar_h, (14, 16, 20), 6)
            draw_label(panel, "нет данных глубины", (tx1 + track_w // 2, radar_y + radar_h // 2 - 6),
                       10, self.COLOR_MUTED, anchor="center")

        # тумблеры 2x2
        toggle_w = (track_w - 8) // 2
        row1, row2 = layout["toggle1_y"], layout["toggle2_y"]
        self._toggle(panel, layout, tx1, row1, toggle_w,
                     f"Авто-DPI {'ON' if ctrl.depth.auto_dpi_depth_comp else 'OFF'}",
                     ctrl.depth.auto_dpi_depth_comp, (60, 160, 210))
        self._toggle(panel, layout, tx1 + toggle_w + 8, row1, toggle_w,
                     f"Z-Push {'ON' if ctrl.depth.z_push_enabled else 'OFF'}",
                     ctrl.depth.z_push_enabled, (70, 210, 120))
        self._toggle(panel, layout, tx1, row2, toggle_w,
                     f"Slow {'ON' if ctrl.slow_mode else 'OFF'}",
                     ctrl.slow_mode, (190, 120, 220))
        self._toggle(panel, layout, tx1 + toggle_w + 8, row2, toggle_w,
                     f"Прогноз {'ON' if getattr(ctrl, 'prediction_on', True) else 'OFF'}",
                     getattr(ctrl, "prediction_on", True), (0, 205, 255))
        ai_on = bool(getattr(ctrl, "ai_on", False))
        self._toggle(panel, layout, tx1, layout["toggle3_y"], track_w,
                     f"ИИ-ассистент {'ON' if ai_on else 'OFF'}", ai_on, (70, 150, 255))

        # статус
        if time.time() - self.status_time < 3:
            draw_label(panel, self.status_msg, (tx1 + track_w // 2, layout["hint_y"]), 10,
                       self.COLOR_EMERALD, anchor="center")
        else:
            draw_label(panel, "колесо: DPI / порог", (tx1 + track_w // 2, layout["hint_y"]), 10,
                       self.COLOR_MUTED, anchor="center")

        return panel

    def _bubble(self, panel, layout, knob_x, track_y, text):
        w, h = 54, 20
        x1 = max(6, min(self.panel_w - w - 6, knob_x - w // 2))
        y1 = int(track_y) - h - 8
        if y1 < 4:
            return
        _round_rect(panel, x1, y1, x1 + w, y1 + h, (12, 14, 18), 6)
        _round_rect(panel, x1, y1, x1 + w, y1 + h, (70, 80, 96), 6, 1)
        draw_label(panel, text, (x1 + w // 2, y1 + 3), 11, self.COLOR_WHITE, anchor="center")
