from __future__ import annotations

import unittest

from translator_bot.languages import LANGUAGES, MIRROR_COMMON_LANGUAGE_CODES, mirror_language_pages


class MirrorLanguagePickerTests(unittest.TestCase):
    def test_common_dropdown_fits_discord_limit(self):
        # 24 common languages + one "More languages" option = Discord's 25-option limit.
        self.assertLessEqual(len(MIRROR_COMMON_LANGUAGE_CODES) + 1, 25)

    def test_every_supported_language_is_reachable(self):
        pages = mirror_language_pages()
        self.assertTrue(all(1 <= len(page) <= 25 for page in pages))
        reachable = set(MIRROR_COMMON_LANGUAGE_CODES)
        for page in pages:
            reachable.update(lang.code for lang in page)
        self.assertEqual(reachable, {lang.code for lang in LANGUAGES})

    def test_no_language_is_duplicated_across_more_pages(self):
        codes = [lang.code for page in mirror_language_pages() for lang in page]
        self.assertEqual(len(codes), len(set(codes)))
        self.assertTrue(set(codes).isdisjoint(MIRROR_COMMON_LANGUAGE_CODES))


if __name__ == "__main__":
    unittest.main()
