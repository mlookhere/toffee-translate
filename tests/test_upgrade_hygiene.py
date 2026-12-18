from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class UpgradeHygieneTests(unittest.TestCase):
    def test_removed_one_way_mirror_test_is_not_shipped(self):
        self.assertFalse((ROOT / "tests" / "test_channel_mirror.py").exists())

    def test_self_check_cleans_stale_one_way_mirror_test(self):
        text = (ROOT / "scripts" / "self-check.ps1").read_text(encoding="utf-8")
        self.assertIn('tests\\test_channel_mirror.py', text)
        self.assertIn('Remove-Item -Recurse -Force', text)


if __name__ == "__main__":
    unittest.main()
