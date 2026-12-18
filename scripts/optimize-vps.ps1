$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$EnvPath = Join-Path $Root ".env"
if (-not (Test-Path $EnvPath)) {
    throw ".env was not found at $EnvPath. Copy .env.example to .env first."
}

$Updates = [ordered]@{
    "QWEN_CPU_THREADS" = "2"
    "QWEN_BLAS_THREADS" = "2"
    "QWEN_BATCH_SIZE" = "512"
    "QWEN_SMARTCACHE_SLOTS" = "4"
    "QWEN_HIGH_PRIORITY" = "false"
    "QWEN_CONTEXT_SIZE" = "2048"
    "QWEN_CONTEXT_MESSAGES" = "1"
    "QWEN_REQUEST_TIMEOUT_SECONDS" = "60"
    "QWEN_QUEUE_TIMEOUT_SECONDS" = "10"
    "QWEN_FANOUT_BATCH_SIZE" = "4"
    "QWEN_COOLDOWN_SECONDS" = "15"
    "QWEN_MAX_OUTPUT_TOKENS" = "256"
    "QWEN_TEMPERATURE" = "0.0"
    "QWEN_TOP_P" = "0.8"
    "GOOGLE_NMT_TIMEOUT_SECONDS" = "2.0"
    "GOOGLE_NMT_CONCURRENCY" = "8"
    "GOOGLE_TLLM_LOCATION" = "global"
    "GOOGLE_TLLM_TIMEOUT_SECONDS" = "4.0"
    "GEMINI_MODEL" = "gemini-3.5-flash-lite"
    "GEMINI_TIMEOUT_SECONDS" = "4.0"
    "QUALITY_REFINEMENT_MODE" = "all"
    "DEEPL_TIMEOUT_SECONDS" = "2.5"
    "DEEPL_CONCURRENCY" = "6"
    "DEEPL_MODEL_TYPE" = "latency_optimized"
    "CLOUD_HEDGE_DELAY_SECONDS" = "0.15"
    "FIRST_VISIBLE_SOFT_DEADLINE_SECONDS" = "0.75"
    "FIRST_VISIBLE_HARD_DEADLINE_SECONDS" = "4.0"
    "PROVIDER_CIRCUIT_FAILURES" = "3"
    "PROVIDER_CIRCUIT_COOLDOWN_SECONDS" = "20"
    "CLOUD_WARM_ON_START" = "true"
    "ENABLE_FASTMT" = "true"
    "FASTMT_COMPUTE_TYPE" = "int8"
    "FASTMT_CPU_THREADS" = "4"
    "FASTMT_BEAM_SIZE" = "1"
    "FASTMT_TIMEOUT_SECONDS" = "5"
    "FASTMT_LOAD_TIMEOUT_SECONDS" = "45"
    "FASTMT_WARM_ON_START" = "true"
    "ENABLE_PROGRESSIVE_REFINEMENT" = "true"
    "REFINEMENT_QUEUE_TIMEOUT_SECONDS" = "2.0"
    "REFINEMENT_IDLE_SECONDS" = "0.75"
    "REFINEMENT_MAX_WAIT_SECONDS" = "6.0"
    "REFINEMENT_MAX_CHARS" = "700"
    "ROOM_ATTACHMENT_PREFETCH_TIMEOUT_SECONDS" = "0.75"
    "ENABLE_APPLICATION_EMOJI_BRIDGE" = "true"
}

$Lines = [System.Collections.Generic.List[string]]::new()
Get-Content $EnvPath | ForEach-Object { [void]$Lines.Add($_) }

foreach ($Name in $Updates.Keys) {
    $Value = $Updates[$Name]
    $Pattern = "^\s*" + [regex]::Escape($Name) + "\s*="
    $Found = $false
    for ($i = 0; $i -lt $Lines.Count; $i++) {
        if ($Lines[$i] -match $Pattern) {
            $Lines[$i] = "$Name=$Value"
            $Found = $true
            break
        }
    }
    if (-not $Found) {
        [void]$Lines.Add("$Name=$Value")
    }
}

Copy-Item $EnvPath "$EnvPath.before-v1.7.0-adaptive" -Force
[System.IO.File]::WriteAllLines($EnvPath, $Lines, [System.Text.UTF8Encoding]::new($false))
Write-Host "Applied the v1.7 adaptive cloud/local low-latency profile." -ForegroundColor Green
Write-Host "Q4_K_M model selection was not changed." -ForegroundColor Green
Write-Host "Backup: $EnvPath.before-v1.7.0-adaptive"
