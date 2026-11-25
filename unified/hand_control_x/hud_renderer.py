"""HUD в визуальном стиле macOS-версии: тёмные панели, циан, изумруд, 3D-Z индикация.

Оптимизации из оригинала сохранены: zero full-frame copies, ROI-блендинг только
заголовка и подвала, лёгкая векторная графика.
"""
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from .common import CONNECTIONS, draw_label, put_text
from .config import Config


class HudRenderer:
    def __init__(self):
        # Палитра BGR (macOS)
        self.COLOR_BG_DARK = (24, 24, 28)
        self.COLOR_ACCENT_GREEN = (80, 230, 120)    # ЛКМ (указательный)
        self.COLOR_ACCENT_PURPLE = (220, 80, 220)   # ПКМ (средний)
        self.COLOR_ACCENT_BLUE = (255, 170, 40)     # скролл (безымянный)
        self.COLOR_ACCENT_YELLOW = (40, 220, 255)   # зум (мизинец)
        self.COLOR_WHITE = (245, 245, 245)
        self.COLOR_GRAY = (140, 140, 150)
        self.COLOR_BOX = (0, 220, 255)
        self.COLOR_CYAN = (0, 230, 255)

        self._gesture_colors: Dict[str, Tuple[int, int, int]] = {
            "MOVE": (50, 180, 50), "POINTER": (50, 180, 50),
            "CLICK": (0, 200, 255), "DRAG": (30, 140, 255),
            "RIGHT CLICK": (180, 40, 200), "DOUBLE CLICK": (0, 240, 220),
            "SCROLL": (220, 120, 20), "SCROLL UP": (220, 120, 20), "SCROLL DOWN": (220, 120, 20),
            "ZOOM": (220, 40, 140), "ZOOM IN": (220, 40, 140), "ZOOM OUT": (220, 40, 140),
            "CLUTCH": (80, 80, 90), "PAUSED": (40, 40, 220),
            "PINCH?": (200, 200, 60), "HAND UNCERTAIN": (120, 120, 60),
            "REJECTED_HAND": (60, 140, 255), "Z-PUSH CLICK": (0, 240, 255),
            "CALIBRATION": (255, 230, 120), "TWO HANDS": (150, 120, 220),
            "GRAB WINDOW": (150, 120, 220), "MOVE WINDOW": (150, 120, 220),
            "SWIPE NEXT DESKTOP": (150, 120, 220), "SWIPE PREV DESKTOP": (150, 120, 220),
        }

        self._tints: Dict[Tuple[int, int], np.ndarray] = {}
        self._footer: Dict[int, np.ndarray] = {}

    def _tint(self, h: int, w: int, color) -> np.ndarray:
        """Готовый слой затемнения: np.full_like на каждый кадр стоил ~0.5 мс."""
        key = (h, w)
        img = self._tints.get(key)
        if img is None:
            if len(self._tints) > 4:
                self._tints.clear()
            img = np.full((h, w, 3), color, np.uint8)
            self._tints[key] = img
        return img

    def _footer_strip(self, w: int, h: int) -> np.ndarray:
        """Нижняя подсказка с русским текстом: спрайты рисуются один раз,
        дальше целая полоса подмешивается одним addWeighted (~0.05 мс)."""
        strip = self._footer.get(w)
        if strip is None:
            if len(self._footer) > 4:
                self._footer.clear()
            strip = np.full((h, w, 3), (18, 18, 22), np.uint8)
            draw_label(strip, " [Б+Указ] ЛКМ | [Б+Сред] ПКМ | [Б+Безым] Скролл | Кулак | "
                              "2 руки: зум/окно | Z-Push",
                       (8, h - 24), 11, (210, 220, 230))
            draw_label(strip, "[P] Пауза  [L] Своя рука  [K] Калибровка  [Q] Выход",
                       (w - 10, h - 24), 11, (100, 200, 255), anchor="right")
            self._footer[w] = strip
        return strip

    @staticmethod
    def _badge(frame, text, x, y, bg_color):
        font, scale, thickness = cv2.FONT_HERSHEY_SIMPLEX, 0.50, 2
        (tw, th), _ = cv2.getTextSize(text, font, scale, thickness)
        pad_x, pad_y = 10, 5
        x2, y2 = x + tw + pad_x * 2, y + th + pad_y * 2
        cv2.rectangle(frame, (x, y), (x2, y2), bg_color, -1, cv2.LINE_AA)
        cv2.rectangle(frame, (x, y), (x2, y2), (245, 245, 245), 1, cv2.LINE_AA)
        cv2.putText(frame, text, (x + pad_x, y + th + pad_y - 2), font, scale,
                    (245, 245, 245), thickness, cv2.LINE_AA)
        return x2

    def draw_active_box(self, frame, w: int, h: int):
        x1, y1 = int(Config.BOX_LEFT * w), int(Config.BOX_TOP * h)
        x2, y2 = int(Config.BOX_RIGHT * w), int(Config.BOX_BOTTOM * h)
        cv2.rectangle(frame, (x1, y1), (x2, y2), (70, 130, 180), 1, cv2.LINE_AA)
        corner, thick, c = 20, 2, self.COLOR_BOX
        for (ax, ay, dx, dy) in ((x1, y1, 1, 1), (x2, y1, -1, 1), (x1, y2, 1, -1), (x2, y2, -1, -1)):
            cv2.line(frame, (ax, ay), (ax + corner * dx, ay), c, thick, cv2.LINE_AA)
            cv2.line(frame, (ax, ay), (ax, ay + corner * dy), c, thick, cv2.LINE_AA)
        cv2.putText(frame, "ACTIVE ZONE", (x1 + 6, y1 - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.35, self.COLOR_GRAY, 1, cv2.LINE_AA)

    def draw_touch_bars(self, frame, w: int, touch: Dict[str, float], ctrl):
        """4 индикатора касаний с двухпороговыми отметками (белые риски)."""
        panel_w, panel_x = 175, w - 175 - 8
        start_y, row_h = 8, 12
        scale = ctrl.touch_scale
        items = [
            ("LMB: Index", touch.get("index", 9.9), ctrl.pinch_on * scale, self.COLOR_ACCENT_GREEN,
             ctrl.pinch == "index"),
            ("RMB: Middle", touch.get("middle", 9.9), ctrl.pinch_on * scale, self.COLOR_ACCENT_PURPLE,
             ctrl.pinch == "middle"),
            ("SCR: Ring", touch.get("ring", 9.9), ctrl.pinch_on * 1.05 * scale, self.COLOR_ACCENT_BLUE,
             ctrl.pinch == "ring"),
            ("ZOM: Pinky", touch.get("pinky", 9.9), ctrl.pinch_on * 1.10 * scale, self.COLOR_ACCENT_YELLOW,
             False),
        ]
        for i, (label, val, th_val, active_col, is_active) in enumerate(items):
            y = start_y + i * (row_h + 2)
            cv2.putText(frame, label, (panel_x, y + 8), cv2.FONT_HERSHEY_SIMPLEX, 0.28,
                        active_col if is_active else self.COLOR_GRAY, 1, cv2.LINE_AA)
            bar_x, bar_w = panel_x + 105, 60
            cv2.rectangle(frame, (bar_x, y), (bar_x + bar_w, y + row_h - 2), (40, 40, 45), -1)
            fill_ratio = max(0.0, min(1.0, 1.0 - (val / 0.75)))
            cv2.rectangle(frame, (bar_x, y), (bar_x + int(bar_w * fill_ratio), y + row_h - 2),
                          active_col if is_active else (150, 150, 160), -1)
            th_ratio = max(0.0, min(1.0, 1.0 - (th_val / 0.75)))
            th_x = int(bar_x + bar_w * th_ratio)
            cv2.line(frame, (th_x, y), (th_x, y + row_h - 2), (255, 255, 255), 1, cv2.LINE_AA)

    def draw_landmarks(self, frame, hands, mine, partner, gesture_color):
        """Скелеты рук: своя - зелёная, вторая своя - голубая, чужие - серые (Windows)."""
        h, w = frame.shape[:2]
        for i, (lm, _label) in enumerate(hands):
            pts = [(int(p.x * w), int(p.y * h)) for p in lm]
            color = ((0, 255, 0) if i == mine else (255, 200, 0) if i == partner else (130, 130, 130))
            for a, b in CONNECTIONS:
                cv2.line(frame, pts[a], pts[b], color, 1, cv2.LINE_AA)
            for p in pts:
                cv2.circle(frame, p, 2, color, -1, cv2.LINE_AA)

    def render(self, frame, gesture: str, hands, mine, partner, ctrl,
               fps: float, touch: Optional[Dict[str, float]] = None,
               voice_text: Optional[str] = None, det_fps: float = 0.0) -> np.ndarray:
        h, w, _ = frame.shape
        depth_data = ctrl.depth_data

        if Config.SHOW_ACTIVE_ZONE:
            self.draw_active_box(frame, w, h)

        # 1. Заголовок: локальное затемнение 64 px (ROI)
        header_h = 64
        header_roi = frame[0:header_h, :]
        cv2.addWeighted(header_roi, 0.25, self._tint(header_h, w, (20, 20, 24)), 0.75, 0, header_roi)

        fps_color = (0, 255, 120) if fps >= 25 else ((0, 220, 255) if fps >= 18 else (50, 50, 255))
        draw_label(frame, "AIR MOUSE X", (12, 6), 18, self.COLOR_CYAN)
        fps_text = f"FPS: {int(fps)}" + (f"  DET: {int(det_fps)}" if det_fps else "")
        cv2.putText(frame, fps_text, (12, 46), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                    fps_color, 2, cv2.LINE_AA)

        # Бейдж жеста
        badge_color = self._gesture_colors.get(gesture, (70, 70, 80))
        x_next = self._badge(frame, f"MODE: {gesture}", 180, 10, badge_color)

        # Бейдж дистанции 3D-Z
        if depth_data is not None:
            zone_colors = {"close": (255, 200, 0), "optimal": (80, 230, 120), "far": (40, 140, 255)}
            zone_names = {"close": "БЛИЗКО", "optimal": "ОПТИМАЛЬНО", "far": "ДАЛЕКО"}
            z_badge = f"3D-Z: {depth_data.z_cm:.1f}cm [{zone_names.get(depth_data.depth_zone, '')}]"
            x_next = self._badge(frame, z_badge, x_next + 8, 10,
                                 zone_colors.get(depth_data.depth_zone, (200, 200, 200)))
            dpi_badge = f"DPI: {ctrl.dpi}"
            self._badge(frame, dpi_badge, x_next + 8, 10, (45, 45, 55))

        # 2. Индикаторы пальцев
        if touch is not None:
            self.draw_touch_bars(frame, w, touch, ctrl)

        # 3. Скелеты
        if Config.SHOW_LANDMARKS:
            self.draw_landmarks(frame, hands, mine, partner, badge_color)

        # 4. Прицел ладони с динамическим 3D-кольцом глубины
        if mine is not None and mine < len(hands):
            lm, _ = hands[mine]
            fw, fh = w, h
            palm_pt = (int(sum(lm[i].x for i in (0, 5, 9, 13, 17)) / 5 * fw),
                       int(sum(lm[i].y for i in (0, 5, 9, 13, 17)) / 5 * fh))
            thumb_tip = (int(lm[4].x * fw), int(lm[4].y * fh))

            if depth_data is not None:
                ring_r = int(max(10, min(36, 16.0 * (50.0 / max(15.0, depth_data.z_cm)))))
            else:
                ring_r = 14

            cv2.circle(frame, palm_pt, ring_r, badge_color, 2, cv2.LINE_AA)
            cv2.circle(frame, palm_pt, 3, (255, 255, 255), -1, cv2.LINE_AA)
            for sx, sy in ((1, 0), (0, 1)):
                cv2.line(frame, (palm_pt[0] - (ring_r + 6) * sx, palm_pt[1] - (ring_r + 6) * sy),
                         (palm_pt[0] - 4 * sx, palm_pt[1] - 4 * sy), badge_color, 2, cv2.LINE_AA)
                cv2.line(frame, (palm_pt[0] + 4 * sx, palm_pt[1] + 4 * sy),
                         (palm_pt[0] + (ring_r + 6) * sx, palm_pt[1] + (ring_r + 6) * sy),
                         badge_color, 2, cv2.LINE_AA)

            if depth_data is not None and depth_data.is_z_push:
                cv2.circle(frame, palm_pt, ring_r + 14, (0, 240, 255), 3, cv2.LINE_AA)
                cv2.circle(frame, palm_pt, ring_r + 24, (0, 200, 255), 1, cv2.LINE_AA)

            if depth_data is not None:
                cv2.putText(frame, f"Z: {int(depth_data.z_cm)}cm", (palm_pt[0] - 18, palm_pt[1] + ring_r + 14),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.35, self.COLOR_CYAN, 1, cv2.LINE_AA)

            # Линия касания большого пальца с активным
            pair_targets = {"index": (8, self.COLOR_ACCENT_GREEN), "middle": (12, self.COLOR_ACCENT_PURPLE),
                            "ring": (16, self.COLOR_ACCENT_BLUE), "pinky": (20, self.COLOR_ACCENT_YELLOW)}
            if ctrl.pinch in pair_targets:
                target_idx, line_col = pair_targets[ctrl.pinch]
                target_pt = (int(lm[target_idx].x * fw), int(lm[target_idx].y * fh))
                cv2.line(frame, thumb_tip, target_pt, line_col, 3, cv2.LINE_AA)
                cv2.circle(frame, thumb_tip, 8, line_col, -1, cv2.LINE_AA)
                cv2.circle(frame, target_pt, 8, line_col, -1, cv2.LINE_AA)

        # 5. Баннер "чужая рука" (Linux slow mode)
        if gesture == "REJECTED_HAND":
            jump = getattr(ctrl, "_last_jump", 0.0)
            put_text(frame, [("НЕ ТА РУКА! Резкий скачок центра - держите руку спокойно", 20, (120, 220, 255)),
                             (f"скачок {jump:.2f} (лимит {Config.MAX_HAND_JUMP_DIST_FRAME:.2f})",
                              14, (180, 180, 180))], y0=70)

        # 6. Подвал подсказок (ROI)
        footer_h = 30
        footer_roi = frame[h - footer_h:h, :]
        cv2.addWeighted(footer_roi, 0.20, self._footer_strip(w, footer_h), 0.80, 0, footer_roi)

        # 7. Голосовая строка (если идёт распознавание)
        if voice_text:
            put_text(frame, [(voice_text, 18, (0, 230, 255))], y0=header_h + 4)

        return frame
