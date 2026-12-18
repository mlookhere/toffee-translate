$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $Root

Write-Host "=== ToffeeTranslate v1.7 First Run ===" -ForegroundColor Cyan
Write-Host "This guided bootstrap installs Python dependencies, writes .env, prepares the local safety engines, and runs acceptance tests."
Write-Host "Large model downloads/conversion can take time on the first run; live Discord traffic never performs these downloads."
Write-Host ""

& (Join-Path $Root "scripts\install.ps1")
if ($LASTEXITCODE -ne 0) { throw "install.ps1 failed" }

& (Join-Path $Root "scripts\setup-wizard.ps1")
if ($LASTEXITCODE -ne 0) { throw "setup-wizard.ps1 failed" }

Write-Host ""
Write-Host "Preparing the always-available local instant engine (CTranslate2/M2M100 INT8)..." -ForegroundColor Cyan
& (Join-Path $Root "scripts\models.ps1") fastmt
if ($LASTEXITCODE -ne 0) { throw "FastMT preparation failed" }

$prepareQwen = Read-Host "Prepare/download Qwen3.5-2B Q4_K_M local contextual fallback now? (Y/n)"
if (-not ($prepareQwen -match '^[Nn]')) {
    & (Join-Path $Root "scripts\models.ps1") qwen
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Qwen preparation failed. Cloud + FastMT can still run; retry later with .\scripts\models.ps1 qwen"
    }
}

Write-Host ""
Write-Host "Checking configured cloud providers..." -ForegroundColor Cyan
& (Join-Path $Root "scripts\models.ps1") cloud-test
if ($LASTEXITCODE -ne 0) {
    Write-Warning "One or more cloud checks failed. The local safety path remains available. Review .env and rerun cloud-test."
}

Write-Host ""
Write-Host "Running the live-race benchmark..." -ForegroundColor Cyan
& (Join-Path $Root "scripts\models.ps1") realtime-test
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Realtime benchmark reported a problem. Review the output before production use."
}

Write-Host ""
Write-Host "Running regression self-check..." -ForegroundColor Cyan
& (Join-Path $Root "scripts\self-check.ps1")
if ($LASTEXITCODE -ne 0) { throw "Self-check failed" }

Write-Host ""
Write-Host "First-run preparation is complete." -ForegroundColor Green
Write-Host "Start the bot with: .\scripts\run.ps1"
Write-Host "Optional autostart (Administrator PowerShell): .\scripts\register-startup-task.ps1"
Write-Host "Then use Discord /health and /performance after sending test messages."
