from io import StringIO
import json
import unittest

from hand_control_x.presentation import PreviewFrame
from hand_control_x.presentation_latency import LatencyLog, distribution, read_video, report


class PresentationLatencyTest(unittest.TestCase):
    def test_paint_metrics_use_the_slower_output_and_keep_unpainted_revisions(self):
        stream = StringIO()
        log = LatencyLog(stream, "en", ("ru", "zh"), "preview")
        log.begin(1, 0)
        log.row.update(path="direct", cache="hit", blocks=2)
        log.painted(PreviewFrame(1, 0, ("a",), False, 2_000_000), 3_000_000)
        log.painted(PreviewFrame(1, 0, ("a", "b"), True, 5_000_000), 6_000_000)
        log.painted(PreviewFrame(1, 1, ("a", "b"), True, 7_000_000), 9_000_000)
        log.begin(2, 10_000_000)
        log.row.update(path="direct", cache="hit", blocks=2)
        log.painted(PreviewFrame(1, 1, ("stale",), True, 11_000_000), 12_000_000)
        log.finish("stop")
        rows = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(rows[0]["screens"][0]["first"], {"paint_ms": 3, "ready_to_paint_ms": 1})
        self.assertIsNone(rows[1]["screens"][1]["first"])
        self.assertEqual(log.stale_paints, 1)
        result = report(rows)
        self.assertEqual(result["qt"]["first"], {"samples": 2, "missed": 1, "missed_percent": 50,
                                                "p50_ms": 9, "p95_ms": None, "p99_ms": None})
        self.assertEqual(result["qt"]["full"]["p50_ms"], 9)
        self.assertEqual(result["cache_hit_percent"], 100)

    def test_video_preserves_source_transitions_missing_from_the_log(self):
        clip = StringIO("revision,source_frame,first_1,first_2,full_1,full_2,stale_frames\n"
                        "1,100,102,103,104,107,0\n"
                        ",200,,,,,2\n")
        trace = LatencyLog(StringIO(), "en", ("ru", "zh"), ("one", "two"))
        trace.begin(1, 0)
        trace.row.update(path="direct", cache="miss", blocks=1)
        for screen in (0, 1):
            trace.painted(PreviewFrame(1, screen, ("text",), True, 0), 10_000_000)
        result = report([trace.row], read_video(clip, 100))
        self.assertEqual(result["video"]["uncaptured_transitions"], 1)
        self.assertEqual(result["video"]["stale_frames"], 2)
        self.assertEqual(result["video"]["first"]["p50_ms"], 30)
        self.assertEqual(result["video"]["full"]["p50_ms"], 70)
        self.assertEqual(result["video"]["full"]["missed"], 1)
        self.assertEqual(result["groups"][0]["video_minus_qt_full"]["p95_ms"], 60)

    def test_one_miss_in_twenty_counts_in_p99(self):
        result = distribution([*range(1, 20), None])
        self.assertEqual(result["p95_ms"], 19)
        self.assertIsNone(result["p99_ms"])
