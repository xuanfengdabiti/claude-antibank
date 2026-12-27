# uninstall-guard.ps1 — 卸载守护：停止并删除计划任务、删除 ClaudeGuard 防火墙规则、置 state=open。
param(
    [string]$TaskName = 'ClaudeGuard',
    [string]$ConfigPath = ''
)

$ErrorActionPreference = 'SilentlyContinue'
$root = if ($env:CLAUDE_GUARD_ROOT) { $env:CLAUDE_GUARD_ROOT } else { Join-Path $env:ProgramData 'ClaudeEnvClient' }
if ($ConfigPath) { $root = Split-Path -Parent $ConfigPath }
elseif ($env:CLAUDE_GUARD_CONFIG) { $root = Split-Path -Parent $env:CLAUDE_GUARD_CONFIG }

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw '卸载守护需要管理员权限。'
}

foreach ($name in @($TaskName, "$TaskName-Watchdog")) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
}
Get-NetFirewallRule -Group 'ClaudeGuard' -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
$logDir = Join-Path $root 'logs'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
Set-Content -LiteralPath (Join-Path $logDir 'claude-guard.state') -Value 'open' -Encoding ASCII
Write-Host '已卸载守护并移除 ClaudeGuard 防火墙规则（state=open）。配置与日志保留。'
