$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"

# v1.3+ replaced the old one-way channel-mirror implementation with translation
# rooms. When a release ZIP is copied over an older directory, files that were
# deleted from the new release can remain on disk and unittest discovery will
# still execute them. Clean only known obsolete project artifacts here.
$LegacyArtifacts = @(
    "tests\test_channel_mirror.py",
    "tests\__pycache__",
    "src\translator_bot\__pycache__",
    "src\translator_bot\cogs\__pycache__"
)
foreach ($RelativePath in $LegacyArtifacts) {
    $Path = Join-Path $Root $RelativePath
    if (Test-Path $Path) {
        Write-Host "Removing obsolete upgrade artifact: $RelativePath" -ForegroundColor DarkYellow
        Remove-Item -Recurse -Force $Path
    }
}

& $Py -c "import sys, discord, aiohttp, argostranslate, lingua, torch, transformers, sentencepiece, huggingface_hub, ctranslate2; print(sys.version); print('discord.py', discord.__version__); print('Imports OK')"
if ($LASTEXITCODE -ne 0) { throw "Dependency import check failed." }

# Report the optional/primary Qwen runtime without making the whole test suite fail
# when an admin has not downloaded the ~1.3 GB model yet. The fallback engines
# remain valid in that situation.
& $Py -m translator_bot.model_cli status
if ($LASTEXITCODE -ne 0) { Write-Warning "Could not query Qwen runtime status." }

& $Py -m compileall -q src
if ($LASTEXITCODE -ne 0) { throw "Python source compilation failed." }

& $Py -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw "Self-check tests failed." }
