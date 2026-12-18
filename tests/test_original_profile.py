"""Original speaker lookup: real Discord SDK, isolated from model dependencies."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import discord
import logging
from translator_bot.room_presentation import profile_link


def isolated_callback():
    path = Path(__file__).resolve().parents[1] / "src/translator_bot/cogs/translation.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cog = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TranslationCog")
    method = next(node for node in cog.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "view_original_profile")
    scope = {"discord": discord, "profile_link": profile_link, "log": logging.getLogger(__name__)}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(path), "exec"), scope)
    return scope["view_original_profile"]


class OriginalProfileTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.callback = isolated_callback()
        self.original = SimpleNamespace(webhook_id=None, author=SimpleNamespace(id=123, bot=False))
        self.source = SimpleNamespace(id=10, fetch_message=AsyncMock(return_value=self.original))
        self.guild = SimpleNamespace(id=1, get_channel=lambda _: self.source)
        self.message = SimpleNamespace(id=501, guild=self.guild, channel=SimpleNamespace(id=20),
                                       webhook_id=42, author=SimpleNamespace(id=42, bot=True))
        self.interaction = SimpleNamespace(
            guild=self.guild, channel_id=20,
            permissions=discord.Permissions(view_channel=True, read_message_history=True),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        self.store = SimpleNamespace(
            get_bridge_origin_for_translated=AsyncMock(return_value=SimpleNamespace(
                origin_channel_id=10, origin_message_id=100, destination_channel_id=20)),
            get_translation_room_for_channel=AsyncMock(return_value=SimpleNamespace(room_id=1, enabled=True)),
            list_translation_room_channels=AsyncMock(return_value=[SimpleNamespace(channel_id=20, language="ko")]),
            room_route_active=AsyncMock(return_value=True),
        )
        self.cog = SimpleNamespace(bot=SimpleNamespace(store=self.store, guild_access_allowed=lambda _: True))

    async def test_mapped_copy_returns_private_real_author_without_source_link(self):
        await self.callback(self.cog, self.interaction, self.message)
        self.source.fetch_message.assert_awaited_once_with(100)
        args = self.interaction.followup.send.await_args
        self.assertIn("<@123>", args.args[0])
        self.assertIn("https://discord.com/users/123", args.args[0])
        self.assertNotIn("/channels/", args.args[0])
        self.assertTrue(args.kwargs["ephemeral"])
        self.assertEqual(args.kwargs["allowed_mentions"].to_dict()["parse"], [])

    async def test_unmapped_webhook_cannot_claim_an_original_profile(self):
        self.store.get_bridge_origin_for_translated.return_value = None
        await self.callback(self.cog, self.interaction, self.message)
        self.source.fetch_message.assert_not_awaited()
        self.assertIn("unavailable", self.interaction.followup.send.await_args.args[0])

    async def test_unlinked_room_prevents_source_lookup(self):
        self.store.room_route_active.return_value = False
        await self.callback(self.cog, self.interaction, self.message)
        self.source.fetch_message.assert_not_awaited()
        self.assertIn("unavailable", self.interaction.followup.send.await_args.args[0])

    async def test_route_changed_during_lookup_does_not_disclose_profile(self):
        self.store.room_route_active.side_effect = [True, False]
        await self.callback(self.cog, self.interaction, self.message)
        self.assertIn("unavailable", self.interaction.followup.send.await_args.args[0])

    async def test_invoker_without_channel_access_is_rejected(self):
        self.interaction.permissions = discord.Permissions.none()
        await self.callback(self.cog, self.interaction, self.message)
        self.store.get_bridge_origin_for_translated.assert_not_awaited()
        self.assertIn("unavailable", self.interaction.response.send_message.await_args.args[0])

    async def test_normal_human_message_uses_its_own_author(self):
        self.message.webhook_id = None
        self.message.author = self.original.author
        await self.callback(self.cog, self.interaction, self.message)
        self.store.get_bridge_origin_for_translated.assert_not_awaited()
        self.assertIn("<@123>", self.interaction.followup.send.await_args.args[0])
