# guard-watchdog.ps1 — 看门狗：守护心跳超过阈值就重新启动计划任务 ClaudeGuard。
# 由计划任务 ClaudeGuard-Watchdog 每分钟运行一次；不常驻。
param(
    [string]$TaskName = 'ClaudeGuard',
    [int]$StaleSec = 45,
    [string]$ConfigPath = ''
)

$ErrorActionPreference = 'SilentlyContinue'
$root = if ($env:CLAUDE_GUARD_ROOT) { $env:CLAUDE_GUARD_ROOT } else { Join-Path $env:ProgramData 'ClaudeEnvClient' }
if ($ConfigPath) {
    $root = Split-Path -Parent $ConfigPath
} elseif ($env:CLAUDE_GUARD_CONFIG) {
    $root = Split-Path -Parent $env:CLAUDE_GUARD_CONFIG
}
$hb = Join-Path $root 'logs\claude-guard.heartbeat'
$log = Join-Path $root 'logs\claude-guard.log'
$age = 99999
if (Test-Path -LiteralPath $hb) {
    $age = ((Get-Date) - (Get-Item -LiteralPath $hb).LastWriteTime).TotalSeconds
}
if ($age -gt $StaleSec) {
    try {
        Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop
        $line = "{0} watchdog: heartbeat {1:N0}s stale -> started task {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $age, $TaskName
    } catch {
        $line = "{0} watchdog: heartbeat {1:N0}s stale, start task failed: {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $age, $_.Exception.Message
    }
    try { Add-Content -LiteralPath $log -Value $line -Encoding UTF8 } catch {}
}
