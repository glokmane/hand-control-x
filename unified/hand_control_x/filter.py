"""Математические фильтры: One Euro, 2D-сглаживатель с мёртвой зоной (из macOS/Linux версий)."""
import math
import time


class LowPassFilter:
    def __init__(self, alpha: float = 0.5):
        self.alpha = alpha
        self.hat_x_prev = None

    def filter(self, x: float, alpha: float = None) -> float:
        if alpha is not None:
            self.alpha = alpha
        if self.hat_x_prev is None:
            hat_x = x
        else:
            hat_x = self.alpha * x + (1.0 - self.alpha) * self.hat_x_prev
        self.hat_x_prev = hat_x
        return hat_x

    def reset(self):
        self.hat_x_prev = None


class OneEuroFilter:
    """1-Euro: сильное сглаживание в покое, нулевая задержка при быстром движении."""

    def __init__(self, min_cutoff: float = 1.0, beta: float = 0.05, d_cutoff: float = 1.0):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.x_filter = LowPassFilter()
        self.dx_filter = LowPassFilter()
        self.last_time = None

    @staticmethod
    def _compute_alpha(rate: float, cutoff: float) -> float:
        tau = 1.0 / (2.0 * math.pi * cutoff)
        te = 1.0 / rate if rate > 0 else 0.001
        return 1.0 / (1.0 + tau / te)

    def filter(self, x: float, timestamp: float = None) -> float:
        if timestamp is None:
            timestamp = time.time()
        if self.last_time is None:
            self.last_time = timestamp
            return self.x_filter.filter(x, 1.0)
        dt = timestamp - self.last_time
        self.last_time = timestamp
        if dt <= 0.0:
            dt = 1e-4
        rate = 1.0 / dt
        prev_x = self.x_filter.hat_x_prev
        dx = (x - prev_x) * rate if prev_x is not None else 0.0
        edx = self.dx_filter.filter(dx, self._compute_alpha(rate, self.d_cutoff))
        cutoff = self.min_cutoff + self.beta * abs(edx)
        return self.x_filter.filter(x, self._compute_alpha(rate, cutoff))

    def reset(self):
        self.x_filter.reset()
        self.dx_filter.reset()
        self.last_time = None


class OneEuroFilter1D(OneEuroFilter):
    pass


class OneEuro:
    """Компактный 1-Euro из Windows-движка: фильтр положения руки для курсора.

    Выставляет .dx (сглаженная скорость) - её использует залипание в покое (stick).
    """

    def __init__(self, min_cutoff: float = 0.5, beta: float = 0.1, d_cutoff: float = 1.0):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.x = self.dx = self.t = None
        self.raw = None

    @staticmethod
    def _alpha(dt, cutoff):
        tau = 1 / (2 * math.pi * cutoff)
        return 1 / (1 + tau / dt)

    def __call__(self, x, t):
        if self.t is None:
            self.x, self.dx, self.t = x, 0.0, t
            self.raw = x
            return x
        dt = max(t - self.t, 1e-3)
        self.t = t
        self.dx += self._alpha(dt, self.d_cutoff) * ((x - self.raw) / dt - self.dx)
        self.raw = x
        cutoff = self.min_cutoff + self.beta * abs(self.dx)
        self.x += self._alpha(dt, cutoff) * (x - self.x)
        return self.x


class PointSmoother:
    """2D-сглаживание с мёртвой зоной и адаптацией beta под DPI."""

    def __init__(self, min_cutoff: float = 1.0, beta: float = 0.05, deadzone: float = 3.0):
        self.base_beta = beta
        self.filter_x = OneEuroFilter(min_cutoff=min_cutoff, beta=beta)
        self.filter_y = OneEuroFilter(min_cutoff=min_cutoff, beta=beta)
        self.deadzone = deadzone
        self.last_out_x = None
        self.last_out_y = None

    def set_dpi(self, dpi: float):
        new_beta = self.base_beta * max(0.5, min(3.0, dpi))
        self.filter_x.beta = new_beta
        self.filter_y.beta = new_beta

    def smooth(self, x: float, y: float, timestamp: float = None) -> tuple:
        if math.isnan(x) or math.isinf(x) or math.isnan(y) or math.isinf(y):
            return (self.last_out_x or 0.0, self.last_out_y or 0.0)
        if timestamp is None:
            timestamp = time.time()
        smooth_x = self.filter_x.filter(x, timestamp)
        smooth_y = self.filter_y.filter(y, timestamp)
        if self.last_out_x is None:
            self.last_out_x, self.last_out_y = smooth_x, smooth_y
            return smooth_x, smooth_y
        dist_sq = (smooth_x - self.last_out_x) ** 2 + (smooth_y - self.last_out_y) ** 2
        if dist_sq < (self.deadzone ** 2):
            return self.last_out_x, self.last_out_y
        self.last_out_x, self.last_out_y = smooth_x, smooth_y
        return smooth_x, smooth_y

    def reset(self):
        self.filter_x.reset()
        self.filter_y.reset()
        self.last_out_x = None
        self.last_out_y = None
