from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from ..db import UserSettings
from ..discord_utils import (
    language_autocomplete,
    source_language_autocomplete,
    translation_embeds,
    user_language_autocomplete,
)
from ..languages import language_name, normalize_language, resolve_user_target
from ..room_presentation import room_author_name, room_message_text
from ..translator import TranslationError

log = logging.getLogger(__name__)


class TranslationCog(commands.Cog):
    language = app_commands.Group(name="language", description="Manage your personal translation language")
    privacy = app_commands.Group(name="privacy", description="Manage passive translation privacy")

    def __init__(self, bot):
        self.bot = bot
        self.translate_context = app_commands.ContextMenu(
            name="Translate",
            callback=self.translate_message_context,
        )

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.translate_context)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.translate_context.name, type=self.translate_context.type)

    async def _fallback_target(self, interaction: discord.Interaction) -> str:
        if interaction.guild_id is not None:
            return (await self.bot.store.get_guild(interaction.guild_id)).default_target
        return "en"

    async def _user_target(self, interaction: discord.Interaction) -> str:
        prefs = await self.bot.store.get_user(interaction.user.id)
        fallback = await self._fallback_target(interaction)
        return resolve_user_target(prefs.preferred_language, interaction.locale, fallback=fallback)

    @app_commands.command(name="translate", description="Translate text with the self-hosted local translation engines")
    @app_commands.describe(
        text="Text to translate",
        target="Target language; omit to use your Discord client language/preference",
        source="Source language or auto",
        public="Post the translation publicly instead of only to you",
    )
    @app_commands.autocomplete(target=language_autocomplete, source=source_language_autocomplete)
    async def translate_command(
        self,
        interaction: discord.Interaction,
        text: str,
        target: str | None = None,
        source: str = "auto",
        public: bool = False,
    ) -> None:
        if len(text) > self.bot.settings.max_translation_chars:
            await interaction.response.send_message(
                f"Text is too long. This bot is configured for at most {self.bot.settings.max_translation_chars:,} characters per request.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=not public, thinking=True)
        try:
            if target is None:
                target = await self._user_target(interaction)
            result = await self.bot.engine.translate(text, target, source)
            result.translated = await self.bot.app_emojis.rewrite(result.translated)
            embeds = translation_embeds(result)
            for embed in embeds:
                if not self.bot.guild_access_allowed(interaction.guild_id):
                    return
                await interaction.followup.send(
                    embed=embed,
                    ephemeral=not public,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            await self.bot.store.record_usage(interaction.guild_id or 0, len(text))
        except TranslationError as exc:
            await self.bot.store.record_usage(interaction.guild_id or 0, len(text), error=True)
            await interaction.followup.send(f"Translation failed: {exc}", ephemeral=True)

    @language.command(name="set", description="Override the language used for your translations")
    @app_commands.describe(language="Choose a language, or select 'Use my Discord client language'")
    @app_commands.autocomplete(language=user_language_autocomplete)
    async def language_set(self, interaction: discord.Interaction, language: str) -> None:
        raw = language.strip().lower()
        if raw in {"discord", "client", "locale", "localized", "default"}:
            code = "discord"
        else:
            code = normalize_language(language)
            if not code or code == "auto":
                await interaction.response.send_message("Choose a valid target language.", ephemeral=True)
                return

        current = await self.bot.store.get_user(interaction.user.id)
        await self.bot.store.save_user(
            UserSettings(user_id=interaction.user.id, preferred_language=code, opt_out=current.opt_out)
        )

        if code == "discord":
            resolved = resolve_user_target("discord", interaction.locale, fallback="en")
            message = (
                "Your translations will follow your **Discord client language** automatically "
                f"(currently **{language_name(resolved)}** / `{resolved}`)."
            )
        else:
            message = f"Your preferred translation language is now **{language_name(code)}** (`{code}`)."
        await interaction.response.send_message(message, ephemeral=True)

    @language.command(name="reset", description="Go back to automatically using your Discord client language")
    async def language_reset(self, interaction: discord.Interaction) -> None:
        current = await self.bot.store.get_user(interaction.user.id)
        await self.bot.store.save_user(
            UserSettings(user_id=interaction.user.id, preferred_language="discord", opt_out=current.opt_out)
        )
        resolved = resolve_user_target("discord", interaction.locale, fallback="en")
        await interaction.response.send_message(
            "Language preference reset. Right-click and slash-command translations will follow your "
            f"**Discord client language** (currently **{language_name(resolved)}** / `{resolved}`).",
            ephemeral=True,
        )

    @language.command(name="show", description="Show the language used for your translations")
    async def language_show(self, interaction: discord.Interaction) -> None:
        current = await self.bot.store.get_user(interaction.user.id)
        if current.preferred_language == "discord":
            resolved = resolve_user_target("discord", interaction.locale, fallback="en")
            message = (
                "Preferred language: **Discord client language (automatic)**\n"
                f"This interaction resolves to **{language_name(resolved)}** (`{resolved}`)."
            )
        else:
            message = (
                f"Preferred language override: **{language_name(current.preferred_language)}** "
                f"(`{current.preferred_language}`).\n"
                "Use `/language reset` to follow your Discord client language again."
            )
        await interaction.response.send_message(message, ephemeral=True)

    @privacy.command(name="optout", description="Opt out of passive channel translation of your messages")
    async def privacy_optout(self, interaction: discord.Interaction, enabled: bool) -> None:
        current = await self.bot.store.get_user(interaction.user.id)
        await self.bot.store.save_user(
            UserSettings(
                user_id=interaction.user.id,
                preferred_language=current.preferred_language,
                opt_out=enabled,
            )
        )
        message = (
            "Your messages will be skipped by passive auto-translation."
            if enabled
            else "Your messages may be translated in configured auto-translation channels."
        )
        await interaction.response.send_message(message, ephemeral=True)

    async def translate_message_context(self, interaction: discord.Interaction, message: discord.Message) -> None:
        """Right-click → Apps → Translate.

        By default the target comes from interaction.locale, i.e. the invoking user's
        selected Discord client language. A /language set override takes precedence.
        """
        text = room_message_text(message)
        if not text.strip():
            await interaction.response.send_message("That message has no text to translate.", ephemeral=True)
            return
        if len(text) > self.bot.settings.max_translation_chars:
            await interaction.response.send_message("That message is too long for this bot's configured limit.", ephemeral=True)
            return

        target = await self._user_target(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.bot.app_emojis.prewarm(text)
            result = await self.bot.engine.translate(text, target, "auto")
            result.translated = await self.bot.app_emojis.rewrite(result.translated)
            for embed in translation_embeds(result, title_prefix=f"{room_author_name(message)}'s message"):
                await interaction.followup.send(
                    embed=embed,
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            await self.bot.store.record_usage(interaction.guild_id or 0, len(text))
        except TranslationError as exc:
            await self.bot.store.record_usage(interaction.guild_id or 0, len(text), error=True)
            await interaction.followup.send(f"Translation failed: {exc}", ephemeral=True)


async def setup(bot) -> None:
    await bot.add_cog(TranslationCog(bot))
