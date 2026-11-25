"""Жесты двумя руками (из Windows-версии): масштаб, перенос окна, рабочие столы."""
import math
import sys
from collections import deque

from .common import FINGER_JOINTS, PALM_POINTS, THUMB_TIP, INDEX_TIP, d3, px_per_meter, straight
from .config import Config
from .filter import OneEuro


def window_at(x, y):
    """Верхнее окно под точкой экрана, кроме окна камеры и рабочего стола."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import pygetwindow
    except ImportError:
        return None
    for w in pygetwindow.getWindowsAt(x, y):
        if w.title and w.visible and not w.isMinimized and "AIR MOUSE" not in w.title \
                and "Hand Control" not in w.title and w.title != "Program Manager":
            return w
    return None


class TwoHands:
    def __init__(self):
        self.engaged = False
        self.reset()

    def reset(self):
        self.mode = None
        self.fx, self.fy, self.fd = OneEuro(), OneEuro(), OneEuro()
        self.hist = deque(maxlen=20)
        self.swipe_until = getattr(self, "swipe_until", 0.0)
        self.window = None

    @staticmethod
    def pose(lm, wlm, ctrl, frame_size, mode):
        w = [(p.x, p.y, p.z) for p in wlm]
        palm3 = d3(w[0], w[9]) or 1e-6
        up = {f: straight(w, f, ctrl.max_bend) for f in FINGER_JOINTS}
        d = d3(w[THUMB_TIP], w[INDEX_TIP]) / palm3
        fw, fh = frame_size
        info = {"center": (sum(lm[i].x for i in PALM_POINTS) / 5 * fw,
                           sum(lm[i].y for i in PALM_POINTS) / 5 * fh),
                "px_per_m": px_per_meter(lm, w, frame_size), "palm3": palm3}
        if d < (ctrl.pinch_off if mode == "zoom" else ctrl.pinch_on):
            info["pose"] = "pinch"
        elif not any(up.values()):
            info["pose"] = "fist"
        elif all(up.values()):
            info["pose"] = "open"
        else:
            info["pose"] = "other"
        return info

    def update(self, mine, other, t, frame_size, ctrl):
        """mine, other: (ориентиры, 3D-ориентиры). Возвращает название жеста."""
        self.engaged = True
        a = self.pose(*mine, ctrl, frame_size, self.mode)
        b = self.pose(*other, ctrl, frame_size, self.mode)
        px_per_m = (a["px_per_m"] + b["px_per_m"]) / 2
        palm_px = (a["palm3"] + b["palm3"]) / 2 * px_per_m
        poses = (a["pose"], b["pose"])
        if poses == ("pinch", "pinch"):
            return self.zoom(max(math.dist(a["center"], b["center"]), 2 * palm_px), t, ctrl)
        mid = ((a["center"][0] + b["center"][0]) / 2, (a["center"][1] + b["center"][1]) / 2)
        if poses == ("fist", "fist"):
            return self.grab(mid, t, ctrl.dpi / Config.INCH / px_per_m, ctrl)
        if self.mode is not None:
            self.reset()
        if poses == ("open", "open"):
            return self.swipe(mid[0] / palm_px, t, ctrl)
        self.hist.clear()
        return "TWO HANDS"

    def zoom(self, d, t, ctrl):
        """Развели руки на ZOOM_STEP - шаг увеличения, свели - уменьшения."""
        if self.mode != "zoom":
            self.reset()
            self.mode, self.ref = "zoom", self.fd(d, t)
            return "ZOOM"
        d = self.fd(d, t)
        steps = 0
        while d > self.ref * (1 + Config.ZOOM_STEP) and steps < 3:
            self.ref *= 1 + Config.ZOOM_STEP
            steps += 1
        while d < self.ref / (1 + Config.ZOOM_STEP) and steps > -3:
            self.ref /= 1 + Config.ZOOM_STEP
            steps -= 1
        if steps:
            ctrl.mouse.ctrl_scroll(120 * steps)
        return "ZOOM " + ("IN" if steps > 0 else "OUT" if steps < 0 else "")

    def grab(self, mid, t, gain, ctrl):
        """Два кулака: окно под курсором едет вместе с серединой между руками."""
        if self.mode != "grab":
            self.reset()
            self.mode = "grab"
            self.anchor = (self.fx(mid[0], t), self.fy(mid[1], t))
            self.window = window_at(*ctrl.mouse.position())
            if self.window is not None:
                if self.window.isMaximized:
                    self.window.restore()
                self.win0 = (self.window.left, self.window.top)
            return "GRAB WINDOW" if self.window else "GRAB: no window"
        if self.window is None:
            return "GRAB: no window"
        mx, my = self.fx(mid[0], t), self.fy(mid[1], t)
        dx, dy = (mx - self.anchor[0]) * gain, (my - self.anchor[1]) * gain
        try:
            self.window.moveTo(int(self.win0[0] + dx), int(self.win0[1] + dy))
        except Exception:
            self.window = None
        return "MOVE WINDOW"

    def swipe(self, x, t, ctrl):
        """Резкий взмах двумя раскрытыми ладонями: рабочие столы."""
        self.hist.append((t, x))
        while self.hist and t - self.hist[0][0] > 0.35:
            self.hist.popleft()
        if len(self.hist) >= 3 and t >= self.swipe_until:
            (t0, x0), (t1, x1) = self.hist[0], self.hist[-1]
            dx = x1 - x0
            if abs(dx) > Config.SWIPE_DIST and abs(dx) / max(t1 - t0, 1e-3) > Config.SWIPE_SPEED:
                ctrl.desktop_swipe(dx < 0)
                self.swipe_until, self.hist = t + Config.SWIPE_COOLDOWN, deque(maxlen=20)
                return "SWIPE " + ("NEXT DESKTOP" if dx < 0 else "PREV DESKTOP")
        return "TWO HANDS"
