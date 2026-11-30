import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QObject, Qt, Signal
    from PySide6.QtWidgets import QApplication

    from hand_control_x.presentation_display import PresentationDisplay
except ImportError:
    QApplication = None

from hand_control_x.presentation import PreviewFrame


@unittest.skipIf(QApplication is None, "PySide6 is not installed")
class PresentationDisplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory(dir=".")
        cls.addClassCleanup(temp.cleanup)
        config = Path(temp.name) / "screens.json"
        config.write_text(json.dumps({"screens": [
            {"name": "presenter", "width": 800, "height": 600},
            {"name": "russian", "x": 800, "width": 1200, "height": 900, "dpr": 1.5},
            {"name": "chinese", "x": -1600, "width": 1600, "height": 1200, "dpr": 2.0},
        ]}), encoding="utf-8")
        relative_config = config.resolve().relative_to(Path.cwd())
        cls.app = QApplication.instance() or QApplication(["test", "-platform", f"offscreen:configfile={relative_config}"])
        cls.screens = {screen.name(): screen for screen in cls.app.screens()}

    def test_preview_renders_and_clears_both_languages(self):
        view = PresentationDisplay(self.app, ("ru", "zh"), None)
        self.addCleanup(view.preview.close)
        view.render(PreviewFrame(1, 0, ("Слайд",), False, 0))
        view.render(PreviewFrame(1, 1, ("幻灯片",), True, 0))
        self.assertEqual([panel.label.text() for panel in view.panels], ["RU\n\nСлайд", "ZH\n\n幻灯片"])
        view.clear()
        self.assertTrue(all(not panel.label.text() for panel in view.panels))

    def test_paint_counts_the_frame_that_survives_coalescing_and_clear(self):
        painted = []
        view = PresentationDisplay(self.app, ("ru", "zh"), None,
                                   painted=lambda frame, _ns: painted.append(frame))
        self.addCleanup(view.preview.close)
        frame = PreviewFrame(1, 0, ("Current", "Full"), True, 0)
        view.render(PreviewFrame(1, 0, ("Current",), False, 0))
        view.render(frame)
        view.render(PreviewFrame(1, 1, ("Old",), False, 0))
        view.panels[1].clear()
        self.app.processEvents()
        self.assertEqual(painted, [frame])

    def test_overlay_is_positioned_above_the_show_without_accepting_focus(self):
        view = PresentationDisplay(self.app, ("en", "zh"), None, preview_overlay=(18, 40, 550, 430))
        self.addCleanup(view.preview.close)
        self.assertEqual(view.preview.geometry().getRect(), (18, 40, 550, 430))
        self.assertTrue(view.preview.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(view.preview.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)

    def test_speech_window_keeps_its_text_when_the_slide_changes(self):
        view = PresentationDisplay(self.app, ("ru", "zh"), None, preview_overlay=(0, 10, 760, 200),
                                   speech=("Test microphone", "en"))
        self.addCleanup(view.preview.close)
        self.addCleanup(view.speech.close)
        self.assertTrue(view.preview.isVisible() and view.speech.isVisible())
        self.assertFalse(view.preview.frameGeometry().intersects(view.speech.frameGeometry()))
        view.speech.render("Spoken phrase", "")
        view.render(PreviewFrame(1, 0, ("Слайд",), True, 0))
        view.clear()
        self.assertEqual(view.speech.caption.label.text(), "Spoken phrase")
        self.assertEqual(view.panels[0].label.text(), "")
        closed = []
        view.speech.closed.connect(lambda: closed.append(True))
        view.speech.close()
        self.assertEqual(closed, [True])
        self.assertTrue(view.preview.isVisible())

    def test_routing_reconnect_and_primary_protection(self):
        if not {"presenter", "russian", "chinese"} <= self.screens.keys():
            self.skipTest("Qt offscreen platform does not provide multiple displays")
        presenter, russian, chinese = (self.screens[name] for name in ("presenter", "russian", "chinese"))

        class Topology(QObject):
            screenAdded = Signal(object)
            screenRemoved = Signal(object)
            primaryScreenChanged = Signal(object)
            active = [presenter, russian, chinese]
            primary = presenter

            def screens(self):
                return self.active

            def primaryScreen(self):
                return self.primary

            def setQuitOnLastWindowClosed(self, enabled):
                self.quit_on_close = enabled

        topology = Topology()
        painted = []
        with patch("hand_control_x.presentation_display.monitor_id", side_effect=lambda screen: screen.name()):
            view = PresentationDisplay(topology, ("ru", "zh"), ("russian", "chinese"),
                                       painted=lambda frame, _ns: painted.append(frame))
            ru, zh = view.panels
            self.addCleanup(ru.bind, None)
            self.addCleanup(zh.bind, None)
            self.app.processEvents()
            self.assertFalse(topology.quit_on_close)
            for panel, screen in zip(view.panels, (russian, chinese)):
                self.assertEqual(panel.windowHandle().screen(), screen)
                self.assertEqual(panel.geometry(), screen.geometry())
                self.assertTrue(panel.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            self.assertNotEqual(russian.devicePixelRatio(), chinese.devicePixelRatio())

            # Qt may still list the removed screen while delivering this signal.
            topology.screenRemoved.emit(chinese)
            self.assertFalse(zh.isVisible())
            self.assertTrue(ru.isVisible())
            view.clear()
            view.render(PreviewFrame(2, 1, ("新幻灯片",), False, 0))
            self.app.processEvents()
            self.assertFalse(painted)
            topology.screenAdded.emit(chinese)
            self.app.processEvents()
            self.assertTrue(zh.isVisible())
            self.assertEqual(zh.label.text(), "ZH\n\n新幻灯片")
            self.assertEqual(zh.windowHandle().screen(), chinese)
            self.assertEqual([(frame.revision, frame.screen) for frame in painted], [(2, 1)])

            topology.primary = russian
            topology.primaryScreenChanged.emit(russian)
            self.assertFalse(ru.isVisible())
            self.assertTrue(zh.isVisible())
            topology.primary = presenter
            topology.primaryScreenChanged.emit(presenter)
            self.assertTrue(ru.isVisible())
