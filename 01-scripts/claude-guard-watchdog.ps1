# claude-guard-watchdog.ps1 —— 每分钟检查两个守护的心跳，不新鲜就拉起来
$Root = Split-Path $PSScriptRoot -Parent
$log = Join-Path $Root 'logs\claude-guard.log'
$now = Get-Date

function Stale([string]$path, [int]$sec) {
    if (-not (Test-Path $path)) { return $true }
    try {
        $t = [datetime]::Parse((Get-Content $path -Raw).Trim())
        return (($now - $t).TotalSeconds -gt $sec)
    } catch { return $true }
}

$checks = @(
    @{ Task = 'ClaudeGuard';   Hb = (Join-Path $Root 'logs\claude-guard.heartbeat'); Sec = 45 },
    @{ Task = 'ClaudeWsWatch'; Hb = (Join-Path $Root 'logs\ws-watch.heartbeat');      Sec = 30 }
)
foreach ($c in $checks) {
    if (Stale $c.Hb $c.Sec) {
        Add-Content -Path $log -Value ((Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " watchdog: " + $c.Task + " heartbeat stale -> restart") -Encoding UTF8
        try { Start-ScheduledTask -TaskName $c.Task -ErrorAction Stop } catch {
            Add-Content -Path $log -Value ((Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " watchdog: " + $c.Task + " start FAILED " + $_.Exception.Message) -Encoding UTF8
        }
    }
}
