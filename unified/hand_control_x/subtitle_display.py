"""Subtitle outputs for the OpenCV HUD, presentation window and OBS."""
from functools import lru_cache
import os
from pathlib import Path
import queue
import re
import tempfile
import threading

import numpy as np
from PIL import Image, ImageDraw, ImageFont


@lru_cache(maxsize=8)
def font(size):
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for candidate in (windows / "msyh.ttc", windows / "simsun.ttc", windows / "segoeui.ttf",
                      Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
                      "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(str(candidate), size)
        except OSError:
            pass
    return ImageFont.load_default()


def wrap(text, face, width):
    current = ""
    for part in re.findall(r"[\u3400-\u9fff]|\s+|[^\u3400-\u9fff\s]+", text):
        if face.getlength(current + part) <= width:
            current += part if current or not part.isspace() else ""
            continue
        if current.strip():
            yield current.rstrip()
        current = ""
        for char in part.lstrip():
            if current and face.getlength(current + char) > width:
                yield current
                current = ""
            current += char
    if current.strip():
        yield current.rstrip()


@lru_cache(maxsize=8)
def band(text, status, width):
    size = min(26, max(13, width // 39))
    lines = []
    for paragraph in text.splitlines():
        face = font(size if not lines else max(12, size - 4))
        wrapped = list(wrap(paragraph, face, width - 24))
        if len(wrapped) > 2:
            wrapped = wrapped[:2]
            while wrapped[-1] and face.getlength(wrapped[-1] + "…") > width - 24:
                wrapped[-1] = wrapped[-1][:-1]
            wrapped[-1] += "…"
        lines.extend((line, face, "#ffffff") for line in wrapped)
    if status:
        face = font(13)
        lines.extend((line, face, "#ecd49a") for line in list(wrap(status, face, width - 24))[:1])
    image = Image.new("RGB", (width, 16 + sum(getattr(face, "size", 13) + 6 for _, face, _ in lines)), "#14141c")
    draw = ImageDraw.Draw(image)
    y = 7
    for line, face, color in lines:
        draw.text((width / 2, y), line, font=face, fill=color, anchor="mt")
        y += getattr(face, "size", 13) + 6
    return np.asarray(image)[:, :, ::-1].copy()


def hud(canvas, text, status):
    if not (text or status):
        return canvas
    image = band(text, status, canvas.shape[1])
    height = min(canvas.shape[0], image.shape[0])
    canvas[-height:] = image[-height:]
    return canvas


class Obs:
    def __init__(self, path):
        self.path = path
        self.latest = ""
        self.error = ""
        self._queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._queue.put("")

    def show(self, text):
        if text != self.latest:
            self.latest = text
            self._queue.put(text)

    def close(self):
        self._queue.put(None)
        self._thread.join(timeout=1)

    def _run(self):
        while True:
            text = self._queue.get()
            temp = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                                 dir=self.path.parent) as stream:
                    temp = Path(stream.name)
                    stream.write(text or "")
                os.replace(temp, self.path)
                self.error = ""
            except OSError as exc:
                self.error = f"OBS: {exc}"
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
            if text is None:
                return


class Overlay:
    def __init__(self, monitor):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtWidgets import QApplication, QLabel

        self.app = QApplication.instance() or QApplication(["AIR MOUSE X"])
        screens = self.app.screens()
        if not 1 <= monitor <= len(screens):
            raise ValueError(f"Номер экрана должен быть от 1 до {len(screens)}")
        self.screen = screens[monitor - 1]
        self.image_type = QImage
        self.pixmap_type = QPixmap
        flags = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                 Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput |
                 Qt.WindowType.WindowDoesNotAcceptFocus)
        self.label = QLabel(None, flags)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.label.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.last = None

    def show(self, text, status):
        screen = self.screen.geometry()
        key = (text, status, screen)
        if self.last != key:
            self.last = key
            if not text:
                self.label.hide()
            else:
                width = min(1250, int(screen.width() * 0.8))
                pixels = np.ascontiguousarray(band(text, status, width)[:, :, ::-1])
                height = pixels.shape[0]
                image = self.image_type(pixels.data, width, height, width * 3, self.image_type.Format.Format_RGB888)
                self.label.setPixmap(self.pixmap_type.fromImage(image.copy()))
                self.label.setGeometry(screen.x() + (screen.width() - width) // 2,
                                       screen.y() + screen.height() - height - 50, width, height)
                self.label.show()
        self.app.processEvents()

    def close(self):
        self.label.close()
        self.app.processEvents()
