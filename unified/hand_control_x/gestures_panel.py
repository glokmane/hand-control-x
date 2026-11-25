"""Левая информационная панель жестов (из Linux-версии, в тёмном стиле macOS).

Список жестов, анатомические комбинации, пороги и динамическая подсветка активного.
Панель статична между сменой жеста и настроек, поэтому целый кадр панели кэшируется:
раньше PIL-текст карточек перерисовывался каждый кадр (~15 мс), теперь - только при
изменении состояния (жест, DPI, порог щипка, скорость скролла, прогноз).
"""
from typing import Optional

import cv2
import numpy as np

from .common import draw_label
from .config import Config


class GesturesPanel:
    def __init__(self, width: int = Config.GESTURES_PANEL_WIDTH):
        self.width = width
        self.enabled = True

        self.BG_COLOR = (20, 22, 27)
        self.BORDER_COLOR = (45, 50, 62)
        self.CARD_BG_NORMAL = (28, 31, 38)
        self.CARD_BG_ACTIVE = (38, 48, 44)
        self.TEXT_TITLE = (0, 230, 255)
        self.TEXT_PRIMARY = (240, 242, 245)
        self.TEXT_MUTED = (145, 155, 170)
        self.ACCENT_GREEN = (80, 230, 120)
        self.ACCENT_PURPLE = (220, 90, 220)
        self.ACCENT_BLUE = (255, 170, 50)
        self.ACCENT_YELLOW = (50, 225, 255)
        self.ACCENT_CYAN = (0, 215, 255)
        self.ACCENT_ALERT = (50, 60, 240)

        self._cache = {}

    def _state_key(self, height, gesture, ctrl):
        flags = (gesture in ("MOVE", "PINCH?"),
                 gesture in ("CLICK", "DRAG"),
                 gesture == "RIGHT CLICK",
                 gesture == "DOUBLE CLICK",
                 gesture.startswith("SCROLL"),
                 gesture.startswith("ZOOM"),
                 gesture == "CLUTCH",
                 gesture == "Z-PUSH CLICK",
                 gesture == "REJECTED_HAND",
                 gesture in ("GRAB WINDOW", "MOVE WINDOW", "SWIPE NEXT DESKTOP", "SWIPE PREV DESKTOP"))
        return (height, flags,
                ctrl.dpi if ctrl else Config.DPI_DEFAULT,
                round(ctrl.pinch_on * ctrl.touch_scale, 2) if ctrl else 0.0,
                ctrl.scroll_rate if ctrl else Config.SCROLL_RATE,
                bool(getattr(ctrl, "prediction_on", True)))

    def image(self, height: int, gesture: str, ctrl=None) -> np.ndarray:
        key = self._state_key(height, gesture, ctrl)
        img = self._cache.get(key)
        if img is None:
            img = np.full((height, self.width, 3), self.BG_COLOR, np.uint8)
            self._draw(img, height, gesture, ctrl)
            if len(self._cache) > 16:
                self._cache.clear()
            self._cache[key] = img
        return img

    def render(self, canvas: np.ndarray, height: int, gesture: str, ctrl=None) -> None:
        if not self.enabled:
            return
        canvas[:height, :self.width] = self.image(height, gesture, ctrl)

    def _draw(self, canvas: np.ndarray, height: int, gesture: str, ctrl) -> None:
        panel_w = self.width
        cv2.line(canvas, (panel_w - 1, 0), (panel_w - 1, height), self.BORDER_COLOR, 1)

        draw_label(canvas, "ЖЕСТЫ & СВОЙСТВА", (14, 12), 15, self.TEXT_TITLE)
        draw_label(canvas, "Справка по управлению рукой", (14, 34), 11, self.TEXT_MUTED)
        cv2.line(canvas, (12, 52), (panel_w - 14, 52), self.BORDER_COLOR, 1)

        is_move = gesture in ("MOVE", "PINCH?")
        is_lmb = gesture in ("CLICK", "DRAG")
        is_rmb = gesture == "RIGHT CLICK"
        is_dbl = gesture == "DOUBLE CLICK"
        is_scroll = gesture.startswith("SCROLL")
        is_zoom = gesture.startswith("ZOOM")
        is_clutch = gesture == "CLUTCH"
        is_zpush = gesture == "Z-PUSH CLICK"
        is_rejected = gesture == "REJECTED_HAND"
        pred_on = bool(getattr(ctrl, "prediction_on", True))

        dpi = ctrl.dpi if ctrl else Config.DPI_DEFAULT
        cards = [
            ("1. ПЕРЕМЕЩЕНИЕ КУРСОРА", "Ладонь (открытая кисть)", [
                "Центр 5 пястных суставов",
                "1-Euro + прогноз 60 мс" if pred_on else "1-Euro, прогноз выключен",
                f"DPI {dpi} · залипание (deadband)",
            ], self.ACCENT_CYAN, is_move),
            ("2. ЛКМ / ЗАХВАТ (DRAG)", "Большой + Указательный", [
                f"Порог щипка < {ctrl.pinch_on * ctrl.touch_scale:.2f}" if ctrl else "Порог щипка 3D",
                "Drag: движение > 1.2 см",
                "Отмотка курсора при клике",
            ], self.ACCENT_GREEN, is_lmb),
            ("3. ПКМ / ДВОЙНОЙ КЛИК", "Большой + Средний / Безымянный", [
                "Средний: контекстное меню",
                "Безымянный: двойной клик",
                "Дебаунс 2 кадра",
            ], self.ACCENT_PURPLE, is_rmb or is_dbl),
            ("4. СКРОЛЛ (V-ДЖОЙСТИК)", "Указательный + Средний вверх", [
                "Скорость = отклонение от точки",
                "Мёртвая зона без прокрутки",
                f"Скорость {ctrl.scroll_rate if ctrl else Config.SCROLL_RATE}/с",
            ], self.ACCENT_BLUE, is_scroll),
            ("5. ЗУМ / ОКНА / СТОЛЫ", "Две руки", [
                "Щипок+щипок: масштаб Ctrl+колесо",
                "Кулак+кулак: перенос окна",
                "Взмах ладонями: рабочий стол",
            ], self.ACCENT_YELLOW, is_zoom or gesture in ("GRAB WINDOW", "MOVE WINDOW",
                                                          "SWIPE NEXT DESKTOP", "SWIPE PREV DESKTOP")),
            ("6. ВОЗДУШНЫЙ КЛИК Z-PUSH", "Толчок руки вперёд", [
                f"Скорость Z <= {Config.Z_PUSH_VELOCITY_TH:.0f} см/с",
                "solvePnP + 1-Euro глубина",
                "Кулак: «поднять мышь»",
            ], (0, 240, 255), is_zpush or is_clutch),
            ("7. ЗАЩИТА ОТ ЧУЖОЙ РУКИ", "Slow-режим (панель справа)", [
                "Скачок центра > 14% кадра",
                "4 кадра стабильности на возврат",
                "Трекинг до 4 рук (HandLock)",
            ], self.ACCENT_ALERT, is_rejected),
        ]

        y = 56
        card_h, step = 54, 58
        for title, combo, props, color, is_active in cards:
            bg = self.CARD_BG_ACTIVE if is_active else self.CARD_BG_NORMAL
            cv2.rectangle(canvas, (12, y), (panel_w - 14, y + card_h), bg, -1)
            cv2.rectangle(canvas, (12, y), (panel_w - 14, y + card_h),
                          color if is_active else self.BORDER_COLOR, 1)
            if is_active:
                cv2.line(canvas, (12, y), (12, y + card_h), color, 3)
            draw_label(canvas, title, (20, y + 2), 11, color if is_active else self.TEXT_PRIMARY)
            draw_label(canvas, combo, (20, y + 14), 9, self.TEXT_MUTED)
            for j, prop in enumerate(props[:3]):
                draw_label(canvas, "· " + prop, (26, y + 26 + j * 9), 8, self.TEXT_MUTED)
            y += step

        # Подсказки внизу
        if height >= y + 12:
            draw_label(canvas, "P пауза · L рука · K калибровка · Q выход", (14, height - 16), 9,
                       self.TEXT_MUTED)
