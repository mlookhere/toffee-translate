$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvPath = Join-Path $Root ".env"
$ExamplePath = Join-Path $Root ".env.example"
Set-Location $Root

if (-not (Test-Path $EnvPath)) {
    Copy-Item $ExamplePath $EnvPath
    Write-Host "Created .env from .env.example" -ForegroundColor Green
}

function Set-EnvValue([string]$Name, [string]$Value) {
    $lines = [System.Collections.Generic.List[string]]::new()
    Get-Content $EnvPath | ForEach-Object { [void]$lines.Add($_) }
    $pattern = "^\s*" + [regex]::Escape($Name) + "\s*="
    $found = $false
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match $pattern) {
            $lines[$i] = "$Name=$Value"
            $found = $true
            break
        }
    }
    if (-not $found) { [void]$lines.Add("$Name=$Value") }
    [System.IO.File]::WriteAllLines($EnvPath, $lines, [System.Text.UTF8Encoding]::new($false))
}

function Read-SecretPlain([string]$Prompt) {
    $secure = Read-Host $Prompt -AsSecureString
    if ($secure.Length -eq 0) { return "" }
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

Copy-Item $EnvPath "$EnvPath.before-setup-wizard" -Force
Write-Host "" 
Write-Host "=== ToffeeTranslate Adaptive Setup Wizard ===" -ForegroundColor Cyan
Write-Host "This only writes local .env configuration. It never uploads or prints your secrets."
Write-Host ""

$discord = Read-SecretPlain "Discord bot token (Enter to keep current)"
if ($discord) { Set-EnvValue "DISCORD_TOKEN" $discord }

Write-Host ""
Write-Host "Translation mode:" -ForegroundColor Cyan
Write-Host "  1) Hybrid Boost (recommended): Google fast path + cloud quality + local safety net"
Write-Host "  2) Local Only: CTranslate2 + Qwen; no message text leaves the VPS"
Write-Host "  3) Cloud Fast + Local Quality: Google NMT first, local Qwen quality fallback"
$mode = Read-Host "Choose 1, 2, or 3 [1]"
if (-not $mode) { $mode = "1" }

switch ($mode) {
    "2" {
        Set-EnvValue "ENABLE_CLOUD_BOOST" "false"
        Set-EnvValue "FAST_CLOUD_PROVIDER" "local"
        Set-EnvValue "QUALITY_CLOUD_PROVIDER" "local"
        Write-Host "Configured Local Only mode." -ForegroundColor Green
    }
    default {
        Set-EnvValue "ENABLE_CLOUD_BOOST" "true"
        Set-EnvValue "FAST_CLOUD_PROVIDER" "auto"

        $gkey = Read-SecretPlain "Google Cloud Translation API key (Enter to keep current)"
        if ($gkey) { Set-EnvValue "GOOGLE_TRANSLATE_API_KEY" $gkey }
        $project = Read-Host "Google Cloud project ID (enables Translation LLM; Enter to skip/keep current)"
        if ($project) { Set-EnvValue "GOOGLE_CLOUD_PROJECT_ID" $project }

        if ($mode -eq "3") {
            Set-EnvValue "QUALITY_CLOUD_PROVIDER" "local"
        } else {
            Set-EnvValue "QUALITY_CLOUD_PROVIDER" "adaptive"
            Write-Host ""
            Write-Host "Optional Gemini contextual/slang boost:" -ForegroundColor Yellow
            Write-Host "  Current Gemini Developer API terms prohibit API Clients directed to or likely accessed by users under 18."
            Write-Host "  For general-audience Discord deployments, leave Gemini disabled and use Google Translation LLM + local Qwen."
            Write-Host "  If you do enable Gemini, a billing-enabled project is recommended for production data handling."
            $enableGemini = Read-Host "Enable Gemini contextual boost for an eligible deployment? (y/N)"
            if ($enableGemini -match '^[Yy]') {
                $gemini = Read-SecretPlain "Gemini API auth key"
                if ($gemini) { Set-EnvValue "GEMINI_API_KEY" $gemini }
            }
        }

        $useDeepL = Read-Host "Add optional DeepL API redundancy? (y/N)"
        if ($useDeepL -match '^[Yy]') {
            $deepl = Read-SecretPlain "DeepL API key"
            if ($deepl) { Set-EnvValue "DEEPL_API_KEY" $deepl }
            $free = Read-Host "Is this a DeepL API Free key? (Y/n)"
            Set-EnvValue "DEEPL_FREE_API" ($(if ($free -match '^[Nn]') { "false" } else { "true" }))
        }
        Write-Host "Configured cloud/local adaptive mode." -ForegroundColor Green
    }
}

# Apply the release's latency defaults without touching API keys/tokens.
& (Join-Path $Root "scripts\optimize-vps.ps1")
if ($LASTEXITCODE -ne 0) { throw "optimize-vps.ps1 failed" }

Write-Host ""
Write-Host "Configuration saved to $EnvPath" -ForegroundColor Green
Write-Host "Backup: $EnvPath.before-setup-wizard"
Write-Host ""
Write-Host "Next commands:" -ForegroundColor Cyan
Write-Host "  .\scripts\models.ps1 fastmt"
Write-Host "  .\scripts\models.ps1 qwen"
Write-Host "  .\scripts\models.ps1 cloud-test"
Write-Host "  .\scripts\models.ps1 realtime-test"
Write-Host "  .\scripts\self-check.ps1"
Write-Host "  .\scripts\run.ps1"
