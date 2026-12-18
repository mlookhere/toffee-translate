from pathlib import Path
import unittest


class TranslationRoomTests(unittest.TestCase):
    def test_listener_is_bidirectional_multichannel_and_loop_safe(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("get_translation_room_for_channel", text)
        self.assertIn("list_translation_room_channels", text)
        self.assertIn("member.channel_id != message.channel.id", text)
        self.assertIn("if message.webhook_id is not None", text)
        self.assertIn("_translated_reply_url", text)
        self.assertIn("get_bridge_origin_for_translated", text)
        self.assertIn("on_raw_message_edit", text)
        self.assertIn("on_raw_message_delete", text)

    def test_listener_reuploads_media_and_preserves_stickers_and_gif_urls(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("attachment.to_file", text)
        self.assertIn("message.attachments", text)
        self.assertIn("force_attachment_links", text)
        self.assertIn("retrying with attachment links", text)
        self.assertIn("message.stickers", text)
        self.assertIn("allowed_mentions", text)
        self.assertIn("avatar_url", text)
        self.assertIn("username", text)

    def test_admin_requires_webhook_and_file_permissions(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "admin.py").read_text(encoding="utf-8")
        self.assertIn("perms.manage_webhooks", text)
        self.assertIn("perms.attach_files", text)
        self.assertIn("ensure_with_retry", text)
        self.assertIn("English primary", text)

    def test_runtime_permission_warning_names_missing_permissions(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("_missing_room_permissions", text)
        self.assertIn("Manage Webhooks", text)
        self.assertIn("missing=%s", text)

    def test_room_uses_hybrid_per_message_source_resolution(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("_resolve_room_source_language", text)
        self.assertIn("is_ambiguous_chat_noise(content)", text)
        self.assertIn("engine.detect_language(content)", text)
        self.assertIn("strong_script_language(content)", text)
        self.assertIn("engine.detect_language_guess(content)", text)
        self.assertIn('RoomSourceResolution(fallback_language, "channel_fallback")', text)
        self.assertIn("content, target_language, source_language, context=context", text)

    def test_translation_rooms_never_fan_out_into_the_source_channel(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("if member.enabled and member.channel_id != message.channel.id", text)
        self.assertNotIn("destinations.insert(0, source_member)", text)
        self.assertNotIn("same_channel_companion", text)

    def test_source_exclusion_is_enforced_at_delivery_and_refinement(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        delivery = text[text.index("    async def _send_pretranslated_room_copy"):text.index("    async def _send_room_copy")]
        refinement = text[text.index("    async def _apply_room_translation_updates"):text.index("    async def _safe_send_pretranslated_room_copy")]
        self.assertIn("if destination_member.channel_id == message.channel.id:\n            return", delivery)
        self.assertIn("if destination_member.channel_id == message.channel.id:\n                continue", refinement)

    def test_room_copies_are_plain_webhook_messages_with_human_identity(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertNotIn("with_profile_link(", text)
        self.assertNotIn("_room_copy_embed", text)
        self.assertNotIn('username = "ToffeeTranslate"', text)
        self.assertIn('"content": piece or None', text)
        self.assertIn('getattr(message.author, "display_name", None)', text)
        self.assertIn('getattr(message.author, "display_avatar", None)', text)
        self.assertIn('"allowed_mentions": discord.AllowedMentions.none()', text)

    def test_replies_use_inline_preview_above_native_message_body(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("async def _room_reply_preview(", text)
        self.assertIn("room_chunks(body, reply_preview, BRIDGE_CONTENT_LIMIT)", text)
        self.assertIn("self._refresh_room_reply_preview(", text)
        self.assertIn("await webhook.fetch_message(copy_id)", text)
        self.assertIn("current_body = room_body(current_message.content)", text)
        self.assertIn("copy_id, content=updated_content, allowed_mentions=discord.AllowedMentions.none()", text)
        self.assertIn("reply_excerpt(preview_text)", text)
        self.assertIn("room_message_text(preview_message)", text)
        self.assertIn("room_author_name(preview_message)", text)

    def test_source_channel_exclusion_does_not_disable_manual_translation(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "translation.py").read_text(encoding="utf-8")
        self.assertIn('name="Translate"', text)
        self.assertIn("await interaction.followup.send(", text)

    def test_project_is_sqlite_only(self):
        root = Path(__file__).resolve().parents[1]
        requirements = (root / "requirements.txt").read_text(encoding="utf-8").lower()
        app = (root / "src" / "translator_bot" / "app.py").read_text(encoding="utf-8").lower()
        db = (root / "src" / "translator_bot" / "db.py").read_text(encoding="utf-8").lower()
        self.assertNotIn("supabase", requirements)
        self.assertNotIn("supabasemirror", app)
        self.assertNotIn("from supabase", db)
        self.assertIn("local sqlite", db)


if __name__ == "__main__":
    unittest.main()
