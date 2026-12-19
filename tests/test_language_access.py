from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock

import discord

from translator_bot.cogs.translation import TranslationCog
from translator_bot.room_access import access_choice, language_access_options, set_language_access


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
            fetch_roles=AsyncMock(return_value=[self.default, self.role, self.high]),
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
