import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from translator_bot.db import GuildSettings, LocalStore
from translator_bot.cogs.developer import ActionConfirm, DeveloperCog, DeveloperPanel, enforce_banned_guild, update_control
from translator_bot.room_access import guild_setup_lock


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
            guild_controls={}, guild_control_revisions={}, get_guild=lambda _: self.guild,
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
        self.local.record_developer_action_sync.assert_called_once_with(123, 999, "ban_leave_confirmed")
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

    async def test_confirmation_rejects_status_changed_away_and_back(self):
        view = ActionConfirm(self.panel, "ban", 123)
        await update_control(self.bot, 123, "paused", 999)
        await update_control(self.bot, 123, "active", 999)
        self.local.set_developer_control_sync.reset_mock()
        await view.confirm.callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()
        self.guild.leave.assert_not_awaited()

    async def test_cancelled_write_keeps_lock_until_cache_is_published(self):
        started, release = threading.Event(), threading.Event()
        def write(*args):
            started.set()
            if not release.wait(5):
                raise TimeoutError("test did not release writer")
        self.local.set_developer_control_sync.side_effect = write
        task = asyncio.create_task(update_control(self.bot, 123, "banned", 999))
        queued = None
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            queued = asyncio.create_task(update_control(self.bot, 123, "active", 999, expected_status="banned"))
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            self.assertFalse(queued.done())
            self.local.set_developer_control_sync.assert_called_once()
        finally:
            release.set()
            results = await asyncio.gather(task, *([queued] if queued is not None else []), return_exceptions=True)
        self.assertIsInstance(results[0], asyncio.CancelledError)
        self.assertTrue(results[1])
        self.assertEqual(self.bot.guild_controls, {})
        self.assertEqual(self.bot.guild_control_revisions[123], 2)

    async def test_failed_persistence_does_not_publish_or_advance_revision(self):
        self.local.set_developer_control_sync.side_effect = sqlite3.OperationalError("disk full")
        with self.assertRaises(sqlite3.OperationalError):
            await update_control(self.bot, 123, "banned", 999)
        self.assertEqual(self.bot.guild_controls, {})
        self.assertEqual(self.bot.guild_control_revisions, {})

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
        self.local.record_developer_action_sync.assert_called_once_with(123, 999, "ban_leave_unconfirmed")

    async def test_other_developer_cannot_confirm_original_owners_action(self):
        view = ActionConfirm(self.panel, "ban", 123)
        self.interaction.user.id = 888
        await view.confirm.callback(self.interaction)
        self.guild.leave.assert_not_awaited()
        self.local.set_developer_control_sync.assert_not_called()

    async def test_leave_audit_records_attempt_and_result(self):
        view = ActionConfirm(self.panel, "leave", 123)
        await view.confirm.callback(self.interaction)
        self.assertEqual([call.args for call in self.local.record_developer_action_sync.call_args_list],
                         [(123, 999, "leave"), (123, 999, "leave_confirmed")])

    async def test_audit_failure_does_not_misreport_successful_removal(self):
        self.local.record_developer_action_sync.side_effect = [None, sqlite3.OperationalError("disk full")]
        view = ActionConfirm(self.panel, "leave", 123)
        await view.confirm.callback(self.interaction)
        self.guild.leave.assert_awaited_once()
        result = self.interaction.edit_original_response.await_args.kwargs["content"]
        self.assertIn("Left server", result)
        self.assertIn("Audit outcome could not be saved", result)


class DeveloperPanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guilds = {i: SimpleNamespace(id=i, name=f"Server {i}", member_count=5, owner_id=1)
                       for i in (123, 456)}
        self.local = SimpleNamespace(set_developer_control_sync=Mock(), list_developer_audit_sync=Mock(return_value=[]))
        self.bot = SimpleNamespace(guilds=list(self.guilds.values()), guild_controls={}, guild_control_revisions={},
            get_guild=self.guilds.get, developer_authorized=AsyncMock(return_value=True),
            store=SimpleNamespace(local=self.local, list_translation_rooms=AsyncMock(return_value=[]),
                get_usage=AsyncMock(return_value=dict(translations=0, characters=0, errors=0))))
        self.interaction = SimpleNamespace(user=SimpleNamespace(id=999),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock()),
            edit_original_response=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()))
        self.panel = DeveloperPanel(self.bot, 999, 123)

    def button(self, label):
        return next(item for item in self.panel.children if getattr(item, "label", None) == label)

    async def test_stale_button_cannot_mutate_new_selection(self):
        old = self.button("Pause / Resume")
        self.panel.selected = 456
        self.panel._render_controls()
        await old.callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()

    async def test_stale_status_cannot_toggle_new_state(self):
        old = self.button("Pause / Resume")
        self.bot.guild_controls[123] = "paused"
        await old.callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()

    async def test_button_rejects_status_changed_away_and_back(self):
        old = self.button("Pause / Resume")
        await update_control(self.bot, 123, "paused", 999)
        await update_control(self.bot, 123, "active", 999)
        self.local.set_developer_control_sync.reset_mock()
        await old.callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()

    async def test_queued_action_checks_revision_after_defer(self):
        async def defer():
            await update_control(self.bot, 123, "paused", 999)
            await update_control(self.bot, 123, "active", 999)
        self.interaction.response.defer.side_effect = defer
        await self.button("Pause / Resume").callback(self.interaction)
        self.assertEqual(self.bot.guild_controls, {})
        self.assertEqual(self.local.set_developer_control_sync.call_count, 2)

    async def test_concurrent_button_is_rejected_while_panel_busy(self):
        self.panel.busy = True
        await self.button("Ban / Unban").callback(self.interaction)
        self.interaction.response.edit_message.assert_not_awaited()

    async def test_authorization_rechecked_inside_lock(self):
        self.bot.developer_authorized.side_effect = [True, False, False]
        await self.button("Pause / Resume").callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()
        self.assertIn("Developer access required", self.interaction.edit_original_response.await_args.kwargs["content"])

    async def test_confirmation_retires_previous_panel(self):
        old = self.button("Pause / Resume")
        await self.button("Ban / Unban").callback(self.interaction)
        self.assertTrue(self.panel.retired)
        self.assertIsInstance(self.interaction.response.edit_message.await_args.kwargs["view"], ActionConfirm)
        await old.callback(self.interaction)
        self.local.set_developer_control_sync.assert_not_called()
        self.assertIn("panel changed", self.interaction.response.send_message.await_args.args[0])

    async def test_invalid_signed_sqlite_id_rejected(self):
        cog = DeveloperCog(self.bot)
        await cog.developer.callback(cog, self.interaction, str(2**63))
        self.bot.store.get_usage.assert_not_awaited()
        self.assertIn("valid numeric", self.interaction.response.send_message.await_args.args[0])


class DeveloperEnforcementTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guilds = {guild_id: SimpleNamespace(id=guild_id, leave=AsyncMock(), unavailable=False)
                       for guild_id in (123, 456, 789)}
        self.bot = SimpleNamespace(
            guild_controls={123: "banned", 456: "paused", 999: "banned"},
            get_guild=self.guilds.get, is_ready=lambda: True,
            store=SimpleNamespace(local=SimpleNamespace(set_developer_control_sync=Mock())),
        )
        self.cog = DeveloperCog(self.bot)

    async def test_ready_enforces_only_installed_bans(self):
        await self.cog.on_ready()
        self.guilds[123].leave.assert_awaited_once()
        self.guilds[456].leave.assert_not_awaited()
        self.guilds[789].leave.assert_not_awaited()

    async def test_resume_retries_banned_membership(self):
        await self.cog.on_resumed()
        self.guilds[123].leave.assert_awaited_once()

    async def test_join_enforces_ban_but_not_pause(self):
        for guild in self.guilds.values():
            await self.cog.on_guild_join(guild)
        self.guilds[123].leave.assert_awaited_once()
        self.guilds[456].leave.assert_not_awaited()
        self.guilds[789].leave.assert_not_awaited()

    async def test_periodic_retry_after_http_failure(self):
        self.guilds[123].leave.side_effect = [
            discord.HTTPException(Mock(status=503, reason="Unavailable"), "temporary"), None,
        ]
        await self.cog.on_ready()
        await self.cog.retry_banned_guilds()
        self.assertEqual(self.guilds[123].leave.await_count, 2)
        self.assertEqual(self.bot.guild_controls[123], "banned")

    async def test_queued_enforcement_rechecks_status_after_unban(self):
        async with guild_setup_lock(123):
            pending = asyncio.create_task(enforce_banned_guild(self.bot, 123))
            await asyncio.sleep(0)
            self.bot.guild_controls.pop(123)
        await pending
        self.guilds[123].leave.assert_not_awaited()

    async def test_periodic_worker_skips_offline_and_unavailable_guilds(self):
        self.bot.is_ready = lambda: False
        await self.cog.retry_banned_guilds()
        self.bot.is_ready = lambda: True
        self.guilds[123].unavailable = True
        await self.cog.retry_banned_guilds()
        self.guilds[123].leave.assert_not_awaited()

    async def test_periodic_worker_continues_after_timeout(self):
        self.guilds[123].leave.side_effect = TimeoutError
        self.bot.guild_controls[789] = "banned"
        await self.cog.retry_banned_guilds()
        self.guilds[789].leave.assert_awaited_once()
        self.assertEqual(self.bot.guild_controls[123], "banned")


if __name__ == "__main__":
    unittest.main()
