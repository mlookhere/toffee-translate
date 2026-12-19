import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock

import discord

from translator_bot.cogs.translation import TranslationCog
from translator_bot.cogs.admin import AdminCog
from translator_bot.cogs.developer import update_control
from translator_bot.room_access import access_choice, guild_setup_lock, language_access_options, set_language_access


class LanguageAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.role = MagicMock(spec=discord.Role)
        self.role.id = 50
        self.role.managed = False
        self.role.permissions = discord.Permissions.none()
        self.default = MagicMock(spec=discord.Role)
        self.default.id = 100
        self.default.permissions = discord.Permissions(view_channel=True, read_message_history=True)
        self.high = MagicMock(spec=discord.Role)
        self.high.id = 60
        self.high.permissions = discord.Permissions(manage_roles=True)
        self.high.__gt__.return_value = True
        self.user = MagicMock(spec=discord.Member)
        self.user.id = 10
        self.user.bot = False
        self.user.pending = False
        self.user.is_timed_out.return_value = False
        self.user.roles = [self.default]
        self.user.add_roles = AsyncMock()
        self.user.remove_roles = AsyncMock()
        self.member = MagicMock(spec=discord.Member)
        self.member.id = 11
        self.member.roles = [self.high]
        self.channels = {}
        for channel_id in (1, 2, 3):
            channel = MagicMock(spec=discord.TextChannel)
            channel.id = channel_id
            channel.nsfw = False
            channel.overwrites = {}
            channel.permissions_for.return_value = discord.Permissions.all()
            self.channels[channel_id] = channel
        self.channels[2].overwrites = {
            self.default: discord.PermissionOverwrite(view_channel=False),
            self.role: discord.PermissionOverwrite(view_channel=True),
            self.member: discord.PermissionOverwrite(view_channel=True),
        }
        self.guild = SimpleNamespace(
            id=100, default_role=self.default, me=self.member,
            fetch_channels=AsyncMock(return_value=list(self.channels.values())),
            roles=[self.default, self.role, self.high],
            fetch_member=AsyncMock(side_effect=lambda member_id: self.user if member_id == 10 else self.member),
        )
        self.interaction = SimpleNamespace(
            guild=self.guild, guild_id=100, channel_id=1, user=self.user,
            permissions=discord.Permissions(view_channel=True, read_message_history=True),
            response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock(),
        )
        self.row = (2, "ko", 50)
        self.choice = access_choice(*self.row)
        self.bot = SimpleNamespace(guild_access_allowed=lambda _: True,
            fetch_guild=AsyncMock(return_value=self.guild),
            store=SimpleNamespace(list_room_language_roles=AsyncMock(return_value=[self.row])))

    async def change(self, enabled=True):
        return await set_language_access(self.bot, self.interaction, self.choice, enabled)

    def assert_no_mutation(self):
        self.user.add_roles.assert_not_awaited()
        self.user.remove_roles.assert_not_awaited()

    async def test_enable_only_selected_role(self):
        self.assertEqual(await self.change(), (2, "ko"))
        self.user.add_roles.assert_awaited_once_with(
            self.role, reason="ToffeeTranslate member language access", atomic=True)
        self.user.remove_roles.assert_not_awaited()

    async def test_disable_only_selected_role(self):
        self.user.roles = [self.default, self.role, self.high]
        await self.change(False)
        self.user.remove_roles.assert_awaited_once_with(
            self.role, reason="ToffeeTranslate member language access", atomic=True)
        self.user.add_roles.assert_not_awaited()

    async def test_idempotent(self):
        await self.change(False)
        self.user.roles.append(self.role)
        await self.change()
        self.assert_no_mutation()

    async def test_stale_or_forged_choice_rejected(self):
        self.choice = access_choice(2, "ko", 60)
        with self.assertRaises(ValueError):
            await self.change()
        self.assert_no_mutation()

    async def test_revocation_during_validation(self):
        self.bot.store.list_room_language_roles.side_effect = [[self.row], []]
        with self.assertRaises(ValueError):
            await self.change()
        self.assert_no_mutation()

    async def test_unrelated_overwrites_rejected(self):
        self.channels[3].overwrites = {self.role: discord.PermissionOverwrite(view_channel=True)}
        with self.assertRaises(ValueError):
            await self.change()
        self.assert_no_mutation()

    async def test_modified_role_or_hierarchy_rejected(self):
        self.role.permissions = discord.Permissions(manage_guild=True)
        with self.assertRaises(ValueError):
            await self.change()
        self.role.permissions = discord.Permissions.none()
        self.high.__gt__.return_value = False
        with self.assertRaises(ValueError):
            await self.change()
        self.assert_no_mutation()

    async def test_modified_channel_access_or_age_restriction_rejected(self):
        self.channels[2].overwrites[self.role] = discord.PermissionOverwrite(view_channel=True, manage_messages=True)
        with self.assertRaises(ValueError):
            await self.change()
        self.channels[2].overwrites[self.role] = discord.PermissionOverwrite(view_channel=True)
        self.channels[2].nsfw = True
        with self.assertRaises(ValueError):
            await self.change()
        self.assert_no_mutation()

    async def test_non_member_pending_or_no_primary_access_rejected(self):
        self.user.pending = True
        self.assertEqual(await language_access_options(self.bot, self.interaction), [])
        with self.assertRaises(ValueError):
            await self.change()
        self.user.pending = False
        self.interaction.permissions = discord.Permissions.none()
        with self.assertRaises(ValueError):
            await self.change()
        self.assert_no_mutation()

    async def test_fresh_guild_role_state_overrides_gateway_cache(self):
        cached_guild = self.guild
        # The gateway still reports a safe role, but the REST guild reports
        # that its privileges have changed.
        privileged_role = MagicMock(spec=discord.Role)
        privileged_role.id = self.role.id
        privileged_role.managed = False
        privileged_role.permissions = discord.Permissions(manage_guild=True)
        fresh_guild = SimpleNamespace(
            id=100, default_role=self.default,
            roles=[self.default, privileged_role, self.high],
            fetch_channels=AsyncMock(return_value=list(self.channels.values())),
            fetch_member=AsyncMock(),
        )
        self.bot.fetch_guild.return_value = fresh_guild
        with self.assertRaises(ValueError):
            await self.change()
        self.bot.fetch_guild.assert_awaited_once_with(100)
        cached_guild.fetch_channels.assert_not_awaited()
        self.assert_no_mutation()

    async def test_private_primary_rejected(self):
        self.channels[1].overwrites = {self.default: discord.PermissionOverwrite(view_channel=False)}
        with self.assertRaises(ValueError):
            await self.change()
        self.assert_no_mutation()

    async def test_command_registers_and_uses_private_response(self):
        command = TranslationCog.language_access
        self.assertEqual(command.name, "access")
        self.assertEqual(len(command.parameters), 2)
        cog = TranslationCog(self.bot)
        await command.callback(cog, self.interaction, self.choice, True)
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.assertIn("enabled", self.interaction.edit_original_response.await_args.kwargs["content"])

    async def test_admin_room_mutations_wait_for_inflight_member_role_change(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def add_role(*args, **kwargs):
            started.set()
            await release.wait()

        self.user.add_roles.side_effect = add_role
        self.user.guild_permissions = discord.Permissions(manage_guild=True)
        self.bot.store.remove_translation_room_channel = AsyncMock(return_value="removed")
        self.bot.store.delete_translation_room_for_channel = AsyncMock(return_value=True)
        self.bot.store.set_translation_room_channel_language = AsyncMock(return_value=True)
        self.bot.store.save_guild = AsyncMock()
        self.bot.store.revoke_room_language_role = AsyncMock(return_value=True)
        cog = AdminCog(self.bot)
        channel = self.channels[2]
        role_task = asyncio.create_task(self.change())
        await asyncio.wait_for(started.wait(), timeout=1)
        admin_tasks = [
            asyncio.create_task(command.callback(cog, self.interaction, *args))
            for command, args in (
                (AdminCog.mirror_remove, (channel,)),
                (AdminCog.mirror_delete_room, (channel,)),
                (AdminCog.mirror_language, (channel, "es")),
                (AdminCog.guildconfig_set, ("en", False)),
                (AdminCog.disable_role_access, (channel,)),
            )
        ]
        try:
            await asyncio.sleep(0)
            for method in (self.bot.store.remove_translation_room_channel,
                           self.bot.store.delete_translation_room_for_channel,
                           self.bot.store.set_translation_room_channel_language,
                           self.bot.store.save_guild,
                           self.bot.store.revoke_room_language_role):
                method.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(role_task, *admin_tasks)
        for method in (self.bot.store.remove_translation_room_channel,
                       self.bot.store.delete_translation_room_for_channel,
                       self.bot.store.set_translation_room_channel_language,
                       self.bot.store.save_guild,
                       self.bot.store.revoke_room_language_role):
            method.assert_awaited_once()

    async def test_developer_pause_waits_for_role_mutation_then_blocks_queued_admin(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def add_role(*args, **kwargs):
            started.set()
            await release.wait()

        self.user.add_roles.side_effect = add_role
        self.user.guild_permissions = discord.Permissions(manage_guild=True)
        self.bot.guild_controls = {}
        self.bot.guild_control_revisions = {}
        self.bot.guild_access_allowed = lambda guild_id: guild_id not in self.bot.guild_controls
        self.bot.store.local = SimpleNamespace(set_developer_control_sync=Mock())
        self.bot.store.remove_translation_room_channel = AsyncMock(return_value="removed")
        role_task = asyncio.create_task(self.change())
        await asyncio.wait_for(started.wait(), timeout=1)
        pause_task = asyncio.create_task(update_control(self.bot, 100, "paused", 99))
        await asyncio.sleep(0)
        admin_task = asyncio.create_task(AdminCog.mirror_remove.callback(
            AdminCog(self.bot), self.interaction, self.channels[2]))
        try:
            await asyncio.sleep(0)
            self.bot.store.local.set_developer_control_sync.assert_not_called()
            self.bot.store.remove_translation_room_channel.assert_not_awaited()
        finally:
            release.set()
            await asyncio.gather(role_task, pause_task, admin_task)
        self.assertEqual(self.bot.guild_controls, {100: "paused"})
        self.bot.store.local.set_developer_control_sync.assert_called_once_with(100, "paused", 99, "")
        self.bot.store.remove_translation_room_channel.assert_not_awaited()
        self.assertIn("unavailable", self.interaction.edit_original_response.await_args.kwargs["content"])
        with self.assertRaises(ValueError):
            await self.change()

    async def test_stale_pause_action_cannot_override_new_ban(self):
        self.bot.guild_controls = {100: "banned"}
        self.bot.store.local = SimpleNamespace(set_developer_control_sync=Mock())
        self.assertFalse(await update_control(self.bot, 100, "paused", 99, expected_status="active"))
        self.bot.store.local.set_developer_control_sync.assert_not_called()
        self.assertEqual(self.bot.guild_controls[100], "banned")


class GuildSetupLockTests(unittest.TestCase):
    def test_retained_contended_lock_is_not_reused_on_new_event_loop(self):
        async def contend():
            lock = guild_setup_lock(100)
            self.assertIs(lock, guild_setup_lock(100))
            self.assertIsNot(lock, guild_setup_lock(101))
            async with lock:
                waiter = asyncio.create_task(lock.acquire())
                await asyncio.sleep(0)
                self.assertFalse(waiter.done())
            await waiter
            lock.release()
            return lock

        first = asyncio.run(contend())
        second = asyncio.run(contend())
        self.assertIsNot(first, second)
