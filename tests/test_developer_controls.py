import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator_bot.db import GuildSettings, LocalStore
from translator_bot.cogs.developer import ActionConfirm, update_control


class DeveloperControlStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "bot.sqlite3"
        self.store = LocalStore(self.path)
        self.store.initialize_sync()

    def tearDown(self):
        self.tmp.cleanup()

    def test_suspend_restore_and_audit_survive_restart(self):
        self.store.upsert_guild_sync(GuildSettings(123, True, "ko", True))
        self.store.set_developer_control_sync(123, "paused", 999, "moderation")
        restarted = LocalStore(self.path)
        restarted.initialize_sync()
        self.assertEqual(restarted.list_developer_controls_sync(), {123: "paused"})
        self.assertTrue(restarted.get_guild_sync(123).enabled)
        self.assertEqual(restarted.get_guild_sync(123).default_target, "ko")
        restarted.set_developer_control_sync(123, "active", 999)
        self.assertEqual(restarted.list_developer_controls_sync(), {})
        self.assertEqual([row["action"] for row in restarted.list_developer_audit_sync(123)], ["active", "paused"])

    def test_ban_is_independent_of_server_membership_and_can_be_lifted(self):
        self.store.set_developer_control_sync(567, "banned", 999)
        self.assertEqual(LocalStore(self.path).list_developer_controls_sync(), {567: "banned"})
        self.store.set_developer_control_sync(567, "active", 999)
        self.assertNotIn(567, LocalStore(self.path).list_developer_controls_sync())

    def test_invalid_access_state_cannot_be_persisted(self):
        with self.assertRaises(ValueError):
            self.store.set_developer_control_sync(123, "superuser", 999)
        self.assertEqual(self.store.list_developer_controls_sync(), {})

    def test_developer_actions_do_not_modify_room_or_usage_data(self):
        self.store.link_translation_channel_sync(123, 10, 20, "es", 999)
        self.store.record_usage_sync(123, 1, 50, 0)
        self.store.set_developer_control_sync(123, "banned", 999)
        self.store.record_developer_action_sync(123, 999, "leave")
        self.assertIsNotNone(self.store.get_translation_room_for_channel_sync(123, 10))
        self.assertEqual(self.store.get_usage_sync(123)["characters"], 50)
        self.assertEqual([r["action"] for r in self.store.list_developer_audit_sync(123)], ["leave", "banned"])

    def test_repeated_initialize_keeps_existing_database(self):
        self.store.set_developer_control_sync(123, "banned", 999)
        self.store.initialize_sync()
        self.assertEqual(self.store.list_developer_controls_sync(), {123: "banned"})
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM developer_audit").fetchone()[0], 1)


class DeveloperConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = SimpleNamespace(id=123, leave=AsyncMock())
        self.local = SimpleNamespace(set_developer_control_sync=Mock(), record_developer_action_sync=Mock())
        self.bot = SimpleNamespace(
            guild_controls={}, get_guild=lambda _: self.guild,
            developer_authorized=AsyncMock(return_value=True),
            store=SimpleNamespace(local=self.local),
        )
        self.panel = SimpleNamespace(bot=self.bot, owner_id=999)
        self.interaction = SimpleNamespace(
            user=SimpleNamespace(id=999),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock()),
            edit_original_response=AsyncMock(),
        )

    async def test_ban_confirmation_is_single_use(self):
        view = ActionConfirm(self.panel, "ban", 123)
        await view.confirm.callback(self.interaction)
        await view.confirm.callback(self.interaction)
        self.local.set_developer_control_sync.assert_called_once_with(123, "banned", 999, "")
        self.guild.leave.assert_awaited_once()
        self.assertEqual(self.bot.guild_controls, {123: "banned"})

    async def test_cancel_cannot_be_followed_by_mutation(self):
        view = ActionConfirm(self.panel, "leave", 123)
        await view.cancel.callback(self.interaction)
        await view.confirm.callback(self.interaction)
        self.local.record_developer_action_sync.assert_not_called()
        self.guild.leave.assert_not_awaited()

    async def test_confirmation_rechecks_authorization(self):
        view = ActionConfirm(self.panel, "ban", 123)
        self.bot.developer_authorized.return_value = False
        await view.confirm.callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()
        self.guild.leave.assert_not_awaited()

    async def test_stale_confirmation_does_not_override_status(self):
        view = ActionConfirm(self.panel, "ban", 123)
        self.bot.guild_controls[123] = "paused"
        await view.confirm.callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()
        self.guild.leave.assert_not_awaited()

    async def test_unban_waits_for_ban_leave_to_finish(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def leave():
            started.set()
            await release.wait()
        self.guild.leave.side_effect = leave
        view = ActionConfirm(self.panel, "ban", 123)
        ban = asyncio.create_task(view.confirm.callback(self.interaction))
        await asyncio.wait_for(started.wait(), 2)
        unban = asyncio.create_task(update_control(self.bot, 123, "active", 999, expected_status="banned"))
        try:
            await asyncio.sleep(0)
            self.assertFalse(unban.done())
            self.assertEqual(self.bot.guild_controls[123], "banned")
        finally:
            release.set()
            await asyncio.gather(ban, unban)
        self.assertEqual(self.bot.guild_controls, {})

    async def test_failed_discord_leave_keeps_ban_and_reports_failure(self):
        self.guild.leave.side_effect = discord.HTTPException(Mock(status=403, reason="Forbidden"), "denied")
        view = ActionConfirm(self.panel, "ban", 123)
        await view.confirm.callback(self.interaction)
        self.assertEqual(self.bot.guild_controls, {123: "banned"})
        self.assertIn("Service remains blocked", self.interaction.edit_original_response.await_args.kwargs["content"])


if __name__ == "__main__":
    unittest.main()
