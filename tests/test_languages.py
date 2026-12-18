import unittest

from translator_bot.languages import (
    DISCORD_LOCALE_TO_LANGUAGE,
    language_from_discord_locale,
    language_name,
    m2m100_code,
    normalize_language,
    resolve_user_target,
)


class LanguageTests(unittest.TestCase):
    def test_aliases(self):
        self.assertEqual(normalize_language("Spanish"), "es")
        self.assertEqual(normalize_language("pt-BR"), "pb")
        self.assertEqual(normalize_language("UA"), "uk")
        self.assertEqual(normalize_language("no"), "nb")
        self.assertEqual(normalize_language("auto"), "auto")
        self.assertEqual(language_name("de"), "German")

    def test_discord_locale_mapping(self):
        self.assertEqual(language_from_discord_locale("en-US"), "en")
        self.assertEqual(language_from_discord_locale("pt-BR"), "pb")
        self.assertEqual(language_from_discord_locale("no"), "nb")
        self.assertEqual(language_from_discord_locale("zh-CN"), "zh")
        self.assertEqual(language_from_discord_locale("zh-TW"), "zt")
        self.assertEqual(language_from_discord_locale("hr"), "hr")
        expected_current_locales = {
            "id", "da", "de", "en-gb", "en-us", "es-es", "es-419", "fr", "hr", "it",
            "lt", "hu", "nl", "no", "pl", "pt-br", "ro", "fi", "sv-se", "vi", "tr", "cs",
            "el", "bg", "ru", "uk", "hi", "th", "zh-cn", "ja", "zh-tw", "ko",
        }
        self.assertEqual(set(DISCORD_LOCALE_TO_LANGUAGE), expected_current_locales)
        self.assertTrue(all(DISCORD_LOCALE_TO_LANGUAGE.values()))

    def test_user_preference_defaults_to_discord_locale(self):
        self.assertEqual(resolve_user_target("discord", "fr"), "fr")
        self.assertEqual(resolve_user_target(None, "de"), "de")
        self.assertEqual(resolve_user_target("client", "ja"), "ja")
        self.assertEqual(resolve_user_target("es", "fr"), "es")

    def test_m2m100_variant_mapping(self):
        self.assertEqual(m2m100_code("pb"), "pt")
        self.assertEqual(m2m100_code("nb"), "no")
        self.assertEqual(m2m100_code("zt"), "zh")
        self.assertEqual(m2m100_code("hr"), "hr")
        self.assertIsNone(m2m100_code("auto"))


if __name__ == "__main__":
    unittest.main()
