import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord

from translator_bot.cogs.translation import TranslationCog
from translator_bot.cogs.admin import AdminCog
from translator_bot.errors import TranslationError


class ServiceBoundaryTests(unittest.IsolatedAsyncioTestCase):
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
