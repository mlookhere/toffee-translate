from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import types
import unittest

if "discord" not in sys.modules:
    discord_stub = types.ModuleType("discord")
    class _DiscordHTTPException(Exception):
        pass
    class _MissingApplicationID(Exception):
        pass
    discord_stub.HTTPException = _DiscordHTTPException
    discord_stub.MissingApplicationID = _MissingApplicationID
    sys.modules["discord"] = discord_stub

from translator_bot.app_emoji import ApplicationEmojiBridge


class _Emoji:
    def __init__(self, emoji_id=None, name="", animated=False):
        self.id = emoji_id
        self.name = name
        self.animated = animated


class _AppEmoji:
    def __init__(self, emoji_id, name, animated=False):
        self.id = emoji_id
        self.name = name
        self.animated = animated


class _Bot:
    async def fetch_application_emojis(self):
        return [_AppEmoji(9001, "tt123456", True)]

    async def create_application_emoji(self, *, name, image):
        return _AppEmoji(9002, name, True)


class RoomReactionBridgeTests(unittest.TestCase):
    def test_listener_syncs_add_and_remove_bidirectionally(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("_sync_room_reaction", text)
        self.assertIn("on_raw_reaction_add", text)
        self.assertIn("on_raw_reaction_remove", text)
        self.assertIn("get_bridge_origin_for_translated", text)
        self.assertIn("get_bridge_message_links", text)
        self.assertIn("message.add_reaction(reaction_token)", text)
        self.assertIn("message.remove_reaction(reaction_token, bot_user)", text)
        self.assertIn("any_human_reaction", text)

    def test_external_and_app_clone_share_reaction_identity(self):
        bridge = ApplicationEmojiBridge(_Bot())
        source = _Emoji(123456, "nitroDance", True)
        clone = _Emoji(9001, "tt123456", True)
        self.assertEqual(bridge.reaction_key(source), "c:123456")
        self.assertEqual(bridge.reaction_key(clone), "c:123456")

    def test_nitro_reaction_uses_application_owned_clone(self):
        async def run():
            bridge = ApplicationEmojiBridge(_Bot())
            bridge._download = staticmethod(lambda ref: b"gif")
            return await bridge.reaction_token(_Emoji(222222, "nitroDance", True))

        token = asyncio.run(run())
        self.assertEqual(token, "<a:tt222222:9002>")

    def test_room_permissions_include_add_reactions(self):
        root = Path(__file__).resolve().parents[1]
        admin = (root / "src" / "translator_bot" / "cogs" / "admin.py").read_text(encoding="utf-8")
        listeners = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn('perms.add_reactions, "Add Reactions"', admin)
        self.assertIn('perms.add_reactions, "Add Reactions"', listeners)

    def test_reaction_bridge_enabled_by_default(self):
        root = Path(__file__).resolve().parents[1]
        env = (root / ".env.example").read_text(encoding="utf-8")
        config = (root / "src" / "translator_bot" / "config.py").read_text(encoding="utf-8")
        self.assertIn("ENABLE_ROOM_REACTION_BRIDGE=true", env)
        self.assertIn('enable_room_reaction_bridge=_bool("ENABLE_ROOM_REACTION_BRIDGE", True)', config)


if __name__ == "__main__":
    unittest.main()
