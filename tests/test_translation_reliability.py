import asyncio
import ast
import logging
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from translator_bot.fastmt import CTranslate2FastMT, FastMTTimedOut
from translator_bot.cloud import CloudTranslationError
from translator_bot.text_utils import protect_discord_tokens, restore_discord_tokens_strict
from translator_bot.languages import normalize_language
from translator_bot.qwen import QwenError
from translator_bot.fastmt import FastMTError


def isolated_engine():
    # Execute actual routing methods without downloading native model dependencies.
    tree = ast.parse((Path(__file__).resolve().parents[1] / "src/translator_bot/translator.py").read_text(encoding="utf-8"))
    engine = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ArgosEngine")
    methods = [node for node in engine.body if isinstance(node, ast.AsyncFunctionDef)
               and node.name in {"refine_many", "_wait_for_refinement_idle", "_run_fast_translation_job"}]
    result = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TranslationResult")
    job = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "FastTranslationJob")
    import hashlib
    from dataclasses import dataclass
    from translator_bot.cache import TTLCache
    scope = dict(globals(), dataclass=dataclass, hashlib=hashlib, log=logging.getLogger(__name__))
    module = ast.fix_missing_locations(ast.Module(body=[result, job, ast.ClassDef(
        name="Engine", bases=[], keywords=[], body=methods, decorator_list=[]
    )], type_ignores=[]))
    exec(compile("from __future__ import annotations", "<future>", "exec"), scope)
    exec(compile(module, "<routing>", "exec"), scope)
    instance = scope["Engine"]()
    instance._fast_cache = TTLCache(10, 60)
    return instance, scope["FastTranslationJob"]


class NativeConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mt = CTranslate2FastMT(enabled=True, model_id="fake", model_dir=Path("fake"))
        self.mt._tokenizer = self.mt._translator = object()

    async def test_cancelled_inference_keeps_native_lock(self):
        entered, release, finished = threading.Event(), threading.Event(), threading.Event()
        def infer(*args):
            entered.set()
            release.wait(5)
            finished.set()
            return {"ko": "translated"}
        self.mt._translate_many_sync = infer
        task = asyncio.create_task(self.mt.translate_many("hello", "en", ["ko"], allow_cold_load=False))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(self.mt.busy)
            self.mt.timeout_seconds = .02
            with self.assertRaises(FastMTTimedOut):
                await self.mt.translate_many("hello", "en", ["ko"], allow_cold_load=False)
            self.assertFalse(finished.is_set())
            unload = asyncio.create_task(self.mt.unload())
            await asyncio.sleep(0)
            self.assertFalse(unload.done())
            release.set()
            await asyncio.wait_for(unload, 2)
            self.assertFalse(self.mt.loaded)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    async def test_timeout_keeps_lock_until_native_finishes(self):
        entered, release = threading.Event(), threading.Event()
        def infer(*args):
            entered.set()
            release.wait(5)
            return {"ko": "translated"}
        self.mt._translate_many_sync = infer
        self.mt.timeout_seconds = .05
        try:
            with self.assertRaises(FastMTTimedOut):
                await self.mt.translate_many("hello", "en", ["ko"], allow_cold_load=False)
            self.assertTrue(entered.is_set())
            self.assertTrue(self.mt.busy)
        finally:
            release.set()
            await asyncio.wait_for(self.mt.unload(), 2)
        self.assertFalse(self.mt.busy)


class RoutingReliabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine, self.Job = isolated_engine()
        e = self.engine
        e.progressive_refinement = True
        e.cloud_enabled = True
        e.quality_cloud_provider = "gemini"
        e.fast_cloud_provider = "google"
        e.cloud_hedge_delay_seconds = 0
        e.first_visible_hard_deadline_seconds = 4
        e._needs_contextual_quality = lambda *args, **kwargs: True
        e._perf = SimpleNamespace(record=lambda *args: None)
        e.fastmt = SimpleNamespace(enabled=False, loaded=False, busy=False)
        e.qwen = SimpleNamespace(enabled=False)
        e._fast_inflight = 0
        e._last_fast_activity = time.monotonic()
        e.refinement_idle_seconds = 0
        e.refinement_max_wait_seconds = 0
        e.cloud = SimpleNamespace(**{
            name: SimpleNamespace(configured=True, breaker=SimpleNamespace(open=False),
                                  translate_many=AsyncMock(), translate_one=AsyncMock())
            for name in ("gemini", "tllm", "google", "deepl")
        })

    async def test_rejected_quality_targets_remain_eligible_for_fallback(self):
        text = "hello <@123>"
        protected = protect_discord_tokens(text)
        token = next(iter(protected.replacements))
        self.engine.cloud.gemini.translate_many.return_value = {
            "ko": "missing token", "zh": " ", "es": f"hola {token}",
        }
        self.engine.cloud.tllm.translate_many.return_value = {
            "ko": f"안녕 {token}", "zh": f"你好 {token}",
        }
        results = await self.engine.refine_many(text, ["ko", "zh", "es"], "en")
        self.assertEqual(set(results), {"ko", "zh", "es"})
        self.assertEqual(self.engine.cloud.tllm.translate_many.await_args.args[2], ["ko", "zh"])
        self.assertIn("<@123>", results["ko"].translated)
        self.assertIn("Gemini", results["es"].engine)

    async def test_auto_retries_only_rejected_google_targets_with_deepl(self):
        self.engine.fast_cloud_provider = "auto"
        token = next(iter(protect_discord_tokens("hello <@123>").replacements))
        async def google(text, source, target):
            if target == "ko":
                return "missing token"
            return f"hola {token}"
        self.engine.cloud.google.translate_one.side_effect = google
        self.engine.cloud.deepl.translate_one.return_value = f"안녕 {token}"
        results = await self.engine._run_fast_translation_job(self.Job(("ko", "es")), "hello <@123>", "en")
        self.engine.cloud.deepl.translate_one.assert_awaited_once_with(
            f"hello {token}", "en", "ko")
        self.assertIn("DeepL", results["ko"].engine)
        self.assertEqual(results["es"].engine, "Google NMT")

    async def test_explicit_google_mode_never_switches_to_deepl(self):
        self.engine.cloud.google.translate_one.return_value = None
        results = await self.engine._run_fast_translation_job(self.Job(("ko",)), "hello", "en")
        self.engine.cloud.deepl.translate_one.assert_not_awaited()
        self.assertIn("safety mirror", results["ko"].engine)

    async def test_cancelled_fast_job_cancels_provider(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()
        async def translate(*args):
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        self.engine.cloud.google.translate_one.side_effect = translate
        task = asyncio.create_task(self.engine._run_fast_translation_job(self.Job(("ko",)), "hello", "en"))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.engine._fast_inflight, 0)

    async def test_refinement_does_not_start_while_native_work_is_busy(self):
        self.engine.fastmt.busy = True
        self.assertFalse(await self.engine._wait_for_refinement_idle())
        self.engine.fastmt.busy = False
        self.assertTrue(await self.engine._wait_for_refinement_idle())


class NativePartialBatchTests(unittest.TestCase):
    def setUp(self):
        self.mt = CTranslate2FastMT(enabled=True, model_id="fake", model_dir=Path("fake"))
        self.mt._tokenizer = SimpleNamespace(
            lang_code_to_token={"ko": "__ko__", "es": "__es__"},
            encode=lambda text: ["source"],
            convert_ids_to_tokens=lambda tokens: tokens,
            convert_tokens_to_ids=lambda tokens: tokens,
            decode=lambda tokens, **kwargs: " ".join(tokens),
        )

    def test_empty_destination_does_not_discard_valid_sibling(self):
        self.mt._translator = SimpleNamespace(translate_batch=lambda *args, **kwargs: [
            SimpleNamespace(hypotheses=[["__ko__"]]),
            SimpleNamespace(hypotheses=[["__es__", "hola"]]),
        ])
        self.assertEqual(self.mt._translate_many_sync("hello", "en", [("ko", "ko"), ("es", "es")]),
                         {"es": "hola"})

    def test_failed_later_chunk_discards_only_incomplete_destination(self):
        self.mt.chunk_chars = 5
        calls = []
        def batch(sources, *, target_prefix, **kwargs):
            calls.append(target_prefix)
            return [SimpleNamespace(hypotheses=[[prefix[0], "ok"]] if prefix[0] != "__ko__"
                                    or len(calls) == 1 else []) for prefix in target_prefix]
        self.mt._translator = SimpleNamespace(translate_batch=batch)
        result = self.mt._translate_many_sync("hello world again", "en", [("ko", "ko"), ("es", "es")])
        self.assertEqual(result, {"es": "ok\nok\nok"})
        self.assertEqual(calls[-1], [["__es__"]])

    def test_missing_tokenizer_language_does_not_discard_supported_targets(self):
        self.mt._translator = SimpleNamespace(translate_batch=lambda *args, **kwargs: [
            SimpleNamespace(hypotheses=[["__es__", "hola"]]),
        ])
        self.assertEqual(self.mt._translate_many_sync("hello", "en", [("ko", "missing"), ("es", "es")]),
                         {"es": "hola"})


class RollingPerformanceTests(unittest.TestCase):
    def test_nearest_rank_p95_matches_benchmark(self):
        import math
        from collections import defaultdict, deque
        tree = ast.parse((Path(__file__).resolve().parents[1] / "src/translator_bot/translator.py").read_text(encoding="utf-8"))
        node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RollingPerformance")
        scope = dict(math=math, defaultdict=defaultdict, deque=deque)
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<metrics>", "exec"), scope)
        metrics = scope["RollingPerformance"]()
        for value in (1, 2, 3, 100):
            metrics.record("test", value)
        self.assertEqual(metrics.snapshot()["test"], {"count": 4, "median_ms": 2.5, "p95_ms": 100.0})
