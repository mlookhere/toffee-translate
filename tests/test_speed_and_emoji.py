from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import types
import unittest

if "discord" not in sys.modules:
    discord_stub = types.ModuleType("discord")
    class _DiscordHTTPException(Exception):
        pass
    class _MissingApplicationID(Exception):
        pass
    discord_stub.HTTPException = _DiscordHTTPException
    discord_stub.MissingApplicationID = _MissingApplicationID
    sys.modules["discord"] = discord_stub

from translator_bot.app_emoji import ApplicationEmojiBridge


class _FakeEmoji:
    def __init__(self, emoji_id: int, name: str, animated: bool = False):
        self.id = emoji_id
        self.name = name
        self.animated = animated


class _FakeBot:
    def __init__(self):
        self.created = []

    async def fetch_application_emojis(self):
        return [_FakeEmoji(9001, "tt123456", False)]

    async def create_application_emoji(self, *, name, image):
        self.created.append((name, image))
        return _FakeEmoji(9002, name, False)


class SpeedAndEmojiTests(unittest.TestCase):
    def test_existing_application_emoji_rewrites_external_token(self):
        async def run():
            bridge = ApplicationEmojiBridge(_FakeBot())
            return await bridge.rewrite("hello <:party:123456> world")

        output = asyncio.run(run())
        self.assertEqual(output, "hello <:tt123456:9001> world")

    def test_new_external_emoji_is_cloned_once_and_reused(self):
        async def run():
            bot = _FakeBot()
            bridge = ApplicationEmojiBridge(bot)
            bridge._download = staticmethod(lambda ref: b"fake-png")
            first = await bridge.rewrite("<:party:222222> <:party:222222>")
            second = await bridge.rewrite("again <:party:222222>")
            return bot, first, second

        bot, first, second = asyncio.run(run())
        self.assertEqual(len(bot.created), 1)
        self.assertEqual(first.count("<:tt222222:9002>"), 2)
        self.assertIn("<:tt222222:9002>", second)

    def test_room_fanout_is_fastmt_first_and_concurrent_delivery(self):
        root = Path(__file__).resolve().parents[1]
        listeners = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        translator = (root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        self.assertIn("engine.start_translate_many_fast", listeners)
        self.assertIn("await asyncio.gather(*jobs)", listeners)
        self.assertIn("_prepare_room_attachments", listeners)
        self.assertIn("room_attachment_prefetch_timeout_seconds", listeners)
        self.assertIn("app_emojis.prewarm", listeners)
        self.assertIn("qwen.semantic_rewrite", translator)

    def test_koboldcpp_cpu_speed_flags_are_enabled(self):
        root = Path(__file__).resolve().parents[1]
        qwen = (root / "src" / "translator_bot" / "qwen.py").read_text(encoding="utf-8")
        env = (root / ".env.example").read_text(encoding="utf-8")
        for flag in ("--blasthreads", "--batchsize", "--smartcache", "--highpriority"):
            self.assertIn(flag, qwen)
        self.assertIn("QWEN_CONTEXT_SIZE=2048", env)
        self.assertIn("QWEN_CONTEXT_MESSAGES=1", env)
        self.assertIn("QWEN_MAX_OUTPUT_TOKENS=256", env)
        self.assertIn("QWEN_BLAS_THREADS=2", env)
        self.assertIn("QWEN_SMARTCACHE_SLOTS=4", env)

    def test_nonblocking_logging_protects_discord_event_loop(self):
        root = Path(__file__).resolve().parents[1]
        logging_setup = (root / "src" / "translator_bot" / "logging_setup.py").read_text(encoding="utf-8")
        self.assertIn("QueueHandler", logging_setup)
        self.assertIn("QueueListener", logging_setup)
        self.assertIn("SimpleQueue", logging_setup)

    def test_large_fanout_tuning_is_exposed(self):
        root = Path(__file__).resolve().parents[1]
        env = (root / ".env.example").read_text(encoding="utf-8")
        optimize = (root / "scripts" / "optimize-vps.ps1").read_text(encoding="utf-8")
        for setting in (
            "QWEN_REQUEST_TIMEOUT_SECONDS=60",
            "QWEN_QUEUE_TIMEOUT_SECONDS=10",
            "QWEN_FANOUT_BATCH_SIZE=4",
            "QWEN_COOLDOWN_SECONDS=15",
        ):
            self.assertIn(setting, env)
        self.assertIn('"QWEN_FANOUT_BATCH_SIZE" = "4"', optimize)

    def test_room_fallback_prefers_installed_argos_before_m2m(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "translator.py").read_text(encoding="utf-8")
        section = text[text.index("        async def fallback_one", text.index("    async def translate_many")):]
        self.assertLess(section.index("await self.can_translate"), section.index("self.m2m100.supports"))

    def test_application_emoji_bridge_is_enabled_by_default(self):
        root = Path(__file__).resolve().parents[1]
        env = (root / ".env.example").read_text(encoding="utf-8")
        app = (root / "src" / "translator_bot" / "app.py").read_text(encoding="utf-8")
        self.assertIn("ENABLE_APPLICATION_EMOJI_BRIDGE=true", env)
        self.assertIn("ApplicationEmojiBridge", app)


if __name__ == "__main__":
    unittest.main()
