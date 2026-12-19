import unittest

from translator_bot.text_utils import (
    chunk_text, is_translatable_message, protect_discord_tokens, restore_discord_tokens,
    protected_tokens_intact, restore_discord_tokens_strict,
)


class TextUtilsTests(unittest.TestCase):
    def test_protect_restore(self):
        original = "Hello <@123> see https://example.com and `x = 1` <:wave:999>."
        protected = protect_discord_tokens(original)
        self.assertNotIn("https://example.com", protected.text)
        self.assertEqual(restore_discord_tokens(protected.text, protected.replacements), original)

    def test_chunk_limit(self):
        text = ("hello world. " * 1000).strip()
        chunks = chunk_text(text, 300)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= 300 for chunk in chunks))
        self.assertEqual(" ".join(chunks).replace("  ", " "), text.replace("  ", " "))

    def test_chunk_keeps_urls_and_discord_tokens_intact(self):
        tokens = [
            "https://example.org/" + "a" * 38,
            "<@123456789012345678>",
            "<a:wave:123456789012345678>",
            "<t:1234567890:R>",
            "```python\nprint('hello world')\n```",
        ]
        for token in tokens:
            with self.subTest(token=token):
                chunks = chunk_text("x" * 30 + " " + token + " " + "y" * 70, 60)
                self.assertTrue(all(len(chunk) <= 60 for chunk in chunks))
                self.assertTrue(any(token in chunk for chunk in chunks))

    def test_oversized_token_still_respects_message_limit(self):
        text = "https://example.org/" + "x" * 150
        chunks = chunk_text(text, 60)
        self.assertTrue(all(len(chunk) <= 60 for chunk in chunks))
        self.assertEqual("".join(chunks), text)

    def test_translatable(self):
        self.assertTrue(is_translatable_message("hola mundo"))
        self.assertFalse(is_translatable_message("https://example.com"))
        self.assertFalse(is_translatable_message("<@123>"))

    def test_strict_protected_token_integrity(self):
        protected = protect_discord_tokens("hey <@123> see https://example.com <:wave:456>")
        self.assertTrue(protected_tokens_intact(protected.text, protected.replacements))
        restored = restore_discord_tokens_strict(protected.text, protected.replacements)
        self.assertEqual(restored, "hey <@123> see https://example.com <:wave:456>")
        damaged = protected.text.replace("ZXQPH0000QXZ", "missing")
        self.assertFalse(protected_tokens_intact(damaged, protected.replacements))
        self.assertIsNone(restore_discord_tokens_strict(damaged, protected.replacements))


if __name__ == "__main__":
    unittest.main()
