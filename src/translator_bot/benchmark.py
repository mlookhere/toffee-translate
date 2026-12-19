"""Synthetic, provider-level latency measurements (no Discord sends or customer text)."""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from statistics import median


TARGETS = ("ko", "zh", "es", "ar", "pb", "de", "fr", "ru")


@dataclass(frozen=True, slots=True)
class ChatCase:
    name: str
    source: str
    text: str
    context: tuple[str, ...]
    meaning: str


# Original synthetic fixtures; the notes guide bilingual review, not string matching.
CHAT_CASES = (
    ChatCase("English slang", "en", "bro we clutched that round lol <@123456789012345678>",
             ("We were losing until the last second.",), "Won a difficult round at the last moment; amused tone."),
    ChatCase("Korean casual", "ko", "와 진짜 아슬아슬하게 이겼네 ㅋㅋ <a:party:123456789012345678>",
             ("마지막까지 지고 있었어.",), "Wow, we barely won; casual laughter and excitement."),
    ChatCase("Chinese gaming", "zh", "这波太极限了，差一点就输了 😂", ("对面只剩一个人。",),
             "That play was very close; we nearly lost. Preserve the amused tone."),
    ChatCase("Spanish idiom", "es", "Nos salvamos por los pelos, jajaja https://example.com/replay",
             ("Quedaba un segundo.",), "We escaped defeat by a hair; laughter, not literal hair."),
    ChatCase("Mixed Korean/English", "ko", "오늘 raid 갈 사람? 시작은 9시야 <t:1893456000:t>",
             (), "Who wants to join today's raid? Start at nine; preserve the timestamp."),
    ChatCase("Mixed Chinese/English", "zh", "别急着 push，等队友到了再打 <#123456789012345678>",
             (), "Don't push yet; wait for teammates before fighting. Preserve the channel mention."),
    ChatCase("English ambiguity", "en", "that's sick, they actually pulled it off!",
             ("Their team completed the impossible challenge.",), "Positive admiration, not illness."),
    ChatCase("Spanish technical", "es", "No cambies `retry_count = 3` hasta mañana.",
             (), "Do not change the exact code until tomorrow; preserve negation."),
)


def case_targets(case: ChatCase, count: int) -> tuple[str, ...]:
    return tuple(code for code in (*TARGETS, "en") if code != case.source)[:count]


@dataclass(frozen=True, slots=True)
class Trial:
    first_ms: float | None
    all_ms: float | None
    fast_final_ms: float
    quality_ms: float | None
    quality_targets: int
    missing_targets: tuple[str, ...]
    soft_targets: int
    fast_outputs: dict[str, str] = field(default_factory=dict, repr=False)
    quality_outputs: dict[str, str] = field(default_factory=dict, repr=False)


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
    quality_results = {}
    observed = set()
    tasks = {task for task in (fast.final_task, quality) if task is not None}
    try:
        while True:
            elapsed = (time.perf_counter() - started) * 1000
            if fast.final_task.done() and fast_ms is None:
                fast.final_task.result()
                fast_ms = elapsed
            if quality is not None and quality.done() and quality_ms is None:
                quality_results = quality.result() or {}
                quality_targets = valid_targets(quality_results, targets)
                quality_ms = elapsed
            if soft_targets is None and elapsed > soft_deadline * 1000:
                # A polling interval can straddle the deadline. Do not credit
                # results first observed after it as on-time.
                soft_targets = len(observed)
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
            poll = 0.01
            if soft_targets is None:
                poll = min(poll, max(0.0, soft_deadline - elapsed / 1000))
            await asyncio.wait(pending, timeout=poll, return_when=asyncio.FIRST_COMPLETED)
        fast_results = fast.snapshot()
        return Trial(first_ms, all_ms, fast_ms, quality_ms, len(quality_targets),
                     tuple(target for target in targets if target not in observed),
                     len(observed) if soft_targets is None else soft_targets,
                     {target: fast_results[target].translated for target in valid_targets(fast_results, targets)},
                     {target: quality_results[target].translated for target in quality_targets})
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
