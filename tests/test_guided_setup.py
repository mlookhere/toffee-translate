from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from translator_bot.cogs.admin import AdminCog, GuidedSetupView, _creation_plan, _fresh_setup_access, _setup_destinations, _setup_preview
from translator_bot.db import TranslationRoom, TranslationRoomChannel


class GuidedSetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = SimpleNamespace(
            guild_access_allowed=lambda _: True,
            store=SimpleNamespace(list_translation_rooms=AsyncMock(return_value=[]),
                                  link_translation_channels=AsyncMock(), room_access_revision=AsyncMock(return_value=0)),
            bridge_webhooks=SimpleNamespace(ensure_with_retry=AsyncMock()),
        )
        self.user = MagicMock(spec=discord.Member)
        self.user.id = 10
        self.user.guild_permissions = discord.Permissions(manage_guild=True)
        self.member = object()
        self.channels = {}
        for channel_id in (1, 2, 3):
            channel = MagicMock(spec=discord.TextChannel)
            channel.id = channel_id
            channel.permissions_for.return_value = discord.Permissions.all()
            self.channels[channel_id] = channel
        guild = SimpleNamespace(id=100, me=self.member, get_channel=self.channels.get,
                                fetch_channels=AsyncMock(side_effect=lambda: list(self.channels.values())))
        self.bot.user = SimpleNamespace(id=11)
        self.bot.fetch_guild = AsyncMock(return_value=guild)
        guild.fetch_member = AsyncMock(side_effect=lambda member_id: self.user if member_id == 10 else guild.me)
        guild.roles = []
        self.interaction = SimpleNamespace(
            guild=guild, guild_id=100, user=self.user,
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock()),
            edit_original_response=AsyncMock(),
        )

    async def preview(self):
        access = await _fresh_setup_access(self.bot, self.interaction)
        return await _setup_preview(self.bot, access, 1, "en", [(2, "ko")], resolved=self.channels)

    async def view(self):
        snapshot, _, _ = await self.preview()
        return GuidedSetupView(self.bot, self.interaction, 1, "en", [(2, "ko")], snapshot)

    def test_setup_command_registers_with_real_sdk(self):
        command = AdminCog.guided_setup
        self.assertEqual(command.name, "setup")
        self.assertTrue(command.guild_only)
        self.assertTrue(command.default_permissions.manage_guild)
        self.assertEqual(len(command.parameters), 11)

    def test_pairs_require_both_fields_and_distinct_channels(self):
        for pairs in ([(self.channels[2], None)], [(None, "ko")],
                      [(self.channels[1], "en")], [(self.channels[2], "ko"), (self.channels[2], "es")]):
            with self.subTest(pairs=pairs), self.assertRaises(ValueError):
                _setup_destinations(1, pairs)
        self.assertEqual(_setup_destinations(1, [(self.channels[2], "ko"), (None, None)]), [(2, "ko")])

    async def test_preview_is_read_only_and_preserves_existing_members(self):
        self.bot.store.list_translation_rooms.return_value = [
            (TranslationRoom(5, 100, 1), [TranslationRoomChannel(5, 100, 1, "en", True),
                                         TranslationRoomChannel(5, 100, 3, "es")])
        ]
        _, preview, _ = await self.preview()
        self.assertIn("<#3>", preview)
        self.bot.store.link_translation_channels.assert_not_awaited()
        self.bot.bridge_webhooks.ensure_with_retry.assert_not_awaited()

    async def test_conflicting_room_rejected(self):
        self.bot.store.list_translation_rooms.return_value = [
            (TranslationRoom(9, 100, 2), [TranslationRoomChannel(9, 100, 2, "ko", True)])
        ]
        with self.assertRaisesRegex(ValueError, "another translation room"):
            await self.preview()

    async def test_missing_bot_permission_rejected(self):
        self.channels[2].permissions_for.side_effect = lambda member: (
            discord.Permissions(view_channel=True) if member is self.member else discord.Permissions.all()
        )
        with self.assertRaisesRegex(ValueError, "Manage Webhooks"):
            await self.preview()

    async def test_hidden_channel_rejected(self):
        self.channels[2].permissions_for.side_effect = lambda member: (
            discord.Permissions.none() if member is self.user else discord.Permissions.all()
        )
        with self.assertRaisesRegex(ValueError, "view every channel"):
            await self.preview()

    async def test_confirm_applies_once(self):
        view = await self.view()
        await view.confirm.callback(self.interaction)
        await view.confirm.callback(self.interaction)
        self.bot.store.link_translation_channels.assert_awaited_once_with(
            100, 1, [(2, "ko")], 10, "en", expected_snapshot=view.snapshot,
        )
        self.assertEqual(self.bot.bridge_webhooks.ensure_with_retry.await_count, 2)

    async def test_confirmation_rejects_forged_requester_before_rest(self):
        view = await self.view()
        self.bot.fetch_guild.reset_mock()
        self.user.id = 20
        await view.confirm.callback(self.interaction)
        self.bot.fetch_guild.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_fresh_revoked_admin_rejected_before_webhooks(self):
        view = await self.view()
        self.interaction.guild.fetch_member.side_effect = lambda member_id: (
            SimpleNamespace(guild_permissions=discord.Permissions.none()) if member_id == 10 else self.member)
        await view.confirm.callback(self.interaction)
        self.bot.bridge_webhooks.ensure_with_retry.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_fresh_admin_revoked_during_webhook_preparation(self):
        view = await self.view()
        async def revoke(channel):
            self.interaction.guild.fetch_member.side_effect = lambda member_id: (
                SimpleNamespace(guild_permissions=discord.Permissions.none()) if member_id == 10 else self.member)
        self.bot.bridge_webhooks.ensure_with_retry.side_effect = revoke
        await view.confirm.callback(self.interaction)
        self.assertEqual(self.bot.bridge_webhooks.ensure_with_retry.await_count, 2)
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_fresh_bot_permission_loss_rejected(self):
        view = await self.view()
        fresh_member = object()
        self.interaction.guild.fetch_member.side_effect = lambda member_id: self.user if member_id == 10 else fresh_member
        self.channels[2].permissions_for.side_effect = lambda member: (
            discord.Permissions.none() if member is fresh_member else discord.Permissions.all())
        await view.confirm.callback(self.interaction)
        self.bot.bridge_webhooks.ensure_with_retry.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_changed_permissions_after_preview_block_commit(self):
        view = await self.view()
        self.channels[2].permissions_for.return_value = discord.Permissions.none()
        await view.confirm.callback(self.interaction)
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_rest_channel_missing_despite_cached_channel_blocks_confirmation(self):
        view = await self.view()
        self.interaction.guild.fetch_channels.return_value = [self.channels[1]]
        self.interaction.guild.fetch_channels.side_effect = None
        await view.confirm.callback(self.interaction)
        self.bot.bridge_webhooks.ensure_with_retry.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_rest_channel_removed_during_webhook_preparation_blocks_commit(self):
        view = await self.view()
        self.interaction.guild.fetch_channels.side_effect = [
            list(self.channels.values()), [self.channels[1]],
        ]
        await view.confirm.callback(self.interaction)
        self.assertEqual(self.bot.bridge_webhooks.ensure_with_retry.await_count, 2)
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_changed_room_after_preview_blocks_commit(self):
        view = await self.view()
        self.bot.store.list_translation_rooms.return_value = [
            (TranslationRoom(5, 100, 1), [TranslationRoomChannel(5, 100, 1, "en", True),
                                         TranslationRoomChannel(5, 100, 3, "es")])
        ]
        await view.confirm.callback(self.interaction)
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_webhook_failure_does_not_link_partial_room(self):
        view = await self.view()
        self.bot.bridge_webhooks.ensure_with_retry.side_effect = [None, RuntimeError("failure")]
        with patch("translator_bot.cogs.admin.log"):
            await view.confirm.callback(self.interaction)
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_wrong_requester_and_cancel(self):
        view = await self.view()
        self.user.id = 20
        self.assertFalse(await view.interaction_check(self.interaction))
        self.user.id = 10
        self.assertTrue(await view.interaction_check(self.interaction))
        await view.cancel.callback(self.interaction)
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_disabled_members_are_not_silently_enabled_by_preview(self):
        self.bot.store.list_translation_rooms.return_value = [
            (TranslationRoom(5, 100, 1), [TranslationRoomChannel(5, 100, 1, "en", True),
                                         TranslationRoomChannel(5, 100, 3, "es", enabled=False)])
        ]
        snapshot, preview, _ = await self.preview()
        self.assertNotIn("<#3>", preview)
        self.assertIn((3, "es", False, False), snapshot[3])

    async def test_transaction_rejection_is_reported(self):
        view = await self.view()
        self.bot.store.link_translation_channels.side_effect = ValueError("The room changed after preview. Run /setup again.")
        await view.confirm.callback(self.interaction)
        self.assertIn("changed after preview", self.interaction.edit_original_response.await_args.kwargs["content"])

    def enable_creation(self):
        guild = self.interaction.guild
        self.member = SimpleNamespace(guild_permissions=discord.Permissions.all())
        guild.me = self.member
        self.user.guild_permissions = discord.Permissions(manage_guild=True, manage_channels=True)
        for channel in self.channels.values():
            channel.name = f"channel-{channel.id}"
            channel.category_id = None
            channel.overwrites = {}
            channel.nsfw = False
        guild.fetch_channels = AsyncMock(side_effect=lambda: list(self.channels.values()))

        async def create(name, **kwargs):
            channel = MagicMock(spec=discord.TextChannel)
            channel.id = 4
            channel.name = name
            channel.category_id = None
            channel.overwrites = kwargs.get("overwrites", {})
            channel.nsfw = kwargs["nsfw"]
            channel.permissions_for.return_value = discord.Permissions.all()
            self.channels[4] = channel
            return channel

        guild.create_text_channel = AsyncMock(side_effect=create)
        return guild

    async def creation_view(self):
        access = await _fresh_setup_access(self.bot, self.interaction)
        snapshot, _, _ = await _setup_preview(self.bot, access, 1, "en", [], resolved=self.channels)
        plan = _creation_plan(access, 1, "ko", snapshot, self.channels)
        return GuidedSetupView(self.bot, self.interaction, 1, "en", [], snapshot, creation=plan)

    async def test_creation_only_after_confirmation_and_uses_atomic_link(self):
        guild = self.enable_creation()
        view = await self.creation_view()
        guild.create_text_channel.assert_not_awaited()
        await view.confirm.callback(self.interaction)
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_awaited_once_with(
            "toffee-ko-1", category=None, nsfw=False, reason="ToffeeTranslate guided setup confirmed",
        )
        self.bot.store.link_translation_channels.assert_awaited_once_with(
            100, 1, [(4, "ko")], 10, "en", expected_snapshot=view.snapshot,
        )

    async def test_creation_cancel_does_not_create(self):
        guild = self.enable_creation()
        view = await self.creation_view()
        await view.cancel.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_creation_permission_removed_after_preview(self):
        guild = self.enable_creation()
        view = await self.creation_view()
        self.user.guild_permissions = discord.Permissions(manage_guild=True)
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_creation_rejects_custom_primary_overwrites(self):
        self.enable_creation()
        self.channels[1].overwrites = {SimpleNamespaceRole(): discord.PermissionOverwrite(view_channel=False)}
        with self.assertRaisesRegex(ValueError, "category-synced"):
            await self.creation_view()

    async def test_creation_name_collision_never_adopts_unlinked_channel(self):
        guild = self.enable_creation()
        view = await self.creation_view()
        self.channels[2].name = view.creation.name
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_creation_reuses_already_linked_channel(self):
        guild = self.enable_creation()
        self.channels[2].name = "toffee-ko-1"
        self.bot.store.list_translation_rooms.return_value = [
            (TranslationRoom(5, 100, 1), [TranslationRoomChannel(5, 100, 1, "en", True),
                                         TranslationRoomChannel(5, 100, 2, "ko")])
        ]
        view = await self.creation_view()
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_awaited_once_with(
            100, 1, [(2, "ko")], 10, "en", expected_snapshot=view.snapshot,
        )

    async def test_creation_partial_failure_preserves_channel_but_no_room_link(self):
        guild = self.enable_creation()
        view = await self.creation_view()
        self.bot.bridge_webhooks.ensure_with_retry.side_effect = RuntimeError("failed")
        with patch("translator_bot.cogs.admin.log"):
            await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_awaited_once()
        self.bot.store.link_translation_channels.assert_not_awaited()
        self.channels[4].delete.assert_not_called()
        self.assertIn("new channel may remain", self.interaction.edit_original_response.await_args.kwargs["content"])

    def enable_role_creation(self):
        guild = self.enable_creation()
        guild.owner_id = 99
        default = MagicMock(spec=discord.Role)
        default.id = guild.id
        default.permissions = discord.Permissions(view_channel=True)
        guild.default_role = default
        role = MagicMock(spec=discord.Role)
        role.id = 50
        role.managed = False
        role.permissions = discord.Permissions.none()
        self.user.guild_permissions = discord.Permissions(manage_guild=True, manage_channels=True, manage_roles=True)
        self.user.roles = [role]
        self.user.top_role = MagicMock()
        self.user.top_role.__gt__.return_value = True
        member = MagicMock(spec=discord.Member)
        member.id = 11
        member.guild_permissions = discord.Permissions.all()
        member.top_role = MagicMock()
        member.top_role.__gt__.return_value = True
        guild.me = member
        guild.roles = [default, role]
        return guild, role

    async def role_creation_view(self, role):
        access = await _fresh_setup_access(self.bot, self.interaction)
        snapshot, _, _ = await _setup_preview(self.bot, access, 1, "en", [], resolved=self.channels)
        plan = _creation_plan(access, 1, "ko", snapshot, self.channels, role=role)
        return GuidedSetupView(self.bot, self.interaction, 1, "en", [], snapshot, creation=plan)

    async def test_role_creation_uses_only_explicit_visibility_overwrites(self):
        guild, role = self.enable_role_creation()
        view = await self.role_creation_view(role)
        guild.create_text_channel.assert_not_awaited()
        await view.confirm.callback(self.interaction)
        overwrites = guild.create_text_channel.await_args.kwargs["overwrites"]
        self.assertEqual(overwrites, {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            role: discord.PermissionOverwrite(view_channel=True),
            guild.me: discord.PermissionOverwrite(view_channel=True),
        })
        self.bot.store.link_translation_channels.assert_awaited_once()
        self.channels[1].set_permissions.assert_not_called()
        self.user.add_roles.assert_not_called()

    async def test_role_creation_rejects_privileged_or_managed_role(self):
        _, role = self.enable_role_creation()
        role.permissions = discord.Permissions(administrator=True)
        with self.assertRaisesRegex(ValueError, "language-only"):
            await self.role_creation_view(role)
        role.permissions = discord.Permissions.none()
        role.managed = True
        with self.assertRaisesRegex(ValueError, "language-only"):
            await self.role_creation_view(role)

    async def test_role_creation_rejects_missing_permission_and_hierarchy(self):
        guild, role = self.enable_role_creation()
        guild.me.guild_permissions = discord.Permissions(manage_channels=True)
        with self.assertRaisesRegex(ValueError, "Manage Roles"):
            await self.role_creation_view(role)
        guild.me.guild_permissions = discord.Permissions.all()
        guild.me.top_role.__gt__.return_value = False
        with self.assertRaisesRegex(ValueError, "highest roles"):
            await self.role_creation_view(role)

    async def test_role_creation_rejects_private_primary(self):
        guild, role = self.enable_role_creation()
        guild.default_role.permissions = discord.Permissions.none()
        with self.assertRaisesRegex(ValueError, "public primary"):
            await self.role_creation_view(role)

    async def test_role_deleted_or_changed_before_confirmation(self):
        guild, role = self.enable_role_creation()
        view = await self.role_creation_view(role)
        guild.roles = []
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_role_creation_rejects_requester_without_role(self):
        _, role = self.enable_role_creation()
        self.user.roles = []
        with self.assertRaisesRegex(ValueError, "already hold"):
            await self.role_creation_view(role)

    async def test_role_change_during_webhook_preparation_blocks_link(self):
        guild, role = self.enable_role_creation()
        view = await self.role_creation_view(role)
        async def change_role(channel):
            role.permissions = discord.Permissions(manage_guild=True)
        self.bot.bridge_webhooks.ensure_with_retry.side_effect = change_role
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_awaited_once()
        self.bot.store.link_translation_channels.assert_not_awaited()
 

    async def test_self_service_requires_explicit_scope_and_persists_with_link(self):
        guild, role = self.enable_role_creation()
        view = await self.role_creation_view(role)
        view.self_service = True
        view.access_revision = 0
        await view.confirm.callback(self.interaction)
        self.bot.store.link_translation_channels.assert_awaited_once_with(
            100, 1, [(4, "ko")], 10, "en", expected_snapshot=view.snapshot, self_service_role=(4, 50), expected_access_revision=0,
        )
        guild.create_text_channel.assert_awaited_once()

    async def test_reused_self_service_channel_not_confused_with_last_destination(self):
        guild, role = self.enable_role_creation()
        channel = self.channels[2]
        channel.name = "toffee-ko-1"
        channel.overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            role: discord.PermissionOverwrite(view_channel=True),
            guild.me: discord.PermissionOverwrite(view_channel=True),
        }
        self.bot.store.list_translation_rooms.return_value = [
            (TranslationRoom(5, 100, 1), [TranslationRoomChannel(5, 100, 1, "en", True),
                                         TranslationRoomChannel(5, 100, 2, "ko")])
        ]
        view = await self.role_creation_view(role)
        view.destinations = [(2, "ko"), (3, "es")]
        view.self_service = True
        view.access_revision = 0
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_awaited_once_with(
            100, 1, [(2, "ko"), (3, "es")], 10, "en", expected_snapshot=view.snapshot,
            self_service_role=(2, 50), expected_access_revision=0,
        )

    async def test_self_service_role_used_elsewhere_blocks_creation(self):
        guild, role = self.enable_role_creation()
        view = await self.role_creation_view(role)
        view.self_service = True
        view.access_revision = 0
        self.channels[3].overwrites = {role: discord.PermissionOverwrite(view_channel=True)}
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_self_service_nsfw_blocked(self):
        guild, role = self.enable_role_creation()
        self.channels[1].nsfw = True
        view = await self.role_creation_view(role)
        view.self_service = True
        view.access_revision = 0
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()

    async def test_revoked_preview_cannot_create_or_restore_access(self):
        guild, role = self.enable_role_creation()
        view = await self.role_creation_view(role)
        view.self_service = True
        view.access_revision = 0
        self.bot.store.room_access_revision.return_value = 1
        await view.confirm.callback(self.interaction)
        guild.create_text_channel.assert_not_awaited()
        self.bot.store.link_translation_channels.assert_not_awaited()
        self.assertIn("Language access changed", self.interaction.edit_original_response.await_args.kwargs["content"])


class SimpleNamespaceRole:
    id = 500
