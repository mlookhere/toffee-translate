import unittest
from types import SimpleNamespace

from translator_bot.room_presentation import (
    ReplyPreview, attachment_fallback, profile_link, reply_excerpt,
    room_author_name, room_body, room_chunks, room_description, room_message_text,
)


class RoomPresentationTests(unittest.TestCase):
    def test_plain_text_does_not_gain_profile_link_or_embed(self):
        self.assertEqual(room_description("안녕하세요"), "안녕하세요")
        self.assertEqual(room_description(""), "")

    def test_reply_appears_above_plain_body_and_is_not_translated_again(self):
        reply = ReplyPreview("original [author]", "https://discord.com/channels/1/2/3", "Hello there")
        description = room_description("번역된 메시지", reply)
        self.assertTrue(description.startswith("↪ [original \\[author\\]](https://discord.com/channels/1/2/3)\n> Hello there\n\n"))
        self.assertTrue(description.endswith("번역된 메시지"))
        self.assertEqual(reply_excerpt(description), "번역된 메시지")
        self.assertEqual(room_body(description), "번역된 메시지")

    def test_neutral_reply_header_is_removable_and_does_not_link_elsewhere(self):
        preview = ReplyPreview("friend [name]", None, "…")
        text = room_description("답장", preview)
        self.assertNotIn("https://", text)
        self.assertEqual(room_body(text), "답장")

    def test_only_first_chunk_gets_reply_header_and_stays_under_limit(self):
        reply = ReplyPreview("nippytime", "https://discord.com/channels/1/2/3", "Hello there")
        chunks = room_chunks("Hello " * 700, reply, 1950)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(chunks[0].startswith("↪ [nippytime]"))
        self.assertTrue(all(len(chunk) <= 1950 for chunk in chunks))
        self.assertTrue(all(not chunk.startswith("↪") for chunk in chunks[1:]))
        self.assertEqual("".join(room_body(chunk) for chunk in chunks).replace(" ", ""), ("Hello " * 700).replace(" ", ""))

    def test_right_click_translate_reads_plain_webhook_copy_without_reply_header(self):
        reply = ReplyPreview("parent", "https://discord.com/channels/1/2/3", "original text")
        message = SimpleNamespace(
            content=room_description("Translated response", reply), webhook_id=555, embeds=[],
            author=SimpleNamespace(display_name="nippytime"),
        )
        self.assertEqual(room_message_text(message), "Translated response")
        self.assertEqual(room_author_name(message), "nippytime")

    def test_human_original_is_unchanged_even_when_it_starts_with_reply_like_text(self):
        text = "↪ [parent](https://discord.com/channels/1/2/3)\n> hi\n\nActual message"
        message = SimpleNamespace(content=text, webhook_id=None)
        self.assertEqual(room_message_text(message), text)

    def test_old_embed_only_copies_still_support_manual_translate_and_reply_preview(self):
        reply = ReplyPreview("parent", "https://discord.com/channels/1/2/3", "original text")
        embed = SimpleNamespace(
            description=room_description("Old translated response", reply),
            author=SimpleNamespace(name="nippytime", url=profile_link(12345)),
        )
        message = SimpleNamespace(
            content="", webhook_id=555, embeds=[embed],
            author=SimpleNamespace(display_name="ToffeeTranslate"),
        )
        self.assertEqual(room_message_text(message), "Old translated response")
        self.assertEqual(room_author_name(message), "nippytime")

    def test_normal_link_embed_is_not_used_as_translation_body(self):
        message = SimpleNamespace(
            content="", webhook_id=555,
            embeds=[SimpleNamespace(description="Do not translate", author=SimpleNamespace(url="https://example.org"))],
            author=SimpleNamespace(display_name="Another webhook"),
        )
        self.assertEqual(room_message_text(message), "")
        self.assertEqual(room_author_name(message), "Another webhook")

    def test_media_urls_are_bare_to_allow_native_previews(self):
        self.assertEqual(attachment_fallback("photo.PNG", "https://cdn.example/photo.png"), "https://cdn.example/photo.png")
        self.assertEqual(attachment_fallback("clip.mp4", "https://cdn.example/clip.mp4"), "https://cdn.example/clip.mp4")
        self.assertEqual(attachment_fallback("private.png", "https://cdn.example/private.png", spoiler=True),
                         "||📎 [private.png](<https://cdn.example/private.png>)||")
        self.assertEqual(attachment_fallback("document.pdf", "https://cdn.example/doc.pdf"),
                         "📎 [document.pdf](https://cdn.example/doc.pdf)")

    def test_reply_excerpt_supports_old_profile_links_and_media_only(self):
        self.assertEqual(reply_excerpt("↗ [Profile](https://discord.com/users/123)\nHi"), "Hi")
        self.assertEqual(reply_excerpt("  \n  "), "Attachment or sticker")
        self.assertEqual(reply_excerpt(" A\n B  "), "A B")
        self.assertEqual(reply_excerpt("abcdefgh", limit=6), "abcde…")


if __name__ == "__main__":
    unittest.main()
