"""Мастер калибровки (из Windows-версии): пороги жестов под руку конкретного человека.

Три шага: раскрытая ладонь, кулак, щипок OK. По записям считаются:
  max_bend    - граница "палец прямой/согнут" (посередине между ладонью и кулаком)
  pinch_on/off- пороги щипка (между расстоянием кончиков при щипке и раскрытой ладони)
  deadband, rest_speed - по дрожи неподвижной руки, чтобы курсор не дрожал и не залипал
"""
import math

from .common import (FINGER_JOINTS, PALM_POINTS, THUMB_TIP, INDEX_TIP, bend, d3,
                     px_per_meter, put_text, quantile)
from .config import Config
from .filter import OneEuro


class Calibration:
    STEPS = [("open", "Раскройте ладонь и держите её неподвижно"),
             ("fist", "Сожмите кулак"),
             ("pinch", "Щипок: соедините большой и указательный (знак OK)")]

    def __init__(self):
        self.active = False
        self.message, self.message_until, self.ok = "", 0.0, True

    def start(self):
        self.active, self.step, self.step_t = True, 0, None
        self.data = {name: [] for name, _ in self.STEPS}
        self.fx, self.fy = OneEuro(), OneEuro()

    def cancel(self, t):
        self.active = False
        self.message, self.message_until, self.ok = "Калибровка отменена", t + 3, False

    def lost(self):
        """Рука пропала посреди записи шага - шаг начинается заново."""
        if self.active and self.step_t is not None:
            self.step_t = None
            self.data[self.STEPS[self.step][0]].clear()

    def feed(self, lm, wlm, t, frame_size):
        """Кадр своей руки. Возвращает словарь порогов, когда калибровка закончилась успешно."""
        if self.step_t is None:
            self.step_t = t
            self.fx, self.fy = OneEuro(), OneEuro()
        elapsed = t - self.step_t
        if elapsed < Config.CALIB_PREP:
            return None
        w = [(p.x, p.y, p.z) for p in wlm]
        palm3 = d3(w[0], w[9]) or 1e-6
        palm_px = palm3 * px_per_meter(lm, w, frame_size)
        fw, fh = frame_size
        cx = sum(lm[i].x for i in PALM_POINTS) / 5 * fw
        cy = sum(lm[i].y for i in PALM_POINTS) / 5 * fh
        fx, fy = self.fx(cx, t), self.fy(cy, t)                   # тот же фильтр, что у курсора
        self.data[self.STEPS[self.step][0]].append({
            "bends": {f: bend(w, f) for f in FINGER_JOINTS},
            "pinch": d3(w[THUMB_TIP], w[INDEX_TIP]) / palm3,
            "pos": (fx / palm_px, fy / palm_px),
            "speed": math.hypot(self.fx.dx, self.fy.dx) / palm_px,
        })
        if elapsed < Config.CALIB_PREP + Config.CALIB_REC:
            return None
        if len(self.data[self.STEPS[self.step][0]]) < Config.CALIB_MIN_FRAMES:
            self.lost()
            return None
        self.step, self.step_t = self.step + 1, None
        if self.step < len(self.STEPS):
            return None
        self.active = False
        result, problem = self.compute(self.data)
        if problem:
            self.message, self.message_until, self.ok = f"Калибровка не удалась: {problem}", t + 6, False
            return None
        self.message, self.message_until, self.ok = "Калибровка сохранена", t + 3, True
        return result

    @staticmethod
    def compute(data):
        """Записанные шаги -> (пороги, None) или (None, что пошло не так)."""
        opened, fist, pinch = data["open"], data["fist"], data["pinch"]
        b_open = quantile([b for s in opened for b in s["bends"].values()], 0.9)
        b_fist = quantile([b for s in fist for b in s["bends"].values()], 0.1)
        if b_fist - b_open < 30:
            return None, "кулак и ладонь почти не отличаются - сожмите пальцы сильнее"
        max_bend = max(40.0, min(120.0, (b_open + b_fist) / 2))
        d_open = quantile([s["pinch"] for s in opened], 0.1)
        d_pinch = quantile([s["pinch"] for s in pinch], 0.9)
        if d_open - d_pinch < 0.2:
            return None, "щипок не распознан - плотнее соедините большой и указательный"
        others_up = sum(1 for s in pinch
                        if any(s["bends"][f] < max_bend for f in ("middle", "ring", "pinky")))
        if others_up < 0.6 * len(pinch):
            return None, "при щипке держите средний, безымянный и мизинец поднятыми"
        gap = d_open - d_pinch
        center = (sum(s["pos"][0] for s in opened) / len(opened),
                  sum(s["pos"][1] for s in opened) / len(opened))
        wobble = max(math.dist(s["pos"], center) for s in opened)  # дрожь неподвижной руки
        return {
            "pinch_on": round(d_pinch + 0.35 * gap, 3),
            "pinch_off": round(d_pinch + 0.6 * gap, 3),
            "max_bend": round(max_bend, 1),
            "deadband": round(max(0.006, min(0.03, 1.3 * wobble)), 4),
            "rest_speed": round(max(0.08, min(0.5, 1.5 * quantile([s["speed"] for s in opened], 0.95))), 3),
        }, None

    def overlay(self, frame, t):
        lines = []
        if self.active:
            name, text = self.STEPS[self.step]
            lines.append((f"Калибровка, шаг {self.step + 1} из {len(self.STEPS)}", 22, (255, 230, 120)))
            lines.append((text, 26, (255, 255, 255)))
            if self.step_t is None:
                lines.append(("Покажите руку в камеру", 18, (255, 170, 90)))
            else:
                left = Config.CALIB_PREP - (t - self.step_t)
                lines.append((f"Приготовьтесь... {left:.1f}" if left > 0 else "Запись, не двигайте рукой",
                              18, (200, 200, 200) if left > 0 else (120, 255, 120)))
            lines.append(("K - отменить", 15, (180, 180, 180)))
        elif t < self.message_until:
            lines.append((self.message, 22, (120, 255, 120) if self.ok else (255, 150, 90)))
        if lines:
            put_text(frame, lines)
