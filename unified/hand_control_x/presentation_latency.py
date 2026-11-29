"""Collect live Qt paint times and compare them with annotated video frames."""
import argparse
from collections import defaultdict
import csv
import json
from math import ceil, inf, isfinite
from pathlib import Path
from time import perf_counter_ns

from .presentation import elapsed_ms


class LatencyLog:
    def __init__(self, stream, source, route, outputs):
        self.stream = stream
        self.source = source
        self.route = route
        self.outputs = outputs
        self.row = None
        self.rejected_frames = 0
        self.stale_paints = 0

    def write(self, row):
        self.stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.stream.flush()

    def begin(self, revision, started_ns):
        self.finish("next_slide")
        self.row = {
            "event": "slide_latency", "revision": revision, "started_ns": started_ns,
            "source": self.source, "route": self.route, "outputs": self.outputs,
            "path": "unconfirmed", "cache": "unknown",
            "screens": [{"language": language, "first": None, "full": None} for language in self.route],
        }

    def finish(self, reason):
        if self.row is not None:
            self.write({**self.row, "ended_by": reason,
                        "observed_ms": elapsed_ms(self.row["started_ns"], perf_counter_ns())})
            self.row = None

    def painted(self, frame, painted_ns):
        row = self.row
        if row is None or frame.revision != row["revision"]:
            self.stale_paints += 1
            return
        screen = row["screens"][frame.screen]
        point = {"paint_ms": elapsed_ms(row["started_ns"], painted_ns),
                 "ready_to_paint_ms": elapsed_ms(frame.ready_ns, painted_ns)}
        if screen["first"] is None:
            screen["first"] = point
        if frame.complete and screen["full"] is None:
            screen["full"] = point


def distribution(values):
    samples = sorted(inf if value is None else value for value in values)
    if not samples:
        return None
    result = {"samples": len(samples), "missed": samples.count(inf)}
    result["missed_percent"] = round(100 * result["missed"] / len(samples), 2)
    for percentile in (50, 95, 99):
        value = samples[ceil(len(samples) * percentile / 100) - 1]
        result[f"p{percentile}_ms"] = value if isfinite(value) else None
    return result


def read_video(stream, fps):
    """Each visible source transition gets a row, including a missed capture."""
    annotations = {}
    unmatched = []
    stale_frames = 0
    reader = csv.DictReader(stream)
    columns = {"revision", "source_frame", "first_1", "first_2", "full_1", "full_2", "stale_frames"}
    if not columns.issubset(reader.fieldnames or []):
        raise ValueError("Video CSV must contain revision, source_frame, first_1, first_2, full_1, full_2, stale_frames")
    for row in reader:
        if any(row[column] is None for column in columns):
            raise ValueError(f"Incomplete video CSV row {reader.line_num}")
        revision = int(row["revision"]) if row["revision"].strip() else None
        source_frame = int(row["source_frame"])
        if source_frame < 0:
            raise ValueError("source_frame must be nonnegative")
        phases = {}
        for phase in ("first", "full"):
            screens = [int(row[f"{phase}_{screen}"]) if row[f"{phase}_{screen}"].strip() else None
                       for screen in (1, 2)]
            if any(frame is not None and frame < source_frame for frame in screens):
                raise ValueError("Output frame precedes its source frame")
            phases[phase] = [elapsed_ms(0, (frame - source_frame) * 1e9 / fps)
                             if frame is not None else None for frame in screens]
        stale = int(row["stale_frames"])
        if stale < 0:
            raise ValueError("stale_frames must be nonnegative")
        stale_frames += stale
        if revision is None:
            unmatched.append(phases)
        elif revision in annotations:
            raise ValueError(f"Duplicate video annotation for revision {revision}")
        else:
            annotations[revision] = phases
    return annotations, unmatched, stale_frames


def report(rows, video=None):
    groups = defaultdict(list)
    slides = [row for row in rows if row["event"] == "slide_latency" and row["path"] != "idle"]
    for row in slides:
        case = row.get("case", "live")
        phase = "matrix" if case in ("hit", "miss") else case
        groups[phase, row["path"], row.get("blocks", 0), tuple(row["route"]), row["cache"]].append(row)

    def last(values):
        return max(values) if all(value is not None for value in values) else None

    def paint_times(row, phase):
        return [screen[phase]["paint_ms"] if screen[phase] is not None else None
                for screen in row["screens"]]

    summary = []
    annotations = video[0] if video is not None else {}
    for (phase_name, path, blocks, route, cache), group in sorted(groups.items()):
        result = {"case": phase_name, "path": path, "blocks": blocks, "route": route, "cache": cache}
        result["stages"] = {
            "capture": distribution([row["capture_ms"] for row in group if "capture_ms" in row]),
            **{stage: distribution([row["translation"][stage] for row in group
                                    if stage in row.get("translation", {})])
               for stage in ("queue_ms", "model_ms")},
        }
        for phase in ("first", "full"):
            result[f"qt_{phase}"] = distribution([last(paint_times(row, phase)) for row in group])
            if video is not None:
                matched = [row for row in group if row["revision"] in annotations]
                result[f"video_{phase}"] = distribution([
                    last(annotations[row["revision"]][phase]) if row["revision"] in annotations else None
                    for row in group])
                differences = []
                for row in matched:
                    recorded = last(annotations[row["revision"]][phase])
                    painted = last(paint_times(row, phase))
                    if recorded is not None and painted is not None:
                        differences.append(round(recorded - painted, 3))
                result[f"video_minus_qt_{phase}"] = distribution(differences)
        summary.append(result)

    known = sum(row["cache"] != "unknown" for row in slides)
    hits = sum(row["cache"] == "hit" for row in slides)
    result = {
        "observed_transitions": len(slides), "cache_hits": hits, "cache_known": known,
        "cache_hit_percent": round(100 * hits / known, 2) if known else None,
        "outputs": slides[0]["outputs"] if slides else None,
        "session_finished": any(row["event"] == "session_end" for row in rows),
        "rejected_stale_frames": sum(row["rejected_stale_frames"] for row in rows if row["event"] == "session_end"),
        "stale_qt_paints": next((row.get("stale_paints") for row in rows if row["event"] == "session_end"), None),
        "qt": {phase: distribution([last(paint_times(row, phase)) for row in slides])
               for phase in ("first", "full")},
        "groups": summary,
    }
    if video is not None:
        unmatched = video[1]
        revisions = {row["revision"] for row in slides}
        if annotations.keys() - revisions:
            raise ValueError("Video contains revisions not found in the slide log")
        result["video"] = {
            "source_transitions": len(annotations) + len(unmatched),
            "uncaptured_transitions": len(unmatched),
            "unannotated_log_revisions": sorted(revisions - annotations.keys()),
            "stale_frames": video[2],
            **{phase: distribution([last(row[phase]) for row in (*annotations.values(), *unmatched)])
               for phase in ("first", "full")},
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="JSON Lines from live_presentation --latency-log")
    parser.add_argument("--video", type=Path, help="CSV with frame numbers for all visible transitions")
    parser.add_argument("--fps", type=float, help="Frame rate of the original video")
    args = parser.parse_args()
    if args.video and (args.fps is None or not isfinite(args.fps) or args.fps <= 0):
        parser.error("--video requires a finite positive --fps")
    try:
        rows = [json.loads(line) for line in args.log.read_text(encoding="utf-8").splitlines()]
        video = None
        if args.video:
            with args.video.open(encoding="utf-8-sig", newline="") as stream:
                video = read_video(stream, args.fps)
        print(json.dumps(report(rows, video), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
