from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw and raw.strip() else default


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw and raw.strip() else default


def _choice(name: str, default: str, allowed: set[str]) -> str:
    value = (os.getenv(name, default).strip().lower() or default)
    return value if value in allowed else default


def _csv(name: str) -> tuple[str, ...]:
    raw = os.getenv(name, "")
    return tuple(v.strip() for v in raw.split(",") if v.strip())


def _csv_int(name: str) -> tuple[int, ...]:
    values: list[int] = []
    for value in _csv(name):
        try:
            values.append(int(value))
        except ValueError as exc:
            raise ValueError(f"{name} contains a non-integer value: {value!r}") from exc
    return tuple(values)


@dataclass(frozen=True, slots=True)
class Settings:
    discord_token: str = field(repr=False)
    owner_ids: tuple[int, ...]
    dev_guild_id: int | None
    enable_message_content: bool

    auto_install_models: bool
    model_hub_language: str
    bootstrap_languages: tuple[str, ...]
    translation_workers: int
    translation_timeout_seconds: int
    model_install_timeout_seconds: int
    hard_restart_on_translation_timeout: bool
    max_translation_chars: int
    max_passive_message_chars: int

    # Conversational semantic/slang quality tier (local Qwen GGUF)
    enable_qwen_primary: bool
    qwen_model_repo: str
    qwen_model_file: str
    qwen_model_path: Path
    qwen_runtime: str
    koboldcpp_path: Path
    llama_server_path: Path
    qwen_host: str
    qwen_port: int
    qwen_auto_start: bool
    qwen_cpu_threads: int
    qwen_blas_threads: int
    qwen_batch_size: int
    qwen_smartcache_slots: int
    qwen_high_priority: bool
    qwen_context_size: int
    qwen_startup_timeout_seconds: int
    qwen_request_timeout_seconds: int
    qwen_queue_timeout_seconds: int
    qwen_fanout_batch_size: int
    qwen_cooldown_seconds: int
    qwen_max_output_tokens: int
    qwen_temperature: float
    qwen_top_p: float
    qwen_context_messages: int

    # Adaptive cloud boost (BYOK; every cloud provider is optional)
    enable_cloud_boost: bool
    fast_cloud_provider: str
    google_translate_api_key: str = field(repr=False)
    google_nmt_timeout_seconds: float
    google_nmt_concurrency: int
    google_cloud_project_id: str
    google_tllm_location: str
    google_tllm_timeout_seconds: float
    quality_cloud_provider: str
    deepl_api_key: str = field(repr=False)
    deepl_free_api: bool
    deepl_timeout_seconds: float
    deepl_concurrency: int
    deepl_model_type: str
    gemini_api_key: str = field(repr=False)
    gemini_model: str
    gemini_timeout_seconds: float
    cloud_hedge_delay_seconds: float
    first_visible_soft_deadline_seconds: float
    first_visible_hard_deadline_seconds: float
    provider_circuit_failures: int
    provider_circuit_cooldown_seconds: float
    cloud_warm_on_start: bool
    quality_refinement_mode: str

    # Instant encoder-decoder fan-out + progressive quality refinement
    enable_fastmt: bool
    fastmt_model_id: str
    fastmt_model_dir: Path
    fastmt_compute_type: str
    fastmt_cpu_threads: int
    fastmt_beam_size: int
    fastmt_timeout_seconds: int
    fastmt_load_timeout_seconds: int
    fastmt_warm_on_start: bool
    enable_progressive_refinement: bool
    refinement_queue_timeout_seconds: float
    refinement_idle_seconds: float
    refinement_max_wait_seconds: float
    refinement_max_chars: int

    enable_m2m100_fallback: bool
    m2m100_model_id: str
    m2m100_cache_dir: Path
    m2m100_device: str
    m2m100_cpu_threads: int
    m2m100_load_timeout_seconds: int

    default_user_language: str
    default_guild_language: str
    enable_reaction_translation: bool
    passive_min_chars: int
    max_passive_jobs: int
    cache_size: int
    cache_ttl_seconds: int
    state_cache_ttl_seconds: int
    enable_application_emoji_bridge: bool
    enable_room_reaction_bridge: bool
    room_attachment_prefetch_timeout_seconds: float
    local_db_path: Path
    log_dir: Path
    log_level: str

    @classmethod
    def load(cls, require_discord_token: bool = True) -> "Settings":
        load_dotenv()
        token = os.getenv("DISCORD_TOKEN", "").strip()
        if require_discord_token and not token:
            raise RuntimeError("DISCORD_TOKEN is required. Copy .env.example to .env and set it.")

        dev_raw = os.getenv("DEV_GUILD_ID", "").strip()
        dev_guild_id = int(dev_raw) if dev_raw else None

        workers = max(1, min(_int("TRANSLATION_WORKERS", 2), 8))
        return cls(
            discord_token=token,
            owner_ids=_csv_int("OWNER_IDS"),
            dev_guild_id=dev_guild_id,
            enable_message_content=_bool("ENABLE_MESSAGE_CONTENT", True),
            auto_install_models=_bool("AUTO_INSTALL_MODELS", True),
            model_hub_language=os.getenv("MODEL_HUB_LANGUAGE", "en").strip().lower() or "en",
            bootstrap_languages=tuple(v.lower() for v in _csv("BOOTSTRAP_LANGUAGES")),
            translation_workers=workers,
            translation_timeout_seconds=max(10, _int("TRANSLATION_TIMEOUT_SECONDS", 75)),
            model_install_timeout_seconds=max(30, _int("MODEL_INSTALL_TIMEOUT_SECONDS", 300)),
            hard_restart_on_translation_timeout=_bool("HARD_RESTART_ON_TRANSLATION_TIMEOUT", False),
            max_translation_chars=max(500, _int("MAX_TRANSLATION_CHARS", 12000)),
            max_passive_message_chars=max(200, _int("MAX_PASSIVE_MESSAGE_CHARS", 3500)),
            enable_qwen_primary=_bool("ENABLE_QWEN_PRIMARY", True),
            qwen_model_repo=os.getenv("QWEN_MODEL_REPO", "unsloth/Qwen3.5-2B-GGUF").strip() or "unsloth/Qwen3.5-2B-GGUF",
            qwen_model_file=os.getenv("QWEN_MODEL_FILE", "Qwen3.5-2B-Q4_K_M.gguf").strip() or "Qwen3.5-2B-Q4_K_M.gguf",
            qwen_model_path=Path(os.getenv("QWEN_MODEL_PATH", "data/qwen/Qwen3.5-2B-Q4_K_M.gguf")),
            qwen_runtime=(os.getenv("QWEN_RUNTIME", "auto").strip().lower().replace("-", "_") or "auto"),
            koboldcpp_path=Path(os.getenv("KOBOLDCPP_PATH", "tools/koboldcpp/koboldcpp_nocuda.exe")),
            llama_server_path=Path(os.getenv("LLAMA_SERVER_PATH", "tools/llama.cpp/llama-server.exe")),
            qwen_host=os.getenv("QWEN_HOST", "127.0.0.1").strip() or "127.0.0.1",
            qwen_port=max(1024, min(_int("QWEN_PORT", 8091), 65535)),
            qwen_auto_start=_bool("QWEN_AUTO_START", True),
            qwen_cpu_threads=max(1, min(_int("QWEN_CPU_THREADS", 2), 32)),
            qwen_blas_threads=max(1, min(_int("QWEN_BLAS_THREADS", 2), 32)),
            qwen_batch_size=max(32, min(_int("QWEN_BATCH_SIZE", 512), 4096)),
            qwen_smartcache_slots=max(0, min(_int("QWEN_SMARTCACHE_SLOTS", 4), 6)),
            qwen_high_priority=_bool("QWEN_HIGH_PRIORITY", False),
            qwen_context_size=max(1024, min(_int("QWEN_CONTEXT_SIZE", 2048), 32768)),
            qwen_startup_timeout_seconds=max(15, _int("QWEN_STARTUP_TIMEOUT_SECONDS", 120)),
            qwen_request_timeout_seconds=max(10, _int("QWEN_REQUEST_TIMEOUT_SECONDS", 60)),
            qwen_queue_timeout_seconds=max(1, min(_int("QWEN_QUEUE_TIMEOUT_SECONDS", 10), 60)),
            qwen_fanout_batch_size=max(1, min(_int("QWEN_FANOUT_BATCH_SIZE", 4), 8)),
            qwen_cooldown_seconds=max(0, min(_int("QWEN_COOLDOWN_SECONDS", 15), 120)),
            qwen_max_output_tokens=max(64, min(_int("QWEN_MAX_OUTPUT_TOKENS", 256), 4096)),
            qwen_temperature=max(0.0, min(_float("QWEN_TEMPERATURE", 0.0), 2.0)),
            qwen_top_p=max(0.05, min(_float("QWEN_TOP_P", 0.8), 1.0)),
            qwen_context_messages=max(0, min(_int("QWEN_CONTEXT_MESSAGES", 1), 6)),
            enable_cloud_boost=_bool("ENABLE_CLOUD_BOOST", True),
            fast_cloud_provider=_choice("FAST_CLOUD_PROVIDER", "auto", {"auto", "google", "deepl", "local", "race"}),
            google_translate_api_key=os.getenv("GOOGLE_TRANSLATE_API_KEY", "").strip(),
            google_nmt_timeout_seconds=max(0.4, min(_float("GOOGLE_NMT_TIMEOUT_SECONDS", 2.0), 10.0)),
            google_nmt_concurrency=max(1, min(_int("GOOGLE_NMT_CONCURRENCY", 8), 16)),
            google_cloud_project_id=os.getenv("GOOGLE_CLOUD_PROJECT_ID", "").strip(),
            google_tllm_location=os.getenv("GOOGLE_TLLM_LOCATION", "global").strip() or "global",
            google_tllm_timeout_seconds=max(0.8, min(_float("GOOGLE_TLLM_TIMEOUT_SECONDS", 4.0), 15.0)),
            quality_cloud_provider=_choice("QUALITY_CLOUD_PROVIDER", "adaptive", {"adaptive", "gemini", "tllm", "local"}),
            deepl_api_key=os.getenv("DEEPL_API_KEY", "").strip(),
            deepl_free_api=_bool("DEEPL_FREE_API", True),
            deepl_timeout_seconds=max(0.4, min(_float("DEEPL_TIMEOUT_SECONDS", 2.5), 10.0)),
            deepl_concurrency=max(1, min(_int("DEEPL_CONCURRENCY", 6), 12)),
            deepl_model_type=os.getenv("DEEPL_MODEL_TYPE", "latency_optimized").strip() or "latency_optimized",
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite",
            gemini_timeout_seconds=max(0.8, min(_float("GEMINI_TIMEOUT_SECONDS", 4.0), 15.0)),
            cloud_hedge_delay_seconds=max(0.0, min(_float("CLOUD_HEDGE_DELAY_SECONDS", 0.15), 2.0)),
            first_visible_soft_deadline_seconds=max(0.25, min(_float("FIRST_VISIBLE_SOFT_DEADLINE_SECONDS", 0.75), 5.0)),
            first_visible_hard_deadline_seconds=max(1.0, min(_float("FIRST_VISIBLE_HARD_DEADLINE_SECONDS", 4.0), 15.0)),
            provider_circuit_failures=max(1, min(_int("PROVIDER_CIRCUIT_FAILURES", 3), 10)),
            provider_circuit_cooldown_seconds=max(5.0, min(_float("PROVIDER_CIRCUIT_COOLDOWN_SECONDS", 20.0), 180.0)),
            cloud_warm_on_start=_bool("CLOUD_WARM_ON_START", True),
            quality_refinement_mode=_choice("QUALITY_REFINEMENT_MODE", "all", {"all", "smart", "off"}),
            enable_fastmt=_bool("ENABLE_FASTMT", True),
            fastmt_model_id=os.getenv("FASTMT_MODEL_ID", "facebook/m2m100_418M").strip() or "facebook/m2m100_418M",
            fastmt_model_dir=Path(os.getenv("FASTMT_MODEL_DIR", "data/fastmt/m2m100-418m-int8")),
            fastmt_compute_type=os.getenv("FASTMT_COMPUTE_TYPE", "int8").strip().lower() or "int8",
            fastmt_cpu_threads=max(1, min(_int("FASTMT_CPU_THREADS", 4), 32)),
            fastmt_beam_size=max(1, min(_int("FASTMT_BEAM_SIZE", 1), 4)),
            fastmt_timeout_seconds=max(1, min(_int("FASTMT_TIMEOUT_SECONDS", 5), 60)),
            fastmt_load_timeout_seconds=max(5, min(_int("FASTMT_LOAD_TIMEOUT_SECONDS", 45), 300)),
            fastmt_warm_on_start=_bool("FASTMT_WARM_ON_START", True),
            enable_progressive_refinement=_bool("ENABLE_PROGRESSIVE_REFINEMENT", True),
            refinement_queue_timeout_seconds=max(0.1, min(_float("REFINEMENT_QUEUE_TIMEOUT_SECONDS", 2.0), 15.0)),
            refinement_idle_seconds=max(0.0, min(_float("REFINEMENT_IDLE_SECONDS", 0.75), 10.0)),
            refinement_max_wait_seconds=max(0.0, min(_float("REFINEMENT_MAX_WAIT_SECONDS", 6.0), 60.0)),
            refinement_max_chars=max(80, min(_int("REFINEMENT_MAX_CHARS", 700), 4000)),
            enable_m2m100_fallback=_bool("ENABLE_M2M100_FALLBACK", True),
            m2m100_model_id=os.getenv("M2M100_MODEL_ID", "facebook/m2m100_418M").strip() or "facebook/m2m100_418M",
            m2m100_cache_dir=Path(os.getenv("M2M100_CACHE_DIR", "data/m2m100")),
            m2m100_device=os.getenv("M2M100_DEVICE", "cpu").strip().lower() or "cpu",
            m2m100_cpu_threads=max(1, min(_int("M2M100_CPU_THREADS", 2), 32)),
            m2m100_load_timeout_seconds=max(60, _int("M2M100_LOAD_TIMEOUT_SECONDS", 720)),
            default_user_language=os.getenv("DEFAULT_USER_LANGUAGE", "discord").strip().lower() or "discord",
            default_guild_language=os.getenv("DEFAULT_GUILD_LANGUAGE", "en").strip().lower() or "en",
            enable_reaction_translation=_bool("ENABLE_REACTION_TRANSLATION", True),
            passive_min_chars=max(1, _int("PASSIVE_MIN_CHARS", 2)),
            max_passive_jobs=max(5, min(_int("MAX_PASSIVE_JOBS", 100), 1000)),
            cache_size=max(50, _int("CACHE_SIZE", 1000)),
            cache_ttl_seconds=max(60, _int("CACHE_TTL_SECONDS", 21600)),
            state_cache_ttl_seconds=max(5, _int("STATE_CACHE_TTL_SECONDS", 60)),
            enable_application_emoji_bridge=_bool("ENABLE_APPLICATION_EMOJI_BRIDGE", True),
            enable_room_reaction_bridge=_bool("ENABLE_ROOM_REACTION_BRIDGE", True),
            room_attachment_prefetch_timeout_seconds=max(0.25, min(_float("ROOM_ATTACHMENT_PREFETCH_TIMEOUT_SECONDS", 0.75), 10.0)),
            local_db_path=Path(os.getenv("LOCAL_DB_PATH", "data/translator_bot.sqlite3")),
            log_dir=Path(os.getenv("LOG_DIR", "logs")),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        )
