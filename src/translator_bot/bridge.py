from __future__ import annotations

import logging

import discord

from .db import BridgeWebhook

log = logging.getLogger(__name__)

WEBHOOK_NAME = "Translator Room Bridge"


class BridgeWebhookManager:
    """Create/reuse one incoming webhook per translated-room channel.

    Webhook credentials are stored only in local SQLite so mirrored messages can
    preserve each sender's display name/avatar and remain editable/deletable
    across process restarts.
    """

    def __init__(self, bot):
        self.bot = bot
        self._cache: dict[tuple[int, int], discord.Webhook] = {}

    async def ensure(self, channel) -> discord.Webhook:
        guild = getattr(channel, "guild", None)
        if guild is None:
            raise RuntimeError("Translation-room webhooks require a guild channel.")
        key = (guild.id, channel.id)
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        stored = await self.bot.store.get_bridge_webhook(guild.id, channel.id)
        if stored is not None:
            webhook = discord.Webhook.partial(
                stored.webhook_id,
                stored.webhook_token,
                client=self.bot,
            )
            self._cache[key] = webhook
            return webhook

        # If the SQLite mapping was lost but the Discord webhook survived, adopt
        # the bot-owned webhook instead of creating duplicates indefinitely.
        try:
            existing = await channel.webhooks()
        except (discord.Forbidden, discord.HTTPException):
            existing = []
        for webhook in existing:
            owner_id = getattr(getattr(webhook, "user", None), "id", None)
            if webhook.name == WEBHOOK_NAME and owner_id == getattr(self.bot.user, "id", None) and webhook.token:
                await self._save(guild.id, channel.id, webhook)
                self._cache[key] = webhook
                return webhook

        webhook = await channel.create_webhook(
            name=WEBHOOK_NAME,
            reason="Bidirectional Discord translation room",
        )
        if not webhook.token:
            raise RuntimeError("Discord created a webhook without an executable token.")
        await self._save(guild.id, channel.id, webhook)
        self._cache[key] = webhook
        log.info("Created translation-room webhook %s in channel %s", webhook.id, channel.id)
        return webhook

    async def find_owned(self, channel, webhook_id: int) -> discord.Webhook | None:
        """Find the exact historical webhook, never substitute a different owner."""
        for webhook in await channel.webhooks():
            if webhook.id != webhook_id:
                continue
            owner_id = getattr(getattr(webhook, "user", None), "id", None)
            if owner_id != getattr(self.bot.user, "id", None) or not webhook.token:
                raise RuntimeError("Mapped webhook exists but is not executable by this bot.")
            return webhook
        return None

    async def _save(self, guild_id: int, channel_id: int, webhook: discord.Webhook) -> None:
        if not webhook.token:
            raise RuntimeError("Cannot persist a webhook without its token.")
        await self.bot.store.save_bridge_webhook(
            BridgeWebhook(
                guild_id=guild_id,
                channel_id=channel_id,
                webhook_id=webhook.id,
                webhook_token=webhook.token,
            )
        )

    async def invalidate(self, guild_id: int, channel_id: int) -> None:
        self._cache.pop((guild_id, channel_id), None)
        await self.bot.store.delete_bridge_webhook(guild_id, channel_id)

    async def ensure_with_retry(self, channel) -> discord.Webhook:
        """Return a usable webhook, recreating a deleted/stale stored webhook."""
        webhook = await self.ensure(channel)
        try:
            await webhook.fetch()
            return webhook
        except discord.NotFound:
            await self.invalidate(channel.guild.id, channel.id)
            return await self.ensure(channel)
