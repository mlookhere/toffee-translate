"""Parse deployment scripts with Windows PowerShell without running installers."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows PowerShell validation runs on Windows")
class WindowsScriptTests(unittest.TestCase):
    def test_all_scripts_parse_in_windows_powershell(self):
        shell = shutil.which("powershell.exe")
        self.assertIsNotNone(shell, "Windows PowerShell is required on Windows")
        command = r"""
$ErrorActionPreference = 'Stop'
$failed = $false
Get-ChildItem -LiteralPath 'scripts' -Filter '*.ps1' -File | ForEach-Object {
    $tokens = $null
    $errors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile(
        $_.FullName, [ref]$tokens, [ref]$errors
    )
    if ($errors.Count -gt 0) {
        $failed = $true
        Write-Output $_.Name
        $errors | ForEach-Object { Write-Output $_.Message }
    }
}
if ($failed) { exit 1 }
exit 0
"""
        result = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command", command],
            cwd=ROOT, capture_output=True, text=True, errors="replace", timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_package_builds_from_ci_checkout(self):
        # A deployment ZIP has no Git metadata. In that environment the
        # separate synthetic Git archive test still covers packaging.
        if not (ROOT / ".git").exists():
            self.skipTest("Extracted deployment package, not a Git checkout")
        import sys
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "package_release.py"), "--output", folder],
                cwd=ROOT, capture_output=True, text=True, errors="replace", timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(len(list(Path(folder).glob("*.zip"))), 1)
            self.assertEqual(len(list(Path(folder).glob("*.zip.sha256"))), 1)
