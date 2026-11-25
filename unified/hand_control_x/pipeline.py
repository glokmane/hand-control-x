"""Конвейер распознавания: MediaPipe и жесты в отдельном потоке.

Раньше детекция шла в главном цикле и весь интерфейс ждал её: при 640x480 MediaPipe
занимает 10-40 мс, поэтому окно рисовалось на 16-20 кадрах в секунду. Теперь главный
поток рисует с частотой камеры, а поток распознавания независимо берёт самый свежий
кадр. Качество не меняется: каждый кадр руки обрабатывается той же моделью, жесты и
курсор (120 Гц) считаются на полной частоте детекции.
"""
import threading
import time


class GesturePipeline(threading.Thread):
    def __init__(self, detector, ctrl, calib, two):
        super().__init__(daemon=True, name="gesture-pipeline")
        self.detector = detector
        self.ctrl = ctrl
        self.calib = calib
        self.two = two

        self.running = True
        self._cond = threading.Condition()
        self._frame = None
        self._now = 0.0
        self._aspect = 1.0
        self._seq = 0
        self.last_seq = 0
        self._timestamp = 0

        self.result_lock = threading.Lock()
        self.result = {"seq": 0, "gesture": "HAND UNCERTAIN", "hands": [],
                       "mine": None, "partner": None, "det_fps": 0.0}

    # ---------------- обмен с главным потоком ----------------

    def submit(self, frame, now: float, aspect: float):
        with self._cond:
            self._frame, self._now, self._aspect = frame, now, aspect
            self._seq += 1
            self._cond.notify()

    def snapshot(self) -> dict:
        with self.result_lock:
            return dict(self.result)

    def request_relock(self):
        """Сброс HandLock делает сам поток детекции, чтобы не спорить за треки."""
        self.ctrl.request_relock()

    def stop(self):
        self.running = False
        with self._cond:
            self._cond.notify()

    # ---------------- поток ----------------

    def run(self):
        detect_s = 0.0
        while self.running:
            with self._cond:
                while self.running and (self._frame is None or self._seq == self.last_seq):
                    self._cond.wait(0.1)
                if not self.running:
                    break
                frame, now, aspect = self._frame, self._now, self._aspect
                self.last_seq = self._seq
            if getattr(self.ctrl, "relock_requested", False):
                self.ctrl.relock_requested = False
                try:
                    self.ctrl.relock()
                except Exception:
                    pass
            started = time.perf_counter()
            try:
                gesture, hands, mine, partner = self._process(frame, now, aspect)
            except Exception as exc:   # сбой модели не должен ронять интерфейс
                print("Ошибка распознавания:", exc)
                gesture, hands, mine, partner = "HAND UNCERTAIN", [], None, None
            elapsed = time.perf_counter() - started
            detect_s = elapsed if detect_s == 0 else detect_s * 0.85 + elapsed * 0.15
            with self.result_lock:
                self.result = {"seq": self.last_seq, "gesture": gesture, "hands": hands,
                               "mine": mine, "partner": partner,
                               "det_fps": 1.0 / max(1e-3, detect_s)}

    def _process(self, frame, now, aspect):
        ctrl, calib, two = self.ctrl, self.calib, self.two
        h, w = frame.shape[:2]
        frame_size = (w, h)
        # MediaPipe требует строго возрастающие метки времени, даже если now повторился.
        self._timestamp = max(self._timestamp + 1, int(now * 1000))
        hands = self.detector.process_frame(frame, self._timestamp)
        observations = [(hd.lm, hd.handedness) for hd in hands]
        mine_i = ctrl.lock.pick(observations, now, aspect)
        partner_i = ctrl.lock.partner()

        gesture = "HAND UNCERTAIN"
        if ctrl.paused:
            gesture = "PAUSED"
        elif mine_i is not None:
            hd = hands[mine_i]
            if hd.is_cached:
                ctrl.lost_hand(now)
            elif calib.active:
                gesture = "CALIBRATION"
                result = calib.feed(hd.lm, hd.wlm, now, frame_size)
                if result:
                    ctrl.apply_calibration(result)
                    ctrl.save_calibration(result)
            elif partner_i is not None:
                ctrl.release()
                gesture = two.update((hd.lm, hd.wlm),
                                     (hands[partner_i].lm, hands[partner_i].wlm),
                                     now, frame_size, ctrl) or "TWO HANDS"
            else:
                gesture = ctrl.update(hd.lm, hd.wlm, now, frame_size,
                                      landmarks_px=hd.landmarks_px,
                                      palm_scale_px=hd.palm_scale)
        else:
            ctrl.lost_hand(now)

        return gesture, observations, mine_i, partner_i
