import ast
import asyncio
from collections import defaultdict, deque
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
from translator_bot.text_utils import is_translatable_message
from translator_bot.room_presentation import (
    ReplyPreview, attachment_fallback, reply_excerpt, room_author_name, room_body, room_chunks,
    room_description, room_message_text,
)


@dataclass
class PreparedAttachment:
    filename: str
    spoiler: bool
    url: str
    data: bytes | None
    description: str | None = None


class FakeFile:
    def __init__(self, stream, *, filename, spoiler, description=None):
        self.stream = stream
        self.filename = filename
        self.spoiler = spoiler
        self.description = description

    def close(self):
        self.stream.close()


def isolated_listener():
    """Exercise the actual delivery methods without installing Discord on the build host."""
    source = (Path(__file__).resolve().parents[1] / "src/translator_bot/cogs/listeners.py").read_text()
    tree = ast.parse(source)
    listener = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ListenerCog")
    selected = {
        "_send_pretranslated_room_copy", "_files_from_prepared", "_translation_tier",
        "_apply_room_translation_updates", "_refresh_room_reply_preview", "_room_reply_preview", "_translated_reply_url",
        "_sync_room_reaction", "_reaction_targets", "_reaction_state", "_promote_room_attachments",
        "_send_room_copy", "_room_group_lock", "_room_delivery_current",
        "_handle_room_delete", "_delete_room_group", "_delete_room_webhook_messages",
        "_delete_all_room_copies", "_delete_bulk_room_copies",
        "_edit_existing_room_copy", "_sync_copy_preview_flag", "_after_room_copy_delivery", "_refresh_room_message",
        "_delete_mapped_room_copies", "_retry_pending_room_deletions", "on_raw_message_edit",
        "_broadcast_room_message", "_consume_background_task", "_attachment_link_fallbacks",
        "_retry_pending_room_edits", "_safe_send_pretranslated_room_copy",
        "_discard_room_edit", "_recover_room_lifecycle", "on_resumed", "_room_route_active",
        "_retain_partial_room_delivery", "_delete_room_channel_messages", "_deliver_queued_room_copy", "_dispatch_room_batch",
        "_valid_room_translation", "_remember_room_results", "_finish_room_message", "_reconcile_room_deliveries", "on_message",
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
        File=FakeFile, Message=SimpleNamespace,
        AllowedMentions=SimpleNamespace(none=lambda: None),
        HTTPException=RuntimeError, Forbidden=PermissionError, NotFound=FileNotFoundError,
    )
    scope = {
        "discord": discord, "io": io, "time": time, "log": logging.getLogger(__name__),
        "room_chunks": room_chunks, "room_body": room_body, "room_description": room_description,
        "attachment_fallback": attachment_fallback, "PreparedAttachment": PreparedAttachment,
        "ReplyPreview": ReplyPreview, "reply_excerpt": reply_excerpt,
        "room_author_name": room_author_name, "room_message_text": room_message_text,
        "asyncio": asyncio, "defaultdict": defaultdict, "deque": deque, "BRIDGE_CONTENT_LIMIT": 1950,
        "is_translatable_message": is_translatable_message, "TranslationError": ValueError,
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
            room_route_active=AsyncMock(return_value=True),
            has_room_deliveries=AsyncMock(return_value=False),
            terminal_room_destinations=AsyncMock(return_value=set()),
            reconcile_room_deliveries=AsyncMock(return_value=(0, 0)),
            cancel_pending_room_deliveries=AsyncMock(return_value=False),
            claim_room_delivery=AsyncMock(),
            room_delivery_scope_active=AsyncMock(return_value=True),
            finish_mapped_room_delivery=AsyncMock(return_value=False),
            prepare_room_delivery_parts=AsyncMock(return_value=True),
            acknowledge_room_delivery_part=AsyncMock(return_value=True),
            retry_room_delivery=AsyncMock(),
            mark_room_delivery_uncertain=AsyncMock(),
            defer_room_delivery=AsyncMock(),
            get_bridge_origin_for_translated=AsyncMock(return_value=None),
            get_bridge_message_links=AsyncMock(return_value=[]),
            delete_bridge_message_links=AsyncMock(),
            mark_pending_room_deletion=AsyncMock(),
            has_pending_room_deletion=AsyncMock(return_value=False),
            list_pending_room_deletions=AsyncMock(return_value=[]),
            finish_pending_room_deletion=AsyncMock(),
            mark_pending_room_edit=AsyncMock(return_value=True),
            has_pending_room_edit=AsyncMock(return_value=True),
            pending_room_edit_scope_matches=AsyncMock(return_value=True),
            list_pending_room_edits=AsyncMock(return_value=[]),
            finish_pending_room_edit=AsyncMock(),
            get_bridge_message_links_for_destination=AsyncMock(
                return_value=[SimpleNamespace(translated_message_id=501)]
            ),
        )
        self.bot = SimpleNamespace(
            settings=SimpleNamespace(max_passive_jobs=8),
            get_channel=lambda channel_id: self.destination,
            get_guild=lambda guild_id: object(),
            fetch_channel=AsyncMock(return_value=self.destination),
            bridge_webhooks=SimpleNamespace(
                ensure=AsyncMock(return_value=self.webhook),
                ensure_with_retry=AsyncMock(return_value=self.webhook),
                find_owned=AsyncMock(return_value=None),
            ),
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
        self.cog._reaction_locks = WeakValueDictionary()
        self.cog._room_recovery_lock = asyncio.Lock()
        self.cog._room_delivery_locks = WeakValueDictionary()
        self.cog._room_translation_cache = TTLCache(100, 180)
        self.cog._room_media_fallbacks = TTLCache(100, 180)
        self.cog._room_dispatch_inputs = TTLCache(100, 60)
        self.cog._room_dispatch_jobs = {}
        self.cog._room_dispatch_wake = asyncio.Event()
        # The reply refresh is exercised separately; don't leave a sleeping task here.
        self.cog._spawn = lambda coroutine: coroutine.close()
        self.message = SimpleNamespace(
            guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=10), id=100,
            author=SimpleNamespace(name="nippytime", display_name="nippytime", display_avatar=SimpleNamespace(url="https://cdn.example/avatar.png")),
            content="Original text", attachments=[], stickers=[], reference=None,
        )
        self.member = SimpleNamespace(channel_id=20, language="ko", room_id=1)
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
        initial = ReplyPreview("friend", None, "…")
        self.cog._room_reply_preview.return_value = preview
        self.cog._translated_reply_url = AsyncMock(return_value=preview.url)
        self.cog._room_versions[(1, 10, 100)] = 1
        posted = SimpleNamespace(content=room_description("Best translation https://example.org/image.png", initial))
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
        source = SimpleNamespace(channel_id=10, enabled=True, language="en", room_id=1)
        members = [source, self.member]
        self.store.list_translation_room_channels = AsyncMock(return_value=members)
        self.store.get_bridge_message_links.return_value = [SimpleNamespace(destination_channel_id=20)]
        self.cog._broadcast_room_message = AsyncMock()
        await self.cog._refresh_room_message(1, 10, 100, version=2)
        self.cog._broadcast_room_message.assert_awaited_once_with(
            self.message, room, members, version=2, replace_existing=True,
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


    async def test_unified_room_routes_from_every_language_view(self):
        from unittest.mock import Mock

        members = [
            SimpleNamespace(channel_id=10, language="en", enabled=True),
            SimpleNamespace(channel_id=20, language="ko", enabled=True),
            SimpleNamespace(channel_id=30, language="zh", enabled=True),
            SimpleNamespace(channel_id=40, language="es", enabled=True),
            SimpleNamespace(channel_id=50, language="en", enabled=True),
            SimpleNamespace(channel_id=60, language="fr", enabled=False),
        ]
        room = SimpleNamespace(room_id=1, enabled=True, primary_channel_id=10, primary_language="en")
        self.bot.settings.passive_min_chars = 2
        self.bot.settings.first_visible_soft_deadline_seconds = 0.75
        self.bot.app_emojis.prewarm = AsyncMock()
        self.cog._prepare_room_attachments = AsyncMock(return_value=())
        self.cog._safe_send_pretranslated_room_copy = AsyncMock()
        self.cog._finish_room_message = AsyncMock()
        self.bot.engine.should_refine_room_message = Mock(return_value=False)

        def start_fast(content, targets, source):
            results = {target: SimpleNamespace(
                translated=f"{source} to {target}", source=source, target=target, engine="google nmt",
            ) for target in targets}
            return SimpleNamespace(final_task=asyncio.create_task(asyncio.sleep(0)), snapshot=lambda: results)

        self.bot.engine.start_translate_many_fast = Mock(side_effect=start_fast)
        for index, origin in enumerate(members[:5]):
            with self.subTest(origin=origin.channel_id):
                self.message.id = 100 + index
                self.message.channel.id = origin.channel_id
                self.cog._resolve_room_source_language = AsyncMock(return_value=SimpleNamespace(
                    language=origin.language, method="test", confidence=None, margin=None,
                ))
                self.cog._safe_send_pretranslated_room_copy.reset_mock()
                self.bot.engine.start_translate_many_fast.reset_mock()
                await self.cog._broadcast_room_message(self.message, room, members)
                expected = {member.channel_id for member in members if member.enabled and member.channel_id != origin.channel_id}
                deliveries = {call.args[2].channel_id: call.kwargs for call in self.cog._safe_send_pretranslated_room_copy.await_args_list}
                self.assertEqual(set(deliveries), expected)
                self.assertEqual(self.cog._safe_send_pretranslated_room_copy.await_count, len(expected))
                expected_targets = list(dict.fromkeys(member.language for member in members
                    if member.channel_id in expected and member.language != origin.language))
                self.bot.engine.start_translate_many_fast.assert_called_once_with(
                    self.message.content, expected_targets, origin.language,
                )
                for member in members:
                    if member.channel_id not in expected:
                        continue
                    delivery = deliveries[member.channel_id]
                    if member.language == origin.language:
                        self.assertEqual(delivery["rendered"], self.message.content)
                        self.assertFalse(delivery["translated"])
                    else:
                        self.assertEqual(delivery["rendered"], f"{origin.language} to {member.language}")

    async def test_same_language_only_room_never_starts_translation_engine(self):
        from unittest.mock import Mock

        room = SimpleNamespace(enabled=True, primary_channel_id=10, primary_language="en")
        members = [SimpleNamespace(channel_id=channel_id, language="en", enabled=True) for channel_id in (10, 20, 30)]
        self.bot.settings.passive_min_chars = 2
        self.bot.app_emojis.prewarm = AsyncMock()
        self.cog._prepare_room_attachments = AsyncMock(return_value=())
        self.cog._safe_send_pretranslated_room_copy = AsyncMock()
        self.cog._resolve_room_source_language = AsyncMock(return_value=SimpleNamespace(
            language="en", method="test", confidence=None, margin=None,
        ))
        self.bot.engine.start_translate_many_fast = Mock()
        self.bot.engine.should_refine_room_message = Mock()
        await self.cog._broadcast_room_message(self.message, room, members)
        self.bot.engine.start_translate_many_fast.assert_not_called()
        self.bot.engine.should_refine_room_message.assert_not_called()
        self.assertEqual(self.cog._safe_send_pretranslated_room_copy.await_count, 2)
        for call in self.cog._safe_send_pretranslated_room_copy.await_args_list:
            self.assertEqual(call.kwargs["rendered"], self.message.content)
            self.assertFalse(call.kwargs["translated"])

    async def test_removed_origin_cannot_fan_out_to_room(self):
        room = SimpleNamespace(enabled=True, primary_channel_id=10, primary_language="en")
        members = [SimpleNamespace(channel_id=20, language="ko", enabled=True)]
        self.cog._resolve_room_source_language = AsyncMock()
        await self.cog._broadcast_room_message(self.message, room, members)
        self.cog._resolve_room_source_language.assert_not_awaited()

    async def test_edit_journal_written_before_refresh(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        async def refresh(*args, **kwargs):
            self.store.mark_pending_room_edit.assert_awaited_once_with(*key)
            self.assertEqual(kwargs["version"], 2)
        self.cog._refresh_room_message = AsyncMock(side_effect=refresh)
        await self.cog.on_raw_message_edit(SimpleNamespace(
            guild_id=1, channel_id=10, message_id=100, data={"content": "New text"},
        ))
        self.cog._refresh_room_message.assert_awaited_once()

    async def test_reconnect_retries_latest_edit_generation(self):
        key = (1, 10, 100)
        self.store.list_pending_room_edits.return_value = [key]
        self.cog._room_versions[key] = 4
        self.cog._refresh_room_message = AsyncMock()
        await self.cog._retry_pending_room_edits()
        self.cog._refresh_room_message.assert_awaited_once_with(*key, version=5)

    async def test_failed_edit_remains_pending_and_stale_success_cannot_clear_new_edit(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 2
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True, room_id=1))
        self.message.webhook_id = None
        self.message.author.bot = False
        self.message.author.id = 123
        self.destination.fetch_message = AsyncMock(return_value=self.message)
        self.store.get_user = AsyncMock(return_value=SimpleNamespace(opt_out=False))
        self.store.list_translation_room_channels = AsyncMock(return_value=[self.member])
        self.cog._broadcast_room_message = AsyncMock(return_value=False)
        await self.cog._refresh_room_message(*key, version=2)
        self.store.finish_pending_room_edit.assert_not_awaited()

        async def newer_edit(*args, **kwargs):
            self.cog._room_versions[key] = 3
            return True
        self.cog._broadcast_room_message.side_effect = newer_edit
        await self.cog._refresh_room_message(*key, version=2)
        self.store.finish_pending_room_edit.assert_not_awaited()
        self.cog._broadcast_room_message.side_effect = None
        self.cog._broadcast_room_message.return_value = True
        await self.cog._refresh_room_message(*key, version=3)
        self.store.finish_pending_room_edit.assert_awaited_once_with(*key)

    async def test_failed_surplus_removal_does_not_report_edit_success(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        self.store.get_bridge_message_links_for_destination.return_value = [
            SimpleNamespace(translated_message_id=501), SimpleNamespace(translated_message_id=502),
        ]
        self.webhook.delete_message.side_effect = RuntimeError("Discord unavailable")
        self.original.delete.side_effect = PermissionError("Missing Manage Messages")
        self.assertFalse(await self.cog._safe_send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Short", translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        ))
        self.store.replace_bridge_message_links.assert_not_awaited()

    async def test_missing_source_clears_pending_edit_without_creating_copy(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 2
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True))
        error = FileNotFoundError("deleted")
        error.code = 10008
        self.destination.fetch_message = AsyncMock(side_effect=error)
        await self.cog._refresh_room_message(*key, version=2)
        self.store.finish_pending_room_edit.assert_awaited_once_with(*key)
        self.webhook.send.assert_not_awaited()

    async def test_resumed_session_recovers_deletes_before_edits(self):
        steps = []
        async def deletions():
            steps.append("delete")
        async def edits():
            steps.append("edit")
        self.cog._retry_pending_room_deletions = AsyncMock(side_effect=deletions)
        self.cog._retry_pending_room_edits = AsyncMock(side_effect=edits)
        await self.cog.on_resumed()
        self.assertEqual(steps, ["delete", "edit"])

    async def test_edit_arriving_during_first_send_reuses_same_message_id(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        self.store.get_bridge_message_links_for_destination.return_value = []
        entered = asyncio.Event()
        release = asyncio.Event()

        async def send(**kwargs):
            entered.set()
            await release.wait()
            return SimpleNamespace(id=501)

        async def map_links(*args):
            self.store.get_bridge_message_links_for_destination.return_value = [
                SimpleNamespace(translated_message_id=value) for value in args[-1]
            ]

        self.webhook.send.side_effect = send
        self.store.replace_bridge_message_links.side_effect = map_links
        original = asyncio.create_task(self.cog._safe_send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Old", translated=False,
            prepared_attachments=(), version=1,
        ))
        await entered.wait()
        self.cog._room_versions[key] = 2
        updated = asyncio.create_task(self.cog._safe_send_pretranslated_room_copy(
            self.message, None, self.member, rendered="New", translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        ))
        await asyncio.sleep(0)
        self.webhook.edit_message.assert_not_awaited()
        release.set()
        self.assertFalse(await original)
        self.assertTrue(await updated)
        self.webhook.send.assert_awaited_once()
        self.webhook.delete_message.assert_not_awaited()
        self.webhook.edit_message.assert_awaited_once_with(
            501, content="New", allowed_mentions=None, attachments=[],
        )

    async def test_removed_destination_is_rejected_before_delivery(self):
        self.store.room_route_active.return_value = False
        result = await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Do not disclose", translated=False,
            prepared_attachments=(),
        )
        self.assertFalse(result)
        self.webhook.send.assert_not_awaited()
        self.store.room_route_active.assert_awaited_once_with(1, 10, 20, 1, "ko")

    async def test_unlinked_destination_cannot_receive_background_refinement(self):
        self.cog._room_versions[(1, 10, 100)] = 1
        self.store.room_route_active.return_value = False
        result = SimpleNamespace(translated="Old translation", source="en", target="ko", engine="google nmt")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(), version_key=(1, 10, 100), version=1,
            metric="room_final_quality", pipeline_started=0,
        )
        self.webhook.edit_message.assert_not_awaited()

    async def test_route_removed_during_preparation_prevents_send(self):
        self.store.room_route_active.side_effect = [True, False, False]
        self.assertFalse(await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Do not disclose", translated=False,
            prepared_attachments=(),
        ))
        self.webhook.send.assert_not_awaited()

    async def test_partial_send_failure_keeps_confirmed_ids_for_recovery(self):
        self.store.get_bridge_message_links_for_destination.return_value = []
        self.webhook.send.side_effect = [SimpleNamespace(id=501), RuntimeError("Discord connection interrupted")]
        with self.assertRaises(RuntimeError):
            await self.cog._send_pretranslated_room_copy(
                self.message, None, self.member, rendered="x" * 2100, translated=False,
                prepared_attachments=(),
            )
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501])
        self.store.mark_pending_room_edit.assert_awaited_once_with(1, 10, 100)
        self.webhook.delete_message.assert_not_awaited()

    async def test_ambiguous_upload_failure_does_not_trigger_blind_repost(self):
        error = RuntimeError("upstream response lost")
        error.status = 502
        self.webhook.send.side_effect = error
        attachment = PreparedAttachment("image.png", False, "https://example.org/image.png", b"image")
        with self.assertRaises(RuntimeError):
            await self.cog._send_pretranslated_room_copy(
                self.message, None, self.member, rendered="Image", translated=False,
                prepared_attachments=(attachment,),
            )
        self.webhook.send.assert_awaited_once()

    async def test_recovery_does_not_broadcast_edit_after_room_scope_changes(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 2
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True, room_id=1))
        self.message.webhook_id = None
        self.message.author.bot = False
        self.message.author.id = 123
        self.destination.fetch_message = AsyncMock(return_value=self.message)
        self.store.get_user = AsyncMock(return_value=SimpleNamespace(opt_out=False))
        self.store.list_translation_room_channels = AsyncMock(return_value=[self.member])
        self.store.pending_room_edit_scope_matches.return_value = False
        self.cog._broadcast_room_message = AsyncMock()
        await self.cog._refresh_room_message(*key, version=2)
        self.cog._broadcast_room_message.assert_not_awaited()
        self.store.finish_pending_room_edit.assert_awaited_once_with(*key)

    async def test_edit_uses_exact_historical_webhook_without_reposting(self):
        error = FileNotFoundError("wrong webhook")
        error.code = 10008
        self.webhook.edit_message.side_effect = error
        historical = SimpleNamespace(edit_message=AsyncMock())
        self.destination.fetch_message = AsyncMock(return_value=SimpleNamespace(webhook_id=42))
        self.bot.bridge_webhooks.find_owned.return_value = historical
        self.assertTrue(await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Updated", translated=False,
            prepared_attachments=(), replace_existing=True,
        ))
        self.bot.bridge_webhooks.find_owned.assert_awaited_once_with(self.destination, 42)
        historical.edit_message.assert_awaited_once_with(501, content="Updated", allowed_mentions=None, attachments=[])
        self.webhook.send.assert_not_awaited()
        self.original.delete.assert_not_awaited()

    async def test_deleted_webhook_copy_replaced_only_after_channel_delete(self):
        error = FileNotFoundError("webhook deleted")
        error.code = 10015
        self.webhook.edit_message.side_effect = error
        self.destination.fetch_message = AsyncMock(return_value=SimpleNamespace(webhook_id=42))
        self.webhook.send.return_value = SimpleNamespace(id=502)
        async def send(**kwargs):
            self.original.delete.assert_awaited_once()
            return SimpleNamespace(id=502)
        self.webhook.send.side_effect = send
        self.assertTrue(await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Updated", translated=False,
            prepared_attachments=(), replace_existing=True,
        ))
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [502])
        await self.cog._handle_room_delete(1, 20, 501)
        self.original.delete.assert_awaited_once()

    async def test_missing_copy_confirmed_by_channel_cascades_without_repost(self):
        error = FileNotFoundError("unknown message")
        error.code = 10008
        self.webhook.edit_message.side_effect = error
        self.destination.fetch_message = AsyncMock(side_effect=error)
        self.assertFalse(await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Updated", translated=False,
            prepared_attachments=(), replace_existing=True,
        ))
        self.original.delete.assert_awaited_once()
        self.webhook.send.assert_not_awaited()
        self.store.mark_pending_room_deletion.assert_awaited_once_with(1, 10, 100, True)

    async def test_webhook_notfound_delete_uses_channel_fallback(self):
        self._linked_group()
        error = FileNotFoundError("unknown message for this webhook")
        error.code = 10008
        self.webhook.delete_message.side_effect = error
        await self.cog._handle_room_delete(1, 10, 100)
        self.assertEqual(self.original.delete.await_count, 2)
        self.store.finish_pending_room_deletion.assert_awaited_once_with(1, 10, 100)

    async def test_refinement_defers_orphaned_webhook_repair_to_source_edit(self):
        self.cog._room_versions[(1, 10, 100)] = 1
        error = FileNotFoundError("webhook deleted")
        error.code = 10015
        self.webhook.edit_message.side_effect = error
        self.destination.fetch_message = AsyncMock(return_value=SimpleNamespace(webhook_id=42))
        result = SimpleNamespace(translated="Updated", source="en", target="ko", engine="google nmt")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(), version_key=(1, 10, 100), version=1,
            metric="room_final_quality", pipeline_started=0,
        )
        self.store.mark_pending_room_edit.assert_awaited_once_with(1, 10, 100)
        self.original.delete.assert_not_awaited()
        self.webhook.send.assert_not_awaited()

    async def test_shrinking_old_webhook_parts_falls_back_to_channel_delete(self):
        self.cog._room_versions[(1, 10, 100)] = 2
        self.store.get_bridge_message_links_for_destination.return_value = [
            SimpleNamespace(translated_message_id=501), SimpleNamespace(translated_message_id=502),
        ]
        error = FileNotFoundError("wrong webhook")
        error.code = 10008
        self.webhook.delete_message.side_effect = error
        self.assertTrue(await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Short", translated=False,
            prepared_attachments=(), version=2, replace_existing=True,
        ))
        self.original.delete.assert_awaited_once()
        self.store.replace_bridge_message_links.assert_awaited_once_with(1, 10, 100, 20, [501])
        await self.cog._handle_room_delete(1, 20, 502)
        self.original.delete.assert_awaited_once()

    async def test_queued_delivery_claims_exact_destination_before_send(self):
        from translator_bot.db import RoomDelivery
        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 0, 0)
        self.store.claim_room_delivery.return_value = delivery
        self.store.finish_mapped_room_delivery.return_value = True
        async def send(**kwargs):
            self.store.claim_room_delivery.assert_awaited_once()
            self.store.room_delivery_scope_active.assert_awaited_once_with(delivery)
            return SimpleNamespace(id=501)
        self.webhook.send.side_effect = send
        self.assertTrue(await self.cog._deliver_queued_room_copy(
            self.message, None, self.member, delivery, rendered="Translated",
            translated=False, prepared_attachments=(),
        ))
        self.assertEqual(self.store.claim_room_delivery.await_args.args[-1], delivery.key)
        self.store.finish_mapped_room_delivery.assert_awaited_once_with(delivery.key)
        self.store.mark_room_delivery_uncertain.assert_not_awaited()

    async def test_pause_during_claim_preparation_never_sends(self):
        from translator_bot.db import RoomDelivery
        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 0, 0)
        self.store.claim_room_delivery.return_value = delivery
        async def prepare(*args):
            self.bot.guild_access_allowed = lambda _: False
            return True
        self.store.prepare_room_delivery_parts.side_effect = prepare
        self.assertFalse(await self.cog._deliver_queued_room_copy(
            self.message, None, self.member, delivery, rendered="Translated",
            translated=False, prepared_attachments=(),
        ))
        self.webhook.send.assert_not_awaited()
        self.store.retry_room_delivery.assert_awaited_once()
        self.store.mark_room_delivery_uncertain.assert_not_awaited()

    async def test_pause_during_live_route_read_rejects_stale_result(self):
        async def route(*args):
            self.bot.guild_access_allowed = lambda _: False
            return True
        self.store.room_route_active.side_effect = route
        self.assertFalse(await self.cog._room_route_active((1, 10, 100), 20, 1, "ko"))

    async def test_queued_delivery_without_claim_never_sends(self):
        from translator_bot.db import RoomDelivery
        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 0, 0)
        self.store.claim_room_delivery.return_value = None
        self.assertFalse(await self.cog._deliver_queued_room_copy(
            self.message, None, self.member, delivery, rendered="Translated",
            translated=False, prepared_attachments=(),
        ))
        self.webhook.send.assert_not_awaited()
        self.store.mark_room_delivery_uncertain.assert_not_awaited()

    async def test_queued_ambiguous_response_is_quarantined(self):
        from translator_bot.db import RoomDelivery
        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 0, 0)
        self.store.claim_room_delivery.return_value = delivery
        self.webhook.send.side_effect = RuntimeError("response lost")
        self.assertFalse(await self.cog._deliver_queued_room_copy(
            self.message, None, self.member, delivery, rendered="Translated",
            translated=False, prepared_attachments=(),
        ))
        self.store.mark_room_delivery_uncertain.assert_awaited_once_with(delivery.key)
        self.store.retry_room_delivery.assert_not_awaited()

    async def test_foreign_language_unavailable_is_not_posted(self):
        from unittest.mock import Mock
        room = SimpleNamespace(enabled=True, primary_channel_id=10, primary_language="en")
        members = [SimpleNamespace(channel_id=10, language="en", enabled=True),
                   SimpleNamespace(channel_id=20, language="ko", enabled=True)]
        self.bot.settings.passive_min_chars = 2
        self.bot.settings.first_visible_soft_deadline_seconds = 0.1
        self.bot.app_emojis.prewarm = AsyncMock()
        self.cog._prepare_room_attachments = AsyncMock(return_value=())
        self.cog._safe_send_pretranslated_room_copy = AsyncMock()
        self.cog._finish_room_message = AsyncMock()
        self.cog._resolve_room_source_language = AsyncMock(return_value=SimpleNamespace(
            language="en", method="test", confidence=None, margin=None,
        ))
        self.bot.engine.should_refine_room_message = Mock(return_value=False)
        result = SimpleNamespace(translated="Original text", source="en", target="ko", engine="Original-language safety mirror")
        self.bot.engine.start_translate_many_fast = Mock(return_value=SimpleNamespace(
            final_task=asyncio.create_task(asyncio.sleep(0)), snapshot=lambda: {"ko": result},
        ))
        self.assertFalse(await self.cog._broadcast_room_message(self.message, room, members))
        self.cog._safe_send_pretranslated_room_copy.assert_not_awaited()

    async def test_explicit_send_rejection_is_retryable(self):
        from translator_bot.db import RoomDelivery
        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 1, 0)
        self.store.claim_room_delivery.return_value = delivery
        error = RuntimeError("bad request")
        error.status = 400
        self.webhook.send.side_effect = error
        self.assertFalse(await self.cog._deliver_queued_room_copy(
            self.message, None, self.member, delivery, rendered="Translated",
            translated=False, prepared_attachments=(),
        ))
        self.store.retry_room_delivery.assert_awaited_once()
        self.store.mark_room_delivery_uncertain.assert_not_awaited()

    async def test_failure_after_accepted_send_is_not_classified_as_rejection(self):
        from translator_bot.db import RoomDelivery
        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 1, 0)
        self.store.claim_room_delivery.return_value = delivery
        error = RuntimeError("later operation failed")
        error.status = 400
        self.store.acknowledge_room_delivery_part.side_effect = error
        self.assertFalse(await self.cog._deliver_queued_room_copy(
            self.message, None, self.member, delivery, rendered="Translated",
            translated=False, prepared_attachments=(),
        ))
        self.store.mark_room_delivery_uncertain.assert_awaited_once_with(delivery.key)
        self.store.retry_room_delivery.assert_not_awaited()

    async def test_late_translation_reused_without_another_provider_call(self):
        from unittest.mock import Mock
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        result = SimpleNamespace(translated="늦은 번역", source="en", target="ko", engine="gemini")
        self.cog._remember_room_results(self.message, key, 1, {"ko": result})
        room = SimpleNamespace(enabled=True, primary_channel_id=10, primary_language="en")
        members = [SimpleNamespace(channel_id=10, language="en", enabled=True),
                   SimpleNamespace(channel_id=20, language="ko", enabled=True)]
        self.bot.app_emojis.prewarm = AsyncMock()
        self.cog._prepare_room_attachments = AsyncMock(return_value=())
        self.cog._safe_send_pretranslated_room_copy = AsyncMock(return_value=True)
        self.cog._resolve_room_source_language = AsyncMock(return_value=SimpleNamespace(
            language="en", method="test", confidence=None, margin=None,
        ))
        self.bot.engine.start_translate_many_fast = Mock()
        self.assertTrue(await self.cog._broadcast_room_message(self.message, room, members, version=1))
        self.bot.engine.start_translate_many_fast.assert_not_called()
        self.assertEqual(self.cog._safe_send_pretranslated_room_copy.await_args.kwargs["rendered"], "늦은 번역")

    async def test_stale_late_result_cannot_populate_new_generation(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 2
        result = SimpleNamespace(translated="Old", source="en", target="ko", engine="gemini")
        self.cog._remember_room_results(self.message, key, 1, {"ko": result})
        self.assertIsNone(self.cog._room_translation_cache.get((key, 1, self.message.content, "ko")))

    async def test_dispatcher_integrates_real_outbox_and_native_sender(self):
        import tempfile
        from unittest.mock import Mock
        from translator_bot.db import LocalStore, StateStore

        with tempfile.TemporaryDirectory() as directory:
            local = LocalStore(Path(directory) / "state.sqlite3")
            store = StateStore(local, "discord", "en", 60)
            await store.initialize()
            local.link_translation_channel_sync(1, 10, 20, "ko", 99)
            local.link_translation_channel_sync(1, 10, 30, "es", 99)
            self.bot.store = store
            self.message.author.id = 123
            self.message.author.bot = False
            self.message.webhook_id = None
            self.destination.fetch_message = AsyncMock(return_value=self.message)
            self.bot.app_emojis.prewarm = AsyncMock()
            self.bot.settings.first_visible_soft_deadline_seconds = 0.1
            self.cog._prepare_room_attachments = AsyncMock(return_value=())
            self.cog._resolve_room_source_language = AsyncMock(return_value=SimpleNamespace(
                language="en", method="test", confidence=None, margin=None,
            ))
            self.bot.engine.should_refine_room_message = Mock(return_value=False)
            results = {
                "ko": SimpleNamespace(translated="번역", source="en", target="ko", engine="Google NMT"),
                "es": SimpleNamespace(translated="Original text", source="en", target="es", engine="Original-language safety mirror"),
            }
            self.bot.engine.start_translate_many_fast = Mock(return_value=SimpleNamespace(
                final_task=asyncio.create_task(asyncio.sleep(0)), snapshot=lambda: results,
            ))
            key = (1, 10, 100)
            self.assertEqual(await store.enqueue_room_deliveries(*key), 2)
            ready = await store.ready_room_deliveries(time.time())
            await self.cog._dispatch_room_batch(key, ready)
            self.bot.engine.start_translate_many_fast.assert_called_once()
            self.assertEqual(set(self.bot.engine.start_translate_many_fast.call_args.args[1]), {"ko", "es"})
            self.webhook.send.assert_awaited_once()
            self.assertEqual(self.webhook.send.await_args.kwargs["content"], "번역")
            remaining = await store.list_room_deliveries()
            self.assertEqual([(row.destination_channel_id, row.state) for row in remaining], [(30, "pending")])
            self.assertEqual(remaining[0].attempts, 1)
            links = await store.get_bridge_message_links(*key)
            self.assertEqual([(link.destination_channel_id, link.translated_message_id) for link in links], [(20, 501)])

    async def test_source_deleted_before_first_copy_cancels_real_outbox(self):
        import tempfile
        from translator_bot.db import LocalStore, StateStore

        with tempfile.TemporaryDirectory() as directory:
            local = LocalStore(Path(directory) / "state.sqlite3")
            store = StateStore(local, "discord", "en", 60)
            await store.initialize()
            local.link_translation_channel_sync(1, 10, 20, "ko", 99)
            self.bot.store = store
            key = (1, 10, 100)
            self.assertEqual(await store.enqueue_room_deliveries(*key), 1)
            await self.cog._handle_room_delete(*key)
            self.assertEqual(await store.list_room_deliveries(), [])
            self.webhook.send.assert_not_awaited()

    async def test_queued_multipart_acknowledges_first_before_second_request(self):
        from translator_bot.db import RoomDelivery
        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 0, 0)
        self.store.claim_room_delivery.return_value = delivery
        self.store.finish_mapped_room_delivery.return_value = True
        async def send(**kwargs):
            if self.webhook.send.await_count == 1:
                return SimpleNamespace(id=501)
            self.store.acknowledge_room_delivery_part.assert_awaited_once_with(delivery.key, 0, 501)
            return SimpleNamespace(id=502)
        self.webhook.send.side_effect = send
        self.assertTrue(await self.cog._deliver_queued_room_copy(
            self.message, None, self.member, delivery, rendered="x" * 2100,
            translated=False, prepared_attachments=(),
        ))
        self.store.prepare_room_delivery_parts.assert_awaited_once_with(delivery.key, 2)
        self.store.acknowledge_room_delivery_part.assert_awaited_with(delivery.key, 1, 502)
        self.store.replace_bridge_message_links.assert_not_awaited()

    async def test_recovery_does_not_invalidate_active_initial_dispatch(self):
        key = (1, 10, 100)
        self.store.list_pending_room_edits.return_value = [key]
        self.cog._room_versions[key] = 2
        self.cog._room_dispatch_jobs[key] = object()
        self.cog._refresh_room_message = AsyncMock()
        await self.cog._retry_pending_room_edits()
        self.cog._refresh_room_message.assert_not_awaited()
        self.assertEqual(self.cog._room_versions[key], 2)

    async def test_autonomous_recovery_wakes_dispatcher_without_admin(self):
        self.store.reconcile_room_deliveries.return_value = (1, 2)
        await self.cog._reconcile_room_deliveries()
        self.store.reconcile_room_deliveries.assert_awaited_once()
        self.assertTrue(self.cog._room_dispatch_wake.is_set())

    async def test_terminal_destination_does_not_get_refinement(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        self.store.terminal_room_destinations.return_value = {20}
        result = SimpleNamespace(translated="Changed", source="en", target="ko", engine="gemini")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(), version_key=key, version=1, metric="test", pipeline_started=time.perf_counter(),
        )
        self.webhook.send.assert_not_awaited()
        self.webhook.edit_message.assert_not_awaited()

    async def test_edit_never_backfills_newly_linked_or_unmapped_channels(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 2
        room = SimpleNamespace(enabled=True, room_id=1)
        self.store.get_translation_room_for_channel = AsyncMock(return_value=room)
        self.message.webhook_id = None
        self.message.author.bot = False
        self.message.author.id = 123
        self.destination.fetch_message = AsyncMock(return_value=self.message)
        self.store.get_user = AsyncMock(return_value=SimpleNamespace(opt_out=False))
        members = [SimpleNamespace(channel_id=cid, enabled=True) for cid in (10, 20, 30)]
        self.store.list_translation_room_channels = AsyncMock(return_value=members)
        self.store.get_bridge_message_links.return_value = [SimpleNamespace(destination_channel_id=20)]
        self.cog._broadcast_room_message = AsyncMock(return_value=True)
        await self.cog._refresh_room_message(*key, version=2)
        self.assertEqual(self.cog._broadcast_room_message.await_args.args[2], members[:2])

    async def test_edit_unknown_channel_does_not_cascade_delete(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 2
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True))
        error = FileNotFoundError("unknown channel")
        error.code = 10003
        self.destination.fetch_message = AsyncMock(side_effect=error)
        self.cog._handle_room_delete = AsyncMock()
        await self.cog._refresh_room_message(*key, version=2)
        self.cog._handle_room_delete.assert_not_awaited()
        self.store.finish_pending_room_edit.assert_not_awaited()

    async def test_early_edit_does_not_drop_initial_intake_or_cache_stale_content(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 2
        self.cog._room_context = {}
        self.bot.user = SimpleNamespace(id=999)
        self.bot.settings.max_translation_chars = 4000
        self.bot.settings.qwen_context_messages = 0
        self.message.webhook_id = None
        self.message.author.bot = False
        self.message.author.id = 123
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True, room_id=1))
        self.store.get_user = AsyncMock(return_value=SimpleNamespace(opt_out=False))
        self.store.enqueue_room_deliveries = AsyncMock(return_value=1)
        await self.cog.on_message(self.message)
        self.store.enqueue_room_deliveries.assert_awaited_once_with(*key)
        self.assertIsNone(self.cog._room_dispatch_inputs.get(key))
        self.assertEqual(self.cog._room_versions[key], 2)
        self.assertTrue(self.cog._room_dispatch_wake.is_set())

    async def test_webhook_timeout_quarantines_claim_without_blind_retry(self):
        from unittest.mock import patch
        from translator_bot.db import RoomDelivery

        delivery = RoomDelivery(1, 10, 100, 20, 1, "ko", "src", "dst", "pending", 1, 0)
        self.store.claim_room_delivery.return_value = delivery
        original_timeout = asyncio.timeout

        async def slow_send(**kwargs):
            await asyncio.sleep(10)

        self.webhook.send.side_effect = slow_send
        with patch.object(asyncio, "timeout", side_effect=lambda _: original_timeout(0.01)):
            self.assertFalse(await self.cog._deliver_queued_room_copy(
                self.message, None, self.member, delivery, rendered="Translated",
                translated=False, prepared_attachments=(),
            ))
        self.store.mark_room_delivery_uncertain.assert_awaited_once_with(delivery.key)
        self.store.retry_room_delivery.assert_not_awaited()
        self.store.acknowledge_room_delivery_part.assert_not_awaited()

    def _reply_parent(self):
        self.message.reference = SimpleNamespace(
            channel_id=10, guild_id=1, message_id=101,
            resolved=SimpleNamespace(content="Foreign source text", webhook_id=None,
                                     author=SimpleNamespace(display_name="friend")),
        )
        del self.cog._room_reply_preview

    async def test_reply_without_local_parent_uses_neutral_header_only(self):
        self._reply_parent()
        self.store.get_bridge_message_links_for_destination.return_value = []
        preview = await self.cog._room_reply_preview(self.message, 20, 1, "ko")
        self.assertEqual(preview, ReplyPreview("friend", None, "…"))
        self.assertNotIn("Foreign source", room_description("답장", preview))
        self.assertNotIn("/channels/", room_description("답장", preview))
        self.assertEqual(room_body(room_description("답장", preview)), "답장")

    async def test_reply_uses_local_parent_excerpt_and_jump(self):
        self._reply_parent()
        self.store.get_bridge_message_links_for_destination.return_value = [
            SimpleNamespace(part_index=0, translated_message_id=499),
        ]
        self.destination.fetch_message = AsyncMock(return_value=SimpleNamespace(
            content="이전 메시지", webhook_id=42, embeds=[],
            author=SimpleNamespace(display_name="friend"),
        ))
        preview = await self.cog._room_reply_preview(self.message, 20, 1, "ko")
        self.assertEqual(preview, ReplyPreview("friend", "https://discord.com/channels/1/20/499", "이전 메시지"))
        self.destination.fetch_message.assert_awaited_once_with(499)

    async def test_reply_from_translated_copy_points_to_original_in_destination(self):
        self._reply_parent()
        self.store.get_bridge_origin_for_translated.return_value = SimpleNamespace(
            origin_channel_id=20, origin_message_id=777, destination_channel_id=10,
        )
        self.destination.fetch_message = AsyncMock(return_value=SimpleNamespace(
            content="원본", webhook_id=None, author=SimpleNamespace(display_name="friend"),
        ))
        preview = await self.cog._room_reply_preview(self.message, 20, 1, "ko")
        self.assertEqual(preview.url, "https://discord.com/channels/1/20/777")
        self.assertEqual(preview.excerpt, "원본")

    async def test_cross_channel_reference_never_fetches_or_quotes_parent(self):
        self._reply_parent()
        self.message.reference.channel_id = 999
        self.assertIsNone(await self.cog._room_reply_preview(self.message, 20, 1, "ko"))
        self.store.get_bridge_origin_for_translated.assert_not_awaited()

    async def test_stale_parent_route_does_not_expose_old_copy(self):
        self._reply_parent()
        self.store.room_route_active.return_value = False
        preview = await self.cog._room_reply_preview(self.message, 20, 1, "ko")
        self.assertIsNone(preview.url)
        self.assertEqual(preview.excerpt, "…")
        self.store.get_bridge_message_links_for_destination.assert_not_awaited()

    async def test_native_attachment_keeps_alt_text_and_spoiler(self):
        self.message.flags = SimpleNamespace(suppress_notifications=True, suppress_embeds=True)
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="Photo", translated=False,
            prepared_attachments=(PreparedAttachment("photo.png", True, "https://cdn.example/photo.png", b"image", "A sunset"),),
        )
        kwargs = self.webhook.send.await_args.kwargs
        self.assertTrue(kwargs["silent"])
        self.assertTrue(kwargs["suppress_embeds"])
        self.assertTrue(kwargs["files"][0].spoiler)
        self.assertEqual(kwargs["files"][0].description, "A sunset")
        kwargs["files"][0].close()

    async def test_spoiler_fallback_remains_hidden_and_does_not_unfurl(self):
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="", translated=False,
            prepared_attachments=(PreparedAttachment("private.png", True, "https://cdn.example/private.png", None),),
        )
        kwargs = self.webhook.send.await_args.kwargs
        self.assertTrue(kwargs["suppress_embeds"])
        self.assertEqual(kwargs["content"], "||📎 [private.png](<https://cdn.example/private.png>)||")

    async def test_refinement_keeps_actual_fallback_after_upload_rejection(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        item = PreparedAttachment("photo.png", False, "https://cdn.example/photo.png", b"image")
        rejection = RuntimeError("upload rejected")
        rejection.status = 413
        self.webhook.send.side_effect = [rejection, SimpleNamespace(id=501)]
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="First", translated=False,
            prepared_attachments=(item,), version=1,
        )
        result = SimpleNamespace(translated="Improved", engine="gemini", source="en", target="ko")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(item,), version_key=key, version=1,
            metric="room_final_quality", pipeline_started=0,
        )
        self.assertEqual(self.webhook.edit_message.await_args.kwargs["content"], "Improved\nhttps://cdn.example/photo.png")
        self.assertNotIn("attachments", self.webhook.edit_message.await_args.kwargs)

    async def test_refinement_without_media_receipt_preserves_existing_message(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        item = PreparedAttachment("photo.png", False, "https://cdn.example/photo.png", b"image")
        result = SimpleNamespace(translated="Improved", engine="gemini", source="en", target="ko")
        await self.cog._apply_room_translation_updates(
            self.message, [self.member], updates={"ko": result}, current={},
            prepared_attachments=(item,), version_key=key, version=1,
            metric="room_final_quality", pipeline_started=0,
        )
        self.webhook.edit_message.assert_not_awaited()

    def _reaction_fixture(self):
        links = [SimpleNamespace(destination_channel_id=20, translated_message_id=501, part_index=0),
                 SimpleNamespace(destination_channel_id=30, translated_message_id=502, part_index=0)]
        self.store.get_bridge_message_links.return_value = links
        self.store.get_translation_room_for_channel = AsyncMock(return_value=SimpleNamespace(enabled=True, room_id=1))
        self.store.list_translation_room_channels = AsyncMock(return_value=[
            SimpleNamespace(channel_id=cid, language=lang, enabled=True)
            for cid, lang in ((10, "en"), (20, "ko"), (30, "es"))
        ])
        self.cog._resolve_room_reaction_origin = AsyncMock(return_value=(10, 100, 0, links))
        self.bot.user = SimpleNamespace(id=999)
        self.bot.app_emojis.reaction_key = str
        self.bot.app_emojis.reaction_token = AsyncMock(return_value="👍")
        payload = SimpleNamespace(guild_id=1, channel_id=10, message_id=100, emoji="👍")
        messages = {cid: SimpleNamespace(reactions=[], add_reaction=AsyncMock(), remove_reaction=AsyncMock())
                    for cid in (10, 20, 30)}
        self.cog._fetch_room_reaction_message = AsyncMock(side_effect=lambda channel, _: messages[channel])
        return payload, messages

    async def test_reaction_never_reaches_unlinked_destination(self):
        payload, messages = self._reaction_fixture()
        messages[10].reactions = [SimpleNamespace(emoji="👍", count=1, me=False)]
        self.store.room_route_active.side_effect = lambda guild, src, dst, room, language: dst != 30
        await self.cog._sync_room_reaction(payload)
        messages[20].add_reaction.assert_awaited_once_with("👍")
        messages[30].add_reaction.assert_not_awaited()
        self.assertNotIn((30, 502), [call.args for call in self.cog._fetch_room_reaction_message.await_args_list])

    async def test_reaction_from_unlinked_copy_cannot_affect_original(self):
        payload, messages = self._reaction_fixture()
        payload.channel_id = 30
        payload.message_id = 502
        self.store.room_route_active.return_value = False
        await self.cog._sync_room_reaction(payload)
        self.cog._fetch_room_reaction_message.assert_not_awaited()
        messages[10].add_reaction.assert_not_awaited()

    async def test_unavailable_view_does_not_cause_false_reaction_removal(self):
        payload, messages = self._reaction_fixture()
        messages[20].reactions = [SimpleNamespace(emoji="👍", count=1, me=True)]
        self.cog._fetch_room_reaction_message.side_effect = lambda channel, _: None if channel == 30 else messages[channel]
        await self.cog._sync_room_reaction(payload)
        messages[20].remove_reaction.assert_not_awaited()

    async def test_media_only_broadcast_waits_for_bounded_attachment_preparation(self):
        from unittest.mock import Mock
        self.message.content = ""
        self.message.attachments = [SimpleNamespace()]
        prepared = (PreparedAttachment("image.png", False, "https://cdn.example/image.png", b"image"),)
        room = SimpleNamespace(enabled=True, primary_channel_id=10, primary_language="en")
        members = [SimpleNamespace(channel_id=10, language="en", enabled=True),
                   SimpleNamespace(channel_id=20, language="ko", enabled=True)]
        self.bot.app_emojis.prewarm = AsyncMock()
        self.cog._resolve_room_source_language = AsyncMock(return_value=SimpleNamespace(
            language="en", method="test", confidence=None, margin=None,
        ))
        async def prepare(message):
            await asyncio.sleep(0)
            return prepared
        self.cog._prepare_room_attachments = AsyncMock(side_effect=prepare)
        self.cog._safe_send_pretranslated_room_copy = AsyncMock(return_value=True)
        self.bot.engine.start_translate_many_fast = Mock()
        self.assertTrue(await self.cog._broadcast_room_message(self.message, room, members))
        self.assertEqual(self.cog._safe_send_pretranslated_room_copy.await_args.kwargs["prepared_attachments"], prepared)
        self.bot.engine.start_translate_many_fast.assert_not_called()

    def _media_promotion_fixture(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        item = PreparedAttachment("image.png", False, "https://cdn.example/image.png", None)
        recovered = PreparedAttachment(item.filename, item.spoiler, item.url, b"image")
        self.cog._room_media_fallbacks.set((key, 1, 20), (item.url,))
        retained = SimpleNamespace(id=42)
        self.webhook.fetch_message.return_value = SimpleNamespace(
            id=501, content="Current translation\n" + item.url, attachments=[retained],
        )
        self.cog._prepare_room_attachments = AsyncMock(return_value=(recovered,))
        return key, item, retained

    async def test_temporary_attachment_is_promoted_without_retranslation_or_repost(self):
        key, item, retained = self._media_promotion_fixture()
        await self.cog._promote_room_attachments(self.message, [self.member], (item,), key, 1)
        args = self.webhook.edit_message.await_args
        self.assertEqual(args.args, (501,))
        self.assertEqual(args.kwargs["content"], "Current translation")
        self.assertIs(args.kwargs["attachments"][0], retained)
        self.assertEqual(args.kwargs["attachments"][1].filename, "image.png")
        self.assertEqual(self.cog._room_media_fallbacks.get((key, 1, 20)), ())
        self.webhook.send.assert_not_awaited()
        self.store.replace_bridge_message_links.assert_not_awaited()

    async def test_attachment_promotion_failure_keeps_existing_fallback_receipt(self):
        key, item, _ = self._media_promotion_fixture()
        self.webhook.edit_message.side_effect = RuntimeError("upload rejected")
        await self.cog._promote_room_attachments(self.message, [self.member], (item,), key, 1)
        self.assertEqual(self.cog._room_media_fallbacks.get((key, 1, 20)), (item.url,))
        self.webhook.send.assert_not_awaited()

    async def test_attachment_promotion_never_mutates_stale_generation(self):
        key, item, _ = self._media_promotion_fixture()
        self.cog._room_versions[key] = 2
        await self.cog._promote_room_attachments(self.message, [self.member], (item,), key, 1)
        self.cog._prepare_room_attachments.assert_not_awaited()
        self.webhook.edit_message.assert_not_awaited()

    async def test_attachment_promotion_skips_multipart_and_unmapped_suffix(self):
        key, item, _ = self._media_promotion_fixture()
        self.store.get_bridge_message_links_for_destination.return_value = [
            SimpleNamespace(translated_message_id=501), SimpleNamespace(translated_message_id=502),
        ]
        await self.cog._promote_room_attachments(self.message, [self.member], (item,), key, 1)
        self.webhook.fetch_message.assert_not_awaited()
        self.store.get_bridge_message_links_for_destination.return_value = [SimpleNamespace(translated_message_id=501)]
        self.webhook.fetch_message.return_value.content = "Different text"
        await self.cog._promote_room_attachments(self.message, [self.member], (item,), key, 1)
        self.webhook.edit_message.assert_not_awaited()

    async def test_edit_updates_preview_flag_only_when_needed(self):
        self.message.flags = SimpleNamespace(suppress_embeds=True)
        edited = SimpleNamespace(id=501, flags=SimpleNamespace(suppress_embeds=False))
        self.webhook.edit_message.return_value = edited
        copy = SimpleNamespace(webhook_id=42, flags=edited.flags, edit=AsyncMock())
        self.destination.fetch_message = AsyncMock(return_value=copy)
        self.assertTrue(await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="https://example.org", translated=False,
            prepared_attachments=(), replace_existing=True,
        ))
        copy.edit.assert_awaited_once_with(suppress=True)
        self.webhook.send.assert_not_awaited()
        self.destination.fetch_message.reset_mock()
        copy.edit.reset_mock()
        edited.flags.suppress_embeds = True
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="https://example.org", translated=False,
            prepared_attachments=(), replace_existing=True,
        )
        self.destination.fetch_message.assert_not_awaited()

    async def test_preview_flag_can_be_restored_without_reposting(self):
        self.message.flags = SimpleNamespace(suppress_embeds=False)
        edited = SimpleNamespace(id=501, flags=SimpleNamespace(suppress_embeds=True))
        self.webhook.edit_message.return_value = edited
        copy = SimpleNamespace(webhook_id=42, flags=edited.flags, edit=AsyncMock())
        self.destination.fetch_message = AsyncMock(return_value=copy)
        await self.cog._send_pretranslated_room_copy(
            self.message, None, self.member, rendered="https://example.org", translated=False,
            prepared_attachments=(), replace_existing=True,
        )
        copy.edit.assert_awaited_once_with(suppress=False)

    async def test_preview_sync_never_changes_human_message_or_stale_route(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        edited = SimpleNamespace(id=501, flags=SimpleNamespace(suppress_embeds=False))
        copy = SimpleNamespace(webhook_id=None, flags=edited.flags, edit=AsyncMock())
        self.destination.fetch_message = AsyncMock(return_value=copy)
        await self.cog._sync_copy_preview_flag(key, 20, edited, suppress=True, room_id=1, language="ko", version=1)
        copy.edit.assert_not_awaited()
        copy.webhook_id = 42
        self.store.room_route_active.return_value = False
        await self.cog._sync_copy_preview_flag(key, 20, edited, suppress=True, room_id=1, language="ko", version=1)
        copy.edit.assert_not_awaited()

    async def test_flags_only_human_edit_synchronizes_but_unfurl_does_not(self):
        key = (1, 10, 100)
        self.cog._room_versions[key] = 1
        self.cog._refresh_room_message = AsyncMock()
        payload = SimpleNamespace(
            guild_id=1, channel_id=10, message_id=100,
            data={"flags": 4},
            cached_message=SimpleNamespace(flags=SimpleNamespace(suppress_embeds=False)),
        )
        await self.cog.on_raw_message_edit(payload)
        self.cog._refresh_room_message.assert_awaited_once_with(*key, version=2)
        self.cog._refresh_room_message.reset_mock()
        payload.data = {"flags": 0, "embeds": []}
        payload.cached_message = None
        await self.cog.on_raw_message_edit(payload)
        self.cog._refresh_room_message.assert_not_awaited()
