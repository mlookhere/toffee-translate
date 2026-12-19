"""Synthetic, provider-level latency measurements (no Discord sends or customer text)."""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from statistics import median


TARGETS = ("ko", "zh", "es", "ar", "pb", "de", "fr", "ru")


@dataclass(frozen=True, slots=True)
class Trial:
    first_ms: float | None
    all_ms: float | None
    fast_final_ms: float
    quality_ms: float | None
    quality_targets: int
    missing_targets: tuple[str, ...]
    soft_targets: int


def valid_targets(results, targets):
    return {
        target for target in targets
        if (result := results.get(target)) is not None
        and result.target == target and result.translated.strip()
        and "safety mirror" not in result.engine.lower()
    }


def latency_summary(values):
    ordered = sorted(value for value in values if value is not None)
    if not ordered:
        return "n=0 (no successful samples)"
    return f"n={len(ordered)} p50={median(ordered):.1f} ms p95={ordered[math.ceil(len(ordered) * .95) - 1]:.1f} ms"


async def measure_trial(engine, text, targets, soft_deadline, *, source="en", context=()):
    started = time.perf_counter()
    fast = engine.start_translate_many_fast(text, targets, source)
    quality = None
    if engine.should_refine_room_message(text, resolution_method="detected", context=context):
        quality = asyncio.create_task(engine.refine_many(text, targets, source, context=context))
    first_ms = all_ms = fast_ms = quality_ms = None
    soft_targets = None
    quality_targets = set()
    observed = set()
    tasks = {task for task in (fast.final_task, quality) if task is not None}
    try:
        while True:
            elapsed = (time.perf_counter() - started) * 1000
            if fast.final_task.done() and fast_ms is None:
                fast.final_task.result()
                fast_ms = elapsed
            if quality is not None and quality.done() and quality_ms is None:
                quality_targets = valid_targets(quality.result() or {}, targets)
                quality_ms = elapsed
            observed.update(valid_targets(fast.snapshot(), targets))
            observed.update(quality_targets)
            if observed and first_ms is None:
                first_ms = elapsed
            if len(observed) == len(targets) and all_ms is None:
                all_ms = elapsed
            if soft_targets is None and elapsed >= soft_deadline * 1000:
                soft_targets = len(observed)
            if all(task.done() for task in tasks):
                break
            pending = {task for task in tasks if not task.done()}
            # Provider snapshots can change before the final task completes.
            await asyncio.wait(pending, timeout=0.01, return_when=asyncio.FIRST_COMPLETED)
        return Trial(first_ms, all_ms, fast_ms, quality_ms, len(quality_targets),
                     tuple(target for target in targets if target not in observed),
                     len(observed) if soft_targets is None else soft_targets)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
