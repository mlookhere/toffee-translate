param(
    [ValidateSet("install", "status", "remove")]
    [string]$Command = "install"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ToolDir = Join-Path $Root "tools\llama.cpp"
$Exe = Join-Path $ToolDir "llama-server.exe"
$VersionFile = Join-Path $ToolDir "VERSION.txt"

function Show-Status {
    if (Test-Path $Exe) {
        $version = if (Test-Path $VersionFile) { (Get-Content $VersionFile -Raw).Trim() } else { "unknown" }
        Write-Host "llama-server: installed ($version)" -ForegroundColor Green
        Write-Host "Path: $Exe"
        try {
            & $Exe --version
        } catch {
            Write-Warning "llama-server exists but --version failed: $($_.Exception.Message)"
        }
    } else {
        Write-Host "llama-server: not installed" -ForegroundColor Yellow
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

Write-Host "== Installing latest llama.cpp Windows x64 CPU build ==" -ForegroundColor Cyan
$headers = @{ "User-Agent" = "ToffeeTranslate-installer"; "Accept" = "application/vnd.github+json" }
$release = Invoke-RestMethod -Uri "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest" -Headers $headers
$asset = $release.assets | Where-Object { $_.name -match '^llama-b[0-9]+-bin-win-cpu-x64\.zip$' } | Select-Object -First 1
if (-not $asset) {
    throw "Could not find the Windows x64 CPU llama.cpp release asset in release $($release.tag_name)."
}

$TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("toffee-llama-" + [Guid]::NewGuid().ToString("N"))
$ZipPath = Join-Path $TempRoot $asset.name
$ExtractDir = Join-Path $TempRoot "extract"
New-Item -ItemType Directory -Force -Path $TempRoot, $ExtractDir | Out-Null

try {
    Write-Host "Downloading $($asset.name) ($($release.tag_name))..."
    Invoke-WebRequest -Uri $asset.browser_download_url -Headers $headers -OutFile $ZipPath -UseBasicParsing
    Expand-Archive -Path $ZipPath -DestinationPath $ExtractDir -Force
    $FoundExe = Get-ChildItem -Path $ExtractDir -Filter "llama-server.exe" -File -Recurse | Select-Object -First 1
    if (-not $FoundExe) {
        throw "Downloaded archive did not contain llama-server.exe."
    }
    $SourceDir = $FoundExe.Directory.FullName
    if (Test-Path $ToolDir) { Remove-Item -Recurse -Force $ToolDir }
    New-Item -ItemType Directory -Force -Path $ToolDir | Out-Null
    Copy-Item -Path (Join-Path $SourceDir "*") -Destination $ToolDir -Recurse -Force
    Set-Content -Path $VersionFile -Value $release.tag_name -Encoding ASCII
} finally {
    Remove-Item -Recurse -Force $TempRoot -ErrorAction SilentlyContinue
}

if (-not (Test-Path $Exe)) { throw "llama-server installation did not produce $Exe" }
Write-Host "llama.cpp installed." -ForegroundColor Green
Show-Status
