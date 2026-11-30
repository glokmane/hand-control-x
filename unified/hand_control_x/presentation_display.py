"""Qt windows for displaying translated slides on the extended desktop."""
import ctypes
from ctypes import wintypes
from hashlib import sha256
import sys
from time import perf_counter_ns

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget


class MeasuredLabel(QLabel):
    def __init__(self, painted):
        super().__init__()
        self.painted = painted
        self.pending = None

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.pending is not None and self.isVisible():
            frame, self.pending = self.pending, None
            self.painted(frame, perf_counter_ns())


class DisplayDevice(ctypes.Structure):
    # DISPLAY_DEVICEW from wingdi.h.
    _fields_ = [
        ("size", wintypes.DWORD),
        ("name", wintypes.WCHAR * 32),
        ("description", wintypes.WCHAR * 128),
        ("flags", wintypes.DWORD),
        ("device_id", wintypes.WCHAR * 128),
        ("device_key", wintypes.WCHAR * 128),
    ]


def monitor_id(screen):
    if sys.platform == "win32":
        device = DisplayDevice()
        device.size = ctypes.sizeof(device)
        enumerate_display = ctypes.windll.user32.EnumDisplayDevicesW
        enumerate_display.argtypes = [wintypes.LPCWSTR, wintypes.DWORD,
                                      ctypes.POINTER(DisplayDevice), wintypes.DWORD]
        enumerate_display.restype = wintypes.BOOL
        # EDD_GET_DEVICE_INTERFACE_NAME returns an ID independent of DISPLAY1, DISPLAY2, etc.
        if enumerate_display(screen.name(), 0, ctypes.byref(device), 1) and device.device_id:
            return "monitor-" + sha256(device.device_id.casefold().encode()).hexdigest()[:16]
    if screen.serialNumber():
        return f"{screen.manufacturer()}:{screen.model()}:{screen.serialNumber()}"
    return None


def list_screens():
    app = QApplication([])
    for screen in app.screens():
        x, y, width, height = screen.geometry().getRect()
        role = "primary" if screen == app.primaryScreen() else "extended"
        identity = monitor_id(screen) or "(no stable ID)"
        print(f"{identity}  {screen.name()}  {role}  "
              f"{width}x{height} at ({x}, {y})  scale {screen.devicePixelRatio():g}")
    return 0


class SlidePanel(QScrollArea):
    def __init__(self, language, projection=False, painted=None):
        super().__init__()
        self.language = language
        self.label = MeasuredLabel(painted) if painted is not None else QLabel()
        if not projection:
            self.label.setText(language.upper())
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.label.setWordWrap(True)
        self.label.setMargin(32 if projection else 12)
        if projection:
            font = self.label.font()
            if language == "zh":
                font.setFamilies(["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"])
            font.setPointSize(28)
            self.label.setFont(font)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setStyleSheet("QScrollArea, QLabel { background: #101114; color: #f7f7f7; border: 0; }")
        self.setWidgetResizable(True)
        self.setWidget(self.label)

    def render(self, frame):
        if isinstance(self.label, MeasuredLabel):
            self.label.pending = frame
        self.label.setText(f"{self.language.upper()}\n\n" + "\n\n".join(frame.blocks))

    def clear(self):
        if isinstance(self.label, MeasuredLabel):
            self.label.pending = None
        self.label.clear()
        self.verticalScrollBar().setValue(0)
        self.horizontalScrollBar().setValue(0)


class ProjectionWindow(SlidePanel):
    def __init__(self, language, painted=None):
        super().__init__(language, projection=True, painted=painted)
        self.setWindowTitle(f"AIR MOUSE X · {language.upper()}")
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.display = None

    def bind(self, screen):
        if screen == self.display:
            return
        self.hide()
        if self.display is not None:
            self.display.geometryChanged.disconnect(self.setGeometry)
        self.display = screen
        if screen is not None:
            self.winId()
            self.windowHandle().setScreen(screen)
            self.setGeometry(screen.geometry())
            screen.geometryChanged.connect(self.setGeometry)
            self.show()


class PreviewWindow(QWidget):
    closed = Signal()

    def closeEvent(self, event):
        super().closeEvent(event)
        self.closed.emit()

    def pin(self):
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)


class SpeechWindow(PreviewWindow):
    def __init__(self, microphone, target):
        super().__init__()
        self.setWindowTitle(f"AIR MOUSE X · Микрофон → {target.upper()}")
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        layout = QVBoxLayout(self)
        device = QLabel(microphone)
        device.setTextFormat(Qt.TextFormat.PlainText)
        device.setToolTip(microphone)
        device.setWordWrap(True)
        layout.addWidget(device)
        self.caption = SlidePanel(target)
        self.caption.clear()
        layout.addWidget(self.caption)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def render(self, text, status):
        if text != self.caption.label.text():
            self.caption.label.setText(text)
            self.caption.verticalScrollBar().setValue(0)
        self.status.setText(status)
        self.status.setVisible(bool(status))


class PresentationDisplay:
    def __init__(self, app, targets, screen_ids, painted=None, preview_overlay=None, speech=None):
        if not screen_ids:
            self.preview = PreviewWindow()
            self.speech = SpeechWindow(*speech) if speech else None
            self.preview.setWindowTitle("AIR MOUSE X · Presentation preview")
            self.preview.resize(960, 400)
            self.panels = [SlidePanel(language, painted=painted) for language in targets]
            layout = QHBoxLayout(self.preview)
            for panel in self.panels:
                layout.addWidget(panel)
            if preview_overlay:
                self.preview.pin()
            if self.speech is not None:
                if preview_overlay:
                    self.speech.pin()
                    x, y, width, height = preview_overlay
                else:
                    area = app.primaryScreen().availableGeometry().adjusted(16, 16, -16, -16)
                    width = area.width()
                    height = min(400, area.height() // 2)
                    x, y = area.x(), area.bottom() - height + 1
                slide_width = (width - 16) * 3 // 5
                self.preview.setGeometry(x, y, slide_width, height)
                self.speech.setGeometry(x + slide_width + 16, y, width - slide_width - 16, height)
                self.speech.show()
            elif preview_overlay:
                self.preview.setGeometry(*preview_overlay)
            self.preview.show()
            return

        self.app = app
        self.screen_ids = screen_ids
        self.panels = [ProjectionWindow(language, painted=painted) for language in targets]
        self.presenter = app.primaryScreen()
        self.presenter_id = monitor_id(self.presenter) if self.presenter is not None else None
        app.setQuitOnLastWindowClosed(False)
        app.screenAdded.connect(self.sync)
        app.screenRemoved.connect(self.screen_removed, Qt.ConnectionType.DirectConnection)
        app.primaryScreenChanged.connect(self.sync)
        self.sync()
        for identity, panel in zip(screen_ids, self.panels):
            if panel.display is None:
                print(f"{panel.language.upper()}: waiting for extended monitor {identity}",
                      file=sys.stderr, flush=True)

    def screen_removed(self, screen):
        if screen == self.presenter:
            self.presenter = None
        self.sync(removed=screen)

    def sync(self, _screen=None, *, removed=None):
        primary = self.app.primaryScreen()
        screens = [(monitor_id(screen), screen) for screen in self.app.screens() if screen != removed]
        for identity, panel in zip(self.screen_ids, self.panels):
            matches = [screen for monitor, screen in screens if monitor == identity]
            target = matches[0] if len(matches) == 1 else None
            if identity == self.presenter_id or target in (primary, self.presenter):
                target = None
            panel.bind(target)

    def render(self, frame):
        self.panels[frame.screen].render(frame)

    def clear(self):
        for panel in self.panels:
            panel.clear()
