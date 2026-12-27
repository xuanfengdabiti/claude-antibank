# check.ps1 — 只读体检：客户端状态 + 实时守护（计划任务/心跳/状态/防火墙规则/最近日志）。
# 用法：powershell -ExecutionPolicy Bypass -File scripts\check.ps1
param(
    [string]$Python = '',
    [int]$LogLines = 12
)

$ErrorActionPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
$scriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$appDir = Split-Path -Parent $scriptsDir
$mainPy = Join-Path $appDir 'main.py'

function Find-Python {
    if ($Python) { return $Python }
    if ($env:CLAUDE_ENV_PYTHON) { return $env:CLAUDE_ENV_PYTHON }
    $venv = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClientBuild\venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) { return $venv }
    if (Get-Command py.exe -ErrorAction SilentlyContinue) { return 'py' }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) { return $python.Source }
    return ''
}

Write-Host '== 客户端 =='
$py = Find-Python
if ($py) {
    if ($py -eq 'py') { & py -3 $mainPy --status } else { & $py $mainPy --status }
} else {
    Write-Host '（未找到 Python，跳过客户端状态）'
}

Write-Host ''
Write-Host '== DNS 防泄漏 =='
if ($py) {
    if ($py -eq 'py') { $dnsRaw = & py -3 $mainPy --dns-check } else { $dnsRaw = & $py $mainPy --dns-check }
    $dnsJson = $null
    try { $dnsJson = ((@($dnsRaw) | Out-String).Trim()) | ConvertFrom-Json } catch {}
    if ($dnsJson) {
        if ($dnsJson.ok -eq $false -or $dnsJson.error) {
            Write-Host ('（无法检查：' + [string]$dnsJson.error + '）')
        } else {
            if ($dnsJson.aligned) {
                Write-Host '配置对齐: 是（Clash fake-ip + 分组 DoH + geosite:cn→system + TUN 劫持 53）' -ForegroundColor Green
            } else {
                Write-Host '配置对齐: 否' -ForegroundColor Yellow
                foreach ($iss in @($dnsJson.issues)) { if ($iss) { Write-Host ('  - ' + [string]$iss) } }
            }
            foreach ($w in @($dnsJson.warnings)) { if ($w) { Write-Host ('  [提示] ' + [string]$w) -ForegroundColor Yellow } }
            if ($dnsJson.live) {
                $live = $dnsJson.live
                if ($live.fakeIp) {
                    Write-Host ('实际解析: {0} -> {1}（fake-ip，DNS 已走 Clash）' -f $live.host, (@($live.ips) -join ', ')) -ForegroundColor Green
                } elseif ($live.error) {
                    Write-Host ('实际解析: {0} 失败（{1}）' -f $live.host, $live.error) -ForegroundColor Yellow
                } else {
                    Write-Host ('实际解析: {0} -> {1}（不是 fake-ip，系统 DNS 可能未走 Clash）' -f $live.host, (@($live.ips) -join ', ')) -ForegroundColor Yellow
                }
            }
        }
    } else {
        Write-Host '（DNS 检查输出无法解析）'
    }
} else {
    Write-Host '（未找到 Python，跳过 DNS 检查）'
}

Write-Host ''
Write-Host '== 系统还原点（最近 3 个） =='
try {
    $points = @(Get-ComputerRestorePoint -ErrorAction Stop | Sort-Object SequenceNumber -Descending | Select-Object -First 3)
    if ($points.Count -eq 0) {
        Write-Host '（无还原点，或系统保护未开启）'
    } else {
        foreach ($rp in $points) {
            Write-Host ("  #{0}  {1}  {2}" -f $rp.SequenceNumber, $rp.ConvertToDateTime($rp.CreationTime).ToString('yyyy-MM-dd HH:mm:ss'), $rp.Description)
        }
        Write-Host '  还原：scripts\restore-point.ps1 -Restore latest  或运行 rstrui.exe'
    }
} catch {
    Write-Host ('（读取失败：' + $_.Exception.Message + '。系统还原组件可能不可用，运行 scripts\restore-point.ps1 -Check 查看诊断；非管理员也会读不到）')
}

Write-Host ''
Write-Host '== 实时守护 =='
$root = if ($env:CLAUDE_GUARD_ROOT) { $env:CLAUDE_GUARD_ROOT } else { Join-Path $env:ProgramData 'ClaudeEnvClient' }
if (-not (Test-Path -LiteralPath (Join-Path $root 'guardian.config.json'))) {
    $alt = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClient'
    if (Test-Path -LiteralPath (Join-Path $alt 'guardian.config.json')) { $root = $alt }
}

foreach ($name in @('ClaudeGuard', 'ClaudeGuard-Watchdog')) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($task) {
        $info = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue
        Write-Host ("任务 {0}: State={1} LastRun={2} LastResult={3}" -f $name, $task.State, $info.LastRunTime, $info.LastTaskResult)
    } else {
        Write-Host ("任务 {0}: 未安装" -f $name)
    }
}

$stateFile = Join-Path $root 'logs\claude-guard.state'
$hbFile = Join-Path $root 'logs\claude-guard.heartbeat'
$logFile = Join-Path $root 'logs\claude-guard.log'
if (Test-Path -LiteralPath $stateFile) { Write-Host ("状态: {0}" -f (Get-Content -LiteralPath $stateFile -Raw).Trim()) } else { Write-Host '状态: （无状态文件，视为 open）' }
if (Test-Path -LiteralPath $hbFile) {
    $age = ((Get-Date) - (Get-Item -LiteralPath $hbFile).LastWriteTime).TotalSeconds
    Write-Host ("心跳: {0:N0}s 前" -f $age)
} else {
    Write-Host '心跳: 无（守护未运行过）'
}

$rules = @(Get-NetFirewallRule -Group 'ClaudeGuard' -ErrorAction SilentlyContinue)
Write-Host ("防火墙规则（ClaudeGuard）: {0} 条" -f $rules.Count)
foreach ($rule in $rules) {
    Write-Host ("  - {0} [{1}]" -f $rule.DisplayName, $rule.Action)
}

if (Test-Path -LiteralPath $logFile) {
    Write-Host '最近日志:'
    Get-Content -LiteralPath $logFile -Tail $LogLines | ForEach-Object { Write-Host ("  " + $_) }
}
