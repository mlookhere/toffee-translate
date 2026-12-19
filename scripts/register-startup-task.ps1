$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principalCheck = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principalCheck.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run PowerShell as Administrator to register the startup task."
}

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RunScript = Join-Path $Root "scripts\run.ps1"
$TaskName = "DiscordTranslatorBot"

foreach ($Required in @("scripts\run.ps1", ".venv\Scripts\python.exe", ".env", "data", "logs")) {
    if (-not (Test-Path -LiteralPath (Join-Path $Root $Required))) {
        throw "Installation is incomplete: $Required. Finish installation and manual acceptance first."
    }
}
$ExistingTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($ExistingTask -and $ExistingTask.State -in @("Running", "Queued")) {
    throw "Stop and disable the existing task before replacing it. Confirm all manual bot processes are stopped too."
}
& (Join-Path $Root ".venv\Scripts\python.exe") -c "import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) and sys.maxsize > 2**32 else 2)"
if ($LASTEXITCODE -ne 0) { throw "The installed virtual environment must use Python 3.12 x64." }

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$RunScript`"" `
    -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtStartup
# Use Network Service rather than SYSTEM so the bot does not run with full machine privileges.
# Grant read/execute on the app and modify rights only where runtime state is written.
# Fail closed on any ACL grant error. These grants do not remove existing
# inherited access; the operator must verify private directory ACLs separately.
foreach ($Grant in @(
    @{ Path = $Root; Rights = 'RX' },
    @{ Path = (Join-Path $Root "data"); Rights = 'M' },
    @{ Path = (Join-Path $Root "logs"); Rights = 'M' }
)) {
    & icacls.exe $Grant.Path /grant "*S-1-5-20:(OI)(CI)$($Grant.Rights)" /T | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Service permission grant failed: $($Grant.Path)" }
}
$Principal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\NETWORK SERVICE" -LogonType ServiceAccount -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
Enable-ScheduledTask -TaskName $TaskName | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Registered and requested startup of '$TaskName'." -ForegroundColor Green
Write-Host "Logs: $Root\logs\translator-bot.log"
