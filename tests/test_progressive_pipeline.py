from __future__ import annotations

from pathlib import Path
import unittest


class ProgressivePipelineTests(unittest.TestCase):
    @property
    def root(self) -> Path:
        return Path(__file__).resolve().parents[1]

    def test_fastmt_is_int8_greedy_batched_m2m100(self):
        text = (self.root / "src" / "translator_bot" / "fastmt.py").read_text(encoding="utf-8")
        self.assertIn('compute_type: str = "int8"', text)
        self.assertIn('beam_size: int = 1', text)
        self.assertIn("translator.translate_batch", text)
        self.assertIn("target_prefix=prefixes", text)
        self.assertIn("return_scores=False", text)
        self.assertIn("TransformersConverter(self.model_id)", text)
        self.assertNotIn("low_cpu_mem_usage=True", text)

    def test_room_first_visible_path_is_deadline_bounded_and_never_waits_for_quality(self):
        text = (self.root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        broadcast = text[text.index("    async def _broadcast_room_message"):text.index("    async def _finish_room_message")]
        self.assertIn("engine.start_translate_many_fast", broadcast)
        self.assertIn("engine.refine_many", broadcast)
        self.assertIn("first_visible_soft_deadline_seconds", broadcast)
        self.assertNotIn('rendered = f"🌐 *Translating…*', broadcast)
        self.assertIn("unresolved = True", broadcast)
        self.assertIn("await asyncio.gather(*jobs)", broadcast)
        self.assertIn("room_first_visible", broadcast)
        self.assertNotIn("qwen.translate", broadcast)

    def test_quality_refinement_is_background_ranked_and_edits_in_place(self):
        text = (self.root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("self._finish_room_message(", text)
        section = text[text.index("    async def _finish_room_message"):text.index("    async def _safe_send_pretranslated_room_copy")]
        self.assertIn("await fast_job.final()", section)
        self.assertIn("await quality_task", section)
        self.assertIn("self._edit_existing_room_copy(", section)
        editor = text[text.index("    async def _edit_existing_room_copy"):text.index("    async def _after_room_copy_delivery")]
        self.assertIn("await webhook.edit_message", editor)
        self.assertIn("self._room_delivery_current", editor)
        self.assertIn("_translation_tier", section)
        self.assertIn("_room_versions", section)
        self.assertIn("room_final_quality", section)

    def test_qwen_is_semantic_relay_not_multi_target_generator_for_progressive_path(self):
        qwen = (self.root / "src" / "translator_bot" / "qwen.py").read_text(encoding="utf-8")
        translator = (self.root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        self.assertIn("async def semantic_rewrite", qwen)
        self.assertIn("SAME source language", qwen)
        self.assertIn("Do not translate it", qwen)
        refine = translator[translator.index("    async def refine_many"):translator.index("    async def prepare_primary")]
        self.assertIn("qwen.semantic_rewrite", refine)
        self.assertIn("fastmt.translate_many", refine)
        self.assertNotIn("qwen.translate_many", refine)

    def test_background_qwen_yields_to_instant_room_traffic(self):
        translator = (self.root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        env = (self.root / ".env.example").read_text(encoding="utf-8")
        optimize = (self.root / "scripts" / "optimize-vps.ps1").read_text(encoding="utf-8")
        self.assertIn("_wait_for_refinement_idle", translator)
        self.assertIn("_last_fast_activity", translator)
        self.assertIn("qwen_refinement_busy_skip", translator)
        self.assertIn("REFINEMENT_IDLE_SECONDS=0.75", env)
        self.assertIn("REFINEMENT_MAX_WAIT_SECONDS=6.0", env)
        self.assertIn("QWEN_HIGH_PRIORITY=false", env)
        self.assertIn('"QWEN_HIGH_PRIORITY" = "false"', optimize)

    def test_fastmt_cli_install_benchmark_and_performance_command_exist(self):
        cli = (self.root / "src" / "translator_bot" / "model_cli.py").read_text(encoding="utf-8")
        admin = (self.root / "src" / "translator_bot" / "cogs" / "admin.py").read_text(encoding="utf-8")
        self.assertIn('args.command == "fastmt"', cli)
        self.assertIn('args.command == "fastmt-test"', cli)
        self.assertIn("FastMT 8-language fan-out", cli)
        self.assertIn('name="performance"', admin)
        self.assertIn("performance_snapshot", admin)

    def test_release_pins_current_ctranslate2_windows_capable_version(self):
        req = (self.root / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("ctranslate2==4.8.1", req)
        check = (self.root / "scripts" / "self-check.ps1").read_text(encoding="utf-8")
        self.assertIn("ctranslate2", check)

    def test_live_fastmt_never_cold_loads_and_warms_before_qwen(self):
        translator = (self.root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        app = (self.root / "src" / "translator_bot" / "app.py").read_text(encoding="utf-8")
        qwen = (self.root / "src" / "translator_bot" / "qwen.py").read_text(encoding="utf-8")
        fast_section = translator[translator.index("    async def translate_many_fast"):translator.index("    async def refine_many")]
        self.assertIn("allow_cold_load=False", fast_section)
        setup = app[app.index("    async def setup_hook"):app.index("    async def on_ready")]
        self.assertLess(setup.index("self._fastmt_warm_task = asyncio.create_task"), setup.index("self._primary_warm_task = asyncio.create_task"))
        self.assertIn("await asyncio.shield(self._fastmt_warm_task)", app)
        self.assertIn("BELOW_NORMAL_PRIORITY_CLASS", qwen)

    def test_pipeline_benchmark_command_is_available(self):
        root = Path(__file__).resolve().parents[1]
        cli = (root / "src" / "translator_bot" / "model_cli.py").read_text(encoding="utf-8")
        self.assertIn('args.command == "pipeline-test"', cli)
        self.assertIn('sub.add_parser("pipeline-test"', cli)
        self.assertIn("FIRST VISIBLE", cli)


    def test_fast_race_streams_cloud_targets_and_hedges_warm_local_engine(self):
        translator = (self.root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        section = translator[translator.index("    def start_translate_many_fast"):translator.index("    async def refine_many")]
        self.assertIn("provider.translate_one", section)
        self.assertIn("cloud_hedge_delay_seconds", section)
        self.assertIn("allow_cold_load=False", section)
        self.assertIn("job.results[target_code] = result", section)
        self.assertIn("first_visible_hard_deadline_seconds", section)
        self.assertIn("Original-language safety mirror", section)

    def test_cloud_quality_can_win_first_visible_without_late_fast_downgrade(self):
        listeners = (self.root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("quality_task in done", listeners)
        self.assertIn("translations.update(quality_initial)", listeners)
        self.assertIn("_translation_tier(result) < self._translation_tier(previous)", listeners)
        self.assertIn('"translation llm" in engine', listeners)
        self.assertIn('"gemini" in engine', listeners)
        self.assertIn('"qwen semantic" in engine', listeners)

    def test_local_qwen_waits_until_fast_cpu_work_is_really_idle(self):
        translator = (self.root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        self.assertIn("self._fast_inflight += 1", translator)
        self.assertIn("self._fast_inflight = max(0, self._fast_inflight - 1)", translator)
        self.assertIn("self._fast_inflight == 0", translator)


if __name__ == "__main__":
    unittest.main()
