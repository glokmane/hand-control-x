import unittest

from hand_control_x.presentation import PreviewFrame, SlideCache, SlideJob, Transition, translate_slide
from hand_control_x.subtitles import Profile


class PresentationTest(unittest.TestCase):
    def test_stale_frames_are_rejected_even_after_return_to_same_slide(self):
        transition = Transition()
        first_a = transition.begin()
        b = transition.begin()
        current_a = transition.begin()
        rendered = []
        for revision in (b, first_a, current_a):
            transition.publish(revision, lambda revision=revision: rendered.append(revision))
        self.assertEqual(rendered, [current_a])

    def test_same_language_fans_out_once_and_the_next_visit_hits_cache(self):
        class Translator:
            def translate(self, text, source, target):
                return f"{target}: {text}"

        cache, frames = {}, []
        models = Translator()
        job = SlideJob(1, "short", ("Title", "3. Body"), ("ru", "ru"), False, 0, 0)
        stats = translate_slide(job, models, cache, frames.append)
        self.assertEqual(stats["model_calls"], 2)
        self.assertEqual([(f.screen, f.complete) for f in frames],
                         [(0, False), (1, False), (0, True), (1, True)])
        self.assertEqual(frames[2].blocks, ("ru: Title", "3. ru: Body"))
        self.assertTrue(all(isinstance(f, PreviewFrame) and f.revision == 1 for f in frames))
        repeat = SlideJob(2, "short", job.blocks, job.route, True, 0, 0)
        stats = translate_slide(repeat, models, cache, lambda _frame: None)
        self.assertEqual(stats["model_calls"], 0)


    def test_live_cache_reuses_blocks_across_slides_and_edits(self):
        class Translator:
            def translate(self, text, source, target):
                return f"{target}: {text}"

        model = Translator()
        cache = SlideCache(model, Profile())

        def job(revision, text, route=("ru", "zh")):
            return SlideJob(revision, "live", text, route, None, 0, 0)

        first = job(1, ("Title", "Old"))
        self.assertEqual(translate_slide(first, model, cache, lambda _: None)["model_calls"], 4)
        next_slide = job(2, ("Title", "Next"))
        self.assertEqual(translate_slide(next_slide, model, cache, lambda _: None)["model_calls"], 2)
        returned = cache.prepared(job(3, first.blocks))
        self.assertEqual([frame.revision for frame in returned], [3, 3])
        self.assertEqual(returned[1].blocks, ("zh: Title", "zh: Old"))
        edited = job(4, ("Title", "New"))
        self.assertFalse(cache.prepared(edited))
        self.assertEqual(translate_slide(edited, model, cache, lambda _: None)["model_calls"], 2)
        passthrough = cache.prepared(job(5, ("New",), route=("en", "en")))
        self.assertEqual(passthrough[0].blocks, ("New",))
