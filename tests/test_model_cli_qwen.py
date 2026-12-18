from pathlib import Path
import unittest


class QwenModelCliTests(unittest.TestCase):
    def test_qwen_test_downloads_model_before_prepare(self):
        path = Path(__file__).resolve().parents[1] / "src" / "translator_bot" / "model_cli.py"
        text = path.read_text(encoding="utf-8")
        section = text[text.index('if args.command == "qwen-test"'):text.index('if args.command == "status"')]
        self.assertIn("_download_qwen_model(settings)", section)
        self.assertLess(section.index("_download_qwen_model(settings)"), section.index("await engine.qwen.prepare()"))

    def test_qwen_download_validates_gguf(self):
        path = Path(__file__).resolve().parents[1] / "src" / "translator_bot" / "model_cli.py"
        text = path.read_text(encoding="utf-8")
        self.assertIn("Qwen download did not produce a valid GGUF", text)


if __name__ == "__main__":
    unittest.main()
