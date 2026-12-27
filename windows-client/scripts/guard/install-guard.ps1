# install-guard.ps1 — 安装 Windows 实时守护（计划任务，开机自启，SYSTEM 权限）。
# 用法（管理员 PowerShell）：
#   powershell -ExecutionPolicy Bypass -File scripts\guard\install-guard.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\guard\install-guard.ps1 -NoWatchdog
param(
    [string]$ConfigPath = '',
    [switch]$NoWatchdog,
    [string]$TaskName = 'ClaudeGuard'
)

$ErrorActionPreference = 'Stop'
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$guardScript = Join-Path $scriptDir 'claude-guard.ps1'
$watchdogScript = Join-Path $scriptDir 'guard-watchdog.ps1'
$root = if ($env:CLAUDE_GUARD_ROOT) { $env:CLAUDE_GUARD_ROOT } else { Join-Path $env:ProgramData 'ClaudeEnvClient' }

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw '安装守护需要管理员权限：请用“以管理员身份运行”的 PowerShell 执行。'
}

if (-not (Test-Path -LiteralPath $root)) { New-Item -ItemType Directory -Path $root -Force | Out-Null }
$targetConfig = if ($ConfigPath) { $ConfigPath } else { Join-Path $root 'guardian.config.json' }
if (-not (Test-Path -LiteralPath $targetConfig)) {
    $example = Join-Path $scriptDir 'guardian.config.example.json'
    Copy-Item -LiteralPath $example -Destination $targetConfig
    Write-Host "已生成守护配置：$targetConfig（请按实际分组/国家/节点修改后重启任务）"
}

$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -ConfigPath "{1}"' -f $guardScript, $targetConfig)
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -Hidden
$taskPrincipal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $taskPrincipal -Description 'Claude 防封实时守护（事件驱动）' -Force | Out-Null
Write-Host "已注册计划任务：$TaskName（开机自启，SYSTEM）"

if (-not $NoWatchdog) {
    $wdAction = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -ConfigPath "{1}" -TaskName "{2}"' -f $watchdogScript, $targetConfig, $TaskName)
    $wdTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
        -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration ([TimeSpan]::MaxValue)
    $wdSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew -Hidden
    Register-ScheduledTask -TaskName "$TaskName-Watchdog" -Action $wdAction -Trigger $wdTrigger -Settings $wdSettings `
        -Principal $taskPrincipal -Description 'Claude 守护看门狗（心跳过期重启）' -Force | Out-Null
    Write-Host "已注册看门狗任务：$TaskName-Watchdog（每分钟检查心跳）"
}

Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3
$state = if (Test-Path -LiteralPath (Join-Path $root 'logs\claude-guard.state')) { (Get-Content -LiteralPath (Join-Path $root 'logs\claude-guard.state') -Raw).Trim() } else { '(none)' }
Write-Host "守护已启动。当前状态：$state"
Write-Host "体检：powershell -ExecutionPolicy Bypass -File `"$guardScript`" -Once -ConfigPath `"$targetConfig`""
