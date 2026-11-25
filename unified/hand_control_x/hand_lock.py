"""HandLock: следит за "своей" рукой среди всех рук в кадре (из Windows-версии).

Все руки ведутся как треки (сопоставление по позиции с учётом скорости, размера ладони
и стороны). Своя рука - самый крупный трек на старте. Чужая рука, виденная одновременно
со своей, управление не перехватывает. Замена своей - только новой рукой, появившейся
после исчезновения прежней; через RELOCK_AFTER секунд - любая той же стороны.
"""
import math

from .common import palm_center, palm_size
from .config import Config
from .cursor_engine import match_hands


class HandLock:
    FORGET = 1.0      # чужие треки, не виденные дольше этого, забываются

    def __init__(self):
        self.reset()

    def reset(self):
        self.tracks = {}          # номер -> {pos, vel, size, label, seen, born}
        self.next_id = 0
        self.mine = None
        self.visible = {}         # номер трека -> индекс руки в текущем кадре
        self.partner_id = None

    @property
    def label(self):
        return self.tracks[self.mine]["label"] if self.mine in self.tracks else None

    @staticmethod
    def _cost(tr, pos, size, label, t):
        dt = t - tr["seen"]
        k = min(dt, 0.3)
        pred = (tr["pos"][0] + tr["vel"][0] * k, tr["pos"][1] + tr["vel"][1] * k)
        if label != tr["label"] and dt > 0.1:
            return None       # непрерывно видимой руке прощаем мигание метки, вернувшейся - нет
        jump = math.dist(pos, pred) / tr["size"]
        scale = abs(math.log(max(size, 1e-6) / tr["size"]))
        if jump > min(1.5 + 4 * dt, 4.0) or scale > 0.6:
            return None
        return jump + 2 * scale + (0.7 if label != tr["label"] else 0)

    def pick(self, hands, t, aspect):
        """hands: [(ориентиры, 'Left'/'Right')] -> индекс своей руки или None."""
        dets = [(palm_center(lm, aspect), palm_size(lm, aspect), label) for lm, label in hands]
        # 1) глобальное сопоставление: близкие руки не отнимают друг у друга трек
        owner = match_hands({tid: [self._cost(tr, *d, t) for d in dets]
                             for tid, tr in self.tracks.items()})
        for di, (pos, size, label) in enumerate(dets):
            tid = owner.get(di)
            if tid is None:                                       # новая рука в кадре
                tid = self.next_id
                self.next_id += 1
                owner[di] = tid
                self.tracks[tid] = {"pos": pos, "vel": (0.0, 0.0), "size": size, "label": label,
                                    "seen": t, "born": t, "hits": 1}
                continue
            tr = self.tracks[tid]
            dt = max(t - tr["seen"], 1e-3)
            tr["hits"] = tr["hits"] + 1 if dt <= 0.15 else 1
            v = ((pos[0] - tr["pos"][0]) / dt, (pos[1] - tr["pos"][1]) / dt)
            tr["vel"] = (tr["vel"][0] * 0.5 + v[0] * 0.5, tr["vel"][1] * 0.5 + v[1] * 0.5)
            tr["pos"], tr["size"], tr["seen"] = pos, tr["size"] * 0.8 + size * 0.2, t
        self.tracks = {tid: tr for tid, tr in self.tracks.items()
                       if tid == self.mine or t - tr["seen"] < self.FORGET}
        visible = self.visible = {tid: di for di, tid in owner.items()}

        # 2) своя рука
        if self.mine not in self.tracks:                          # начало работы или "сменить руку"
            if not visible:
                return None
            self.mine = max(visible, key=lambda tid: self.tracks[tid]["size"])
            return visible[self.mine] if self.tracks[self.mine]["hits"] >= 3 else None
        if self.mine in visible:
            return visible[self.mine] if self.tracks[self.mine]["hits"] >= 3 else None
        me = self.tracks[self.mine]
        lost = t - me["seen"]
        # заменить свою может только рука, появившаяся ПОСЛЕ её исчезновения
        fresh = [tid for tid in visible if self.tracks[tid]["born"] > me["seen"]]
        near = [(c, tid) for tid in fresh if self.tracks[tid]["label"] == me["label"]
                and (c := self._cost(me, self.tracks[tid]["pos"], self.tracks[tid]["size"],
                                     me["label"], t)) is not None]
        if near:
            new = min(near)[1]
        elif lost > 3 * Config.RELOCK_AFTER and visible:
            new = max(visible, key=lambda tid: self.tracks[tid]["size"])
        elif lost > Config.RELOCK_AFTER and (same := [tid for tid in fresh
                                                     if self.tracks[tid]["label"] == me["label"]]):
            new = max(same, key=lambda tid: self.tracks[tid]["size"])
        else:
            return None
        del self.tracks[self.mine]
        self.mine = new
        return visible[new] if self.tracks[new]["hits"] >= 3 else None

    def partner(self):
        """Вторая рука того же человека в текущем кадре -> индекс или None."""
        me = self.tracks.get(self.mine)
        if me is None or self.mine not in self.visible:
            self.partner_id = None
            return None
        best = None
        for tid, di in self.visible.items():
            tr = self.tracks[tid]
            if tid == self.mine or tr["label"] == me["label"]:
                continue
            if tr["hits"] < 3:
                continue
            scale = abs(math.log(max(tr["size"], 1e-6) / me["size"]))
            gap = math.dist(tr["pos"], me["pos"]) / me["size"]
            if scale > Config.PARTNER_SCALE or gap > Config.PARTNER_DIST:
                continue
            cost = gap + 3 * scale - (2 if tid == self.partner_id else 0)   # прежнюю напарницу держим
            if best is None or cost < best[0]:
                best = (cost, tid, di)
        self.partner_id = best[1] if best else None
        return best[2] if best else None
