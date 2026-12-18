$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$TaskName = "DiscordTranslatorBot"
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "Task state: $($task.State)"
    Write-Host "Last result: $($info.LastTaskResult)"
    Write-Host "Last run: $($info.LastRunTime)"
} else {
    Write-Host "Startup task is not registered."
}
$log = Join-Path $Root "logs\translator-bot.log"
if (Test-Path $log) {
    Write-Host "`nLast 40 log lines:" -ForegroundColor Cyan
    Get-Content $log -Tail 40
}
