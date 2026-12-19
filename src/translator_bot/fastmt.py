from __future__ import annotations

import asyncio
import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .languages import m2m100_code
from .text_utils import chunk_text

log = logging.getLogger(__name__)


class FastMTError(RuntimeError):
    pass


class FastMTUnavailable(FastMTError):
    pass


class FastMTTimedOut(FastMTError):
    pass


@dataclass(frozen=True, slots=True)
class FastMTStatus:
    enabled: bool
    installed: bool
    loaded: bool
    model_dir: str
    model_id: str
    compute_type: str
    detail: str


class CTranslate2FastMT:
    """Low-latency multilingual MT using CTranslate2 + M2M100 INT8.

    The production hot path intentionally uses an encoder-decoder MT runtime rather
    than a decoder-only chat LLM. One source sentence can be fanned out to many
    target languages in a single CTranslate2 batch, which is a much better fit for
    a 4-vCPU Discord bridge. Qwen remains the semantic/slang refinement layer.

    Model conversion is an explicit install step (`models.ps1 fastmt`) so a live
    Discord process never downloads or converts a 400M+ parameter model on demand.
    """

    def __init__(
        self,
        *,
        enabled: bool,
        model_id: str,
        model_dir: Path,
        compute_type: str = "int8",
        cpu_threads: int = 4,
        beam_size: int = 1,
        timeout_seconds: int = 8,
        load_timeout_seconds: int = 45,
        chunk_chars: int = 650,
    ):
        self.enabled = bool(enabled)
        self.model_id = model_id
        self.model_dir = Path(model_dir)
        self.compute_type = (compute_type or "int8").strip().lower()
        self.cpu_threads = max(1, min(int(cpu_threads), 32))
        self.beam_size = max(1, min(int(beam_size), 4))
        self.timeout_seconds = max(1, min(int(timeout_seconds), 60))
        self.load_timeout_seconds = max(5, min(int(load_timeout_seconds), 300))
        self.chunk_chars = max(200, min(int(chunk_chars), 1200))

        self._load_lock = asyncio.Lock()
        self._translate_lock = asyncio.Lock()
        self._translator = None
        self._tokenizer = None
        self._last_latency_ms: float | None = None

    @property
    def tokenizer_dir(self) -> Path:
        return self.model_dir / "tokenizer"

    @property
    def installed(self) -> bool:
        return (
            self.model_dir.is_dir()
            and (self.model_dir / "model.bin").is_file()
            and self.tokenizer_dir.is_dir()
        )

    @property
    def loaded(self) -> bool:
        return self._translator is not None and self._tokenizer is not None

    def supports(self, source: str, target: str) -> bool:
        return bool(self.enabled and m2m100_code(source) and m2m100_code(target))

    def supports_many(self, source: str, targets: Sequence[str]) -> bool:
        return bool(self.enabled and m2m100_code(source) and all(m2m100_code(t) for t in targets))

    async def status(self) -> FastMTStatus:
        if not self.enabled:
            detail = "disabled"
        elif self.loaded:
            detail = "ready"
        elif self.installed:
            detail = "installed; will load on first use"
        else:
            detail = "model not installed; run scripts\\models.ps1 fastmt"
        return FastMTStatus(
            enabled=self.enabled,
            installed=self.installed,
            loaded=self.loaded,
            model_dir=str(self.model_dir),
            model_id=self.model_id,
            compute_type=self.compute_type,
            detail=detail,
        )

    async def install(self, *, force: bool = False) -> None:
        """Download/convert the model to an optimized CTranslate2 INT8 directory."""
        if self.installed and not force:
            return
        await asyncio.to_thread(self._install_sync, force)

    def _install_sync(self, force: bool) -> None:
        try:
            import ctranslate2
            from transformers import M2M100Tokenizer
        except ImportError as exc:
            raise FastMTUnavailable(
                "CTranslate2/Transformers are missing. Re-run scripts\\install.ps1."
            ) from exc

        self.model_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = self.model_dir.with_name(self.model_dir.name + ".building")
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if force and self.model_dir.exists():
            shutil.rmtree(self.model_dir, ignore_errors=True)

        log.info(
            "Converting %s to CTranslate2 (%s) at %s. This is a one-time setup step.",
            self.model_id,
            self.compute_type,
            self.model_dir,
        )
        try:
            staging.mkdir(parents=True, exist_ok=True)
            converter = ctranslate2.converters.TransformersConverter(self.model_id)
            converter.convert(
                str(staging),
                quantization=self.compute_type,
                force=True,
            )
            tokenizer_dir = staging / "tokenizer"
            tokenizer = M2M100Tokenizer.from_pretrained(self.model_id)
            tokenizer.save_pretrained(str(tokenizer_dir))

            if not (staging / "model.bin").is_file():
                raise RuntimeError("CTranslate2 conversion did not create model.bin")
            if self.model_dir.exists():
                shutil.rmtree(self.model_dir, ignore_errors=True)
            staging.replace(self.model_dir)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    @property
    def busy(self) -> bool:
        return self._translate_lock.locked() or self._load_lock.locked()

    @staticmethod
    async def _run_native(lock, timeout, function, *args):
        """Keep native work serialized even after the caller times out or cancels."""
        async with asyncio.timeout(timeout):
            await lock.acquire()
            try:
                worker = asyncio.create_task(asyncio.to_thread(function, *args))
            except BaseException:
                lock.release()
                raise

            def finished(task):
                lock.release()
                if not task.cancelled():
                    task.exception()  # Consume late failure after timeout/cancellation.

            worker.add_done_callback(finished)
            return await asyncio.shield(worker)

    async def prepare(self) -> None:
        if not self.enabled:
            raise FastMTUnavailable("FastMT is disabled.")
        if self.loaded:
            return
        if not self.installed:
            raise FastMTUnavailable(
                f"FastMT model is not installed at {self.model_dir}. Run `scripts\\models.ps1 fastmt`."
            )
        try:
            await self._run_native(
                self._load_lock, self.load_timeout_seconds, self._load_if_needed,
            )
        except TimeoutError as exc:
            raise FastMTTimedOut(
                f"FastMT model loading exceeded {self.load_timeout_seconds}s."
            ) from exc
        except FastMTError:
            raise
        except Exception as exc:
            raise FastMTUnavailable(f"Could not load FastMT ({type(exc).__name__}).") from exc

    def _load_if_needed(self) -> None:
        if not self.loaded:
            self._load_sync()

    def _load_sync(self) -> None:
        try:
            import ctranslate2
            from transformers import M2M100Tokenizer
        except ImportError as exc:
            raise FastMTUnavailable(
                "CTranslate2/Transformers are missing. Re-run scripts\\install.ps1."
            ) from exc

        tokenizer = M2M100Tokenizer.from_pretrained(
            str(self.tokenizer_dir),
            local_files_only=True,
        )
        translator = ctranslate2.Translator(
            str(self.model_dir),
            device="cpu",
            compute_type=self.compute_type,
            intra_threads=self.cpu_threads,
            inter_threads=1,
        )
        self._tokenizer = tokenizer
        self._translator = translator
        log.info(
            "FastMT ready: %s via CTranslate2 compute=%s threads=%d",
            self.model_id,
            self.compute_type,
            self.cpu_threads,
        )

    async def translate_many(
        self,
        text: str,
        source: str,
        targets: Sequence[str],
        *,
        allow_cold_load: bool = True,
    ) -> dict[str, str]:
        unique = list(dict.fromkeys(t for t in targets if t and t != source))
        if not unique:
            return {}
        src = m2m100_code(source)
        mapped = [(target, m2m100_code(target)) for target in unique]
        if not src or any(code is None for _, code in mapped):
            unsupported = [target for target, code in mapped if code is None]
            raise FastMTUnavailable(
                f"FastMT does not support {source} -> {','.join(unsupported or unique)}"
            )

        if allow_cold_load:
            await self.prepare()
        elif not self.loaded:
            raise FastMTUnavailable(
                "FastMT is still warming up; the live room path will use an immediate fallback instead of cold-loading."
            )
        started = time.perf_counter()
        try:
            result = await self._run_native(
                self._translate_lock, self.timeout_seconds, self._translate_many_sync,
                text, src, [(target, code) for target, code in mapped if code is not None],
            )
        except TimeoutError as exc:
            raise FastMTTimedOut(
                f"FastMT fan-out exceeded {self.timeout_seconds}s including queue wait."
            ) from exc
        except FastMTError:
            raise
        except Exception as exc:
            raise FastMTError(f"FastMT fan-out failed ({type(exc).__name__}).") from exc
        self._last_latency_ms = (time.perf_counter() - started) * 1000.0
        return result

    def _translate_many_sync(
        self,
        text: str,
        source: str,
        targets: list[tuple[str, str]],
    ) -> dict[str, str]:
        tokenizer = self._tokenizer
        translator = self._translator
        if tokenizer is None or translator is None:
            raise FastMTUnavailable("FastMT is not loaded.")

        active = [(target, code) for target, code in targets
                  if code in tokenizer.lang_code_to_token]
        outputs: dict[str, list[str]] = {target: [] for target, _ in active}
        for piece in chunk_text(text, self.chunk_chars):
            if not active:
                break
            tokenizer.src_lang = source
            ids = tokenizer.encode(piece)
            source_tokens = tokenizer.convert_ids_to_tokens(ids)
            if not source_tokens:
                return {}

            sources = [source_tokens for _ in active]
            prefixes = [[tokenizer.lang_code_to_token[code]] for _, code in active]

            # Greedy decoding is deliberate here. This is the instant visible pass;
            # Qwen semantic refinement can improve difficult/slang messages later.
            max_decoding_length = min(900, max(96, int(len(source_tokens) * 2.0) + 48))
            translated = translator.translate_batch(
                sources,
                target_prefix=prefixes,
                beam_size=self.beam_size,
                return_scores=False,
                max_decoding_length=max_decoding_length,
            )
            if len(translated) != len(active):
                raise FastMTError("FastMT returned an unexpected batch size.")

            for ((target, _), prefix, item) in zip(active, prefixes, translated):
                hypothesis = list(item.hypotheses[0]) if item.hypotheses else []
                # CTranslate2's M2M100 example returns the forced target token as
                # the first generated token, so exclude it before detokenization.
                if hypothesis and hypothesis[0] == prefix[0]:
                    hypothesis = hypothesis[1:]
                token_ids = tokenizer.convert_tokens_to_ids(hypothesis)
                rendered = tokenizer.decode(token_ids, skip_special_tokens=True).strip()
                if not rendered:
                    # A failed chunk invalidates this destination, not the entire batch.
                    outputs.pop(target)
                    continue
                outputs[target].append(rendered)
            active = [(target, code) for target, code in active if target in outputs]

        return {target: "\n".join(parts).strip() for target, parts in outputs.items() if parts}

    async def unload(self) -> None:
        async with self._load_lock, self._translate_lock:
            self._translator = None
            self._tokenizer = None
