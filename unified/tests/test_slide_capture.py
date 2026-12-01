from concurrent.futures import Future
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from PIL import Image, ImageDraw

from hand_control_x.live_presentation import Latest
from hand_control_x.slide_capture import ScreenSource, Tesseract, slide_blocks, text_blocks


def items(*entries):
    return NS(Count=len(entries), Item=lambda index: entries[index - 1])


def text_shape(ident, text, *, top=0, left=0):
    return NS(Id=ident, Visible=-1, Type=17, Top=top, Left=left, HasTable=0,
              HasTextFrame=-1, TextFrame=NS(HasText=-1, TextRange=NS(Text=text,
                  ParagraphFormat=NS(Bullet=NS(Type=0)))))


class SlideCaptureTest(TestCase):
    def test_title_first_then_groups_and_list_paragraphs(self):
        title = text_shape(1, "Title", top=35)
        group = NS(Id=2, Visible=-1, Type=6, Top=12, Left=0, GroupItems=items(
            text_shape(3, "Second", left=100), text_shape(4, "First\r120 Hz", left=1),
        ))
        hidden = text_shape(5, "hidden")
        hidden.Visible = 0
        shapes = items(hidden, group, title)
        shapes.HasTitle, shapes.Title = -1, title
        self.assertEqual(slide_blocks(NS(Shapes=shapes)), ("Title", "First", "120 Hz", "Second"))

    def test_bullets_and_numbered_paragraphs_preserve_their_markers(self):
        bullets = [NS(Type=1, Visible=-1), NS(Type=2, Visible=-1, Number=3)]
        text = NS(Text="Open\rChoose 120 Hz", ParagraphFormat=NS(Bullet=NS(Type=-2)),
                  Paragraphs=lambda index, _: NS(ParagraphFormat=NS(Bullet=bullets[index - 1])))
        self.assertEqual(text_blocks(text), ("• Open", "3. Choose 120 Hz"))

    def test_ocr_groups_wrapped_lines_and_reuses_identical_images(self):
        image = Image.new("RGB", (4, 4), "white")
        ocr = Tesseract("en", executable="tesseract-test")
        response = NS(returncode=0, stdout=b"Title\r\n\r\n1. A long line\r\nwraps\r\n2. A new item\f")
        with patch("hand_control_x.slide_capture.subprocess.run", return_value=response) as run:
            expected = ("Title", "1. A long line wraps", "2. A new item")
            self.assertEqual(ocr.recognize(image), expected)
            self.assertEqual(ocr.recognize(image.copy()), expected)
            run.assert_called_once()
            image.putpixel((0, 0), (0, 0, 0))
            ocr.recognize(image)
            self.assertEqual(run.call_count, 2)

    def test_pixel_source_debounces_changes_and_submits_once(self):
        blank = Image.new("RGB", (400, 200), "white")
        alternate = blank.copy()
        ImageDraw.Draw(alternate).rectangle((10, 10, 140, 90), fill="black")
        changes, accepted = [], []

        def invalidate():
            changes.append(len(changes) + 1)
            return changes[-1]

        source = ScreenSource((0, 0, 400, 200))
        for moment, image in enumerate((blank, blank, blank, alternate, blank, blank, blank)):
            with patch("hand_control_x.slide_capture.monotonic", return_value=1 + moment / 8):
                with patch("hand_control_x.slide_capture.ImageGrab.grab", return_value=image):
                    source.poll(invalidate, lambda revision, content: accepted.append((revision, content.image)))
        self.assertEqual(changes, [1, 2, 3])
        self.assertEqual([revision for revision, _ in accepted], [1, 3])

    def test_running_item_is_discarded_and_only_latest_pending_item_starts(self):
        futures = []

        def submit(action):
            future = Future()
            futures.append((future, action))
            return future

        queue = Latest(NS(submit=submit))
        results = []
        done = lambda revision, result: results.append((revision, result))
        queue.replace(1, lambda: "old")
        queue.replace(2, lambda: "replaced")
        queue.replace(3, lambda: "current")
        futures[0][0].set_result(futures[0][1]())
        queue.poll(3, done, self.fail)
        self.assertEqual(results, [])
        self.assertEqual(len(futures), 2)
        futures[1][0].set_result(futures[1][1]())
        queue.poll(3, done, self.fail)
        self.assertEqual(results, [(3, "current")])
