# unblock-guard.ps1 — 一键解封：停止并禁用守护任务、删除 ClaudeGuard 防火墙规则、state=open。
# 用法（管理员 PowerShell）：powershell -ExecutionPolicy Bypass -File scripts\guard\unblock-guard.ps1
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
    throw '解封需要管理员权限。'
}

foreach ($name in @($TaskName, "$TaskName-Watchdog")) {
    Disable-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue | Out-Null
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
}
# 任务可能立即重启：等一会儿再删规则
Start-Sleep -Seconds 1
Get-NetFirewallRule -Group 'ClaudeGuard' -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
$logDir = Join-Path $root 'logs'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
Set-Content -LiteralPath (Join-Path $logDir 'claude-guard.state') -Value 'open' -Encoding ASCII
Add-Content -LiteralPath (Join-Path $logDir 'claude-guard.log') -Value ("{0} UNBLOCKED by unblock-guard.ps1" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')) -Encoding UTF8
Write-Host '已解封：守护任务已停用，ClaudeGuard 防火墙规则已删除，state=open。'
Write-Host '重新启用：Enable-ScheduledTask -TaskName ClaudeGuard; Enable-ScheduledTask -TaskName ClaudeGuard-Watchdog; Start-ScheduledTask -TaskName ClaudeGuard'
