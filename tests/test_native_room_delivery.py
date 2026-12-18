import ast
import io
import logging
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from translator_bot.room_presentation import (
    ReplyPreview, attachment_fallback, room_author_name, room_body, room_chunks,
    room_description, room_message_text,
)


@dataclass
class PreparedAttachment:
    filename: str
    spoiler: bool
    url: str
    data: bytes | None


class FakeFile:
    def __init__(self, stream, *, filename, spoiler):
        self.stream = stream
        self.filename = filename
        self.spoiler = spoiler

    def close(self):
        self.stream.close()


def isolated_listener():
    """Exercise the actual delivery methods without installing Discord on the build host."""
    source = (Path(__file__).resolve().parents[1] / "src/translator_bot/cogs/listeners.py").read_text()
    tree = ast.parse(source)
    listener = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ListenerCog")
    selected = {
        "_send_pretranslated_room_copy", "_files_from_prepared", "_translation_tier",
        "_apply_room_translation_updates", "_refresh_room_reply_preview",
        "_send_room_copy",
    }
    methods = [node for node in listener.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in selected]
    isolated_class = ast.ClassDef(name="IsolatedListener", bases=[], keywords=[], body=methods, decorator_list=[])
    module = ast.fix_missing_locations(ast.Module(body=[isolated_class], type_ignores=[]))
    discord = SimpleNamespace(
        File=FakeFile,
        AllowedMentions=SimpleNamespace(none=lambda: None),
        HTTPException=RuntimeError, Forbidden=PermissionError, NotFound=FileNotFoundError,
    )
    scope = {
        "discord": discord, "io": io, "time": time, "log": logging.getLogger(__name__),
        "room_chunks": room_chunks, "room_body": room_body, "room_description": room_description,
        "attachment_fallback": attachment_fallback, "PreparedAttachment": PreparedAttachment,
        "asyncio": __import__("asyncio"), "BRIDGE_CONTENT_LIMIT": 1950,
    }
    exec(compile("from __future__ import annotations\n" + ast.unparse(module), "listeners_delivery_subset.py", "exec"), scope)
    return scope["IsolatedListener"]()


class NativeRoomDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.webhook = SimpleNamespace(
            send=AsyncMock(return_value=SimpleNamespace(id=501)),
            edit_message=AsyncMock(),
            fetch_message=AsyncMock(),
        )
        self.destination = SimpleNamespace(create_webhook=lambda: None)
        self.store = SimpleNamespace(
            replace_bridge_message_links=AsyncMock(),
            record_usage=AsyncMock(),
            get_bridge_message_links_for_destination=AsyncMock(
                return_value=[SimpleNamespace(translated_message_id=501)]
            ),
        )
        self.bot = SimpleNamespace(
            settings=SimpleNamespace(max_passive_jobs=8),
            get_channel=lambda channel_id: self.destination,
            fetch_channel=AsyncMock(return_value=self.destination),
            bridge_webhooks=SimpleNamespace(ensure=AsyncMock(return_value=self.webhook)),
            store=self.store,
            guild_access_allowed=lambda guild_id: True,
            app_emojis=SimpleNamespace(rewrite=AsyncMock(side_effect=lambda text: text)),
            engine=SimpleNamespace(record_performance=lambda *args: None),
        )
        self.cog = isolated_listener()
        self.cog.bot = self.bot
        self.cog._room_versions = {}
        # The reply refresh is exercised separately; don't leave a sleeping task here.
        self.cog._spawn = lambda coroutine: coroutine.close()
        self.message = SimpleNamespace(
            guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=10), id=100,
            author=SimpleNamespace(name="nippytime", display_name="nippytime", display_avatar=SimpleNamespace(url="https://cdn.example/avatar.png")),
            content="Original text", attachments=[], stickers=[], reference=None,
        )
        self.member = SimpleNamespace(channel_id=20, language="ko")
        self.cog._room_reply_preview = AsyncMock(return_value=None)

    async def test_initial_message_is_native_webhook_text_with_link_preview(self):
        text = "Translated! https://example.org/story"
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered=text, translated=True,
            prepared_attachments=(),
        )
        sent = self.webhook.send.await_args.kwargs
        self.assertEqual(sent["content"], text)
        self.assertEqual(sent["username"], "nippytime")
        self.assertEqual(sent["avatar_url"], "https://cdn.example/avatar.png")
        self.assertNotIn("embed", sent)
        self.assertNotIn("embeds", sent)
        self.assertTrue(sent["wait"])
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501])

    async def test_reply_header_precedes_translated_text_and_media_url(self):
        preview = ReplyPreview("friend", "https://discord.com/channels/1/20/499", "Earlier translation")
        self.cog._room_reply_preview.return_value = preview
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="번역된 답장", translated=False,
            prepared_attachments=(PreparedAttachment("photo.jpg", False, "https://cdn.example/photo.jpg", None),),
        )
        sent = self.webhook.send.await_args.kwargs
        self.assertTrue(sent["content"].startswith("↪ [friend](https://discord.com/channels/1/20/499)\n> Earlier translation\n\n번역된 답장"))
        self.assertIn("https://cdn.example/photo.jpg", sent["content"])
        self.assertNotIn("embed", sent)
        self.assertNotIn("embeds", sent)

    async def test_legacy_delivery_helper_also_uses_plain_webhook_text(self):
        self.cog._translated_room_content = AsyncMock(return_value=("Hola https://example.org", True))
        self.cog._attachment_files = AsyncMock(return_value=([], []))
        await self.cog._send_room_copy(self.message, None, self.member, source_language="en")
        sent = self.webhook.send.await_args.kwargs
        self.assertEqual(sent["content"], "Hola https://example.org")
        self.assertEqual(sent["username"], "nippytime")
        self.assertNotIn("embed", sent)
        self.assertNotIn("embeds", sent)

    async def test_uploaded_image_kept_as_real_attachment(self):
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Here", translated=False,
            prepared_attachments=(PreparedAttachment("photo.png", False, "https://cdn.example/photo.png", b"fake-image"),),
        )
        sent = self.webhook.send.await_args.kwargs
        self.assertEqual(sent["content"], "Here")
        self.assertEqual(len(sent["files"]), 1)
        self.assertEqual(sent["files"][0].filename, "photo.png")
        self.assertNotIn("embed", sent)
        sent["files"][0].close()

    async def test_background_quality_edits_plain_body_not_embed(self):
        self.cog._room_versions[(1, 10, 100)] = 1
        result = SimpleNamespace(translated="Better translation https://example.org/picture.png", engine="google nmt", source="en", target="ko")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(), version_key=(1, 10, 100), version=1,
            metric="room_fast_finalized", pipeline_started=0,
        )
        edited = self.webhook.edit_message.await_args
        self.assertEqual(edited.args, (501,))
        self.assertEqual(edited.kwargs["content"], result.translated)
        self.assertNotIn("embed", edited.kwargs)
        self.assertNotIn("embeds", edited.kwargs)

    async def test_delayed_reply_refresh_replaces_header_without_touching_translation(self):
        preview = ReplyPreview("friend", "https://discord.com/channels/1/20/499", "New parent preview")
        initial = ReplyPreview("friend", "https://discord.com/channels/1/10/101", "Original parent")
        self.cog._room_reply_preview.return_value = preview
        self.cog._translated_reply_url = AsyncMock(return_value=preview.url)
        self.cog._room_versions[(1, 10, 100)] = 1
        posted = SimpleNamespace(content="↪ [friend](https://discord.com/channels/1/10/101)\n> Original parent\n\nBest translation https://example.org/image.png")
        self.webhook.fetch_message.return_value = posted
        async def edit(message_id, *, content, allowed_mentions):
            posted.content = content
        self.webhook.edit_message.side_effect = edit
        # No real timers needed to exercise both refresh passes.
        from unittest.mock import patch
        with patch.object(__import__("asyncio"), "sleep", new_callable=AsyncMock):
            await self.cog._refresh_room_reply_preview(self.message, 20, 501, initial)
        self.assertEqual(self.webhook.edit_message.await_count, 1)
        self.assertIn("https://discord.com/channels/1/20/499", posted.content)
        self.assertEqual(room_body(posted.content), "Best translation https://example.org/image.png")
