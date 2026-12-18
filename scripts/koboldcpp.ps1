param(
    [ValidateSet("install", "status", "remove")]
    [string]$Command = "install"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ToolDir = Join-Path $Root "tools\koboldcpp"
$Exe = Join-Path $ToolDir "koboldcpp_nocuda.exe"
$VersionFile = Join-Path $ToolDir "VERSION.txt"

function Show-Status {
    if (Test-Path $Exe) {
        $version = if (Test-Path $VersionFile) { (Get-Content $VersionFile -Raw).Trim() } else { "unknown" }
        Write-Host "KoboldCpp no-CUDA: installed ($version)" -ForegroundColor Green
        Write-Host "Path: $Exe"
        try {
            & $Exe --version
        } catch {
            Write-Warning "KoboldCpp exists but --version failed: $($_.Exception.Message)"
        }
    } else {
        Write-Host "KoboldCpp no-CUDA: not installed" -ForegroundColor Yellow
        Write-Host "Expected: $Exe"
    }
}

if ($Command -eq "status") {
    Show-Status
    exit 0
}

if ($Command -eq "remove") {
    if (Test-Path $ToolDir) {
        Remove-Item -Recurse -Force $ToolDir
        Write-Host "Removed $ToolDir" -ForegroundColor Yellow
    }
    exit 0
}

Write-Host "== Installing latest KoboldCpp Windows no-CUDA build ==" -ForegroundColor Cyan
$headers = @{ "User-Agent" = "ToffeeTranslate-installer"; "Accept" = "application/vnd.github+json" }
$release = Invoke-RestMethod -Uri "https://api.github.com/repos/LostRuins/koboldcpp/releases/latest" -Headers $headers

# The no-CUDA build is the right default for this CPU-only VPS. Release naming has
# varied slightly, so accept version-suffixed names while intentionally excluding
# oldpc builds unless no modern no-CUDA asset exists.
$asset = $release.assets |
    Where-Object { $_.name -match '^koboldcpp[_-]?nocuda.*\.exe$' -and $_.name -notmatch 'oldpc' } |
    Select-Object -First 1
if (-not $asset) {
    $asset = $release.assets |
        Where-Object { $_.name -match '^koboldcpp.*nocuda.*\.exe$' -and $_.name -notmatch 'oldpc' } |
        Select-Object -First 1
}
if (-not $asset) {
    throw "Could not find a Windows no-CUDA KoboldCpp executable in release $($release.tag_name)."
}

$TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("toffee-koboldcpp-" + [Guid]::NewGuid().ToString("N"))
$TempExe = Join-Path $TempRoot $asset.name
New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null

try {
    Write-Host "Downloading $($asset.name) ($($release.tag_name))..."
    Invoke-WebRequest -Uri $asset.browser_download_url -Headers $headers -OutFile $TempExe -UseBasicParsing
    if (-not (Test-Path $TempExe)) { throw "KoboldCpp download did not produce an executable." }
    if (Test-Path $ToolDir) { Remove-Item -Recurse -Force $ToolDir }
    New-Item -ItemType Directory -Force -Path $ToolDir | Out-Null
    Copy-Item -Path $TempExe -Destination $Exe -Force
    Set-Content -Path $VersionFile -Value $release.tag_name -Encoding ASCII
} finally {
    Remove-Item -Recurse -Force $TempRoot -ErrorAction SilentlyContinue
}

if (-not (Test-Path $Exe)) { throw "KoboldCpp installation did not produce $Exe" }
Write-Host "KoboldCpp installed." -ForegroundColor Green
Show-Status
