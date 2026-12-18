from __future__ import annotations

from pathlib import Path
import unittest


class ReactionDeliveryTests(unittest.TestCase):
    def test_flag_translation_replies_in_channel_not_dm(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / "src" / "translator_bot" / "cogs" / "listeners.py").read_text(encoding="utf-8")
        self.assertIn("await message.reply(", text)
        self.assertNotIn("await user.send(", text)
        self.assertIn("key = (payload.message_id, target)", text)


if __name__ == "__main__":
    unittest.main()
