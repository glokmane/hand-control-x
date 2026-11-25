"""Рендер HUD и панелей, калибровка, разбор голосовых команд, псевдоним hand_control.

Без камеры, микрофона и реальной мыши.
"""
import math
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2
import numpy as np

from hand_control_x.calibration import Calibration  # noqa: E402
from hand_control_x.depth_engine import DepthEngine  # noqa: E402
from hand_control_x.gesture_engine import Controller  # noqa: E402
from hand_control_x.gestures_panel import GesturesPanel  # noqa: E402
from hand_control_x.hud_renderer import HudRenderer  # noqa: E402
from hand_control_x.side_panel import SidePanel  # noqa: E402
from hand_control_x.voice import parse  # noqa: E402


class Pt:
    def __init__(self, x, y, z=0.0):
        self.x, self.y, self.z = x, y, z


class MockMouse:
    screen_width, screen_height = 1920, 1080

    def __init__(self):
        self.pos, self.events = (960, 540), []

    def position(self):
        return self.pos

    def move_to(self, x, y):
        self.pos = (int(x), int(y))

    def left_click(self):
        self.events.append("click")

    def right_click(self):
        self.events.append("rclick")

    def double_click(self):
        self.events.append("dclick")

    def start_drag(self):
        self.events.append("drag+")

    def stop_drag(self):
        self.events.append("drag-")

    def scroll(self, dy):
        self.events.append(f"scroll{dy}")

    def freeze(self, ms):
        pass

    def ctrl_scroll(self, steps):
        self.events.append(f"ctrlscroll{steps}")

    def hotkey(self, *keys):
        pass

    def zoom_in(self):
        pass

    def zoom_out(self):
        pass

    def zoom_reset(self):
        pass


def synthetic_hand(center=(320, 240), scale_px=90.0):
    lm, wlm = [], []
    for i in range(21):
        ang = i / 21 * 2 * math.pi
        px = center[0] + scale_px * 0.55 * math.cos(ang)
        py = center[1] + scale_px * 0.45 * math.sin(ang)
        x, y = px / 640.0, py / 480.0
        z = -0.5 + 0.005 * math.sin(ang)
        lm.append(Pt(x, y, z))
        wlm.append(Pt(x * 0.32, y * 0.24, z))
    return lm, wlm


def calibration_data():
    data = {"open": [], "fist": [], "pinch": []}
    for s, bends, pinch_d in (("open", 20, 0.5), ("fist", 100, 0.5), ("pinch", 25, 0.08)):
        for k in range(20):
            data[s].append({
                "bends": {f: bends + (k % 3) * 2
                          for i, f in enumerate(("index", "middle", "ring", "pinky"))},
                "pinch": pinch_d + (k % 3) * 0.01,
                "pos": (k * 0.001, k * 0.001), "speed": 0.05})
    return data


class PanelTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        import hand_control_x.gesture_engine as ge
        patches = [patch.object(ge, 'load_settings', return_value={}),
                   patch.object(ge, 'save_setting')]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.ctrl = Controller(mouse=MockMouse())
        self.addCleanup(self.ctrl.stop_cursor)

    def test_engine_update_with_synthetic_hand(self):
        c = self.ctrl
        lm, wlm = synthetic_hand()
        px = [(int(p.x * 640), int(p.y * 480)) for p in lm]
        gesture = None
        t0 = time.time()
        for step in range(8):
            t = t0 + step / 30.0
            shift = min(step * 4, 28)
            lm2 = [Pt(p.x + shift / 640.0, p.y, p.z) for p in lm]
            gesture = c.update(lm2, wlm, t, (640, 480), landmarks_px=px, palm_scale_px=90.0)
        self.assertIn(gesture, ("MOVE", "PINCH?"))
        self.assertIsNotNone(c.depth_data)
        self.assertEqual(c.depth_data.depth_zone, "optimal")
        self.assertIn("index", c.touch)

    def test_hud_and_panels_render(self):
        c = self.ctrl
        lm, wlm = synthetic_hand()
        frame = np.full((480, 640, 3), (30, 32, 38), np.uint8)
        HudRenderer().render(frame, "MOVE", [(lm, "Right")], 0, None, c, 30.0, touch=c.touch)
        self.assertEqual(frame.shape, (480, 640, 3))
        radar = DepthEngine().render_3d_radar(c.depth_data)
        side = SidePanel(c).render(480, radar)
        self.assertEqual(side.shape, (480, 280, 3))
        panel = GesturesPanel()
        gp = np.full((480, panel.width, 3), (20, 22, 27), np.uint8)
        panel.render(gp, 480, "MOVE", c)
        self.assertEqual(gp.shape, (480, 270, 3))

    def test_prediction_toggle(self):
        from unittest.mock import patch
        import hand_control_x.gesture_engine as ge
        from hand_control_x.config import Config
        c = self.ctrl
        self.assertTrue(c.prediction_on)
        self.assertAlmostEqual(c.motion.horizon, Config.PREDICTION_MS / 1000.0)
        with patch.object(ge, 'save_setting') as save:
            c.set_prediction(False)
            save.assert_called_once_with('prediction_on', False)
        self.assertFalse(c.prediction_on)
        self.assertEqual(c.motion.horizon, 0.0)
        self.assertEqual(c.motion.max_lead, 0.0)
        c.set_prediction(True)
        self.assertAlmostEqual(c.motion.horizon, Config.PREDICTION_MS / 1000.0)

    def test_side_panel_slider_and_prediction_toggle(self):
        c = self.ctrl
        side = SidePanel(c)
        layout = side._get_layout(480)
        self.assertTrue(side.handle_mouse_event(
            cv2.EVENT_LBUTTONDOWN, layout["track_x1"] + layout["track_w"] // 2,
            layout["dpi_y"], 0, 480))
        self.assertGreater(c.dpi, 1200)
        side.handle_mouse_event(cv2.EVENT_LBUTTONUP, 0, 0, 0, 480)
        toggle_w = (layout["track_w"] - 8) // 2
        x_predict = layout["track_x1"] + toggle_w + 8 + 10
        before = c.prediction_on
        self.assertTrue(side.handle_mouse_event(
            cv2.EVENT_LBUTTONDOWN, x_predict, layout["toggle2_y"] + 5, 0, 480))
        self.assertNotEqual(c.prediction_on, before)

    def test_side_panel_wheel_adjusts_dpi_and_threshold(self):
        c = self.ctrl
        side = SidePanel(c)
        layout = side._get_layout(480)
        before = c.dpi
        wheel_up = 120 << 16
        self.assertTrue(side.handle_mouse_event(
            cv2.EVENT_MOUSEWHEEL, 100, layout["dpi_y"], wheel_up, 480))
        self.assertGreater(c.dpi, before)
        before_scale = c.touch_scale
        wheel_down = (0x10000 - 120) << 16  # -120 в 16-битном дополнении
        self.assertTrue(side.handle_mouse_event(
            cv2.EVENT_MOUSEWHEEL, 100, layout["dist_y"], wheel_down, 480))
        self.assertLess(c.touch_scale, before_scale)

    def test_side_panel_ai_toggle(self):
        c = self.ctrl
        side = SidePanel(c)
        layout = side._get_layout(480)
        self.assertFalse(c.ai_on)
        self.assertTrue(side.handle_mouse_event(
            cv2.EVENT_LBUTTONDOWN, 100, layout["toggle3_y"] + 5, 0, 480))
        self.assertTrue(c.ai_on)
        self.assertTrue(side.handle_mouse_event(
            cv2.EVENT_LBUTTONDOWN, 100, layout["toggle3_y"] + 5, 0, 480))
        self.assertFalse(c.ai_on)

    def test_calibration_computes_thresholds(self):
        result, problem = Calibration.compute(calibration_data())
        self.assertIsNone(problem)
        self.assertLess(result["pinch_on"], result["pinch_off"])
        self.assertGreater(result["max_bend"], 0)
        self.assertGreater(result["deadband"], 0)

    def test_calibration_rejects_bad_data(self):
        data = calibration_data()
        data["fist"] = data["open"]  # кулак не отличается от ладони
        result, problem = Calibration.compute(data)
        self.assertIsNone(result)
        self.assertIn("кулак", problem)

    def test_hand_control_alias_for_games(self):
        import hand_control
        self.assertEqual(hand_control.__name__, "hand_control_x")
        self.assertGreater(len(hand_control.CONNECTIONS), 0)
        self.assertTrue(callable(hand_control.dist))
        self.assertTrue(callable(hand_control.ensure_model))


class VoiceParseTests(unittest.TestCase):
    def test_command_parsing(self):
        self.assertIsNone(parse("компьютер слушай"))
        self.assertIsNone(parse("компьютер молчи"))
        desc, target, act, arg = parse("найди на ютубе котики")
        self.assertEqual(desc, "поиск на YouTube: котики")
        self.assertEqual(target, "browser")
        self.assertEqual(arg, "котики")
        desc, _, _, arg = parse("открой яндекс")
        self.assertEqual(arg, "яндекс")
        desc, _, _, _ = parse("следующая вкладка")
        self.assertEqual(desc, "следующая вкладка")
        desc, _, _, arg = parse("изменить dpi на тысяча пятьсот")
        self.assertEqual(desc, "изменить DPI")
        self.assertEqual(arg, 1500)
        desc, _, act, arg = parse("перемотай вперед на тридцать секунд")
        self.assertEqual(desc, "музыка: seek")
        self.assertEqual(arg, ("seek", 30))
        desc, _, _, arg = parse("громкость сорок")
        self.assertEqual(desc, "громкость 40%")
        self.assertEqual(arg, 40)


if __name__ == '__main__':
    unittest.main()
