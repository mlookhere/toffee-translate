$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

# Clean files intentionally removed in v1.3+. Copying a ZIP over an old folder
# does not delete obsolete files, which can otherwise leave stale tests/Supabase
# artifacts behind even though the runtime is SQLite-only.
$LegacyArtifacts = @(
    "tests\test_channel_mirror.py",
    "tests\__pycache__",
    "src\translator_bot\__pycache__",
    "src\translator_bot\cogs\__pycache__",
    "sql\schema.sql"
)
foreach ($RelativePath in $LegacyArtifacts) {
    $Path = Join-Path $Root $RelativePath
    if (Test-Path $Path) {
        Write-Host "Removing obsolete upgrade artifact: $RelativePath" -ForegroundColor DarkYellow
        Remove-Item -Recurse -Force $Path
    }
}
$LegacySqlDir = Join-Path $Root "sql"
if ((Test-Path $LegacySqlDir) -and -not (Get-ChildItem -Force $LegacySqlDir | Select-Object -First 1)) {
    Remove-Item -Force $LegacySqlDir
}

Write-Host "== Discord Translator Bot installer ==" -ForegroundColor Cyan

if (-not (Get-Command py.exe -ErrorAction SilentlyContinue)) {
    throw "The Python Launcher (py.exe) was not found. Install 64-bit Python 3.12 first."
}

& py -3.12 -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32 else 2)"
if ($LASTEXITCODE -ne 0) {
    throw "64-bit Python 3.12 was not found. Python 3.12.10 x64 is the recommended Windows installer for this build."
}
$PythonVersion = & py -3.12 -c "import sys, platform; print(platform.python_version() + ' ' + platform.architecture()[0])"
if ($LASTEXITCODE -ne 0) { throw "Could not query Python 3.12." }
Write-Host "Using Python $PythonVersion"

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Failed to create the Python virtual environment." }
}

$Py = Join-Path $Root ".venv\Scripts\python.exe"
& $Py -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32 and sys.prefix != sys.base_prefix else 2)"
if ($LASTEXITCODE -ne 0) { throw "Existing .venv is not a valid Python 3.12 x64 virtual environment. Recreate it before installing." }
& $Py -m pip install --upgrade pip setuptools wheel
if ($LASTEXITCODE -ne 0) { throw "Failed to update pip/setuptools/wheel." }

# Force the CPU-only PyTorch wheel on a normal VPS so pip does not pull CUDA runtime packages.
Write-Host "Installing CPU-only PyTorch..."
& $Py -m pip install "torch>=2.5,<3" --index-url https://download.pytorch.org/whl/cpu
if ($LASTEXITCODE -ne 0) { throw "CPU-only PyTorch installation failed." }

& $Py -m pip install -e .
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed." }
& $Py -m pip check
if ($LASTEXITCODE -ne 0) { throw "Installed dependency versions are inconsistent." }

New-Item -ItemType Directory -Force -Path "data", "data\argos-packages", "data\m2m100", "data\fastmt", "data\qwen", "tools", "tools\koboldcpp", "logs" | Out-Null
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example" -ForegroundColor Yellow
}

Write-Host "Testing imports..."
& $Py -c "import discord, argostranslate, lingua, torch, transformers, sentencepiece, huggingface_hub, ctranslate2; print('Dependency imports OK')"
if ($LASTEXITCODE -ne 0) { throw "One or more required Python packages could not be imported." }

$KoboldExe = Join-Path $Root "tools\koboldcpp\koboldcpp_nocuda.exe"
if (-not (Test-Path $KoboldExe)) {
    Write-Host "Installing KoboldCpp no-CUDA runtime for the Qwen semantic-quality tier..." -ForegroundColor Cyan
    try {
        & (Join-Path $Root "scripts\koboldcpp.ps1") install
        if ($LASTEXITCODE -ne 0) { throw "koboldcpp.ps1 returned $LASTEXITCODE" }
    } catch {
        Write-Warning "KoboldCpp automatic install failed: $($_.Exception.Message)"
        Write-Warning "The bot will still run on M2M100/Argos fallbacks. Retry: .\scripts\koboldcpp.ps1 install"
    }
}

Write-Host ""
Write-Host "Install complete." -ForegroundColor Green
Write-Host "Next: run .\scripts\setup-wizard.ps1 (recommended), or edit $Root\.env manually."
Write-Host "Local SQLite is created/migrated automatically."
Write-Host "Prepare the always-available local hedge: .\scripts\models.ps1 fastmt" -ForegroundColor Yellow
Write-Host "Keep/download Qwen local quality fallback: .\scripts\models.ps1 qwen" -ForegroundColor Yellow
Write-Host "Validate configured cloud providers: .\scripts\models.ps1 cloud-test"
Write-Host "Benchmark the exact live race: .\scripts\models.ps1 realtime-test"
Write-Host "Optional deep fallbacks: .\scripts\models.ps1 m2m and .\scripts\models.ps1 bootstrap"
