"""Measure live PowerPoint capture, NLLB translation and Qt rendering on Windows."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
import win32com.client

from hand_control_x import live_presentation
from hand_control_x.presentation import SLIDES, SlideCache
from hand_control_x.presentation_latency import LatencyLog


def build_deck(deck, path):
    for blocks in SLIDES.values():
        slide = deck.Slides.Add(deck.Slides.Count + 1, 12)
        for index, text in enumerate(blocks):
            box = slide.Shapes.AddTextbox(1, 35, 30 + 75 * index, 630, 65)
            box.TextFrame.TextRange.Text = text
            box.TextFrame.TextRange.Font.Size = 22
    image = Image.new("RGB", (1600, 900), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("arial.ttf", 64)
    for index, text in enumerate(("Camera calibration", "Keep both hands in view.")):
        draw.text((100, 130 + index * 140), text, font=font, fill="black")
    image.save(path)
    slide = deck.Slides.Add(3, 12)
    slide.Shapes.AddPicture(str(path), 0, -1, 0, 0, deck.PageSetup.SlideWidth, deck.PageSetup.SlideHeight)


def run(args, folder, stream):
    route = ("ru", args.second_language)
    trace = LatencyLog(stream, "en", route, "offscreen-preview")
    cases = [(slide, cache) for _ in range(args.runs) for slide in (1, 2, 3)
             for cache in ("miss", "hit")]
    schedule = [(1, "startup")]
    for slide, cache in cases:
        schedule.extend(((4, "separator"), (slide, cache)))
    # Allow B to be observed before returning to A, while B is still being translated.
    schedule.extend(((4, "separator"), (1, "rapid_a"), (2, "rapid_b"), (1, "rapid_return")))
    office = win32com.client.Dispatch("PowerPoint.Application")
    if office.SlideShowWindows.Count:
        raise RuntimeError("Close the running PowerPoint show before the probe")
    deck = office.Presentations.Add()
    with ExitStack() as cleanup:
        cleanup.callback(deck.Close)
        build_deck(deck, folder / "image.png")
        deck.Slides.Add(4, 12).Shapes.AddTextbox(1, 35, 30, 630, 60).TextFrame.TextRange.Text = "Intermission"
        deck.SlideShowSettings.ShowType = 2
        deck.SaveAs(str(folder / "probe.pptx"))
        show = deck.SlideShowSettings.Run()
        cleanup.callback(show.View.Exit)
        app = QApplication(["probe", "-platform", "offscreen"])
        timer = QTimer()
        original_cache = SlideCache
        original_prefetch = live_presentation.PowerPointSource.prefetch_blocks
        cache = None
        index = 0
        current_revision = 0
        deadline = monotonic() + 180
        arrival_at = None
        soak_until = None
        errors = []

        def new_cache(*values):
            nonlocal cache
            cache = original_cache(*values)
            return cache

        def drive():
            nonlocal index, current_revision, deadline, arrival_at, soak_until
            try:
                now = monotonic()
                if now >= deadline:
                    raise RuntimeError(f"Timed out waiting for visit {index}")
                row = trace.row
                if row is None or row["revision"] <= current_revision:
                    return
                slide, case = schedule[index]
                row["case"] = case
                row["fixture_slide"] = slide
                if case == "rapid_b":
                    if arrival_at is None:
                        arrival_at = now
                    if now - arrival_at < 0.12:
                        return
                elif (any(screen["full"] is None for screen in row["screens"])
                      or "translation" not in row):
                    return
                if case in ("hit", "miss") and row["cache"] != case:
                    raise RuntimeError(f"Expected {case} for slide {slide}, got {row['cache']}")
                current_revision = row["revision"]
                index += 1
                arrival_at = None
                if index == len(schedule):
                    if args.soak_seconds and soak_until is None:
                        soak_until = now + args.soak_seconds
                    if soak_until is None or now >= soak_until:
                        app.quit()
                        return
                    schedule.append((2 if slide != 2 else 3, "soak"))
                next_slide, next_case = schedule[index]
                if next_case == "miss":
                    with cache.lock:
                        cache.entries.clear()
                show.View.GotoSlide(next_slide)
                deadline = now + 45
            except Exception as exc:
                errors.append(exc)
                app.quit()

        def prefetch(source):
            return original_prefetch(source) if soak_until is not None else ()

        timer.timeout.connect(drive)
        timer.start(40)
        with (patch("PySide6.QtWidgets.QApplication", return_value=app),
              patch.object(live_presentation, "SlideCache", new_cache),
              patch.object(live_presentation.PowerPointSource, "prefetch_blocks", prefetch)):
            options = argparse.Namespace(powerpoint=True, capture_only=False, targets=route, screens=None,
                                         preview_overlay=None, speech=False,
                                         translation_backend=args.translation_backend,
                                         profile=args.profile, source="en", tesseract=None, tessdata=None)
            result = live_presentation.live(options, trace)
        timer.stop()
        if errors:
            raise errors[0]
        if result or index != len(schedule):
            raise RuntimeError("Acceptance probe did not complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--second-language", choices=("ru", "zh"), default="zh")
    parser.add_argument("--translation-backend", choices=("auto", "pytorch"), default="auto")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--soak-seconds", type=int, default=0)
    parser.add_argument("--profile", type=Path, default=Path("subtitle-profile.example.json"))
    args = parser.parse_args()
    if args.runs < 1 or args.soak_seconds < 0:
        parser.error("Use a positive run count and a nonnegative soak duration")
    with TemporaryDirectory() as directory, args.output.open("x", encoding="utf-8") as stream:
        run(args, Path(directory), stream)


if __name__ == "__main__":
    main()
