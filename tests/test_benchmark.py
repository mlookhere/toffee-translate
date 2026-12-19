import asyncio
import unittest
from types import SimpleNamespace

from translator_bot.benchmark import CHAT_CASES, case_targets, latency_summary, measure_trial, valid_targets


def result(target, engine="FastMT", text="translated"):
    return SimpleNamespace(target=target, translated=text, engine=engine)


class BenchmarkTests(unittest.IsolatedAsyncioTestCase):
    def test_percentiles_and_missing_samples(self):
        self.assertEqual(latency_summary([1, 2, 3, 4, None]), "n=4 p50=2.5 ms p95=4.0 ms")
        self.assertIn("n=0", latency_summary([None]))

    def test_safety_and_mismatched_results_are_not_valid(self):
        self.assertEqual(valid_targets({
            "ko": result("ko", "Original-language safety mirror"),
            "zh": result("es"), "es": result("es", text=" "), "fr": result("fr"),
        }, ("ko", "zh", "es", "fr")), {"fr"})

    def test_multilingual_corpus_has_distinct_targets_at_every_fanout(self):
        self.assertEqual({case.source for case in CHAT_CASES}, {"en", "ko", "zh", "es"})
        for case in CHAT_CASES:
            self.assertTrue(case.meaning)
            for count in (1, 3, 8):
                targets = case_targets(case, count)
                self.assertEqual(len(set(targets)), count)
                self.assertNotIn(case.source, targets)

    async def test_partial_fast_and_quality_coverage(self):
        data = {}
        async def fast():
            data["ko"] = result("ko")
            await asyncio.sleep(.03)
            data["zh"] = result("zh", "Original-language safety mirror")
            return data
        async def quality(*args, **kwargs):
            await asyncio.sleep(.05)
            return {"zh": result("zh", "quality")}
        engine = SimpleNamespace(
            start_translate_many_fast=lambda *args: SimpleNamespace(
                final_task=asyncio.create_task(fast()), snapshot=lambda: dict(data)),
            should_refine_room_message=lambda *args, **kwargs: True,
            refine_many=quality,
        )
        trial = await measure_trial(engine, "synthetic", ("ko", "zh", "es"), .02)
        self.assertEqual(trial.missing_targets, ("es",))
        self.assertIsNone(trial.all_ms)
        self.assertIsNotNone(trial.first_ms)
        self.assertEqual(trial.quality_targets, 1)
        self.assertEqual(trial.fast_outputs, {"ko": "translated"})
        self.assertEqual(trial.quality_outputs, {"zh": "translated"})
        self.assertLess(trial.first_ms, trial.quality_ms)
        self.assertEqual(trial.soft_targets, 1)

    async def test_complete_fast_without_quality(self):
        data = {}
        async def fast():
            data["ko"] = result("ko")
            return data
        engine = SimpleNamespace(
            start_translate_many_fast=lambda *args: SimpleNamespace(
                final_task=asyncio.create_task(fast()), snapshot=lambda: dict(data)),
            should_refine_room_message=lambda *args, **kwargs: False,
        )
        trial = await measure_trial(engine, "synthetic", ("ko",), .75)
        self.assertEqual(trial.missing_targets, ())
        self.assertIsNotNone(trial.all_ms)
        self.assertIsNone(trial.quality_ms)
        self.assertEqual(trial.soft_targets, 1)

    async def test_result_first_seen_after_deadline_is_not_credited(self):
        data = {}
        async def fast():
            await asyncio.sleep(.03)
            data["ko"] = result("ko")
            return data
        engine = SimpleNamespace(
            start_translate_many_fast=lambda *args: SimpleNamespace(
                final_task=asyncio.create_task(fast()), snapshot=lambda: dict(data)),
            should_refine_room_message=lambda *args, **kwargs: False,
        )
        trial = await measure_trial(engine, "synthetic", ("ko",), .005)
        self.assertEqual(trial.soft_targets, 0)
        self.assertEqual(trial.missing_targets, ())
