"""Exercise the actual tree-wide access check without loading translation models."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from discord import app_commands


class CommandTreeAccessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1]
        tree = ast.parse((root / "src/translator_bot/app.py").read_text(encoding="utf-8"))
        node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ToffeeCommandTree")
        scope = {"discord": discord, "app_commands": app_commands}
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<command tree>", "exec"), scope)
        self.check = scope["ToffeeCommandTree"].interaction_check
        self.client = SimpleNamespace(
            guild_access_allowed=Mock(return_value=False),
            developer_authorized=AsyncMock(return_value=True),
        )
        self.tree = SimpleNamespace(client=self.client)
        self.interaction = SimpleNamespace(
            guild_id=123, command=None, user=object(),
            type=discord.InteractionType.application_command,
            data={"name": "developer", "type": 1},
            response=SimpleNamespace(send_message=AsyncMock(), autocomplete=AsyncMock()),
        )

    async def test_owner_can_recover_suspended_guild_before_command_resolution(self):
        self.assertTrue(await self.check(self.tree, self.interaction))
        self.client.developer_authorized.assert_awaited_once_with(self.interaction.user)
        self.interaction.response.send_message.assert_not_awaited()

    async def test_unauthorized_developer_gets_private_denial(self):
        self.client.developer_authorized.return_value = False
        self.assertFalse(await self.check(self.tree, self.interaction))
        self.interaction.response.send_message.assert_awaited_once()
        self.assertTrue(self.interaction.response.send_message.call_args.kwargs["ephemeral"])

    async def test_other_commands_cannot_bypass_suspension(self):
        for data in ({"name": "translate", "type": 1}, {"name": "developer", "type": 3}):
            self.interaction.data = data
            self.assertFalse(await self.check(self.tree, self.interaction))
        self.client.developer_authorized.assert_not_awaited()

    async def test_blocked_autocomplete_uses_empty_choices(self):
        self.interaction.type = discord.InteractionType.autocomplete
        self.assertFalse(await self.check(self.tree, self.interaction))
        self.interaction.response.autocomplete.assert_awaited_once_with([])
        self.interaction.response.send_message.assert_not_awaited()
        self.client.developer_authorized.assert_not_awaited()

    async def test_active_guild_is_unchanged(self):
        self.client.guild_access_allowed.return_value = True
        self.assertTrue(await self.check(self.tree, self.interaction))
        self.client.developer_authorized.assert_not_awaited()
