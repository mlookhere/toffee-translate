import ast
import asyncio
from collections import defaultdict
from weakref import WeakValueDictionary
import io
import logging
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from translator_bot.cache import TTLCache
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
        "_send_room_copy", "_room_group_lock", "_room_delivery_current",
        "_handle_room_delete", "_delete_room_group", "_delete_room_webhook_messages",
        "_delete_all_room_copies", "_delete_bulk_room_copies",
        "_edit_existing_room_copy", "_after_room_copy_delivery", "_refresh_room_message",
        "_delete_mapped_room_copies", "_retry_pending_room_deletions", "on_raw_message_edit",
    }
    methods = [node for node in listener.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in selected]
    for method in methods:
        # Strip gateway listener decorators, but preserve staticmethod binding.
        method.decorator_list = [
            decorator for decorator in method.decorator_list
            if isinstance(decorator, ast.Name) and decorator.id == "staticmethod"
        ]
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
        "asyncio": asyncio, "defaultdict": defaultdict, "BRIDGE_CONTENT_LIMIT": 1950,
    }
    exec(compile("from __future__ import annotations\n" + ast.unparse(module), "listeners_delivery_subset.py", "exec"), scope)
    return scope["IsolatedListener"]()


class NativeRoomDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.webhook = SimpleNamespace(
            send=AsyncMock(return_value=SimpleNamespace(id=501)),
            delete_message=AsyncMock(),
            edit_message=AsyncMock(),
            fetch_message=AsyncMock(),
        )
        self.original = SimpleNamespace(delete=AsyncMock())
        self.destination = SimpleNamespace(create_webhook=lambda: None, get_partial_message=lambda _: self.original)
        self.store = SimpleNamespace(
            replace_bridge_message_links=AsyncMock(),
            record_usage=AsyncMock(),
            get_guild=AsyncMock(return_value=SimpleNamespace(enabled=True)),
            get_bridge_origin_for_translated=AsyncMock(return_value=None),
            get_bridge_message_links=AsyncMock(return_value=[]),
            delete_bridge_message_links=AsyncMock(),
            mark_pending_room_deletion=AsyncMock(),
            has_pending_room_deletion=AsyncMock(return_value=False),
            list_pending_room_deletions=AsyncMock(return_value=[]),
            finish_pending_room_deletion=AsyncMock(),
            get_bridge_message_links_for_destination=AsyncMock(
                return_value=[SimpleNamespace(translated_message_id=501)]
            ),
        )
        self.bot = SimpleNamespace(
            settings=SimpleNamespace(max_passive_jobs=8),
            get_channel=lambda channel_id: self.destination,
            get_guild=lambda guild_id: object(),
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
        self.cog._room_deleted = TTLCache(100, 3600)
        self.cog._room_internal_deletes = TTLCache(100, 600)
        self.cog._room_locks = WeakValueDictionary()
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

    def _linked_group(self):
        self.store.get_bridge_message_links.return_value = [
            SimpleNamespace(destination_channel_id=20, translated_message_id=501),
            SimpleNamespace(destination_channel_id=30, translated_message_id=502),
        ]

    async def test_delete_original_invalidates_refinement_and_removes_all_copies(self):
        self._linked_group()
        self.cog._room_versions[(1, 10, 100)] = 1
        await self.cog._handle_room_delete(1, 10, 100)
        self.assertEqual([call.args[0] for call in self.webhook.delete_message.await_args_list], [501, 502])
        self.store.finish_pending_room_deletion.assert_awaited_once_with(1, 10, 100)
        self.original.delete.assert_not_awaited()
        self.assertFalse(self.cog._room_delivery_current((1, 10, 100), 1))

    async def test_delete_translated_copy_cascades_back_to_original(self):
        self._linked_group()
        self.store.get_bridge_origin_for_translated.return_value = SimpleNamespace(
            origin_channel_id=10, origin_message_id=100
        )
        await self.cog._handle_room_delete(1, 20, 501)
        self.webhook.delete_message.assert_awaited_once_with(502)
        self.original.delete.assert_awaited_once()
        self.store.finish_pending_room_deletion.assert_awaited_once_with(1, 10, 100)

    async def test_bridge_generated_delete_events_do_not_cascade(self):
        self._linked_group()
        await self.cog._delete_all_room_copies(1, 10, 100, delete_links=True)
        await self.cog._handle_room_delete(1, 20, 501)
        await self.cog._handle_room_delete(1, 30, 502)
        self.store.get_bridge_origin_for_translated.assert_not_awaited()
        self.original.delete.assert_not_awaited()

    async def test_bulk_delete_handles_multiple_members_of_one_group_once(self):
        self._linked_group()
        self.store.get_bridge_origin_for_translated.return_value = SimpleNamespace(
            origin_channel_id=10, origin_message_id=100
        )
        await self.cog._delete_bulk_room_copies(1, 20, [501, 503])
        self.original.delete.assert_awaited_once()
        self.store.finish_pending_room_deletion.assert_awaited_once()

    async def test_delete_during_webhook_send_cleans_late_delivery(self):
        async def send(**kwargs):
            await self.cog._handle_room_delete(1, 10, 100)
            return SimpleNamespace(id=501)
        self.webhook.send.side_effect = send
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Translation", translated=False,
            prepared_attachments=(),
        )
        self.webhook.delete_message.assert_awaited_once_with(501)
        self.store.replace_bridge_message_links.assert_not_awaited()

    async def test_copy_deleted_before_mapping_cascades_after_send(self):
        self._linked_group()
        async def send(**kwargs):
            # Discord can deliver a deletion event before the send returns its ID.
            self.store.get_bridge_message_links.return_value = []
            await self.cog._handle_room_delete(1, 20, 501)
            self._linked_group()
            return SimpleNamespace(id=501)
        self.webhook.send.side_effect = send
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Translation", translated=False,
            prepared_attachments=(),
        )
        self.webhook.delete_message.assert_awaited_once_with(502)
        self.original.delete.assert_awaited_once()

    async def test_deleted_group_rejects_new_delivery(self):
        await self.cog._handle_room_delete(1, 10, 100)
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Late", translated=False,
            prepared_attachments=(),
        )
        self.webhook.send.assert_not_awaited()

    async def test_source_edit_reuses_existing_message_id_and_native_body(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Updated translation", translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        )
        self.webhook.edit_message.assert_awaited_once_with(
            501, content="Updated translation", allowed_mentions=None, attachments=[],
        )
        self.webhook.send.assert_not_awaited()
        self.webhook.delete_message.assert_not_awaited()
        self.store.replace_bridge_message_links.assert_not_awaited()

    async def test_source_edit_replaces_attachments_without_reposting(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Updated image", translated=False,
            prepared_attachments=(PreparedAttachment("new.png", False, "https://example.org/new.png", b"image"),),
            version=2, replace_existing=True,
        )
        edit = self.webhook.edit_message.await_args
        self.assertEqual(edit.args, (501,))
        self.assertEqual(edit.kwargs["attachments"][0].filename, "new.png")
        edit.kwargs["attachments"][0].close()
        self.webhook.send.assert_not_awaited()

    async def test_edit_growing_chunks_preserves_first_id_and_maps_new_part(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        self.webhook.send.return_value = SimpleNamespace(id=502)
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="x" * 2100, translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        )
        self.assertEqual(self.webhook.edit_message.await_args.args, (501,))
        self.webhook.send.assert_awaited_once()
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501, 502])

    async def test_edit_shrinking_chunks_keeps_first_and_suppresses_removed_part(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        self.store.get_bridge_message_links_for_destination.return_value = [
            SimpleNamespace(translated_message_id=501), SimpleNamespace(translated_message_id=502),
        ]
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Short", translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        )
        self.assertEqual(self.webhook.edit_message.await_args.args, (501,))
        self.webhook.delete_message.assert_awaited_once_with(502)
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501])
        await self.cog._handle_room_delete(1, 20, 502)
        self.original.delete.assert_not_awaited()

    async def test_edit_without_existing_mapping_creates_destination(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        self.store.get_bridge_message_links_for_destination.return_value = []
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="New translation", translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        )
        self.webhook.send.assert_awaited_once()
        self.webhook.edit_message.assert_not_awaited()
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501])

    async def test_stale_edit_never_touches_existing_copy(self):
        self.cog._room_versions[(1, 10, 100)] = 3
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Outdated", translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        )
        self.webhook.edit_message.assert_not_awaited()
        self.webhook.send.assert_not_awaited()

    async def test_refinement_rechecks_generation_after_waiting_for_group_lock(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        result = SimpleNamespace(translated="Old refinement", engine="google nmt", source="en", target="ko")
        async with self.cog._room_group_lock(key):
            task = asyncio.create_task(self.cog._apply_room_translation_updates(
                self.message, [self.member], updates={"ko": result}, current={},
                prepared_attachments=(), version_key=key, version=1,
                metric="room_fast_finalized", pipeline_started=0,
            ))
            await asyncio.sleep(0)
            self.cog._room_versions[key] = 2
        await task
        self.webhook.edit_message.assert_not_awaited()

    async def test_refresh_fetches_latest_original_and_requests_in_place_delivery(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        room = SimpleNamespace(enabled=True, room_id=1)
        self.message.webhook_id = None
        self.message.author.bot = False
        self.message.author.id = 123
        self.destination.fetch_message = AsyncMock(return_value=self.message)
        self.store.get_translation_room_for_channel = AsyncMock(return_value=room)
        self.store.get_user = AsyncMock(return_value=SimpleNamespace(opt_out=False))
        self.store.list_translation_room_channels = AsyncMock(return_value=[self.member])
        self.cog._broadcast_room_message = AsyncMock()
        await self.cog._refresh_room_message(1, 10, 100, version=2)
        self.cog._broadcast_room_message.assert_awaited_once_with(
            self.message, room, [self.member], version=2, replace_existing=True,
        )
        self.webhook.delete_message.assert_not_awaited()

    async def test_refinement_grows_to_multiple_parts_preserving_attachment_and_first_id(self):
        self.cog._room_versions[(1, 10, 100)] = 1
        self.webhook.send.return_value = SimpleNamespace(id=502)
        result = SimpleNamespace(translated="x" * 2100, engine="google nmt", source="en", target="ko")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(), version_key=(1, 10, 100), version=1,
            metric="room_final_quality", pipeline_started=0,
        )
        self.assertEqual(self.webhook.edit_message.await_args.args, (501,))
        self.assertNotIn("attachments", self.webhook.edit_message.await_args.kwargs)
        self.webhook.send.assert_awaited_once()
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501, 502])

    async def test_refinement_shrinks_multiple_parts_without_reposting(self):
        self.cog._room_versions[(1, 10, 100)] = 1
        self.store.get_bridge_message_links_for_destination.return_value = [
            SimpleNamespace(translated_message_id=501), SimpleNamespace(translated_message_id=502),
        ]
        result = SimpleNamespace(translated="Short", engine="google nmt", source="en", target="ko")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(), version_key=(1, 10, 100), version=1,
            metric="room_final_quality", pipeline_started=0,
        )
        self.webhook.edit_message.assert_awaited_once_with(501, content="Short", allowed_mentions=None)
        self.webhook.delete_message.assert_awaited_once_with(502)
        self.webhook.send.assert_not_awaited()
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501])

    async def test_permission_failure_keeps_group_pending_for_recovery(self):
        self._linked_group()
        self.store.get_bridge_origin_for_translated.return_value = SimpleNamespace(
            origin_channel_id=10, origin_message_id=100
        )
        self.original.delete.side_effect = PermissionError("missing Manage Messages")
        await self.cog._handle_room_delete(1, 20, 501)
        self.store.mark_pending_room_deletion.assert_awaited_once_with(1, 10, 100, True)
        self.store.finish_pending_room_deletion.assert_not_awaited()
        self.store.delete_bridge_message_links.assert_not_awaited()
        self.original.delete.side_effect = None
        self.store.list_pending_room_deletions.return_value = [(1, 10, 100, True)]
        await self.cog._retry_pending_room_deletions()
        self.store.finish_pending_room_deletion.assert_awaited_once_with(1, 10, 100)

    async def test_missing_webhook_uses_channel_delete_fallback(self):
        self._linked_group()
        self.bot.bridge_webhooks.ensure.side_effect = FileNotFoundError("webhook removed")
        await self.cog._handle_room_delete(1, 10, 100)
        self.assertEqual(self.original.delete.await_count, 2)
        self.store.finish_pending_room_deletion.assert_awaited_once_with(1, 10, 100)

    async def test_failed_copy_delete_retains_mappings(self):
        self._linked_group()
        self.webhook.delete_message.side_effect = PermissionError("webhook denied")
        self.original.delete.side_effect = PermissionError("channel denied")
        await self.cog._handle_room_delete(1, 10, 100)
        self.store.mark_pending_room_deletion.assert_awaited_once_with(1, 10, 100, False)
        self.store.finish_pending_room_deletion.assert_not_awaited()

    async def test_pending_deletion_blocks_source_edit_after_restart(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True))
        self.store.has_pending_room_deletion.return_value = True
        self.destination.fetch_message = AsyncMock()
        await self.cog._refresh_room_message(1, 10, 100, version=2)
        self.destination.fetch_message.assert_not_awaited()

    async def test_failed_late_send_cleanup_preserves_mapping_for_reconnect(self):
        self.store.get_bridge_message_links_for_destination.return_value = []
        async def send(**kwargs):
            await self.cog._handle_room_delete(1, 10, 100)
            return SimpleNamespace(id=501)
        self.webhook.send.side_effect = send
        self.webhook.delete_message.side_effect = PermissionError("webhook denied")
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Late translation", translated=False,
            prepared_attachments=(),
        )
        self.store.mark_pending_room_deletion.assert_awaited_once_with(1, 10, 100, False)
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501])
        self.store.finish_pending_room_deletion.assert_not_awaited()

    async def test_disabled_guild_does_not_refresh_existing_room_messages(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True))
        self.store.get_guild.return_value = SimpleNamespace(enabled=False)
        self.destination.fetch_message = AsyncMock()
        await self.cog._refresh_room_message(1, 10, 100, version=2)
        self.destination.fetch_message.assert_not_awaited()

    async def test_webhook_edit_is_never_an_authoritative_input(self):
        payload = SimpleNamespace(
            guild_id=1, channel_id=20, message_id=501,
            data={"content": "External edit", "webhook_id": "42"},
        )
        self.cog._refresh_room_message = AsyncMock()
        await self.cog.on_raw_message_edit(payload)
        self.cog._refresh_room_message.assert_not_awaited()
        self.store.get_bridge_origin_for_translated.assert_not_awaited()

    async def test_partial_webhook_edit_event_is_rejected_by_reverse_mapping(self):
        payload = SimpleNamespace(guild_id=1, channel_id=20, message_id=501, data={"content": "External edit"})
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True))
        self.store.get_bridge_origin_for_translated.return_value = SimpleNamespace(
            origin_channel_id=10, origin_message_id=100,
        )
        self.cog._refresh_room_message = AsyncMock()
        await self.cog.on_raw_message_edit(payload)
        self.cog._refresh_room_message.assert_not_awaited()
