from __future__ import annotations

import ast
from pathlib import Path
import unittest


class ExtensionEntryPointTests(unittest.TestCase):
    def test_loaded_extensions_have_async_setup(self):
        root = Path(__file__).resolve().parents[1] / "src" / "translator_bot" / "cogs"
        for name in ("translation", "admin", "listeners"):
            with self.subTest(extension=name):
                tree = ast.parse((root / f"{name}.py").read_text(encoding="utf-8"))
                setups = [
                    node for node in tree.body
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "setup"
                ]
                self.assertEqual(len(setups), 1, f"{name}.py must define exactly one async setup(bot)")
                self.assertEqual(len(setups[0].args.args), 1, f"{name}.setup must accept bot")
                self.assertEqual(setups[0].args.args[0].arg, "bot")


if __name__ == "__main__":
    unittest.main()
