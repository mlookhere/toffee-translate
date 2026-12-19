from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

import argostranslate.package
import argostranslate.translate
from lingua import LanguageDetectorBuilder

from .cache import TTLCache
from .errors import TranslationError
from .cloud import CloudProviderHub, CloudTranslationError
from .fastmt import CTranslate2FastMT, FastMTError, FastMTUnavailable
from .languages import m2m100_code, normalize_language, supported_language
from .text_utils import (
    chunk_text, protect_discord_tokens, restore_discord_tokens, restore_discord_tokens_strict,
)
from .qwen import QwenError, QwenLocalTranslator

log = logging.getLogger(__name__)


class ModelUnavailable(TranslationError):
    pass


class LanguageDetectionError(TranslationError):
    pass


class TranslationTimedOut(TranslationError):
    pass


@dataclass(slots=True)
class TranslationResult:
    original: str
    translated: str
    source: str
    target: str
    detected: bool
    cache_hit: bool
    engine: str = "Argos Translate"




class FastTranslationJob:
    """Live first-visible translation job with a mutable per-target snapshot.

    Cloud providers can complete targets independently while the local CTranslate2
    hedge works on the remaining batch. The Discord listener can inspect ``snapshot``
    at its soft deadline without cancelling the work that will later edit pending
    webhook copies in place.
    """

    def __init__(self, targets: tuple[str, ...]):
        self.targets = targets
        self.results: dict[str, TranslationResult] = {}
        self.final_task: asyncio.Task | None = None
        self.started_at = time.perf_counter()

    def snapshot(self) -> dict[str, TranslationResult]:
        return dict(self.results)

    @property
    def done(self) -> bool:
        return bool(self.final_task is not None and self.final_task.done())

    async def final(self) -> dict[str, TranslationResult]:
        if self.final_task is None:
            return self.snapshot()
        return await self.final_task


@dataclass(frozen=True, slots=True)
class LanguageGuess:
    language: str
    confidence: float
    runner_up_confidence: float

    @property
    def margin(self) -> float:
        return max(0.0, self.confidence - self.runner_up_confidence)


class RollingPerformance:
    """Small RAM-only rolling latency tracker used by /performance."""

    def __init__(self, size: int = 300):
        self._values: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=size))

    def record(self, metric: str, milliseconds: float) -> None:
        if milliseconds >= 0:
            self._values[metric].append(float(milliseconds))

    def snapshot(self) -> dict[str, dict[str, float | int]]:
        result: dict[str, dict[str, float | int]] = {}
        for metric, values in self._values.items():
            if not values:
                continue
            ordered = sorted(values)
            n = len(ordered)
            mid = n // 2
            median = ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2.0
            p95 = ordered[math.ceil(n * 0.95) - 1]
            result[metric] = {
                "count": n,
                "median_ms": round(median, 1),
                "p95_ms": round(p95, 1),
            }
        return result


_SLANG_RE = re.compile(
    r"\b(?:bro|bruh|lmao|lmfao|lol|rofl|fr|frfr|ngl|idk|idc|imo|imho|tbh|irl|af|rn|"
    r"cap|no\s+cap|cooked|cookin|cooking|washed|locked\s+in|lowkey|highkey|wild|sus|"
    r"based|cringe|goated|goat|w|l|gg|ez|salty|clutch|mid|bet|slaps|fire|deadass|ight|"
    r"aint|ain't|yall|y'all|finna|gonna|wanna|gotta|nah|yup|yep|tf|wtf)\b",
    re.IGNORECASE,
)
_CHAT_SIGNAL_RE = re.compile(r"(?:[!?]{2,}|\.{3,}|(.)\1{3,}|<a?:[A-Za-z0-9_]+:\d+>)")


class M2M100Fallback:
    """Lazy local fallback using Meta's MIT-licensed M2M100 418M model.

    This is intentionally loaded only when Argos has no route. It gives the bot a
    single-model path across 100 languages, including Discord's Croatian locale.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        model_id: str,
        cache_dir: Path,
        device: str,
        cpu_threads: int,
        load_timeout_seconds: int,
        translation_timeout_seconds: int,
    ):
        self.enabled = enabled
        self.model_id = model_id
        self.cache_dir = cache_dir
        self.device = device
        self.cpu_threads = max(1, cpu_threads)
        self.load_timeout_seconds = max(60, load_timeout_seconds)
        self.translation_timeout_seconds = max(10, translation_timeout_seconds)
        self._load_lock = asyncio.Lock()
        self._translate_lock = asyncio.Lock()
        self._tokenizer = None
        self._model = None
        self._torch = None

    def supports(self, source: str, target: str) -> bool:
        return bool(self.enabled and m2m100_code(source) and m2m100_code(target))

    @property
    def loaded(self) -> bool:
        return self._tokenizer is not None and self._model is not None and self._torch is not None

    async def prepare(self) -> None:
        if not self.enabled:
            raise ModelUnavailable("The M2M100 fallback is disabled.")
        if self.loaded:
            return
        async with self._load_lock:
            if self.loaded:
                return
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(self._load_sync),
                    timeout=self.load_timeout_seconds,
                )
            except TimeoutError as exc:
                raise ModelUnavailable(
                    "M2M100 model loading/downloading timed out. Run `scripts\\models.ps1 m2m` on the VPS to pre-download it."
                ) from exc
            except ImportError as exc:
                raise ModelUnavailable(
                    "M2M100 dependencies are missing. Re-run `scripts\\install.ps1`."
                ) from exc
            except Exception as exc:
                raise ModelUnavailable(f"Could not load the M2M100 fallback model ({type(exc).__name__}).") from exc

    def _load_sync(self) -> None:
        import torch
        from transformers import M2M100ForConditionalGeneration, M2M100Tokenizer

        torch.set_num_threads(self.cpu_threads)
        tokenizer = M2M100Tokenizer.from_pretrained(self.model_id, cache_dir=str(self.cache_dir))
        model = M2M100ForConditionalGeneration.from_pretrained(self.model_id, cache_dir=str(self.cache_dir))

        requested = self.device.strip().lower()
        if requested.startswith("cuda") and not torch.cuda.is_available():
            log.warning("M2M100_DEVICE=%s requested but CUDA is unavailable; using CPU", self.device)
            requested = "cpu"
        model.to(requested)
        model.eval()

        self._torch = torch
        self._tokenizer = tokenizer
        self._model = model
        self.device = requested
        log.info("Loaded M2M100 fallback model %s on %s", self.model_id, self.device)

    async def translate(self, text: str, source: str, target: str) -> str:
        src = m2m100_code(source)
        tgt = m2m100_code(target)
        if not src or not tgt:
            raise ModelUnavailable(f"M2M100 does not support {source} → {target}.")
        await self.prepare()

        # Tokenizer source language is mutable, so serialize M2M inference. This also
        # keeps a CPU-only VPS from being swamped by a large fallback model.
        async with self._translate_lock:
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._translate_sync, text, src, tgt),
                    timeout=self.translation_timeout_seconds,
                )
            except TimeoutError as exc:
                raise TranslationTimedOut(
                    f"M2M100 translation exceeded {self.translation_timeout_seconds}s. Try a shorter message."
                ) from exc
            except TranslationError:
                raise
            except Exception as exc:
                raise TranslationError(f"M2M100 failed to translate {source} → {target} ({type(exc).__name__}).") from exc

    def _translate_sync(self, text: str, source: str, target: str) -> str:
        tokenizer = self._tokenizer
        model = self._model
        torch = self._torch
        if tokenizer is None or model is None or torch is None:
            raise ModelUnavailable("M2M100 is not loaded.")

        outputs: list[str] = []
        # A conservative character limit keeps chunks below M2M100's 1024-position
        # context even for CJK and other languages with dense tokenization.
        for piece in chunk_text(text, 700):
            tokenizer.src_lang = source
            encoded = tokenizer(piece, return_tensors="pt", truncation=True, max_length=900)
            encoded = {key: value.to(self.device) for key, value in encoded.items()}
            input_len = int(encoded["input_ids"].shape[-1])
            max_new_tokens = min(900, max(96, int(input_len * 1.8) + 48))
            with torch.inference_mode():
                generated = model.generate(
                    **encoded,
                    forced_bos_token_id=tokenizer.get_lang_id(target),
                    max_new_tokens=max_new_tokens,
                    num_beams=2,
                )
            outputs.append(tokenizer.batch_decode(generated, skip_special_tokens=True)[0].strip())
        return "\n".join(part for part in outputs if part)


class ArgosEngine:
    def __init__(
        self,
        *,
        auto_install: bool,
        hub_language: str,
        workers: int,
        timeout_seconds: int,
        model_install_timeout_seconds: int,
        cache_size: int,
        cache_ttl_seconds: int,
        hard_restart_on_timeout: bool = False,
        qwen_enabled: bool = True,
        qwen_model_path: Path | str = Path("data/qwen/Qwen3.5-2B-Q4_K_M.gguf"),
        qwen_runtime: str = "auto",
        koboldcpp_path: Path | str = Path("tools/koboldcpp/koboldcpp_nocuda.exe"),
        llama_server_path: Path | str = Path("tools/llama.cpp/llama-server.exe"),
        qwen_host: str = "127.0.0.1",
        qwen_port: int = 8091,
        qwen_auto_start: bool = True,
        qwen_cpu_threads: int = 3,
        qwen_blas_threads: int = 3,
        qwen_batch_size: int = 512,
        qwen_smartcache_slots: int = 4,
        qwen_high_priority: bool = False,
        qwen_context_size: int = 2048,
        qwen_startup_timeout_seconds: int = 120,
        qwen_request_timeout_seconds: int = 60,
        qwen_queue_timeout_seconds: int = 10,
        qwen_fanout_batch_size: int = 4,
        qwen_cooldown_seconds: int = 15,
        qwen_max_output_tokens: int = 256,
        qwen_temperature: float = 0.0,
        qwen_top_p: float = 0.8,
        qwen_log_dir: Path | str = Path("logs"),
        cloud_enabled: bool = True,
        fast_cloud_provider: str = "auto",
        google_translate_api_key: str = "",
        google_nmt_timeout_seconds: float = 2.0,
        google_nmt_concurrency: int = 8,
        google_cloud_project_id: str = "",
        google_tllm_location: str = "global",
        google_tllm_timeout_seconds: float = 4.0,
        quality_cloud_provider: str = "adaptive",
        deepl_api_key: str = "",
        deepl_free_api: bool = True,
        deepl_timeout_seconds: float = 2.5,
        deepl_concurrency: int = 6,
        deepl_model_type: str = "latency_optimized",
        gemini_api_key: str = "",
        gemini_model: str = "gemini-3.5-flash-lite",
        gemini_timeout_seconds: float = 4.0,
        cloud_hedge_delay_seconds: float = 0.20,
        first_visible_hard_deadline_seconds: float = 5.0,
        provider_circuit_failures: int = 3,
        provider_circuit_cooldown_seconds: float = 20.0,
        quality_refinement_mode: str = "all",
        fastmt_enabled: bool = True,
        fastmt_model_id: str = "facebook/m2m100_418M",
        fastmt_model_dir: Path | str = Path("data/fastmt/m2m100-418m-int8"),
        fastmt_compute_type: str = "int8",
        fastmt_cpu_threads: int = 4,
        fastmt_beam_size: int = 1,
        fastmt_timeout_seconds: int = 8,
        fastmt_load_timeout_seconds: int = 45,
        progressive_refinement: bool = True,
        refinement_queue_timeout_seconds: float = 2.0,
        refinement_idle_seconds: float = 0.75,
        refinement_max_wait_seconds: float = 6.0,
        refinement_max_chars: int = 700,
        m2m100_enabled: bool = True,
        m2m100_model_id: str = "facebook/m2m100_418M",
        m2m100_cache_dir: Path | str = Path("data/m2m100"),
        m2m100_device: str = "cpu",
        m2m100_cpu_threads: int = 2,
        m2m100_load_timeout_seconds: int = 720,
    ):
        self.auto_install = auto_install
        self.hub_language = normalize_language(hub_language) or "en"
        self.timeout_seconds = timeout_seconds
        self.model_install_timeout_seconds = model_install_timeout_seconds
        self.hard_restart_on_timeout = hard_restart_on_timeout
        self._semaphore = asyncio.Semaphore(workers)
        self._install_lock = asyncio.Lock()
        self._index_lock = asyncio.Lock()
        self._index_updated = False
        self._cache: TTLCache[str, TranslationResult] = TTLCache(cache_size, cache_ttl_seconds)
        self._detector = LanguageDetectorBuilder.from_all_languages().with_minimum_relative_distance(0.08).build()
        self.qwen = QwenLocalTranslator(
            enabled=qwen_enabled,
            model_path=Path(qwen_model_path),
            runtime=qwen_runtime,
            koboldcpp_path=Path(koboldcpp_path),
            server_path=Path(llama_server_path),
            host=qwen_host,
            port=qwen_port,
            auto_start=qwen_auto_start,
            cpu_threads=qwen_cpu_threads,
            blas_threads=qwen_blas_threads,
            batch_size=qwen_batch_size,
            smartcache_slots=qwen_smartcache_slots,
            high_priority=qwen_high_priority,
            context_size=qwen_context_size,
            startup_timeout_seconds=qwen_startup_timeout_seconds,
            request_timeout_seconds=qwen_request_timeout_seconds,
            queue_timeout_seconds=qwen_queue_timeout_seconds,
            fanout_batch_size=qwen_fanout_batch_size,
            cooldown_seconds=qwen_cooldown_seconds,
            max_output_tokens=qwen_max_output_tokens,
            temperature=qwen_temperature,
            top_p=qwen_top_p,
            log_dir=Path(qwen_log_dir),
        )
        self.cloud_enabled = bool(cloud_enabled)
        self.fast_cloud_provider = (fast_cloud_provider or "auto").strip().lower()
        if self.fast_cloud_provider not in {"auto", "google", "deepl", "local", "race"}:
            self.fast_cloud_provider = "auto"
        self.cloud_hedge_delay_seconds = max(0.0, float(cloud_hedge_delay_seconds))
        self.first_visible_hard_deadline_seconds = max(1.0, float(first_visible_hard_deadline_seconds))
        self.quality_refinement_mode = (quality_refinement_mode or "all").strip().lower()
        if self.quality_refinement_mode not in {"all", "smart", "off"}:
            self.quality_refinement_mode = "all"
        self.quality_cloud_provider = (quality_cloud_provider or "adaptive").strip().lower()
        if self.quality_cloud_provider not in {"adaptive", "gemini", "tllm", "local"}:
            self.quality_cloud_provider = "adaptive"
        self.cloud = CloudProviderHub(
            google_api_key=google_translate_api_key if self.cloud_enabled else "",
            google_timeout_seconds=google_nmt_timeout_seconds,
            google_concurrency=google_nmt_concurrency,
            google_project_id=google_cloud_project_id if self.cloud_enabled else "",
            google_tllm_location=google_tllm_location,
            google_tllm_timeout_seconds=google_tllm_timeout_seconds,
            deepl_api_key=deepl_api_key if self.cloud_enabled else "",
            deepl_free_api=deepl_free_api,
            deepl_timeout_seconds=deepl_timeout_seconds,
            deepl_concurrency=deepl_concurrency,
            deepl_model_type=deepl_model_type,
            gemini_api_key=gemini_api_key if self.cloud_enabled else "",
            gemini_model=gemini_model,
            gemini_timeout_seconds=gemini_timeout_seconds,
            circuit_failures=provider_circuit_failures,
            circuit_cooldown_seconds=provider_circuit_cooldown_seconds,
        )

        self.fastmt = CTranslate2FastMT(
            enabled=fastmt_enabled,
            model_id=fastmt_model_id,
            model_dir=Path(fastmt_model_dir),
            compute_type=fastmt_compute_type,
            cpu_threads=fastmt_cpu_threads,
            beam_size=fastmt_beam_size,
            timeout_seconds=fastmt_timeout_seconds,
            load_timeout_seconds=fastmt_load_timeout_seconds,
        )
        self.progressive_refinement = bool(progressive_refinement)
        self.refinement_queue_timeout_seconds = max(0.1, float(refinement_queue_timeout_seconds))
        self.refinement_idle_seconds = max(0.0, float(refinement_idle_seconds))
        self.refinement_max_wait_seconds = max(0.0, float(refinement_max_wait_seconds))
        self.refinement_max_chars = max(80, int(refinement_max_chars))
        self._last_fast_activity = 0.0
        self._fast_inflight = 0
        self._fast_cache: TTLCache[str, TranslationResult] = TTLCache(cache_size, cache_ttl_seconds)
        self._perf = RollingPerformance()

        self.m2m100 = M2M100Fallback(
            enabled=m2m100_enabled,
            model_id=m2m100_model_id,
            cache_dir=Path(m2m100_cache_dir),
            device=m2m100_device,
            cpu_threads=m2m100_cpu_threads,
            load_timeout_seconds=m2m100_load_timeout_seconds,
            translation_timeout_seconds=max(timeout_seconds * 3, 180),
        )

    def _detection_text(self, text: str) -> str:
        protected = protect_discord_tokens(text)
        return " ".join(
            token for token in protected.text.split() if not token.startswith("ZXQPH")
        ).strip()

    @staticmethod
    def _lingua_code(language) -> str | None:
        iso1 = getattr(language, "iso_code_639_1", None)
        if iso1 is not None:
            code = supported_language(getattr(iso1, "name", "").lower())
            if code:
                return code
        # Some useful source languages (for example Cebuano) do not have an
        # ISO-639-1 code. Fall back to Lingua's enum name and our friendly aliases.
        raw_name = str(getattr(language, "name", "")).replace("_", " ").strip()
        return supported_language(raw_name)

    async def detect_language(self, text: str) -> str:
        detection_text = self._detection_text(text)
        if not detection_text:
            raise LanguageDetectionError("There is not enough natural-language text to detect a source language.")

        def _detect() -> str:
            detected = self._detector.detect_language_of(detection_text)
            if detected is None:
                raise LanguageDetectionError("I couldn't confidently detect the source language.")
            code = self._lingua_code(detected)
            if not code:
                raise LanguageDetectionError("The detected language is not supported by the local translation engines.")
            return code

        try:
            return await asyncio.wait_for(asyncio.to_thread(_detect), timeout=10)
        except TimeoutError as exc:
            raise LanguageDetectionError("Language detection timed out.") from exc

    async def detect_language_guess(self, text: str) -> LanguageGuess | None:
        """Return Lingua's best probability guess without forcing a translation decision.

        Translation rooms use this only after strict detection fails, and apply
        conservative chat-specific thresholds before trusting it.
        """
        detection_text = self._detection_text(text)
        if not detection_text:
            return None

        def _guess() -> LanguageGuess | None:
            values = list(self._detector.compute_language_confidence_values(detection_text))
            if not values:
                return None
            # The list is ordered by probability. Do not silently skip an unsupported
            # top language and promote a lower-ranked supported language, because that
            # would make the confidence margin look much stronger than it really is.
            top = values[0]
            top_code = self._lingua_code(top.language)
            if not top_code:
                return None
            top_value = float(top.value)
            runner_up = float(values[1].value) if len(values) > 1 else 0.0
            return LanguageGuess(top_code, top_value, runner_up)

        try:
            return await asyncio.wait_for(asyncio.to_thread(_guess), timeout=10)
        except TimeoutError as exc:
            raise LanguageDetectionError("Language confidence detection timed out.") from exc
        except LanguageDetectionError:
            raise
        except Exception as exc:
            raise LanguageDetectionError(f"Language confidence detection failed ({type(exc).__name__}).") from exc

    async def translate(
        self,
        text: str,
        target: str,
        source: str | None = None,
        *,
        context: tuple[str, ...] | list[str] = (),
    ) -> TranslationResult:
        target_code = normalize_language(target)
        source_code = normalize_language(source) if source else "auto"
        if not target_code or target_code == "auto":
            raise TranslationError("A valid target language is required.")
        if source_code == "auto":
            source_code = await self.detect_language(text)
            detected = True
        elif source_code:
            detected = False
        else:
            raise TranslationError("A valid source language is required.")

        if source_code == target_code:
            return TranslationResult(text, text, source_code, target_code, detected, False, "No translation needed")

        context_key = "\n".join(str(v) for v in context[-6:]) if context and self.qwen.enabled else ""
        cache_key = hashlib.sha256(
            f"{source_code}\0{target_code}\0{text}\0{context_key}".encode("utf-8")
        ).hexdigest()
        cached = self._cache.get(cache_key)
        if cached:
            return TranslationResult(
                original=text,
                translated=cached.translated,
                source=cached.source,
                target=cached.target,
                detected=cached.detected,
                cache_hit=True,
                engine=cached.engine,
            )

        protected = protect_discord_tokens(text)
        backend_errors: list[str] = []

        # Primary: local Qwen3.5 served by the selected local GGUF runtime. A short in-memory context
        # window lets it translate slang by conversational meaning.
        if self.qwen.enabled:
            try:
                translated = await self.qwen.translate(
                    protected.text, source_code, target_code, context=context
                )
                translated = restore_discord_tokens(translated, protected.replacements)
                result = TranslationResult(
                    text, translated, source_code, target_code, detected, False,
                    "Qwen3.5-2B local",
                )
                self._cache.set(cache_key, result)
                return result
            except QwenError as exc:
                backend_errors.append(f"Qwen: {type(exc).__name__}")
                log.warning(
                    "Qwen primary unavailable for %s -> %s (%s); trying local MT fallbacks",
                    source_code, target_code, exc,
                )

        # Secondary: broad deterministic local MT model.
        if self.m2m100.supports(source_code, target_code):
            try:
                translated = await self.m2m100.translate(protected.text, source_code, target_code)
                translated = restore_discord_tokens(translated, protected.replacements)
                result = TranslationResult(
                    text, translated, source_code, target_code, detected, False,
                    "M2M100 local fallback",
                )
                self._cache.set(cache_key, result)
                return result
            except TranslationError as exc:
                backend_errors.append(f"M2M100: {type(exc).__name__}")
                log.warning(
                    "M2M100 fallback failed for %s -> %s (%s); trying Argos",
                    source_code, target_code, exc,
                )

        # Final lightweight fallback: Argos.
        try:
            if not await self.can_translate(source_code, target_code):
                if not self.auto_install:
                    raise ModelUnavailable(
                        f"No installed Argos model path for {source_code} → {target_code}."
                    )
                await self.ensure_translation_path(source_code, target_code)
            translated = await self._translate_argos(protected.text, source_code, target_code)
            translated = restore_discord_tokens(translated, protected.replacements)
            result = TranslationResult(
                text, translated, source_code, target_code, detected, False,
                "Argos Translate fallback",
            )
            self._cache.set(cache_key, result)
            return result
        except (ModelUnavailable, TranslationTimedOut, TranslationError) as exc:
            backend_errors.append(f"Argos: {type(exc).__name__}")
            raise TranslationError(
                f"No local translation engine succeeded for {source_code} → {target_code}. "
                + " | ".join(backend_errors)
            ) from exc

    async def translate_many(
        self,
        text: str,
        targets: list[str] | tuple[str, ...],
        source: str | None = None,
        *,
        context: tuple[str, ...] | list[str] = (),
    ) -> dict[str, TranslationResult]:
        """Translate one source message to many targets with one Qwen inference.

        Translation rooms call this once per human message. Repeated destination
        languages are deduplicated, cache hits are reused, and only cache misses are
        sent to Qwen. If Qwen fan-out fails, each target degrades independently to
        M2M100/Argos so one language can never block the whole room.
        """
        source_code = normalize_language(source) if source else "auto"
        if source_code == "auto":
            source_code = await self.detect_language(text)
            detected = True
        elif source_code:
            detected = False
        else:
            raise TranslationError("A valid source language is required.")

        target_codes: list[str] = []
        for target in targets:
            code = normalize_language(target)
            if code and code != "auto" and code not in target_codes:
                target_codes.append(code)
        if not target_codes:
            return {}

        context_key = "\n".join(str(v) for v in context[-2:]) if context and self.qwen.enabled else ""

        def cache_key(target_code: str) -> str:
            return hashlib.sha256(
                f"{source_code}\0{target_code}\0{text}\0{context_key}".encode("utf-8")
            ).hexdigest()

        results: dict[str, TranslationResult] = {}
        missing: list[str] = []
        for target_code in target_codes:
            if target_code == source_code:
                results[target_code] = TranslationResult(
                    text, text, source_code, target_code, detected, False, "No translation needed"
                )
                continue
            cached = self._cache.get(cache_key(target_code))
            if cached:
                results[target_code] = TranslationResult(
                    original=text,
                    translated=cached.translated,
                    source=cached.source,
                    target=cached.target,
                    detected=cached.detected,
                    cache_hit=True,
                    engine=cached.engine,
                )
            else:
                missing.append(target_code)

        if not missing:
            return results

        protected = protect_discord_tokens(text)
        unresolved = list(missing)
        if self.qwen.enabled:
            try:
                qwen_results = await self.qwen.translate_many(
                    protected.text, source_code, unresolved, context=context
                )
                for target_code, translated in qwen_results.items():
                    translated = restore_discord_tokens(translated, protected.replacements)
                    result = TranslationResult(
                        text, translated, source_code, target_code, detected, False,
                        "Qwen3.5-2B local fan-out",
                    )
                    results[target_code] = result
                    self._cache.set(cache_key(target_code), result)
                unresolved = [code for code in unresolved if code not in qwen_results]
            except QwenError as exc:
                log.warning(
                    "Qwen fan-out unavailable for %s -> %s (%s); using local MT fallbacks",
                    source_code, ",".join(unresolved), exc,
                )

        async def fallback_one(target_code: str) -> tuple[str, TranslationResult]:
            backend_errors: list[str] = []

            # Fast-path already-installed Argos models before waking the much larger
            # M2M100 CPU model. Qwen is the quality path; when it is busy/slow we
            # prioritize keeping Discord chat moving. We never auto-download Argos
            # on this fast path.
            try:
                if await self.can_translate(source_code, target_code):
                    translated = await self._translate_argos(protected.text, source_code, target_code)
                    translated = restore_discord_tokens(translated, protected.replacements)
                    result = TranslationResult(
                        text, translated, source_code, target_code, detected, False,
                        "Argos Translate fast fallback",
                    )
                    self._cache.set(cache_key(target_code), result)
                    return target_code, result
            except (ModelUnavailable, TranslationTimedOut, TranslationError) as exc:
                backend_errors.append(f"Argos-installed: {type(exc).__name__}")

            if self.m2m100.supports(source_code, target_code):
                try:
                    translated = await self.m2m100.translate(protected.text, source_code, target_code)
                    translated = restore_discord_tokens(translated, protected.replacements)
                    result = TranslationResult(
                        text, translated, source_code, target_code, detected, False,
                        "M2M100 local fallback",
                    )
                    self._cache.set(cache_key(target_code), result)
                    return target_code, result
                except TranslationError as exc:
                    backend_errors.append(f"M2M100: {type(exc).__name__}")

            # Last resort: allow the existing Argos auto-install behavior only after
            # the ready local engines have been tried.
            try:
                if not await self.can_translate(source_code, target_code):
                    if not self.auto_install:
                        raise ModelUnavailable(
                            f"No installed Argos model path for {source_code} → {target_code}."
                        )
                    await self.ensure_translation_path(source_code, target_code)
                translated = await self._translate_argos(protected.text, source_code, target_code)
                translated = restore_discord_tokens(translated, protected.replacements)
                result = TranslationResult(
                    text, translated, source_code, target_code, detected, False,
                    "Argos Translate fallback",
                )
                self._cache.set(cache_key(target_code), result)
                return target_code, result
            except (ModelUnavailable, TranslationTimedOut, TranslationError) as exc:
                backend_errors.append(f"Argos: {type(exc).__name__}")
                log.warning(
                    "No translation engine succeeded for room fan-out %s -> %s: %s",
                    source_code, target_code, " | ".join(backend_errors),
                )
                return target_code, TranslationResult(
                    text, f"⚠️ Translation unavailable\n{text}", source_code, target_code,
                    detected, False, "Translation unavailable",
                )

        if unresolved:
            fallback_pairs = await asyncio.gather(*(fallback_one(code) for code in unresolved))
            results.update(fallback_pairs)
        return results

    def record_performance(self, metric: str, milliseconds: float) -> None:
        self._perf.record(metric, milliseconds)

    def performance_snapshot(self) -> dict[str, dict[str, float | int]]:
        return self._perf.snapshot()

    async def prepare_fastmt(self) -> None:
        await self.fastmt.prepare()

    async def fastmt_status(self):
        return await self.fastmt.status()

    def _needs_contextual_quality(
        self,
        text: str,
        *,
        resolution_method: str = "detected",
        context: tuple[str, ...] | list[str] = (),
    ) -> bool:
        compact = " ".join((text or "").split())
        if not compact:
            return False
        if _SLANG_RE.search(compact) or _CHAT_SIGNAL_RE.search(compact):
            return True
        if resolution_method in {"chat_fallback", "channel_fallback", "confidence", "script"}:
            return True
        if context and len(compact) <= 360:
            lowered_tokens = set(re.findall(r"[\w']+", compact.lower()))
            if lowered_tokens & {"he", "she", "they", "it", "that", "this", "him", "her", "them", "there"}:
                return True
        emojiish = sum(1 for ch in compact if ord(ch) >= 0x1F000)
        return emojiish >= 1 and len(compact) <= 220

    def should_refine_room_message(
        self,
        text: str,
        *,
        resolution_method: str = "detected",
        context: tuple[str, ...] | list[str] = (),
    ) -> bool:
        """Route messages to a quality tier without ever gating first-visible output."""
        if not self.progressive_refinement or self.quality_refinement_mode == "off":
            return False
        compact = " ".join((text or "").split())
        if not compact or len(compact) > self.refinement_max_chars:
            return False

        cloud_quality_available = self.cloud_enabled and (
            (self.cloud.gemini.configured and not self.cloud.gemini.breaker.open)
            or (self.cloud.tllm.configured and not self.cloud.tllm.breaker.open)
        )
        if self.quality_refinement_mode == "all" and cloud_quality_available:
            return True

        if self._needs_contextual_quality(
            compact, resolution_method=resolution_method, context=context
        ):
            return bool(
                cloud_quality_available
                or self.qwen.enabled
            )
        return False

    async def _wait_for_refinement_idle(self) -> bool:
        """Keep background Qwen work out of the instant-translation critical path.

        A new room message updates ``_last_fast_activity``. Refinement waits for a
        short quiet window and gives up during sustained chat instead of competing
        with CTranslate2 for all four CPU cores. The already-visible FastMT result
        remains valid when refinement is skipped.
        """
        started = time.monotonic()
        while True:
            quiet_for = time.monotonic() - self._last_fast_activity
            if self._fast_inflight == 0 and not self.fastmt.busy and quiet_for >= self.refinement_idle_seconds:
                return True
            if (
                time.monotonic() - started >= self.refinement_max_wait_seconds
            ):
                return False
            await asyncio.sleep(min(0.1, max(0.02, self.refinement_idle_seconds - quiet_for)))

    def start_translate_many_fast(
        self,
        text: str,
        targets: list[str] | tuple[str, ...],
        source: str,
    ) -> FastTranslationJob:
        """Start the latency-critical translation race without awaiting completion.

        Google/DeepL targets complete independently, so one slow language cannot
        hold the others hostage. A warm local CTranslate2 batch begins after a tiny
        hedge delay. The caller may inspect ``job.snapshot()`` at any time and then
        await ``job.final()`` for the bounded final fast-stage result.
        """
        source_code = normalize_language(source)
        if not source_code or source_code == "auto":
            raise TranslationError("A resolved source language is required for fast room translation.")

        target_codes: list[str] = []
        for target in targets:
            code = normalize_language(target)
            if code and code != "auto" and code not in target_codes:
                target_codes.append(code)
        job = FastTranslationJob(tuple(target_codes))
        job.final_task = asyncio.create_task(
            self._run_fast_translation_job(job, text, source_code)
        )
        return job

    async def translate_many_fast(
        self,
        text: str,
        targets: list[str] | tuple[str, ...],
        source: str,
    ) -> dict[str, TranslationResult]:
        """Compatibility wrapper that awaits a live translation race to completion."""
        return await self.start_translate_many_fast(text, targets, source).final()

    async def _run_fast_translation_job(
        self,
        job: FastTranslationJob,
        text: str,
        source_code: str,
    ) -> dict[str, TranslationResult]:
        self._last_fast_activity = time.monotonic()
        self._fast_inflight += 1
        tasks: set[asyncio.Task] = set()
        try:
            if not job.targets:
                return job.snapshot()

            def cache_key(target_code: str) -> str:
                return hashlib.sha256(
                    f"live\0{source_code}\0{target_code}\0{text}".encode("utf-8")
                ).hexdigest()

            unresolved: set[str] = set()
            for target_code in job.targets:
                if target_code == source_code or {target_code, source_code} <= {"pt", "pb"}:
                    job.results[target_code] = TranslationResult(
                        text, text, source_code, target_code, False, False, "No translation needed"
                    )
                    continue
                cached = self._fast_cache.get(cache_key(target_code))
                if cached:
                    job.results[target_code] = TranslationResult(
                        text, cached.translated, source_code, target_code, False, True, cached.engine
                    )
                else:
                    unresolved.add(target_code)

            if not unresolved:
                return job.snapshot()

            protected = protect_discord_tokens(text)

            async def cloud_one(provider_name: str, provider, target_code: str):
                started = time.perf_counter()
                try:
                    translated = await provider.translate_one(
                        protected.text, source_code, target_code
                    )
                    metric = "google_nmt" if provider_name == "Google NMT" else "deepl_fast"
                    self._perf.record(metric, (time.perf_counter() - started) * 1000.0)
                    return provider_name, target_code, translated
                except CloudTranslationError as exc:
                    metric = "google_nmt_failure" if provider_name == "Google NMT" else "deepl_failure"
                    self._perf.record(metric, (time.perf_counter() - started) * 1000.0)
                    log.debug("%s unavailable for %s -> %s: %s", provider_name, source_code, target_code, exc)
                    return provider_name, target_code, None

            async def local_batch(delay: float):
                if delay > 0:
                    await asyncio.sleep(delay)
                # A live message never cold-loads the model. Startup warm-up owns
                # that work; cloud/installed fallback covers the cold-start window.
                if not self.fastmt.enabled or not self.fastmt.loaded:
                    return "CTranslate2 FastMT INT8", {}
                supported = [
                    code for code in tuple(unresolved)
                    if self.fastmt.supports(source_code, code)
                ]
                if not supported:
                    return "CTranslate2 FastMT INT8", {}
                started = time.perf_counter()
                try:
                    translated = await self.fastmt.translate_many(
                        protected.text, source_code, supported, allow_cold_load=False
                    )
                    self._perf.record("fastmt_batch", (time.perf_counter() - started) * 1000.0)
                    return "CTranslate2 FastMT INT8", translated
                except FastMTError as exc:
                    self._perf.record("fastmt_failure", (time.perf_counter() - started) * 1000.0)
                    log.debug("FastMT hedge unavailable: %s", exc)
                    return "CTranslate2 FastMT INT8", {}

            mode = self.fast_cloud_provider
            google_ok = (
                self.cloud_enabled and self.cloud.google.configured
                and not self.cloud.google.breaker.open
            )
            deepl_ok = (
                self.cloud_enabled and self.cloud.deepl.configured
                and not self.cloud.deepl.breaker.open
            )

            if mode in {"auto", "google", "race"} and google_ok:
                for target_code in tuple(unresolved):
                    tasks.add(asyncio.create_task(
                        cloud_one("Google NMT", self.cloud.google, target_code)
                    ))
            if (
                mode == "deepl" or mode == "race"
                or (mode == "auto" and not google_ok)
            ) and deepl_ok:
                for target_code in tuple(unresolved):
                    tasks.add(asyncio.create_task(
                        cloud_one("DeepL latency optimized", self.cloud.deepl, target_code)
                    ))

            cloud_started = bool(tasks)
            if self.fastmt.enabled and self.fastmt.loaded:
                tasks.add(asyncio.create_task(
                    local_batch(self.cloud_hedge_delay_seconds if cloud_started else 0.0)
                ))

            # During a true cold startup without cloud, do not wait seconds for a
            # model load inside the gateway task. Installed Argos gets a small
            # bounded opportunity; otherwise the listener defers unresolved copies
            # until recovery can supply valid translations.
            if not tasks and unresolved:
                async def installed_argos_batch():
                    mapping: dict[str, str] = {}
                    for target_code in tuple(unresolved):
                        try:
                            if not await self.can_translate(source_code, target_code):
                                continue
                            translated = await asyncio.wait_for(
                                asyncio.to_thread(
                                    argostranslate.translate.translate,
                                    protected.text, source_code, target_code
                                ),
                                timeout=min(1.25, float(self.timeout_seconds)),
                            )
                            mapping[target_code] = translated
                        except Exception:
                            continue
                    return "Argos warm fallback", mapping
                tasks.add(asyncio.create_task(installed_argos_batch()))

            deadline = time.monotonic() + self.first_visible_hard_deadline_seconds
            pending = set(tasks)
            while pending and unresolved:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                done, pending = await asyncio.wait(
                    pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    break
                retry_deepl: set[str] = set()
                for task in done:
                    try:
                        value = task.result()
                    except asyncio.CancelledError:
                        continue
                    except Exception as exc:
                        log.debug("Fast translation provider task failed: %s", exc)
                        continue

                    if len(value) == 3:
                        engine_name, target_code, translated = value
                        mapping = {target_code: translated} if translated else {}
                        if mode == "auto" and engine_name == "Google NMT":
                            retry_deepl.add(target_code)
                    else:
                        engine_name, mapping = value
                    for target_code, translated in mapping.items():
                        if target_code not in unresolved or not translated or not translated.strip():
                            continue
                        restored = restore_discord_tokens_strict(translated, protected.replacements)
                        if restored is None:
                            log.debug(
                                "Rejected %s result for %s -> %s because a protected Discord token was lost.",
                                engine_name, source_code, target_code,
                            )
                            continue
                        result = TranslationResult(
                            text, restored, source_code, target_code, False, False, engine_name
                        )
                        job.results[target_code] = result
                        self._fast_cache.set(cache_key(target_code), result)
                        unresolved.discard(target_code)
                if (deepl_ok and not self.cloud.deepl.breaker.open
                        and time.monotonic() < deadline):
                    for target_code in retry_deepl & unresolved:
                        fallback = asyncio.create_task(
                            cloud_one("DeepL latency optimized", self.cloud.deepl, target_code)
                        )
                        tasks.add(fallback)
                        pending.add(fallback)

            # Compatibility sentinel only. Room delivery rejects it and retries
            # unresolved destinations; it must never be published as translated text.
            for target_code in unresolved:
                job.results[target_code] = TranslationResult(
                    text,
                    f"🌐 *Translating…*\n{text}",
                    source_code, target_code, False, False, "Original-language safety mirror",
                )
            return job.snapshot()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            try:
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                self._fast_inflight = max(0, self._fast_inflight - 1)
                self._last_fast_activity = time.monotonic()

    async def refine_many(
        self,
        text: str,
        targets: list[str] | tuple[str, ...],
        source: str,
        *,
        context: tuple[str, ...] | list[str] = (),
    ) -> dict[str, TranslationResult]:
        """Background quality translation with adaptive cloud/local routing.

        * Conversational/slang/context-heavy text prefers Gemini structured output.
        * Straightforward text prefers Google's specialized Translation LLM when a
          project ID is configured, because it is translation-specific.
        * Either cloud tier can fill targets the other missed.
        * Local Qwen performs one same-language semantic rewrite only after live
          FastMT work is idle, then CTranslate2 fans that meaning out locally.

        None of this sits on the first-visible critical path.
        """
        source_code = normalize_language(source)
        if not source_code or source_code == "auto" or not self.progressive_refinement:
            return {}
        target_codes = list(dict.fromkeys(
            code for code in (normalize_language(t) for t in targets)
            if code and code != "auto" and code != source_code
        ))
        if not target_codes:
            return {}

        protected = protect_discord_tokens(text)
        results: dict[str, TranslationResult] = {}
        unresolved = list(target_codes)
        contextual = self._needs_contextual_quality(text, context=context)

        provider_order: list[str] = []
        if self.cloud_enabled and self.quality_cloud_provider != "local":
            if self.quality_cloud_provider == "gemini":
                provider_order = ["gemini", "tllm"]
            elif self.quality_cloud_provider == "tllm":
                provider_order = ["tllm", "gemini"]
            else:  # adaptive
                provider_order = ["gemini", "tllm"] if contextual else ["tllm", "gemini"]

        for provider_name in provider_order:
            if not unresolved:
                break
            if provider_name == "gemini":
                provider = self.cloud.gemini
                if not provider.configured or provider.breaker.open:
                    continue
                started = time.perf_counter()
                try:
                    translated = await provider.translate_many(
                        protected.text, source_code, unresolved, context=context
                    )
                    self._perf.record("gemini_quality", (time.perf_counter() - started) * 1000.0)
                    engine_name = "Gemini 3.5 Flash-Lite contextual quality"
                except CloudTranslationError as exc:
                    self._perf.record("gemini_quality_failure", (time.perf_counter() - started) * 1000.0)
                    log.debug("Gemini quality layer unavailable: %s", exc)
                    continue
            else:
                provider = self.cloud.tllm
                if not provider.configured or provider.breaker.open:
                    continue
                started = time.perf_counter()
                try:
                    translated = await provider.translate_many(
                        protected.text, source_code, unresolved
                    )
                    self._perf.record("google_tllm_quality", (time.perf_counter() - started) * 1000.0)
                    engine_name = "Google Translation LLM quality"
                except CloudTranslationError as exc:
                    self._perf.record("google_tllm_failure", (time.perf_counter() - started) * 1000.0)
                    log.debug("Google Translation LLM quality layer unavailable: %s", exc)
                    continue

            for target_code, value in translated.items():
                if target_code not in unresolved or not value or not value.strip():
                    continue
                restored = restore_discord_tokens_strict(value, protected.replacements)
                if restored is None:
                    log.debug(
                        "Rejected %s result for %s -> %s because a protected Discord token was lost.",
                        engine_name, source_code, target_code,
                    )
                    continue
                results[target_code] = TranslationResult(
                    text, restored, source_code, target_code, False, False, engine_name,
                )
            unresolved = [code for code in unresolved if code not in results]

        if not unresolved:
            return results

        # Local private quality fallback: one semantic rewrite, never N LLM
        # generations. Wait until all first-visible CPU work has actually drained.
        if not self.qwen.enabled or not self.fastmt.enabled or not self.fastmt.loaded:
            return results
        idle_started = time.perf_counter()
        if not await self._wait_for_refinement_idle():
            self._perf.record("qwen_refinement_busy_skip", (time.perf_counter() - idle_started) * 1000.0)
            return results

        qwen_started = time.perf_counter()
        try:
            semantic = await self.qwen.semantic_rewrite(
                protected.text,
                source_code,
                context=context,
                queue_timeout_seconds=self.refinement_queue_timeout_seconds,
                max_tokens=128,
            )
        except QwenError as exc:
            self._perf.record("qwen_semantic_skip", (time.perf_counter() - qwen_started) * 1000.0)
            log.debug("Local Qwen quality fallback skipped: %s", exc)
            return results
        self._perf.record("qwen_semantic", (time.perf_counter() - qwen_started) * 1000.0)

        if (not semantic.strip() or semantic.strip() == protected.text.strip()
                or restore_discord_tokens_strict(semantic, protected.replacements) is None):
            return results
        unresolved = [code for code in unresolved if self.fastmt.supports(source_code, code)]
        if not unresolved or not await self._wait_for_refinement_idle():
            return results

        mt_started = time.perf_counter()
        try:
            refined = await self.fastmt.translate_many(
                semantic, source_code, unresolved, allow_cold_load=False
            )
        except FastMTError as exc:
            log.debug("Local refined FastMT fallback skipped: %s", exc)
            return results
        self._perf.record("refine_fastmt", (time.perf_counter() - mt_started) * 1000.0)
        for target_code, translated in refined.items():
            if target_code not in unresolved or not translated or not translated.strip():
                continue
            restored = restore_discord_tokens_strict(translated, protected.replacements)
            if restored is None:
                continue
            results[target_code] = TranslationResult(
                text, restored, source_code, target_code, False, False,
                "Qwen semantic relay + CTranslate2 FastMT",
            )
        return results

    async def prepare_cloud(self) -> dict[str, bool]:
        if not self.cloud_enabled:
            return {"google_nmt": False, "google_tllm": False, "deepl": False, "gemini": False}
        return await self.cloud.warm()

    async def cloud_statuses(self):
        return await self.cloud.statuses()

    async def prepare_primary(self) -> None:
        if self.qwen.enabled:
            await self.qwen.prepare()

    async def primary_status(self):
        return await self.qwen.status()

    async def close(self) -> None:
        await asyncio.gather(
            self.qwen.close(), self.fastmt.unload(), self.cloud.close(), return_exceptions=True
        )

    async def _translate_argos(self, text: str, source_code: str, target_code: str) -> str:
        async with self._semaphore:
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(argostranslate.translate.translate, text, source_code, target_code),
                    timeout=self.timeout_seconds,
                )
            except TimeoutError as exc:
                log.error("Translation timed out: %s -> %s", source_code, target_code)
                if self.hard_restart_on_timeout:
                    log.critical("HARD_RESTART_ON_TRANSLATION_TIMEOUT is enabled; terminating for supervisor restart")
                    os._exit(70)
                raise TranslationTimedOut(
                    f"Translation exceeded {self.timeout_seconds}s. Try a shorter message or retry."
                ) from exc
            except Exception as exc:
                raise TranslationError(f"Argos failed to translate {source_code} → {target_code} ({type(exc).__name__}).") from exc

    async def can_translate(self, source: str, target: str) -> bool:
        def _check() -> bool:
            installed = argostranslate.translate.get_installed_languages()
            from_lang = next((lang for lang in installed if lang.code == source), None)
            to_lang = next((lang for lang in installed if lang.code == target), None)
            if from_lang is None or to_lang is None:
                return False
            return from_lang.get_translation(to_lang) is not None

        return await asyncio.to_thread(_check)

    async def update_package_index(self, force: bool = False) -> None:
        async with self._index_lock:
            if self._index_updated and not force:
                return
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(argostranslate.package.update_package_index),
                    timeout=min(self.model_install_timeout_seconds, 120),
                )
            except TimeoutError as exc:
                raise ModelUnavailable("Refreshing the Argos model index timed out.") from exc
            self._index_updated = True

    async def available_pairs(self) -> set[tuple[str, str]]:
        await self.update_package_index()
        packages = await asyncio.to_thread(argostranslate.package.get_available_packages)
        return {(pkg.from_code, pkg.to_code) for pkg in packages}

    async def installed_pairs(self) -> set[tuple[str, str]]:
        def _pairs() -> set[tuple[str, str]]:
            pairs: set[tuple[str, str]] = set()
            for lang in argostranslate.translate.get_installed_languages():
                for trans in lang.translations_from:
                    if trans.to_lang.code != lang.code:
                        pairs.add((lang.code, trans.to_lang.code))
            return pairs

        return await asyncio.to_thread(_pairs)

    async def install_pair(self, source: str, target: str) -> bool:
        source_code = normalize_language(source)
        target_code = normalize_language(target)
        if not source_code or not target_code or source_code == "auto" or target_code == "auto":
            raise ModelUnavailable("Invalid model language code.")
        if await self.can_translate(source_code, target_code):
            return False

        async with self._install_lock:
            if await self.can_translate(source_code, target_code):
                return False
            await self.update_package_index()
            packages = await asyncio.to_thread(argostranslate.package.get_available_packages)
            pkg = next(
                (p for p in packages if p.from_code == source_code and p.to_code == target_code),
                None,
            )
            if pkg is None:
                raise ModelUnavailable(f"Argos has no downloadable direct model for {source_code} → {target_code}.")
            log.info("Downloading Argos model %s -> %s", source_code, target_code)
            try:
                path = await asyncio.wait_for(
                    asyncio.to_thread(pkg.download),
                    timeout=self.model_install_timeout_seconds,
                )
                await asyncio.wait_for(
                    asyncio.to_thread(argostranslate.package.install_from_path, path),
                    timeout=self.model_install_timeout_seconds,
                )
            except TimeoutError as exc:
                raise ModelUnavailable(
                    f"Model download/install timed out for {source_code} → {target_code}."
                ) from exc
            log.info("Installed Argos model %s -> %s", source_code, target_code)
            return True

    async def ensure_translation_path(self, source: str, target: str) -> None:
        if await self.can_translate(source, target):
            return

        await self.update_package_index()
        available = await self.available_pairs()

        if (source, target) in available:
            await self.install_pair(source, target)
            return

        hub = self.hub_language
        needed: list[tuple[str, str]] = []
        if source != hub:
            needed.append((source, hub))
        if target != hub:
            needed.append((hub, target))
        if not needed or any(pair not in available for pair in needed):
            raise ModelUnavailable(
                f"No Argos model path is available for {source} → {target} (direct or via {hub})."
            )
        for pair in needed:
            if not await self.can_translate(pair[0], pair[1]):
                await self.install_pair(*pair)

        if not await self.can_translate(source, target):
            raise ModelUnavailable(f"Models were installed, but Argos still cannot build {source} → {target}.")
