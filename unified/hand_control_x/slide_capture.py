"""Text sources for the live presentation mode."""
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import blake2b
from io import BytesIO
from inspect import signature
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns

from PIL import Image, ImageChops, ImageGrab, ImageStat


@dataclass(frozen=True)
class SlideText:
    blocks: tuple[str, ...] = ()
    image: Image.Image | None = None
    observed_ns: int | None = None


def paragraphs(text):
    return tuple(line.strip() for line in re.split(r"[\r\n\v]+", text) if line.strip())


def ocr_paragraphs(text):
    blocks = []
    for paragraph in re.split(r"\n[^\S\n]*\n", text.replace("\f", "")):
        lines = []
        for line in paragraphs(paragraph):
            if lines and re.match(r"(?:[•●▪*–-]|\d+[.)])\s", line):
                blocks.append(" ".join(lines))
                lines.clear()
            lines.append(line)
        if lines:
            blocks.append(" ".join(lines))
    return tuple(blocks)


def text_blocks(text_range):
    text = text_range.Text
    if text_range.ParagraphFormat.Bullet.Type == 0:
        return paragraphs(text)
    blocks = []
    for index, paragraph in enumerate(text.split("\r"), 1):
        lines = paragraphs(paragraph)
        if not lines:
            continue
        bullet = text_range.Paragraphs(index, 1).ParagraphFormat.Bullet
        marker = (f"{bullet.Number}. " if bullet.Type == 2 else "• ") if bullet.Visible == -1 else ""
        blocks.append(marker + " ".join(lines))
    return tuple(blocks)


def shape_blocks(shape):
    if shape.Visible == 0:
        return ()
    if shape.Type == 6:  # msoGroup
        return tuple(block for item in reading_order(shape.GroupItems) for block in shape_blocks(item))
    if shape.HasTable:
        import pywintypes

        table = shape.Table
        rows = []
        for row in range(1, table.Rows.Count + 1):
            cells = []
            for column in range(1, table.Columns.Count + 1):
                # PowerPoint raises E_INVALIDARG on covered coordinates of merged cells.
                try:
                    field = table.Cell(row, column).Shape.TextFrame.TextRange.Text
                except pywintypes.com_error as exc:
                    if exc.hresult != -2147024809 and not (
                        exc.excepinfo and exc.excepinfo[-1] == -2147024809
                    ):
                        raise
                    field = ""
                cells.append(" ".join(paragraphs(field)))
            if any(cells):
                rows.append("\t".join(cells))
        return tuple(rows)
    if shape.HasTextFrame and shape.TextFrame.HasText:
        return text_blocks(shape.TextFrame.TextRange)
    return ()


def reading_order(collection):
    return sorted((collection.Item(index) for index in range(1, collection.Count + 1)),
                  key=lambda shape: (round(shape.Top / 8), shape.Left, shape.Top))


def slide_blocks(slide):
    shapes = slide.Shapes
    title = shapes.Title if shapes.HasTitle else None
    blocks = list(shape_blocks(title)) if title is not None else []
    for shape in reading_order(shapes):
        if title is None or shape.Id != title.Id:
            blocks.extend(shape_blocks(shape))
    return tuple(blocks)


class PowerPointSource:
    """Attach to a running PowerPoint show and confirm each change through View.Slide."""

    def __init__(self):
        import pythoncom
        import pywintypes
        from win32com import client

        self.com = pythoncom
        self.error = pywintypes.com_error
        self.client = client
        self.app = self.events = self.key = None
        self.retry_at = 0.0
        self.next_poll = 0.0
        self.event_count = 0
        self.dirty = False
        self.blocks = ()
        self.prefetch_key = None
        self.prefetch_order = iter(())
        self.com.CoInitialize()

    def attach(self):
        if monotonic() < self.retry_at:
            return
        self.retry_at = monotonic() + 1.0
        try:
            self.app = self.client.GetActiveObject("PowerPoint.Application")
        except self.error:
            return
        source = self

        class Events:
            def OnSlideShowBegin(self, _window):
                source.event_count += 1
                source.next_poll = 0.0

            OnSlideShowNextSlide = OnSlideShowBegin

            def OnPresentationSave(self, _presentation):
                source.dirty = True
                source.prefetch_key = None
                source.next_poll = 0.0

            def OnSlideShowEnd(self, _presentation):
                source.next_poll = 0.0

        try:
            self.events = self.client.WithEvents(self.app, Events)
        except (self.error, AttributeError, TypeError):
            # Polling also covers Office installations where the type library is unavailable.
            self.events = None

    def poll(self, invalidate, publish):
        self.com.PumpWaitingMessages()
        if self.app is None:
            self.attach()
        now = monotonic()
        if self.app is None or now < self.next_poll:
            return
        self.next_poll = now + 0.08
        try:
            windows = self.app.SlideShowWindows
            view = windows.Item(1).View if windows.Count else None
            slide = view.Slide if view is not None and view.State in (1, 2) else None
            key = (windows.Item(1).Presentation.FullName, slide.SlideID) if slide is not None else None
            if key == self.key and not self.dirty:
                return
            observed_ns = perf_counter_ns()
            blocks = slide_blocks(slide) if slide is not None else ()
            self.dirty = False
            if key == self.key and blocks == self.blocks and (blocks or slide is None):
                return
            revision = invalidate()
            image = None
            if slide is not None and not blocks:
                with TemporaryDirectory() as folder:
                    path = Path(folder) / "slide.png"
                    slide.Export(str(path), "PNG", 1600)
                    with Image.open(path) as exported:
                        image = exported.convert("RGB")
            self.key = key
            self.blocks = blocks
            publish(revision, SlideText(blocks, image, observed_ns))
        except self.error as exc:
            if exc.hresult in (-2147418111, -2147417846):
                return  # PowerPoint is busy switching views. Retry on the next poll.
            self.detach()
            if self.key is not None:
                self.key = None
                publish(invalidate(), SlideText())

    def prefetch_blocks(self):
        """Read one neighboring slide on the COM thread while translation is idle."""
        if self.app is None:
            return ()
        try:
            windows = self.app.SlideShowWindows
            if windows.Count:
                window = windows.Item(1)
                deck, index = window.Presentation, window.View.Slide.SlideIndex
            elif self.app.Presentations.Count:
                deck, index = self.app.ActivePresentation, 0
            else:
                return ()
            key = (deck.FullName, index, deck.Slides.Count)
            if key != self.prefetch_key:
                self.prefetch_key = key
                indexes = (item for item in range(1, key[2] + 1) if item != index)
                order = sorted(indexes, key=lambda item: (abs(item - index), item < index))
                self.prefetch_order = iter(order)
            item = next(self.prefetch_order, None)
            if item is None:
                return ()
            slide = deck.Slides.Item(item)
            return () if slide.SlideShowTransition.Hidden == -1 else slide_blocks(slide)
        except self.error:
            return ()

    def detach(self):
        if self.events is not None:
            try:
                self.events.close()
            except self.error:
                pass
        self.events = self.app = None
        self.prefetch_key = None

    def close(self):
        try:
            self.detach()
        finally:
            self.com.CoUninitialize()


class ScreenSource:
    """Emit one image after the selected window or region has settled."""

    def __init__(self, region=None, hwnd=None):
        if hwnd is not None and "window" not in signature(ImageGrab.grab).parameters:
            raise RuntimeError("--hwnd requires Pillow 11.2.1 or newer. --region also works with earlier releases.")
        self.region = region
        self.hwnd = hwnd
        self.candidate = self.revision = None
        self.observed_ns = None
        self.settle_at = 0.0
        self.sent = False
        self.last_poll = 0.0

    def poll(self, invalidate, publish):
        now = monotonic()
        if now - self.last_poll < 0.075:
            return
        self.last_poll = now
        observed_ns = perf_counter_ns()
        if self.hwnd is not None:
            from win32gui import IsWindow
            if not IsWindow(self.hwnd):
                raise RuntimeError(f"Presentation window {self.hwnd:#x} is closed")
            image = ImageGrab.grab(window=self.hwnd)
        else:
            image = ImageGrab.grab(bbox=self.region, all_screens=True)
        sketch = image.convert("L").resize((192, 108))
        if self.candidate is None or ImageStat.Stat(ImageChops.difference(sketch, self.candidate)).mean[0] > 0.65:
            self.candidate = sketch
            self.revision = invalidate()
            self.observed_ns = observed_ns
            self.settle_at = monotonic() + 0.1
            self.sent = False
        elif not self.sent and monotonic() >= self.settle_at:
            self.sent = True
            publish(self.revision, SlideText(image=image, observed_ns=self.observed_ns))


OCR_LANGUAGE = {"en": "eng", "ru": "rus", "zh": "chi_sim"}


class Tesseract:
    def __init__(self, source, executable=None, data=None):
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "AIR-MOUSE-X" / "Tesseract"
        locations = (local / "tesseract.exe",
                     Path(os.environ.get("ProgramFiles", "")) / "Tesseract-OCR" / "tesseract.exe")
        installed = next((path for path in locations if path.is_file()), None)
        self.executable = executable or shutil.which("tesseract") or installed
        if self.executable is None:
            raise RuntimeError("Tesseract not found. Install it or pass --tesseract PATH.")
        self.language = OCR_LANGUAGE[source]
        local_data = local / "tessdata-fast"
        self.data = data or (local_data if local_data.is_dir() else None)
        self.options = ["--tessdata-dir", str(self.data)] if self.data else []
        self.cached = OrderedDict()

    def recognize(self, image):
        key = (image.mode, image.size, blake2b(image.tobytes(), digest_size=16).digest())
        if key in self.cached:
            self.cached.move_to_end(key)
            return self.cached[key]
        raw = BytesIO()
        image.save(raw, format="PNG", compress_level=1)
        result = subprocess.run(
            [str(self.executable), "stdin", "stdout", *self.options, "-l", self.language, "--oem", "1", "--psm", "3"],
            input=raw.getvalue(), capture_output=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip())
        blocks = ocr_paragraphs(result.stdout.decode("utf-8"))
        self.cached[key] = blocks
        if len(self.cached) > 16:
            self.cached.popitem(last=False)
        return blocks
