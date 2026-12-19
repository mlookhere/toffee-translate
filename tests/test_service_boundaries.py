import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from translator_bot.cogs.translation import TranslationCog
from translator_bot.cogs.admin import AdminCog, MirrorDestinationView, MirrorLanguagePickerView, _configure_room_link
from translator_bot.errors import TranslationError


class ServiceBoundaryFixture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.allowed = True
        self.guild = SimpleNamespace(id=1)
        self.user = MagicMock(spec=discord.Member)
        self.user.id = 99
        self.user.guild_permissions = discord.Permissions(manage_guild=True)
        self.interaction = SimpleNamespace(
            guild=self.guild, guild_id=1, channel_id=10, user=self.user, locale=discord.Locale.american_english,
            permissions=discord.Permissions(view_channel=True, read_message_history=True),
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock(), is_done=lambda: False),
            followup=SimpleNamespace(send=AsyncMock()), edit_original_response=AsyncMock(),
        )
        self.message = SimpleNamespace(
            guild=self.guild, channel=SimpleNamespace(id=10), content="Hello there", embeds=[],
            author=SimpleNamespace(name="user", display_name="user"), attachments=[], stickers=[],
        )
        self.result = SimpleNamespace(translated="Hola", source="en", target="es", detected=False,
                                      cache_hit=False, engine="test")
        self.bot = SimpleNamespace(
            guild_access_allowed=lambda _: self.allowed,
            settings=SimpleNamespace(max_translation_chars=2000),
            engine=SimpleNamespace(translate=AsyncMock(return_value=self.result)),
            app_emojis=SimpleNamespace(prewarm=AsyncMock(), rewrite=AsyncMock(side_effect=lambda text: text)),
            store=SimpleNamespace(
                get_user=AsyncMock(return_value=SimpleNamespace(preferred_language="es")),
                get_guild=AsyncMock(return_value=SimpleNamespace(default_target="en")),
                record_usage=AsyncMock(), save_channel_rule=AsyncMock(), delete_channel_rule=AsyncMock(),
            ),
        )
        self.cog = TranslationCog(self.bot)


class ServiceBoundaryTests(ServiceBoundaryFixture):
    async def test_context_rejects_foreign_guild_before_translation(self):
        self.message.guild = SimpleNamespace(id=2)
        await self.cog.translate_message_context(self.interaction, self.message)
        self.bot.engine.translate.assert_not_awaited()

    async def test_context_suspension_during_translation_suppresses_result(self):
        async def translate(*args):
            self.allowed = False
            return self.result
        self.bot.engine.translate.side_effect = translate
        await self.cog.translate_message_context(self.interaction, self.message)
        self.bot.engine.translate.assert_awaited_once()
        self.assertIn("unavailable", self.interaction.followup.send.await_args.args[0])
        self.bot.store.record_usage.assert_not_awaited()

    async def test_manual_failure_does_not_expose_provider_exception(self):
        self.bot.engine.translate.side_effect = TranslationError("secret-provider-detail")
        await self.cog.translate_command.callback(self.cog, self.interaction, "Hello", "es")
        self.assertNotIn("secret-provider-detail", self.interaction.followup.send.await_args.args[0])

    async def test_legacy_rule_mutations_recheck_service_after_defer(self):
        async def defer(**kwargs):
            self.allowed = False
        self.interaction.response.defer.side_effect = defer
        channel = SimpleNamespace(id=10, mention="<#10>")
        admin = AdminCog(self.bot)
        await admin.autotranslate_add.callback(admin, self.interaction, channel, "es")
        await admin.autotranslate_remove.callback(admin, self.interaction, channel)
        self.bot.store.save_channel_rule.assert_not_awaited()
        self.bot.store.delete_channel_rule.assert_not_awaited()
        self.assertIn("unavailable", self.interaction.edit_original_response.await_args.kwargs["content"])

    async def test_queued_admin_write_rechecks_revoked_manage_server(self):
        self.bot.fetch_guild = AsyncMock(return_value=self.guild)
        self.guild.fetch_member = AsyncMock(return_value=SimpleNamespace(guild_permissions=discord.Permissions.none()))
        self.bot.store.save_guild = AsyncMock()
        admin = AdminCog(self.bot)
        await admin.guildconfig_set.callback(admin, self.interaction, "en", False)
        self.bot.store.save_guild.assert_not_awaited()
        self.assertIn("Manage Server", self.interaction.edit_original_response.await_args.kwargs["content"])

    async def test_hidden_channel_cannot_be_mutated(self):
        self.bot.fetch_guild = AsyncMock(return_value=self.guild)
        self.guild.fetch_member = AsyncMock(return_value=self.user)
        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 10
        channel.permissions_for.return_value = discord.Permissions.none()
        self.guild.fetch_channels = AsyncMock(return_value=[channel])
        self.bot.store.remove_translation_room_channel = AsyncMock()
        admin = AdminCog(self.bot)
        await admin.mirror_remove.callback(admin, self.interaction, channel)
        self.bot.store.remove_translation_room_channel.assert_not_awaited()
        self.assertIn("view the selected channel", self.interaction.edit_original_response.await_args.kwargs["content"])

    async def test_customer_cannot_access_global_operator_diagnostics(self):
        self.bot.developer_authorized = AsyncMock(return_value=False)
        admin = AdminCog(self.bot)
        for command in (admin.health, admin.performance, admin.models_list, admin.models_install):
            with self.subTest(command=command.name):
                await command.callback(admin, self.interaction, * (("en", "es") if command.name == "install" else ()))
        self.assertEqual(self.interaction.response.send_message.await_count, 4)
        self.interaction.response.defer.assert_not_awaited()
        self.assertIn("Developer access required", self.interaction.response.send_message.await_args.args[0])

    async def test_suspended_legacy_pickers_reject_interaction(self):
        self.allowed = False
        args = dict(requester_id=99, guild_id=1, source_channel_id=10)
        for view in (MirrorLanguagePickerView(self.bot, **args),
                     MirrorDestinationView(self.bot, **args, target_language="es")):
            self.assertFalse(await view.interaction_check(self.interaction))


class LegacyRoomAuthorizationTests(ServiceBoundaryFixture):
    # Keep the shared interaction fixtures but exercise the real link helper.
    def setUp(self):
        super().setUp()
        self.bot.user = SimpleNamespace(id=42)
        self.bot_member = SimpleNamespace(id=42)
        self.channels = {}
        for channel_id in (10, 20):
            channel = MagicMock(spec=discord.TextChannel)
            channel.id = channel_id
            channel.permissions_for.return_value = discord.Permissions.all()
            self.channels[channel_id] = channel
        self.guild.fetch_member = AsyncMock(side_effect=lambda user_id: self.user if user_id == 99 else self.bot_member)
        self.guild.fetch_channels = AsyncMock(side_effect=lambda: list(self.channels.values()))
        self.bot.fetch_guild = AsyncMock(return_value=self.guild)
        self.bot.bridge_webhooks = SimpleNamespace(ensure_with_retry=AsyncMock())
        self.bot.store.get_translation_room_for_channel = AsyncMock(return_value=None)
        self.bot.store.link_translation_channel = AsyncMock(return_value=SimpleNamespace(
            room_id=1, primary_channel_id=10, primary_language="en"))
        self.bot.store.list_translation_room_channels = AsyncMock(return_value=[])

    async def link(self):
        return await _configure_room_link(self.bot, self.interaction, source_channel_id=10,
                                          destination_channel_id=20, target_language="es", requester_id=99)

    async def test_suspended_legacy_link_has_no_discord_side_effects(self):
        self.allowed = False
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await self.link()
        self.bot.fetch_guild.assert_not_awaited()
        self.bot.bridge_webhooks.ensure_with_retry.assert_not_awaited()

    async def test_hidden_legacy_destination_is_not_linked(self):
        self.channels[20].permissions_for.side_effect = lambda member: (
            discord.Permissions.none() if member is self.user else discord.Permissions.all())
        with self.assertRaisesRegex(ValueError, "view both"):
            await self.link()
        self.bot.bridge_webhooks.ensure_with_retry.assert_not_awaited()
        self.bot.store.link_translation_channel.assert_not_awaited()

    async def test_fresh_revoked_admin_cannot_link(self):
        self.guild.fetch_member.side_effect = lambda user_id: (
            SimpleNamespace(guild_permissions=discord.Permissions.none()) if user_id == 99 else self.bot_member)
        with self.assertRaisesRegex(ValueError, "Manage Server"):
            await self.link()
        self.bot.bridge_webhooks.ensure_with_retry.assert_not_awaited()

    async def test_channel_removed_during_webhook_setup_cannot_commit(self):
        self.guild.fetch_channels.side_effect = [list(self.channels.values()), [self.channels[10]]]
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            await self.link()
        self.assertEqual(self.bot.bridge_webhooks.ensure_with_retry.await_count, 2)
        self.bot.store.link_translation_channel.assert_not_awaited()

    async def test_legacy_link_success_revalidates_and_commits_once(self):
        await self.link()
        self.assertEqual(self.bot.fetch_guild.await_count, 2)
        self.bot.store.link_translation_channel.assert_awaited_once_with(1, 10, 20, "es", 99)
