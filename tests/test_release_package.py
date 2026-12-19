import hashlib
import importlib.util
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "package_release", Path(__file__).resolve().parents[1] / "scripts" / "package_release.py"
)
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


class ReleasePackageTests(unittest.TestCase):
    def test_allowlist_rejects_private_and_generated_files(self):
        for name in (".env", ".env.backup", "data/state.sqlite3", "logs/private.log",
                     ".venv/Lib/site.py", "scripts/.env.py", "src/__pycache__/x.py",
                     "src/../secret.py", "tests/fixture.sqlite3", "tools/runtime.exe"):
            with self.subTest(name=name):
                self.assertFalse(package.allowed_path(name))
        self.assertTrue(package.allowed_path(".env.example"))
        self.assertTrue(package.allowed_path("src/translator_bot/app.py"))

    @unittest.skipUnless(shutil.which("git"), "Git required for source packaging test")
    def test_archive_contains_committed_source_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def git(*args):
                return subprocess.check_output(["git", "-C", str(root), *args])
            git("init", "-q")
            git("config", "user.email", "test@example.invalid")
            git("config", "user.name", "Packaging Test")
            git("config", "commit.gpgsign", "false")
            git("config", "core.autocrlf", "false")
            for name in package.REQUIRED | {".env", "data/private.sqlite3", "logs/private.log"}:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("committed fixture", encoding="utf-8")
            git("add", "-f", ".")
            git("commit", "-qm", "synthetic fixtures")
            (root / "src/translator_bot/app.py").write_text("uncommitted change", encoding="utf-8")
            archive, checksum = package.build_package(root, root / "dist")
            with zipfile.ZipFile(archive) as z:
                self.assertEqual(
                    {name for name in z.namelist() if not name.endswith("/")},
                    {"toffee-translate/" + name for name in package.REQUIRED},
                )
                self.assertEqual(z.read("toffee-translate/src/translator_bot/app.py"), b"committed fixture")
            self.assertEqual(checksum.read_text().split()[0], hashlib.sha256(archive.read_bytes()).hexdigest())
