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

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$RunScript`"" `
    -WorkingDirectory $Root
$Trigger = New-ScheduledTaskTrigger -AtStartup
# Use Network Service rather than SYSTEM so the bot does not run with full machine privileges.
# Grant read/execute on the app and modify rights only where runtime state is written.
& icacls.exe $Root /grant '*S-1-5-20:(OI)(CI)RX' /T /C | Out-Null
& icacls.exe (Join-Path $Root "data") /grant '*S-1-5-20:(OI)(CI)M' /T /C | Out-Null
& icacls.exe (Join-Path $Root "logs") /grant '*S-1-5-20:(OI)(CI)M' /T /C | Out-Null
$Principal = New-ScheduledTaskPrincipal -UserId "NT AUTHORITY\NETWORK SERVICE" -LogonType ServiceAccount -RunLevel Limited
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Write-Host "Registered and started '$TaskName'." -ForegroundColor Green
Write-Host "Logs: $Root\logs\translator-bot.log"
