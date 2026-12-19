from __future__ import annotations

from dotenv import load_dotenv

load_dotenv()

import argparse
import asyncio
import os
from pathlib import Path
import shutil
import time

from .config import Settings
from .benchmark import CHAT_CASES, TARGETS, case_targets, latency_summary, measure_trial
from .languages import language_name, normalize_language
from .translator import ArgosEngine, TranslationError


def _engine(settings: Settings) -> ArgosEngine:
    return ArgosEngine(
        auto_install=True,
        hub_language=settings.model_hub_language,
        workers=1,
        timeout_seconds=settings.translation_timeout_seconds,
        model_install_timeout_seconds=settings.model_install_timeout_seconds,
        cache_size=100,
        cache_ttl_seconds=60,
        hard_restart_on_timeout=False,
        qwen_enabled=settings.enable_qwen_primary,
        qwen_model_path=settings.qwen_model_path,
        qwen_runtime=settings.qwen_runtime,
        koboldcpp_path=settings.koboldcpp_path,
        llama_server_path=settings.llama_server_path,
        qwen_host=settings.qwen_host,
        qwen_port=settings.qwen_port,
        qwen_auto_start=settings.qwen_auto_start,
        qwen_cpu_threads=settings.qwen_cpu_threads,
        qwen_blas_threads=settings.qwen_blas_threads,
        qwen_batch_size=settings.qwen_batch_size,
        qwen_smartcache_slots=settings.qwen_smartcache_slots,
        qwen_high_priority=settings.qwen_high_priority,
        qwen_context_size=settings.qwen_context_size,
        qwen_startup_timeout_seconds=settings.qwen_startup_timeout_seconds,
        qwen_request_timeout_seconds=settings.qwen_request_timeout_seconds,
        qwen_queue_timeout_seconds=settings.qwen_queue_timeout_seconds,
        qwen_fanout_batch_size=settings.qwen_fanout_batch_size,
        qwen_cooldown_seconds=settings.qwen_cooldown_seconds,
        qwen_max_output_tokens=settings.qwen_max_output_tokens,
        qwen_temperature=settings.qwen_temperature,
        qwen_top_p=settings.qwen_top_p,
        qwen_log_dir=settings.log_dir,
        cloud_enabled=settings.enable_cloud_boost,
        fast_cloud_provider=settings.fast_cloud_provider,
        google_translate_api_key=settings.google_translate_api_key,
        google_nmt_timeout_seconds=settings.google_nmt_timeout_seconds,
        google_nmt_concurrency=settings.google_nmt_concurrency,
        google_cloud_project_id=settings.google_cloud_project_id,
        google_tllm_location=settings.google_tllm_location,
        google_tllm_timeout_seconds=settings.google_tllm_timeout_seconds,
        quality_cloud_provider=settings.quality_cloud_provider,
        deepl_api_key=settings.deepl_api_key,
        deepl_free_api=settings.deepl_free_api,
        deepl_timeout_seconds=settings.deepl_timeout_seconds,
        deepl_concurrency=settings.deepl_concurrency,
        deepl_model_type=settings.deepl_model_type,
        gemini_api_key=settings.gemini_api_key,
        gemini_model=settings.gemini_model,
        gemini_timeout_seconds=settings.gemini_timeout_seconds,
        cloud_hedge_delay_seconds=settings.cloud_hedge_delay_seconds,
        first_visible_hard_deadline_seconds=settings.first_visible_hard_deadline_seconds,
        provider_circuit_failures=settings.provider_circuit_failures,
        provider_circuit_cooldown_seconds=settings.provider_circuit_cooldown_seconds,
        quality_refinement_mode=settings.quality_refinement_mode,
        fastmt_enabled=settings.enable_fastmt,
        fastmt_model_id=settings.fastmt_model_id,
        fastmt_model_dir=settings.fastmt_model_dir,
        fastmt_compute_type=settings.fastmt_compute_type,
        fastmt_cpu_threads=settings.fastmt_cpu_threads,
        fastmt_beam_size=settings.fastmt_beam_size,
        fastmt_timeout_seconds=settings.fastmt_timeout_seconds,
        fastmt_load_timeout_seconds=settings.fastmt_load_timeout_seconds,
        progressive_refinement=settings.enable_progressive_refinement,
        refinement_queue_timeout_seconds=settings.refinement_queue_timeout_seconds,
        refinement_idle_seconds=settings.refinement_idle_seconds,
        refinement_max_wait_seconds=settings.refinement_max_wait_seconds,
        refinement_max_chars=settings.refinement_max_chars,
        m2m100_enabled=settings.enable_m2m100_fallback,
        m2m100_model_id=settings.m2m100_model_id,
        m2m100_cache_dir=settings.m2m100_cache_dir,
        m2m100_device=settings.m2m100_device,
        m2m100_cpu_threads=settings.m2m100_cpu_threads,
        m2m100_load_timeout_seconds=settings.m2m100_load_timeout_seconds,
    )


def _download_qwen_model(settings: Settings) -> Path:
    """Ensure the configured Qwen GGUF exists locally and return its path."""
    from huggingface_hub import hf_hub_download

    destination = Path(settings.qwen_model_path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    if destination.is_file() and destination.stat().st_size > 10 * 1024 * 1024:
        size_gb = destination.stat().st_size / (1024 ** 3)
        print(f"Qwen model already present: {destination} ({size_gb:.2f} GiB)")
        return destination

    print(f"Qwen model is missing; downloading {settings.qwen_model_repo}/{settings.qwen_model_file} ...")
    print("This is a one-time download and may take several minutes depending on your VPS connection.")
    downloaded = Path(
        hf_hub_download(
            repo_id=settings.qwen_model_repo,
            filename=settings.qwen_model_file,
            local_dir=str(destination.parent),
        )
    )
    if downloaded.resolve() != destination.resolve():
        shutil.copy2(downloaded, destination)

    if not destination.is_file() or destination.stat().st_size <= 10 * 1024 * 1024:
        raise RuntimeError(f"Qwen download did not produce a valid GGUF at {destination}")

    size_gb = destination.stat().st_size / (1024 ** 3)
    print(f"Qwen model ready: {destination} ({size_gb:.2f} GiB)")
    return destination


async def run(args: argparse.Namespace) -> int:
    settings = Settings.load(require_discord_token=False)
    engine = _engine(settings)
    if args.command == "list":
        pairs = sorted(await engine.installed_pairs())
        if not pairs:
            print("No Argos translation models are installed.")
            return 0
        for source, target in pairs:
            print(f"{source:>4} -> {target:<4}  {language_name(source)} -> {language_name(target)}")
        return 0

    if args.command == "install":
        source = normalize_language(args.source)
        target = normalize_language(args.target)
        if not source or not target:
            print("Invalid language code.")
            return 2
        try:
            changed = await engine.install_pair(source, target)
            print("Installed." if changed else "Already available through installed models.")
            return 0
        except TranslationError as exc:
            print(f"ERROR: {exc}")
            return 1


    if args.command == "fastmt":
        try:
            print(f"Preparing instant FastMT: {settings.fastmt_model_id}")
            print(f"Output: {settings.fastmt_model_dir} ({settings.fastmt_compute_type})")
            await engine.fastmt.install(force=bool(getattr(args, "force", False)))
            await engine.fastmt.prepare()
            print("FastMT ready. This model is now the first-visible translation path for rooms.")
            return 0
        except Exception as exc:
            print(f"ERROR: Could not prepare FastMT: {exc}")
            return 1

    if args.command == "fastmt-test":
        try:
            await engine.fastmt.prepare()
            targets = ["ko", "ar", "zh", "es", "pb", "de", "fr", "ru"]
            sample = "bro ain't no way he actually did that lmao 💀"
            started = time.perf_counter()
            results = await engine.fastmt.translate_many(sample, "en", targets)
            elapsed = (time.perf_counter() - started) * 1000.0
            print(f"FastMT 8-language fan-out: {elapsed:.0f} ms")
            for target in targets:
                print(f"{target:>3}: {results.get(target, '[missing]')}")
            print("Tip: this is the first-visible pass. Qwen semantic refinement runs later only for difficult chat.")
            return int(any(not results.get(target, "").strip() for target in targets))
        except Exception as exc:
            print(f"ERROR: {exc}")
            return 1

    if args.command == "pipeline-test":
        targets = ["ko", "ar", "zh", "es", "pb", "de", "fr", "ru"]
        sample = "bro ain't no way he actually did that lmao 💀"
        context = ("They said he would never actually press the button.",)
        try:
            await engine.fastmt.prepare()
            started = time.perf_counter()
            instant = await engine.fastmt.translate_many(sample, "en", targets)
            first_ms = (time.perf_counter() - started) * 1000.0

            print(f"FIRST VISIBLE: {first_ms:.0f} ms for {len(targets)} languages")
            print("Warming Qwen semantic tier (startup time is not counted as per-message latency)...")
            await engine.qwen.prepare()

            qwen_started = time.perf_counter()
            semantic = await engine.qwen.semantic_rewrite(
                sample,
                "en",
                context=context,
                queue_timeout_seconds=max(2.0, settings.refinement_queue_timeout_seconds),
                max_tokens=128,
            )
            qwen_ms = (time.perf_counter() - qwen_started) * 1000.0

            refine_started = time.perf_counter()
            refined = await engine.fastmt.translate_many(semantic, "en", targets)
            refine_mt_ms = (time.perf_counter() - refine_started) * 1000.0
            final_ms = qwen_ms + refine_mt_ms

            print(f"QWEN SEMANTIC RELAY: {qwen_ms:.0f} ms")
            print(f"REFINED FASTMT FAN-OUT: {refine_mt_ms:.0f} ms")
            print(f"BACKGROUND QUALITY PASS: {final_ms:.0f} ms after first-visible output")
            print(f"Semantic relay: {semantic}")
            print("")
            print("Instant -> refined samples:")
            for target in targets:
                print(f"{target:>3} instant: {instant.get(target, '[missing]')}")
                print(f"    refined: {refined.get(target, '[missing]')}")
            return 0
        except Exception as exc:
            print(f"ERROR: {exc}")
            return 1
        finally:
            await engine.close()

    if args.command == "cloud-test":
        targets = ["ko", "es", "de", "fr"]
        sample = "bro ain't no way he actually did that lmao 💀"
        any_configured = False
        try:
            states = await engine.prepare_cloud()
            print("Cloud warm-up:")
            for name, ready in states.items():
                print(f"  {name:<12} {'ready' if ready else 'not ready / not configured'}")
            if settings.google_translate_api_key:
                any_configured = True
                started = time.perf_counter()
                output = await engine.cloud.google.translate_many(sample, "en", targets)
                elapsed = (time.perf_counter() - started) * 1000.0
                print(f"\nGoogle NMT: {elapsed:.0f} ms for {len(output)}/{len(targets)} targets")
                for target in targets:
                    print(f"  {target}: {output.get(target, '[missing]')}")
            if settings.google_translate_api_key and settings.google_cloud_project_id:
                any_configured = True
                started = time.perf_counter()
                output = await engine.cloud.tllm.translate_many(sample, "en", targets)
                elapsed = (time.perf_counter() - started) * 1000.0
                print(f"\nGoogle Translation LLM: {elapsed:.0f} ms for {len(output)}/{len(targets)} targets")
                for target in targets:
                    print(f"  {target}: {output.get(target, '[missing]')}")
            if settings.gemini_api_key:
                any_configured = True
                started = time.perf_counter()
                output = await engine.cloud.gemini.translate_many(
                    sample, "en", targets,
                    context=("They said he would never actually press the button.",),
                )
                elapsed = (time.perf_counter() - started) * 1000.0
                print(f"\nGemini quality: {elapsed:.0f} ms for {len(output)}/{len(targets)} targets")
                for target in targets:
                    print(f"  {target}: {output.get(target, '[missing]')}")
            if settings.deepl_api_key:
                any_configured = True
                started = time.perf_counter()
                output = await engine.cloud.deepl.translate_many(sample, "en", targets)
                elapsed = (time.perf_counter() - started) * 1000.0
                print(f"\nDeepL: {elapsed:.0f} ms for {len(output)}/{len(targets)} targets")
            if not any_configured:
                print("\nNo cloud API keys are configured. Local-only mode remains fully functional.")
                print("Add GOOGLE_TRANSLATE_API_KEY and/or GEMINI_API_KEY to .env, then rerun this test.")
            return 0
        except Exception as exc:
            print(f"ERROR: {exc}")
            return 1
        finally:
            await engine.close()

    if args.command == "quality-test":
        try:
            if settings.enable_fastmt:
                await engine.fastmt.prepare()
            if settings.enable_cloud_boost:
                await engine.prepare_cloud()
            if settings.enable_qwen_primary:
                try:
                    await engine.qwen.prepare()
                except Exception as exc:
                    print(f"Qwen warm-up unavailable: {type(exc).__name__}")
            missing = 0
            for case in CHAT_CASES:
                # English plus the other primary room languages for bilingual review.
                targets = tuple(code for code in ("en", "ko", "zh", "es") if code != case.source)
                trial = await measure_trial(
                    engine, case.text, targets, settings.first_visible_soft_deadline_seconds,
                    source=case.source, context=case.context,
                )
                print(f"\n{case.name} ({case.source}): {case.text}")
                if case.context:
                    print("  Context:", " / ".join(case.context))
                print("  Review meaning:", case.meaning)
                for target in targets:
                    print(f"  {target} fast: {trial.fast_outputs.get(target, '[missing]')}")
                    print(f"  {target} quality: {trial.quality_outputs.get(target, '[not produced]')}")
                missing += len(trial.missing_targets)
            print(f"\nMissing targets: {missing}. Bilingual human review required; no automatic quality score.")
            return int(bool(missing))
        except Exception as exc:
            print(f"ERROR: {type(exc).__name__}")
            return 1
        finally:
            await engine.close()

    if args.command == "performance-test":
        failures = 0
        cold_missing = 0
        # Each fan-out starts with a fresh engine; cold means not pre-warmed,
        # not an OS cache flush. Synthetic unique text avoids warm result-cache hits.
        try:
            for count in (1, 3, 8):
                targets = TARGETS[:count]
                cold = await measure_trial(
                    engine, "bro that was a wild match lol <@123456789012345678>", targets,
                    settings.first_visible_soft_deadline_seconds,
                    context=("The team barely won.",),
                )
                cold_missing += len(cold.missing_targets)
                print(f"\n{count} targets | cold (one sample): {cold}")
                if settings.enable_fastmt:
                    try:
                        await engine.fastmt.prepare()
                    except Exception as exc:
                        print(f"FastMT warm-up unavailable: {type(exc).__name__}")
                if settings.enable_cloud_boost:
                    await engine.prepare_cloud()
                if settings.enable_qwen_primary:
                    try:
                        await engine.qwen.prepare()
                    except Exception as exc:
                        print(f"Qwen warm-up unavailable: {type(exc).__name__}")
                trials = []
                for index in range(args.samples):
                    case = CHAT_CASES[index % len(CHAT_CASES)]
                    sample = f"{case.text} [{index + 1}]"
                    trials.append(await measure_trial(
                        engine, sample, case_targets(case, count), settings.first_visible_soft_deadline_seconds,
                        source=case.source, context=case.context,
                    ))
                failures += sum(bool(trial.missing_targets) for trial in trials)
                print(f"{count} targets | warmed attempts={len(trials)} complete={sum(not t.missing_targets for t in trials)}")
                print("  First valid target:", latency_summary(t.first_ms for t in trials))
                print("  All valid targets: ", latency_summary(t.all_ms for t in trials))
                print("  Fast stage final:  ", latency_summary(t.fast_final_ms for t in trials))
                print("  Quality completion:", latency_summary(t.quality_ms for t in trials if t.quality_targets))
                print(f"  Soft deadline coverage: {sum(t.soft_targets for t in trials)}/{count * len(trials)}")
                print(f"  Quality coverage: {sum(t.quality_targets for t in trials)}/{count * len(trials)}")
                await engine.close()
                if count != 8:
                    engine = _engine(settings)
            print(f"\nCold missing targets: {cold_missing}/12 (unprepared-engine diagnostic; not a warmed success gate).")
            print("Warm incomplete trials:", failures)
            print("Provider-level results only; no Discord webhook or network delivery latency.")
            return int(bool(failures))
        except Exception as exc:
            print(f"ERROR: {type(exc).__name__}")
            return 1
        finally:
            await engine.close()

    if args.command == "realtime-test":
        targets = ["ko", "ar", "zh", "es", "pb", "de", "fr", "ru"]
        sample = "bro ain't no way he actually did that lmao 💀"
        context = ("They said he would never actually press the button.",)
        try:
            if settings.enable_fastmt:
                try:
                    await engine.fastmt.prepare()
                except Exception as exc:
                    print(f"NOTE: local FastMT is not ready: {exc}")
            if settings.enable_cloud_boost:
                await engine.prepare_cloud()

            fast_job = engine.start_translate_many_fast(sample, targets, "en")
            quality_task = None
            if engine.should_refine_room_message(sample, resolution_method="detected", context=context):
                quality_task = asyncio.create_task(engine.refine_many(sample, targets, "en", context=context))

            started = time.perf_counter()
            waiters = {fast_job.final_task}
            if quality_task is not None:
                waiters.add(quality_task)
            deadline = time.monotonic() + settings.first_visible_soft_deadline_seconds
            quality_first = {}
            while waiters:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                done, pending = await asyncio.wait(waiters, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                if quality_task in done:
                    try:
                        quality_first = quality_task.result() or {}
                    except Exception:
                        quality_first = {}
                snapshot = fast_job.snapshot()
                merged = dict(snapshot)
                merged.update(quality_first)
                if all(target in merged for target in targets):
                    break
                if not done:
                    break
                waiters = pending
            first_snapshot = fast_job.snapshot()
            first_snapshot.update(quality_first)
            first_ms = (time.perf_counter() - started) * 1000.0
            visible_count = sum(1 for target in targets if target in first_snapshot and "safety mirror" not in first_snapshot[target].engine.lower())
            print(f"FIRST-VISIBLE DEADLINE: {first_ms:.0f} ms • translated {visible_count}/{len(targets)} targets")
            for target in targets:
                result = first_snapshot.get(target)
                print(f"  {target}: {result.translated if result and 'safety mirror' not in result.engine.lower() else '[not yet translated]'}")

            fast_final = await fast_job.final()
            fast_ms = (time.perf_counter() - started) * 1000.0
            print(f"\nFAST STAGE FINAL: {fast_ms:.0f} ms")
            engines = sorted({result.engine for result in fast_final.values()})
            print("  engines:", ", ".join(engines))

            quality = {}
            if quality_task is not None:
                quality = await quality_task
                quality_ms = (time.perf_counter() - started) * 1000.0
                print(f"QUALITY STAGE: {quality_ms:.0f} ms • {len(quality)}/{len(targets)} targets")
                for target in targets:
                    if target in quality:
                        print(f"  {target}: {quality[target].translated}")
            print("\nThis benchmark measures the same hedged provider pipeline used by live rooms.")
            from .benchmark import valid_targets
            missing = set(targets) - (valid_targets(fast_final, targets) | valid_targets(quality, targets))
            if missing:
                print("Missing valid targets:", ", ".join(sorted(missing)))
            return int(bool(missing))
        except Exception as exc:
            print(f"ERROR: {exc}")
            return 1
        finally:
            await engine.close()

    if args.command == "qwen":
        try:
            _download_qwen_model(settings)
            if not settings.koboldcpp_path.is_file() and settings.qwen_runtime in {"auto", "koboldcpp"}:
                print("NOTE: KoboldCpp is missing. Run scripts\\koboldcpp.ps1 install.")
            elif settings.qwen_runtime == "llama_cpp" and not settings.llama_server_path.is_file():
                print("NOTE: llama-server is missing. Run scripts\\llama.ps1 install.")
            return 0
        except Exception as exc:
            print(f"ERROR: Could not download Qwen model: {exc}")
            return 1

    if args.command == "qwen-test":
        try:
            # Make the smoke test self-contained. If the GGUF is missing, download
            # it before launching KoboldCpp instead of surfacing its opaque code 2.
            _download_qwen_model(settings)
            await engine.qwen.prepare()
            translated = await engine.qwen.translate(
                "bro that was actually cooked lmao 💀",
                "en",
                "ko",
                context=("The match was a complete disaster.",),
            )
            print("Qwen local translator ready.")
            print("Test EN -> KO:", translated)
            return 0
        except Exception as exc:
            print(f"ERROR: {exc}")
            return 1
        finally:
            # The smoke test may auto-start a managed local Qwen runtime. Do not
            # leave that child process orphaned after this one-shot CLI exits.
            await engine.close()

    if args.command == "status":
        status = await engine.primary_status()
        print(f"Qwen enabled: {status.enabled}")
        print(f"Qwen ready: {status.ready}")
        print(f"Model present: {status.model_present} ({settings.qwen_model_path})")
        print(f"Selected runtime: {status.runtime}")
        print(f"Runtime present: {status.server_present} ({status.runtime_path})")
        print(f"KoboldCpp present: {settings.koboldcpp_path.is_file()} ({settings.koboldcpp_path})")
        print(f"llama-server present: {settings.llama_server_path.is_file()} ({settings.llama_server_path})")
        print(f"Endpoint: {status.endpoint}")
        print(
            "Tuning: "
            f"threads={settings.qwen_cpu_threads}, blas={settings.qwen_blas_threads}, "
            f"batch={settings.qwen_batch_size}, ctx={settings.qwen_context_size}, "
            f"history={settings.qwen_context_messages}, smartcache={settings.qwen_smartcache_slots}, "
            f"highpriority={settings.qwen_high_priority}"
        )
        print(f"Status: {status.detail}")
        fast = await engine.fastmt_status()
        print("")
        print(f"FastMT enabled: {fast.enabled}")
        print(f"FastMT installed: {fast.installed} ({fast.model_dir})")
        print(f"FastMT loaded: {fast.loaded}")
        print(f"FastMT model: {fast.model_id}")
        print(f"FastMT compute: {fast.compute_type}")
        print(f"FastMT status: {fast.detail}")
        print("")
        print(f"Cloud boost enabled: {settings.enable_cloud_boost}")
        for cloud_status in await engine.cloud_statuses():
            latency = f" • last {cloud_status.last_latency_ms:.0f} ms" if cloud_status.last_latency_ms is not None else ""
            print(f"{cloud_status.name}: {cloud_status.detail}{latency}")
        return 0

    if args.command == "m2m":
        try:
            await engine.m2m100.prepare()
            print(f"M2M100 fallback ready: {settings.m2m100_model_id}")
            return 0
        except TranslationError as exc:
            print(f"ERROR: {exc}")
            return 1

    if args.command == "bootstrap":
        hub = settings.model_hub_language
        languages = [normalize_language(v) for v in settings.bootstrap_languages]
        languages = [v for v in languages if v and v != hub]
        failures = 0
        for lang in languages:
            for source, target in ((lang, hub), (hub, lang)):
                try:
                    changed = await engine.install_pair(source, target)
                    print(f"{source} -> {target}: {'installed' if changed else 'ready'}")
                except TranslationError as exc:
                    failures += 1
                    print(f"{source} -> {target}: ERROR {exc}")
        return 1 if failures else 0

    return 2


def main() -> None:
    os.environ.setdefault("ARGOS_DEVICE_TYPE", "cpu")
    parser = argparse.ArgumentParser(description="Manage local translation models for the Discord translation bot.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List installed model pairs")
    install = sub.add_parser("install", help="Install one direct model pair")
    install.add_argument("source")
    install.add_argument("target")
    sub.add_parser("bootstrap", help="Install both directions between the hub and BOOTSTRAP_LANGUAGES")
    fastmt = sub.add_parser("fastmt", help="Download and convert the CTranslate2 INT8 instant multilingual MT model")
    fastmt.add_argument("--force", action="store_true", help="Rebuild the converted FastMT model")
    sub.add_parser("fastmt-test", help="Benchmark an 8-language instant fan-out on this VPS")
    sub.add_parser("pipeline-test", help="Benchmark the local FastMT + Qwen quality path")
    sub.add_parser("cloud-test", help="Verify configured Google/Gemini/DeepL API keys and latency")
    sub.add_parser("realtime-test", help="Benchmark the exact hedged cloud/local live-room pipeline")
    sub.add_parser("quality-test", help="Print synthetic multilingual fast/refined results for bilingual review")
    perf = sub.add_parser("performance-test", help="Measure cold and warm 1/3/8-target provider latency and coverage")
    perf.add_argument("--samples", type=int, choices=range(1, 101), default=20, metavar="1-100")
    sub.add_parser("qwen", help="Download the Qwen3.5 GGUF semantic/slang quality model")
    sub.add_parser("qwen-test", help="Start Qwen locally and run a slang-heavy EN -> KO smoke test")
    sub.add_parser("status", help="Show local Qwen GGUF model and runtime status")
    sub.add_parser("m2m", help="Download and load the local M2M100 100-language fallback model")
    raise SystemExit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
