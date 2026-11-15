# Copyright (c) 2026 Hand Control X authors. All rights reserved.
# Proprietary and confidential — see LICENSE. Do not redistribute.
"""Короткий прогноз курсора. Чистая математика: без камеры, мыши и потоков."""
import math


class CursorPredictor:
    """Прогноз по скорости с ограничением времени и расстояния.

    Координаты target — измеренный путь, output — то, что показано пользователю.
    Предсказание не накапливается в target: остановка не меняет чувствительность DPI.
    """

    def __init__(self, position, horizon=0.06, max_lead=45.0):
        self.horizon = max(0.0, min(0.06, horizon))
        self.max_lead = max_lead
        self.reset(position)

    def reset(self, position):
        self.target = self.output = tuple(position)
        self.velocity = (0.0, 0.0)
        self.output_velocity = (0.0, 0.0)
        self.sample_t = self.render_t = None

    def submit(self, position, t, predict=True):
        position = tuple(position)
        if not all(math.isfinite(v) for v in (*position, t)):
            return
        if self.sample_t is not None and t <= self.sample_t:
            return
        dt = t - self.sample_t if self.sample_t is not None else 0.0
        delta = tuple(a - b for a, b in zip(position, self.target))
        if predict and 0.005 <= dt <= 0.12 and math.hypot(*delta) > 0.5:
            measured = tuple(d / dt for d in delta)
            # Разворот обнуляет инерцию; неподвижность выключает прогноз сразу.
            if math.hypot(*measured) < 60:
                self.velocity = (0.0, 0.0)  # микродвижения сглаживаем, не усиливая прогнозом шум
            elif sum(a * b for a, b in zip(measured, self.velocity)) < 0:
                self.velocity = measured
                self.output_velocity = (0.0, 0.0)
            else:
                a = 1 - math.exp(-dt / 0.025)
                self.velocity = tuple(v + a * (m - v) for v, m in zip(self.velocity, measured))
        else:
            self.velocity = (0.0, 0.0)
        self.target, self.sample_t = position, t

    def advance(self, now):
        dt = min(0.05, max(0.0, now - self.render_t)) if self.render_t is not None else 1 / 60
        self.render_t = now
        if self.sample_t is None:
            return self.output
        age = max(0.0, now - self.sample_t)
        if age > 0.12:
            # Зависшее распознавание: остаёмся на месте, не ползём по старой скорости.
            self.velocity = (0.0, 0.0)
            self.output_velocity = (0.0, 0.0)
            return self.output
        lead = tuple(v * min(age, self.horizon) for v in self.velocity)
        length = math.hypot(*lead)
        if length > self.max_lead:
            lead = tuple(v * self.max_lead / length for v in lead)
        goal = tuple(p + d for p, d in zip(self.target, lead))
        goal_velocity = self.velocity if age < self.horizon and length < self.max_lead else (0.0, 0.0)
        # Критически затухающий фильтр второго порядка: скорость непрерывна даже
        # при поступлении очередного кадра. Решение аналитическое, не зависит от Гц.
        omega = 70.0
        decay = math.exp(-omega * dt)
        position, velocity = [], []
        for p, v, g, gv in zip(self.output, self.output_velocity, goal, goal_velocity):
            error = p - (g - gv * dt)
            rel_v = v - gv
            j = (rel_v + omega * error) * dt
            new_p = g + (error + j) * decay
            new_v = gv + (rel_v - omega * j) * decay
            # Остановка у цели без пролёта за неё и последующего возврата.
            if gv == 0 and (g - p) * (g - new_p) <= 0:
                new_p, new_v = g, 0.0
            position.append(new_p)
            velocity.append(new_v)
        self.output, self.output_velocity = tuple(position), tuple(velocity)
        return self.output


def match_hands(costs, unmatched=3.0):
    """Глобальное сопоставление <=4 детекций трекам; None означает невозможную пару.

    В отличие от жадного выбора, близкие руки не отнимают друг у друга единственное
    подходящее совпадение. Поиск ограничен четырьмя руками MediaPipe.
    """
    count = len(next(iter(costs.values()), []))
    states = {0: (0.0, {})}
    for tid, row in costs.items():
        updated = dict(states)
        for mask, (score, assignments) in states.items():
            for di, cost in enumerate(row):
                if cost is None or mask & (1 << di):
                    continue
                new_mask, value = mask | (1 << di), score + cost - unmatched
                if new_mask not in updated or value < updated[new_mask][0]:
                    updated[new_mask] = (value, {**assignments, di: tid})
        states = updated
    return min(states.values(), key=lambda s: s[0])[1] if count else {}


def valid_landmarks(lm, world, frame_size):
    """Отбрасывает обрезанные, вырожденные и нечисловые результаты модели."""
    if len(lm) != 21 or len(world) != 21:
        return False
    if not all(math.isfinite(v) for p in (*lm, *world) for v in (p.x, p.y, p.z)):
        return False
    fw, fh = frame_size
    if fw <= 0 or fh <= 0 or any(not (-0.15 <= p.x <= 1.15 and -0.15 <= p.y <= 1.15) for p in lm):
        return False
    span = math.hypot((lm[0].x - lm[9].x) * fw, (lm[0].y - lm[9].y) * fh)
    palm = math.dist((world[0].x, world[0].y, world[0].z), (world[9].x, world[9].y, world[9].z))
    return span >= 12 and 0.015 <= palm <= 0.25
