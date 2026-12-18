from __future__ import annotations

import unittest

from translator_bot.room_language import (
    confidence_guess_is_reliable,
    is_ambiguous_chat_noise,
    natural_language_text,
    strong_script_language,
    text_signal_stats,
)


class RoomLanguageResolutionTests(unittest.TestCase):
    def test_distinctive_short_scripts_are_recognized(self):
        self.assertEqual(strong_script_language("ㅋㅋㅋㅋ"), "ko")
        self.assertEqual(strong_script_language("こんにちは"), "ja")
        self.assertEqual(strong_script_language("γεια"), "el")
        self.assertEqual(strong_script_language("สวัสดี"), "th")

    def test_ambiguous_shared_scripts_are_not_forced(self):
        self.assertIsNone(strong_script_language("привет"))  # many Cyrillic languages
        self.assertIsNone(strong_script_language("مرحبا"))   # Arabic/Persian/Urdu/etc.
        self.assertIsNone(strong_script_language("שלום"))    # Hebrew/Yiddish
        self.assertIsNone(strong_script_language("你好"))     # Chinese/Japanese Han ambiguity


    def test_common_chat_noise_is_detected_before_statistical_language_id(self):
        for value in ("hahahaha", "HAHA!!!", "lol", "bruh", "lmao", "gg"):
            with self.subTest(value=value):
                self.assertTrue(is_ambiguous_chat_noise(value))
        self.assertFalse(is_ambiguous_chat_noise("hola"))
        self.assertFalse(is_ambiguous_chat_noise("bonjour"))
        self.assertFalse(is_ambiguous_chat_noise("ㅋㅋㅋㅋ"))

    def test_short_latin_chat_noise_falls_back_to_channel_language(self):
        # Even an implausibly strong probability should not override the configured
        # room fallback for a single tiny Latin token such as laughter or slang.
        self.assertFalse(confidence_guess_is_reliable("hahahaha", 0.99, 0.90))
        self.assertFalse(confidence_guess_is_reliable("lol", 0.99, 0.90))
        self.assertFalse(confidence_guess_is_reliable("bruh", 0.99, 0.90))

    def test_meaningful_foreign_phrase_can_use_confidence_fallback(self):
        self.assertTrue(confidence_guess_is_reliable("hola amigos", 0.90, 0.60))
        self.assertTrue(confidence_guess_is_reliable("bonjour tout le monde", 0.80, 0.45))
        self.assertTrue(confidence_guess_is_reliable("привет друзья", 0.75, 0.35))

    def test_discord_tokens_do_not_pollute_room_detection_signal(self):
        text = "hola <@123> https://example.com `x = 1`"
        natural = natural_language_text(text)
        self.assertIn("hola", natural)
        self.assertNotIn("example.com", natural)
        letters, words, _ = text_signal_stats(text)
        self.assertEqual(letters, 4)
        self.assertEqual(words, 1)


if __name__ == "__main__":
    unittest.main()
