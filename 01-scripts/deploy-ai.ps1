# deploy-ai.ps1 —— 一体化部署：AI 分组 + 规则 + DNS + 掉线守护 + Clash 退出清理
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File deploy-ai.ps1
#   powershell -ExecutionPolicy Bypass -File deploy-ai.ps1 -RestartClash
#   powershell -ExecutionPolicy Bypass -File deploy-ai.ps1 -DryRun
#
# 节点配置：同目录 ai-node.json（家宽节点填进去即可）
param(
    [string]$NodeFile = '',
    [switch]$RestartClash,
    [switch]$SkipGuard,
    [switch]$DryRun
)

$ErrorActionPreference = 'Continue'
$Root = Split-Path $PSScriptRoot -Parent
$LogPath = Join-Path $Root 'logs\deploy.log'
$VergeDir = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev'
$ProfilesDir = Join-Path $VergeDir 'profiles'

function Log($m) {
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m
    New-Item -ItemType Directory -Force -Path (Split-Path $LogPath -Parent) | Out-Null
    Add-Content -Path $LogPath -Value $line -Encoding UTF8
    Write-Host $line
}

if (-not $NodeFile) { $NodeFile = Join-Path $PSScriptRoot 'ai-node.json' }
if (-not (Test-Path $NodeFile)) { Log "找不到节点配置: $NodeFile"; exit 1 }
if (-not (Test-Path $ProfilesDir)) { Log "找不到 Clash Verge 目录: $ProfilesDir"; exit 1 }

# ---------- 1) 读取节点 ----------
$cfg = Get-Content $NodeFile -Raw -Encoding UTF8 | ConvertFrom-Json
$group = if ($cfg.group) { [string]$cfg.group } else { 'AI-UK' }
$builtin = [ordered]@{
    name = 'YG-personal-UK'; type = 'vless'; server = '82.139.204.6'; port = 2087
    uuid = 'a6efa7f9-73ee-4e12-a9f6-69b2936b85f9'; encryption = ''; tls = $true
    servername = 'chenbo.cc'; flow = 'xtls-rprx-vision'; 'client-fingerprint' = 'chrome'; network = 'tcp'
    'reality-opts' = [ordered]@{ 'public-key' = 'hSz970A2WEMw1wOsx9TSaNkJOVwELWnwjkfQ2ex4X3o'; 'short-id' = '8cf014d279397f29' }
}

$nodes = New-Object System.Collections.ArrayList
foreach ($n in @($cfg.nodes)) {
    if (-not $n) { continue }
    if ($n.server -eq 'REPLACE_ME' -or $n.uuid -eq 'REPLACE_ME') {
        Log ("跳过占位节点: " + $n.name)
        continue
    }
    $obj = [ordered]@{
        name = [string]$n.name; type = [string]$n.type; server = [string]$n.server; port = [int]$n.port
        uuid = [string]$n.uuid; encryption = ''; tls = $true; servername = [string]$n.sni
        flow = [string]$n.flow; 'client-fingerprint' = [string]$n.clientFingerprint; network = [string]$n.network
    }
    if ($n.realityPublicKey -and $n.realityPublicKey -ne 'REPLACE_ME') {
        $ro = [ordered]@{ 'public-key' = [string]$n.realityPublicKey }
        if ($n.realityShortId) { $ro['short-id'] = [string]$n.realityShortId }
        $obj['reality-opts'] = $ro
    }
    [void]$nodes.Add($obj)
    Log ("已加载节点: " + $n.name + " -> " + $n.server + ":" + $n.port)
}

$members = @()
if ($nodes.Count -eq 0) {
    [void]$nodes.Add($builtin)
    Log '未配置家宽节点，使用内置 YG-personal-UK'
}
# keepMembers 里的内置节点也要有定义
foreach ($m in @($cfg.keepMembers)) {
    if (-not $m) { continue }
    if ($m -eq $builtin.name -and -not ($nodes | Where-Object { $_.name -eq $builtin.name })) {
        [void]$nodes.Add($builtin)
    }
}
$members = @($nodes | ForEach-Object { $_.name })
foreach ($m in @($cfg.keepMembers)) {
    if ($m -and $members -notcontains $m) { $members += [string]$m }
}
if ($members.Count -eq 0) { Log '没有可用节点，退出'; exit 1 }

# ---------- 2) 渲染 Script.js ----------
$tpl = Join-Path $Root '02-browser\clash-global-script.template.js'
if (-not (Test-Path $tpl)) { Log "缺少模板: $tpl"; exit 1 }
$js = Get-Content $tpl -Raw -Encoding UTF8
$js = $js.Replace('__NODES_JSON__', (ConvertTo-Json @($nodes) -Compress -Depth 10))
$js = $js.Replace('__GROUP_NAME__', $group)
$js = $js.Replace('__GROUP_MEMBERS_JSON__', (ConvertTo-Json @($members) -Compress -Depth 10))

if ($DryRun) {
    Log ('[DryRun] 组=' + $group + ' 成员=' + ($members -join ','))
    Log ('[DryRun] 渲染后行数=' + ($js -split "`n").Count)
    exit 0
}

$dst = Join-Path $ProfilesDir 'Script.js'
$bakDir = Join-Path $Root ('backups\script-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Force -Path $bakDir | Out-Null
if (Test-Path $dst) { Copy-Item $dst (Join-Path $bakDir 'Script.js') -Force }
[IO.File]::WriteAllText($dst, $js, (New-Object Text.UTF8Encoding($false)))
Log ('全局脚本已写入: ' + $dst + '（组 ' + $group + '，成员 ' + ($members -join ', ') + '）')

# ---------- 3) 确保 profiles.yaml 里有 Script 项 ----------
$py = Join-Path $VergeDir 'profiles.yaml'
if (Test-Path $py) {
    $t = Get-Content $py -Raw -Encoding UTF8
    if ($t -notmatch 'uid:\s*Script\b') {
        $now = [int][double]::Parse((Get-Date -UFormat %s))
        $block = "- uid: Script`n  type: script`n  name: null`n  file: Script.js`n  updated: $now`n"
        $t = [regex]::Replace($t, '(?m)^(items:\s*)$', '$1' + "`n" + $block, 1)
        Set-Content -Path $py -Value $t -Encoding UTF8
        Log 'profiles.yaml 已补充 Script 项'
    }
}

# ---------- 4) 测速链接（避免 gstatic 被 AI 白名单挡） ----------
$vy = Join-Path $VergeDir 'verge.yaml'
if (Test-Path $vy) {
    $v = Get-Content $vy -Raw -Encoding UTF8
    if ($v -match 'default_latency_test:\s*null') {
        $v = $v -replace 'default_latency_test:\s*null', 'default_latency_test: https://www.anthropic.com/'
        $v = $v -replace 'default_latency_timeout:\s*null', 'default_latency_timeout: 5000'
        Set-Content -Path $vy -Value $v -Encoding UTF8
        Log '测速链接已设为 anthropic.com'
    }
}

# ---------- 5) Clash 退出清理守护 ----------
$exitScript = Join-Path $PSScriptRoot 'clash-exit-guard.ps1'
$exitTask = 'ClashExitGuard'
try {
    $act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $exitScript + '"')
    $trg = New-ScheduledTaskTrigger -AtLogOn
    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    $prn = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
    Register-ScheduledTask -TaskName $exitTask -Action $act -Trigger $trg -Settings $set -Principal $prn -Force | Out-Null
    Start-ScheduledTask -TaskName $exitTask -ErrorAction SilentlyContinue
    Log '已注册 ClashExitGuard（Clash 关闭时恢复系统代理/防火墙/守护任务）'
} catch { Log ('注册 ClashExitGuard 失败: ' + $_.Exception.Message) }

# ---------- 6) 掉线守护（guard + ws-watch + watchdog + 开机） ----------
if (-not $SkipGuard) {
    $guardian = Join-Path $PSScriptRoot 'claude-guardian.ps1'
    if (Test-Path $guardian) {
        Log '安装掉线守护（ClaudeGuard / ClaudeWsWatch / watchdog / boot）...'
        & powershell -NoProfile -ExecutionPolicy Bypass -File $guardian -Setup 2>&1 | ForEach-Object { Log ('  ' + $_) }
    } else { Log '警告：未找到 claude-guardian.ps1，跳过守护安装' }
}

# ---------- 7) 重启 Clash 使脚本生效 ----------
if ($RestartClash) {
    Log '重启 Clash Verge 以加载全局脚本...'
    Get-Process clash-verge -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep 3
    $exe = 'D:\Clash Verge\clash-verge.exe'
    if (-not (Test-Path $exe)) {
        $c = Get-ChildItem 'C:\Program Files','D:\' -Filter 'clash-verge.exe' -Recurse -Depth 2 -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($c) { $exe = $c.FullName }
    }
    if (Test-Path $exe) { Start-Process $exe; Start-Sleep 20; Log 'Clash Verge 已重启' }
    else { Log '找不到 clash-verge.exe，请手动重启' }
}

Log '部署完成'
