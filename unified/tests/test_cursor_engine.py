"""python -m unittest discover -s tests -v (из корня unified/).

Мышь подменена; камера, микрофон и пользовательские настройки не используются.
Адаптировано из тестов Windows-версии под пакет hand_control_x.
"""
import sys
import statistics
import time
from pathlib import Path
from types import SimpleNamespace as Point
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hand_control_x.cursor_engine import CursorPredictor, match_hands, valid_landmarks  # noqa: E402
from hand_control_x.config import Config  # noqa: E402


def hand(x=0.45, side='Right', pinch=False, fist=False):
    world = [Point(x=0., y=0., z=0.) for _ in range(21)]
    world[0] = Point(x=0., y=0.09, z=0.)
    for base, px in ((5, -.03), (9, -.01), (13, .01), (17, .03)):
        shape = ((0, 0), (-.03, -.01), (-.02, -.035), (0, -.035)) if fist else (
            (0, 0), (-.04, 0), (-.065, 0), (-.085, 0))
        for offset, (py, pz) in enumerate(shape):
            world[base + offset] = Point(x=px, y=py, z=pz)
    world[4] = Point(x=-.075, y=0., z=-.015)
    if pinch:
        world[8] = Point(x=-.05, y=-.03, z=-.03)
        world[4] = Point(x=-.046, y=-.026, z=-.03)
    lm = [Point(x=x + p.x * 2, y=.45 + p.y * 2, z=p.z) for p in world]
    return lm, world, side


class MotionTests(unittest.TestCase):
    def test_uniform_motion_stays_smooth_between_sparse_frames(self):
        p = CursorPredictor((0, 0))
        previous_sample = -1
        positions = []
        for i in range(360):
            now = i / 120
            sample = int(max(0, now - .02) * 20)
            if sample != previous_sample:
                p.submit((600 * sample / 20, 0), sample / 20)
                previous_sample = sample
            x = p.advance(now)[0]
            if i > 60:
                positions.append(x)
        speeds = [(b - a) * 120 for a, b in zip(positions, positions[1:])]
        self.assertLess(statistics.pstdev(speeds) / statistics.mean(speeds), .35)

    def test_slow_jitter_is_not_extrapolated(self):
        p = CursorPredictor((0, 0))
        p.submit((0, 0), 0.)
        for i in range(1, 30):
            p.submit(((-1.) ** i, 0), i / 20)
            self.assertEqual(p.velocity, (0, 0))
            self.assertLessEqual(abs(p.advance(i / 20 + .02)[0]), 1)

    def test_prediction_reduces_constant_speed_lag_at_three_camera_rates(self):
        for fps in (24, 30, 60):
            p = CursorPredictor((0, 0))
            predicted_error, held_error = [], []
            last_sample = -1
            for tick in range(120):
                now = tick / 60
                sample = int(max(0, now - .02) * fps)
                if sample != last_sample:
                    t = sample / fps
                    p.submit((600 * t, 0), t)
                    last_sample = sample
                output = p.advance(now)[0]
                if tick > 20:
                    predicted_error.append(abs(600 * now - output))
                    held_error.append(abs(600 * now - 600 * last_sample / fps))
            self.assertLess(sum(predicted_error), sum(held_error) * .85, fps)

    def test_stop_reversal_and_stale_frame_are_bounded(self):
        p = CursorPredictor((0, 0))
        for i in range(20):
            p.submit((i * 20, 0), i / 30)
            p.advance(i / 30 + .02)
        p.submit((380, 0), 20 / 30)
        self.assertEqual(p.velocity, (0, 0))
        for i in range(12):
            p.submit((380, 0), (21 + i) / 30)
            point = p.advance((21 + i) / 30 + .02)
        self.assertAlmostEqual(point[0], 380, places=3)
        p.submit((360, 0), 34 / 30)
        p.advance(34 / 30 + .02)
        before = p.advance(2.)
        self.assertEqual(p.advance(10.), before)
        p.reset((123, 456))
        self.assertEqual(p.advance(20.), (123, 456))

    def test_prediction_cannot_run_away_or_accept_bad_time(self):
        p = CursorPredictor((0, 0))
        p.submit((0, 0), 0.)
        p.submit((10000, 0), .03)
        for tick in range(1, 30):
            x, _ = p.advance(.03 + tick / 1000)
            self.assertLessEqual(x, 10045)
        p.submit((float('nan'), 0), .04)
        p.submit((-10000, 0), .01)
        self.assertEqual(p.target, (10000, 0))

    def test_global_matching_handles_competing_neighbours(self):
        # Жадный алгоритм занял бы A->0 и оставил B без соответствия.
        self.assertEqual(match_hands({'A': [0.2, 0.3], 'B': [0.25, None]}), {0: 'B', 1: 'A'})
        self.assertEqual(match_hands({'A': [None, 4.0]}), {})

    def test_invalid_detections(self):
        lm, world, _ = hand()
        self.assertTrue(valid_landmarks(lm, world, (960, 540)))
        self.assertFalse(valid_landmarks(lm[:20], world, (960, 540)))
        lm[8].x = float('nan')
        self.assertFalse(valid_landmarks(lm, world, (960, 540)))
        lm, world, _ = hand()
        world[9] = world[0]
        self.assertFalse(valid_landmarks(lm, world, (960, 540)))


class MockMouse:
    """Мышь с журналом событий: как pyautogui в тестах Windows-версии."""
    screen_width, screen_height = 3840, 2160

    def __init__(self, holder):
        self.holder = holder

    def position(self):
        return self.holder['pos']

    def move_to(self, x, y):
        self.holder['pos'] = (x, y)
        self.holder['events'].append(('move', time.monotonic(), (x, y)))

    def _at(self, name):
        self.holder['events'].append((name, time.monotonic(), self.holder['pos']))

    def start_drag(self):
        self._at('mouseDown')

    def stop_drag(self):
        self._at('mouseUp')

    def left_click(self):
        self._at('mouseDown')
        self._at('mouseUp')

    def right_click(self):
        self._at('rightClick')

    def double_click(self):
        self._at('doubleClick')

    def scroll(self, dy):
        self._at('scroll')

    def ctrl_scroll(self, steps):
        self._at('scroll')

    def freeze(self, ms):
        pass

    def zoom_in(self):
        pass

    def zoom_out(self):
        pass

    def zoom_reset(self):
        pass

    def hotkey(self, *keys):
        pass


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        import hand_control_x.gesture_engine as ge
        self.ge = ge
        self.holder = {'pos': (800, 500), 'events': []}
        self.mouse = MockMouse(self.holder)
        patches = [patch.object(ge, 'load_settings', return_value={}),
                   patch.object(ge, 'save_setting')]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.ctrl = ge.Controller(mouse=self.mouse)
        self.addCleanup(self.ctrl.stop_cursor)
        self.addCleanup(self.ctrl.release)

    @property
    def position(self):
        return self.holder['pos']

    @position.setter
    def position(self, value):
        self.holder['pos'] = value

    @property
    def events(self):
        return self.holder['events']

    def test_lock_survives_reordering_and_rejects_one_frame_hand(self):
        lock = self.ctrl.lock
        own, _, _ = hand(.3)
        other, _, _ = hand(.8)
        self.assertIsNone(lock.pick([(own, 'Right')], 0., 1.5))
        lock.pick([(own, 'Right')], .033, 1.5)
        self.assertEqual(lock.pick([(own, 'Right')], .066, 1.5), 0)
        for i in range(3, 20):
            dets = [(other, 'Right'), (own, 'Right')] if i % 2 else [(own, 'Right'), (other, 'Right')]
            self.assertIs(dets[lock.pick(dets, i / 30, 1.5)][0], own)
        self.assertIsNone(lock.pick([(other, 'Right')], .7, 1.5))

    def test_cursor_ticks_between_camera_frames_and_freezes(self):
        c = self.ctrl
        c.start_cursor()
        started = time.monotonic()
        # Измерения ~30 Гц, отдельный поток должен добавлять промежуточные положения.
        while time.monotonic() - started < 1.3:
            with c.cursor_mutex:
                c.move(8, 0, time.monotonic())
            time.sleep(1 / 30)
        updates = [e for e in self.events if e[0] == 'move']
        self.assertGreater(len(updates), 45)
        self.assertGreater(c.cursor_hz, 35)
        c.release()
        frozen = self.position
        time.sleep(.1)
        self.assertEqual(self.position, frozen)
        c.stop_cursor()
        self.assertIsNone(c.cursor_error)

    def test_clutch_invalid_hand_and_click_cancel_prediction(self):
        c = self.ctrl
        c.cursor_thread = Point()  # управляем тактами вручную, не создаём поток
        self.addCleanup(setattr, c, 'cursor_thread', None)
        lm, w, _ = hand()
        for i in range(15):
            c.update(lm, w, i / 30, (640, 480))
            c.render_cursor(i / 30 + .02)
        # Щипок даёт ровно down/up, во время удержания нет движения потока.
        lm, w, _ = hand(pinch=True)
        for i in range(15, 21):
            c.update(lm, w, i / 30, (640, 480))
            c.render_cursor(i / 30 + .02)
        self.assertEqual(len([e for e in self.events if e[0] == 'mouseDown']), 1)
        clicked = self.position
        c.render_cursor(.72)
        self.assertEqual(self.position, clicked)
        c.release()
        self.assertEqual(len([e for e in self.events if e[0] == 'mouseUp']), 1)
        c.motion.submit((1200, 500), .8)
        lm, w, _ = hand(fist=True)
        self.assertEqual(c.update(lm, w, .83, (640, 480)), 'CLUTCH')
        c.render_cursor(.85)
        self.assertEqual(self.position, clicked)
        c.motion.submit((1200, 500), .86)
        lm[5].x = float('nan')
        self.assertEqual(c.update(lm, w, .9, (640, 480)), 'HAND UNCERTAIN')
        c.render_cursor(.91)
        self.assertEqual(self.position, clicked)

    def test_physical_mouse_takes_over_without_jump(self):
        c = self.ctrl
        c.motion.submit((1200, 500), 1.)
        self.position = (400, 200)
        c.render_cursor(1.02)
        self.assertEqual(c.motion.target, (400, 200))
        self.assertEqual(self.position, (400, 200))

    def test_dpi_path_is_not_amplified_by_prediction(self):
        c = self.ctrl
        c.cursor_thread = Point()
        self.addCleanup(setattr, c, 'cursor_thread', None)
        for i in range(60):
            # Покой для прогрева, затем ровно 0.5 дюйма по модели камеры.
            distance = min(1., max(0., (i - 15) / 15)) * .5 * Config.INCH
            lm, world, _ = hand(.45 + distance * 2)
            c.update(lm, world, i / 30, (640, 480))
            c.render_cursor(i / 30 + .01)
            c.render_cursor(i / 30 + .026)
        self.assertAlmostEqual(c.cur_x - 800, 500, delta=25)

    def test_leaving_rest_does_not_dump_dead_zone_in_one_frame(self):
        c = self.ctrl
        c.start_t, c.stick_t, c.out = 0., 1., (0., 0.)
        c.resting = True
        c.fx.dx, c.fy.dx = 100., 0.
        radius = c.deadband * 100
        self.assertEqual(c.stick(radius * 1.5, 0., 1.03, 100), (0., 0.))
        positions = [c.stick(10., 0., 1.03 + i / 30, 100)[0] for i in range(1, 25)]
        self.assertTrue(all(a <= b for a, b in zip(positions, positions[1:])))
        self.assertAlmostEqual(positions[-1], 10., places=5)

    def test_pause_and_two_hand_handoff_stop_pending_motion(self):
        c = self.ctrl
        c.motion.submit((1200, 500), .03)
        c.paused = True
        lm, world, _ = hand()
        self.assertEqual(c.update(lm, world, .04, (640, 480)), 'PAUSED')
        c.render_cursor(.05)
        self.assertEqual(self.position, (800, 500))
        c.paused = False
        c.motion.submit((1200, 500), .06)
        c.release()    # тот же переход, что перед TwoHands.update
        c.render_cursor(.07)
        self.assertEqual(self.position, (800, 500))

    def test_brief_occlusion_does_not_jump_or_repeat_click(self):
        c = self.ctrl
        lm, world, _ = hand()
        for i in range(15):
            c.update(lm, world, i / 30, (640, 480))
        lm, world, _ = hand(pinch=True)
        for i in range(15, 19):
            c.update(lm, world, i / 30, (640, 480))
        self.assertTrue(c.left_down)
        c.lost_hand(19 / 30)
        self.assertFalse(c.left_down)
        fixed = self.position
        # Рука вернулась в другом месте, всё ещё сжимая пальцы.
        lm, world, _ = hand(.5, pinch=True)
        for i in range(20, 24):
            c.update(lm, world, i / 30, (640, 480))
        self.assertEqual(self.position, fixed)
        self.assertEqual(len([e for e in self.events if e[0] == 'mouseDown']), 1)
        self.assertLess(c.start_t, 20 / 30)


if __name__ == '__main__':
    unittest.main()
