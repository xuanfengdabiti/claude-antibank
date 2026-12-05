# claude-guardian.ps1 (v2 · 可移植版) —— Claude 防封 一键检测 / 修复 / 回滚
#
# 设计目标：换电脑、换 Clash 版本、换目录也能用
#   · 所有机器相关参数集中到 guardian.config.json（不存在就自动探测生成）
#   · 不再依赖 python：YAML 列表用纯文本块替换，改完通过 mihomo API 校验
#   · 所有路径都相对脚本自身（整个 fangfengclaude 文件夹拷走即可）
#
# 用法：
#   -Init            重新探测环境并写配置
#   -Check           只检测
#   -Apply           检测 + 修复（默认）
#   -UpdateRules     只拉取并应用最新分流规则
#   -Rollback        回滚到最近快照
#   -Silent          静默（开机任务用）

param(
    [switch]$Init,
    [switch]$Check,
    [switch]$Apply,
    [switch]$UpdateRules,
    [switch]$Rollback,
    [switch]$Setup,
    [switch]$Migrate,
    [switch]$Silent,
    [switch]$NoRulesUpdate
)

$ErrorActionPreference = 'Continue'
$Root     = Split-Path $PSScriptRoot -Parent
$LogPath  = Join-Path $Root 'logs\guardian.log'
$SnapRoot = Join-Path $Root 'snapshots'
$CfgPath  = Join-Path $Root 'guardian.config.json'
$RuleUrl  = 'https://ip.net.coffee/claude/site.html'

if (-not ($Init -or $Check -or $Apply -or $UpdateRules -or $Rollback -or $Setup -or $Migrate)) { $Apply = $true }

$script:results = New-Object System.Collections.ArrayList
$script:changed = $false
$script:cfg     = $null

function Write-Log([string]$msg) {
    $line = ('{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg)
    try { New-Item -ItemType Directory -Force -Path (Split-Path $LogPath -Parent) | Out-Null; Add-Content -Path $LogPath -Value $line -Encoding UTF8 } catch {}
    if (-not $Silent) { Write-Host $line }
}

function Add-Result([string]$name, [string]$status, [string]$detail) {
    [void]$script:results.Add([pscustomobject]@{ Item = $name; Status = $status; Detail = $detail })
    Write-Log ("[{0}] {1} — {2}" -f $status, $name, $detail)
}

function Test-Tcp([string]$h, [int]$p, [int]$timeoutMs = 1200) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $iar = $c.BeginConnect($h, $p, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne($timeoutMs)) { $c.Close(); return $false }
        $c.EndConnect($iar); $c.Close(); return $true
    } catch { return $false }
}

# ---------------- 配置：自动探测 + 读写 ----------------
function Find-RuntimeConfig {
    $cands = @()
    $cands += Get-ChildItem 'C:\ProgramData\clash-verge-service\users\*\runtime\config.yaml' -ErrorAction SilentlyContinue
    $cands += Get-ChildItem (Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev\profiles\*.yaml') -ErrorAction SilentlyContinue | Where-Object { $_.Name -notlike 'Merge*' }
    $best = $cands | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($best) { return $best.FullName }
    return $null
}

function Find-ClaudeExe {
    foreach ($p in @(
        (Join-Path $env:LOCALAPPDATA 'AnthropicClaude\claude.exe'),
        (Join-Path $env:ProgramFiles 'Claude\claude.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Claude\claude.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Claude\claude.exe')
    )) { if ($p -and (Test-Path $p)) { return $p } }
    $hit = Get-ChildItem $env:LOCALAPPDATA -Recurse -Filter 'claude.exe' -Depth 3 -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { return $hit.FullName }
    return $null
}

function Get-CtrlFromRuntime([string]$rt) {
    $res = @{ controller = $null; secret = $null; port = 9097 }
    if (-not $rt -or -not (Test-Path $rt)) { return $res }
    $txt = Get-Content $rt -Raw -Encoding UTF8
    $m = [regex]::Match($txt, '(?m)^external-controller:\s*"?([0-9\.\:]+)"?')
    if ($m.Success) {
        $res.controller = $m.Groups[1].Value
        $portM = [regex]::Match($res.controller, ':(\d+)$')
        if ($portM.Success) { $res.port = [int]$portM.Groups[1].Value }
    }
    $s = [regex]::Match($txt, '(?m)^secret:\s*"?([^"\r\n]+)"?')
    if ($s.Success) { $res.secret = $s.Groups[1].Value.Trim() }
    return $res
}

function Find-RulesEnhanceFile([string]$profilesDir) {
    if (-not (Test-Path $profilesDir)) { return $null }
    $best = $null; $bestScore = -1
    foreach ($f in (Get-ChildItem (Join-Path $profilesDir '*.yaml') -ErrorAction SilentlyContinue)) {
        $t = Get-Content $f.FullName -Raw -ErrorAction SilentlyContinue
        if (-not $t -or $t -notmatch '(?m)^prepend:') { continue }
        $score = 0
        if ($t -match 'clau\.de') { $score += 3 }
        if ($t -match 'anthropic\.com') { $score += 2 }
        if ($t -match 'AI-UK') { $score += 1 }
        if ($score -gt $bestScore) { $bestScore = $score; $best = $f }
        elseif ($score -eq $bestScore -and $best -and $f.LastWriteTime -gt $best.LastWriteTime) { $best = $f }
    }
    if ($best -and $bestScore -ge 3) { return $best.FullName }
    return $null
}

function Initialize-Config {
    $profilesDir = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev\profiles'
    $rt = Find-RuntimeConfig
    $ctrl = Get-CtrlFromRuntime $rt
    $cfg = [ordered]@{
        version         = 2
        detectedAt      = (Get-Date).ToString('o')
        runtimeConfig   = $rt
        profilesDir     = $profilesDir
        mergeFile       = (Join-Path $profilesDir 'Merge.yaml')
        rulesEnhanceFile= (Find-RulesEnhanceFile $profilesDir)
        controller      = $(if ($ctrl.controller) { $ctrl.controller } else { '127.0.0.1:9097' })
        secret          = $(if ($ctrl.secret) { $ctrl.secret } else { '' })
        group           = 'AI-UK'
        groupFallbackHint = 'UK'
        claudeExe       = (Find-ClaudeExe)
        processRuleName = 'claude.exe'
        expectCountry   = 'GB'
        proxyPort       = 7897
        tasks           = @{ guard = 'ClaudeGuard'; wsWatch = 'ClaudeWsWatch'; watchdog = 'ClaudeGuard-Watchdog'; dnsFilter = 'DNSDropRR'; geoProvider = 'GeoProvider' }
        ruleUrl         = $RuleUrl
    }
    $json = $cfg | ConvertTo-Json -Depth 5
    Set-Content -Path $CfgPath -Value $json -Encoding UTF8
    Write-Log ("已生成配置: " + $CfgPath)
    return [pscustomobject]$cfg
}

function Load-Config {
    if ($Init -or -not (Test-Path $CfgPath)) { return Initialize-Config }
    try {
        $c = Get-Content $CfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        # 关键路径失效时自动重新探测
        $bad = $false
        if ($c.runtimeConfig -and -not (Test-Path $c.runtimeConfig)) { $bad = $true }
        if (-not $c.runtimeConfig) { $bad = $true }
        if ($bad) { Write-Log '配置里的运行时路径已失效，重新探测'; return Initialize-Config }
        if (-not $c.rulesEnhanceFile -or -not (Test-Path $c.rulesEnhanceFile)) { $c.rulesEnhanceFile = Find-RulesEnhanceFile $c.profilesDir }
        if (-not $c.claudeExe -or -not (Test-Path $c.claudeExe)) { $c.claudeExe = Find-ClaudeExe }
        return $c
    } catch {
        Write-Log ('配置损坏，重新探测: ' + $_.Exception.Message)
        return Initialize-Config
    }
}

$script:cfg = Load-Config
$RT        = $script:cfg.runtimeConfig
$Auth      = @{ Authorization = 'Bearer ' + $script:cfg.secret }
$Ctrl      = 'http://' + $script:cfg.controller
$Group     = $script:cfg.group
$Proxy     = ('http://127.0.0.1:{0}' -f $script:cfg.proxyPort)

# ---------------- Clash API ----------------
function Get-ClashMode {
    try { return (Invoke-RestMethod "$Ctrl/configs" -Headers $Auth -TimeoutSec 4).mode } catch { return $null }
}
function Set-ClashMode([string]$mode) {
    try {
        Invoke-RestMethod "$Ctrl/configs" -Method Patch -Headers ($Auth + @{ 'Content-Type' = 'application/json' }) -Body (@{ mode = $mode } | ConvertTo-Json) -TimeoutSec 5 | Out-Null
        return $true
    } catch { return $false }
}
function Invoke-ClashReload {
    try {
        Invoke-RestMethod "$Ctrl/configs?force=true" -Method Put -Headers ($Auth + @{ 'Content-Type' = 'application/json' }) -Body (@{ path = $RT } | ConvertTo-Json) -TimeoutSec 25 | Out-Null
        return $true
    } catch { return $false }
}
function Get-RuleCount {
    try {
        $r = Invoke-RestMethod "$Ctrl/rules" -Headers $Auth -TimeoutSec 6
        return @($r.rules).Count
    } catch { return -1 }
}
function Get-ExitInfo {
    try {
        $r = Invoke-WebRequest 'https://claude.ai/cdn-cgi/trace' -Proxy $Proxy -TimeoutSec 12 -UseBasicParsing
        $ip = ''; $loc = ''
        foreach ($l in ($r.Content -split "`n")) {
            if ($l -like 'ip=*')  { $ip = $l.Substring(3).Trim() }
            if ($l -like 'loc=*') { $loc = $l.Substring(4).Trim() }
        }
        return @{ ok = ($loc -eq $script:cfg.expectCountry); ip = $ip; loc = $loc }
    } catch { return @{ ok = $false; ip = ''; loc = 'ERR' } }
}

# ---------------- 纯文本 YAML 列表替换（不依赖 python） ----------------
function Get-YamlListBlock([string[]]$lines, [string]$key) {
    $idx = -1
    for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match ('^' + [regex]::Escape($key) + ':\s*$')) { $idx = $i; break } }
    if ($idx -lt 0) { return $null }
    $end = $idx + 1
    while ($end -lt $lines.Count) {
        $l = $lines[$end]
        if ($l -match '^\s*-\s' -or $l.Trim() -eq '') { $end++; continue }
        break
    }
    # 去掉尾部空行
    while ($end -gt $idx + 1 -and $lines[$end - 1].Trim() -eq '') { $end-- }
    return @{ start = $idx; end = $end }
}

function Set-YamlList([string]$path, [string]$key, [string[]]$items) {
    $lines = [System.Collections.ArrayList](Get-Content $path -Encoding UTF8)
    $blk = Get-YamlListBlock $lines $key
    $new = @($key + ':') + ($items | ForEach-Object { '- ' + $_ })
    if ($blk) {
        $lines.RemoveRange($blk.start, $blk.end - $blk.start)
        $lines.InsertRange($blk.start, $new)
    } else {
        $lines.AddRange($new)
    }
    [System.IO.File]::WriteAllLines($path, $lines, (New-Object System.Text.UTF8Encoding($false)))
}

function Get-YamlList([string]$path, [string]$key) {
    $lines = Get-Content $path -Encoding UTF8
    $blk = Get-YamlListBlock $lines $key
    $out = New-Object System.Collections.Generic.List[string]
    if (-not $blk) { return $out }
    for ($i = $blk.start + 1; $i -lt $blk.end; $i++) {
        $m = [regex]::Match($lines[$i], '^\s*-\s*(.+)$')
        if ($m.Success) { $out.Add($m.Groups[1].Value.Trim().Trim('"').Trim("'")) }
    }
    return $out
}

# ---------------- 快照 ----------------
function New-Snapshot([string]$reason) {
    try {
        $dir = Join-Path $SnapRoot (Get-Date -Format 'yyyyMMdd-HHmmss')
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        foreach ($f in @($script:cfg.mergeFile, $script:cfg.rulesEnhanceFile, $RT)) {
            if ($f -and (Test-Path $f)) { Copy-Item $f (Join-Path $dir (Split-Path $f -Leaf)) -Force }
        }
        $meta = @{
            reason = $reason
            time   = (Get-Date).ToString('o')
            dns    = (Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object { $_.ServerAddresses } | ForEach-Object { @{ if = $_.InterfaceAlias; dns = ($_.ServerAddresses -join ',') } })
            lang   = ((Get-WinUserLanguageList).LanguageTag -join ',')
            ipv6   = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -ErrorAction SilentlyContinue).DisabledComponents
            cfg    = $script:cfg
        } | ConvertTo-Json -Depth 6
        Set-Content -Path (Join-Path $dir 'meta.json') -Value $meta -Encoding UTF8
        Write-Log "snapshot -> $dir"
        return $dir
    } catch { Write-Log ("snapshot failed: " + $_.Exception.Message); return $null }
}

function Invoke-Rollback {
    $latest = Get-ChildItem $SnapRoot -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { Add-Result 'Rollback' 'FAIL' '没有可用快照'; return }
    Write-Log ("rolling back from " + $latest.FullName)
    $map = @{
        'Merge.yaml'   = $script:cfg.mergeFile
        'config.yaml'  = $RT
    }
    if ($script:cfg.rulesEnhanceFile) { $map[(Split-Path $script:cfg.rulesEnhanceFile -Leaf)] = $script:cfg.rulesEnhanceFile }
    foreach ($name in $map.Keys) {
        $src = Join-Path $latest.FullName $name
        if ((Test-Path $src) -and $map[$name]) { Copy-Item $src $map[$name] -Force }
    }
    $ok = Invoke-ClashReload
    Add-Result 'Rollback' ($(if ($ok) { 'PASS' } else { 'FAIL' })) ("从快照 " + $latest.Name + " 恢复" + $(if ($ok) { '，Clash 已重载' } else { '，但重载失败' }))
}

# ---------------- 规则抓取 ----------------
function Get-RulesFromWeb {
    try {
        $resp = Invoke-WebRequest -Uri $script:cfg.ruleUrl -Proxy $Proxy -TimeoutSec 30 -UseBasicParsing
        $text = $resp.Content -replace '(?s)<script.*?</script>', '' -replace '(?s)<style.*?</style>', '' -replace '<br\s*/?>', "`n" -replace '</p>', "`n" -replace '</div>', "`n" -replace '</li>', "`n" -replace '<[^>]+>', ''
        $text = [System.Net.WebUtility]::HtmlDecode($text)
        $out = New-Object System.Collections.Generic.List[string]
        $seen = @{}
        foreach ($ln in ($text -split "`n")) {
            $t = $ln.Trim()
            if ($t -match '^(DOMAIN(?:-SUFFIX|-KEYWORD)?|IP-CIDR6?|IP-ASN),([^,\s]+)') {
                $type = $Matches[1]; $val = $Matches[2]
                if ($type -ne 'IP-ASN' -and $val -notmatch '^[A-Za-z0-9\.\-]+(/[0-9]{1,3})?$') { continue }
                $rule = if ($type -like 'IP-CIDR*') { "$type,$val,$Group,no-resolve" } elseif ($type -eq 'IP-ASN') { "IP-ASN,$val,$Group,no-resolve" } else { "$type,$val,$Group" }
                if (-not $seen.ContainsKey($rule)) { $seen[$rule] = 1; $out.Add($rule) }
            }
        }
        if ($out.Count -lt 5) { return $null }
        return $out.ToArray()
    } catch {
        Write-Log ("rules fetch failed: " + $_.Exception.Message)
        return $null
    }
}

function Apply-Rules([string[]]$webRules) {
    try {
        New-Snapshot 'before rules update' | Out-Null
        $proc = @(
            ('PROCESS-NAME,{0},{1}' -f $script:cfg.processRuleName, $Group)
        )
        if ($script:cfg.claudeExe) { $proc += ('PROCESS-PATH,{0},{1}' -f $script:cfg.claudeExe, $Group) }

        # 运行态：并集（网站优先 + 本地已有 AI-UK 规则）
        $cur = Get-YamlList $RT 'rules'
        $localAI = @($cur | Where-Object { $_ -like "*$Group*" -and $_ -notlike 'PROCESS-*' })
        $merged = New-Object System.Collections.Generic.List[string]
        foreach ($r in $webRules) { if (-not $merged.Contains($r)) { $merged.Add($r) } }
        foreach ($r in $localAI) { if (-not $merged.Contains($r)) { $merged.Add($r) } }
        $keep = @($cur | Where-Object { $_ -notlike "*$Group*" -and $_ -notlike ('PROCESS-NAME,' + $script:cfg.processRuleName + '*') -and ($script:cfg.claudeExe -eq $null -or $_ -notlike ('PROCESS-PATH,' + $script:cfg.claudeExe + '*')) })
        Set-YamlList $RT 'rules' (@($proc) + @($merged) + @($keep))

        # 增强文件：prepend 同步
        if ($script:cfg.rulesEnhanceFile -and (Test-Path $script:cfg.rulesEnhanceFile)) {
            $pre = Get-YamlList $script:cfg.rulesEnhanceFile 'prepend'
            $keepPre = @($pre | Where-Object { $_ -notlike "*$Group*" -and $_ -notlike ('PROCESS-NAME,' + $script:cfg.processRuleName + '*') -and ($script:cfg.claudeExe -eq $null -or $_ -notlike ('PROCESS-PATH,' + $script:cfg.claudeExe + '*')) })
            Set-YamlList $script:cfg.rulesEnhanceFile 'prepend' (@($proc) + @($merged) + @($keepPre))
        }

        $ok = Invoke-ClashReload
        $cnt = Get-RuleCount
        Write-Log ("rules applied: web={0} merged={1} apiRules={2} reload={3}" -f $webRules.Count, $merged.Count, $cnt, $ok)
        return $ok
    } catch {
        Write-Log ("Apply-Rules failed: " + $_.Exception.Message)
        return $false
    }
}

# ---------------- Setup：注册/修复本机所有任务与启动器 ----------------
function Get-NodePath {
    $c = Get-Command node -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    foreach ($p in @('C:\Program Files\nodejs\node.exe', (Join-Path $env:LOCALAPPDATA 'Programs\nodejs\node.exe'))) {
        if (Test-Path $p) { return $p }
    }
    return $null
}

function Register-SysTask([string]$name, [string]$exe, [string]$arguments, $trigger) {
    $pr  = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $name -Action (New-ScheduledTaskAction -Execute $exe -Argument $arguments) -Trigger $trigger -Principal $pr -Settings $set -Force | Out-Null
}

function Write-Launchers {
    $vbs      = Join-Path $PSScriptRoot 'claude-guard.vbs'
    $guardPs1 = Join-Path $PSScriptRoot 'claude-guard-v5.ps1'
    $vbsBody  = 'CreateObject("WScript.Shell").Run "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File ""' + $guardPs1 + '""", 0, True'
    Set-Content -Path $vbs -Value $vbsBody -Encoding ASCII
    $node = Get-NodePath
    if ($node) {
        $cmdB  = Join-Path $PSScriptRoot 'claude-ws-watch.cmd'
        $mjs   = Join-Path $PSScriptRoot 'claude-ws-watch.mjs'
        $lines = @('@echo off', ':loop', ('"' + $node + '" "' + $mjs + '"'), 'timeout /t 2 /nobreak >nul', 'goto loop')
        Set-Content -Path $cmdB -Value $lines -Encoding ASCII
    }
    return $node
}

function Invoke-Setup {
    $node = Write-Launchers
    $py   = Get-PythonPath
    $startup = New-ScheduledTaskTrigger -AtStartup
    $bootTrg = New-ScheduledTaskTrigger -AtStartup
    $bootTrg.Delay = 'PT30S'
    $minus1 = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)

    try { Register-SysTask $script:cfg.tasks.guard  'wscript.exe' ('"' + (Join-Path $PSScriptRoot 'claude-guard.vbs') + '"') $startup; Start-ScheduledTask -TaskName $script:cfg.tasks.guard -ErrorAction SilentlyContinue; Add-Result ('注册 ' + $script:cfg.tasks.guard) 'FIXED' 'wscript 隐藏运行 guard v5' } catch { Add-Result ('注册 ' + $script:cfg.tasks.guard) 'FAIL' $_.Exception.Message }

    if ($node) {
        try { Register-SysTask $script:cfg.tasks.wsWatch 'cmd.exe' ('/c "' + (Join-Path $PSScriptRoot 'claude-ws-watch.cmd') + '"') $startup; Start-ScheduledTask -TaskName $script:cfg.tasks.wsWatch -ErrorAction SilentlyContinue; Add-Result ('注册 ' + $script:cfg.tasks.wsWatch) 'FIXED' ('node=' + $node) } catch { Add-Result ('注册 ' + $script:cfg.tasks.wsWatch) 'FAIL' $_.Exception.Message }
    } else {
        Add-Result ('注册 ' + $script:cfg.tasks.wsWatch) 'WARN' '未找到 node.exe（实时通道需要 Node.js）'
    }

    try { Register-SysTask $script:cfg.tasks.watchdog 'powershell.exe' ('-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + (Join-Path $PSScriptRoot 'claude-guard-watchdog.ps1') + '"') $minus1; Add-Result ('注册 ' + $script:cfg.tasks.watchdog) 'FIXED' '每分钟检查心跳' } catch { Add-Result ('注册 ' + $script:cfg.tasks.watchdog) 'FAIL' $_.Exception.Message }

    try { Register-SysTask 'ClaudeGuardian-Boot' 'powershell.exe' ('-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + (Join-Path $PSScriptRoot 'guardian-boot.ps1') + '"') $bootTrg; Add-Result '注册 ClaudeGuardian-Boot' 'FIXED' '开机 30 秒后静默体检' } catch { Add-Result '注册 ClaudeGuardian-Boot' 'FAIL' $_.Exception.Message }

    if ($py) {
        $dns = Join-Path $PSScriptRoot 'dns-drop-rr.py'
        $geo = Join-Path $PSScriptRoot 'geo-provider.py'
        if (Test-Path $dns) {
            try { Register-SysTask $script:cfg.tasks.dnsFilter $py ('"' + $dns + '"') $startup; Start-ScheduledTask -TaskName $script:cfg.tasks.dnsFilter -ErrorAction SilentlyContinue; Add-Result ('注册 ' + $script:cfg.tasks.dnsFilter) 'FIXED' $py } catch { Add-Result ('注册 ' + $script:cfg.tasks.dnsFilter) 'FAIL' $_.Exception.Message }
        }
        if (Test-Path $geo) {
            try { Register-SysTask $script:cfg.tasks.geoProvider $py ('"' + $geo + '"') $startup; Start-ScheduledTask -TaskName $script:cfg.tasks.geoProvider -ErrorAction SilentlyContinue; Add-Result ('注册 ' + $script:cfg.tasks.geoProvider) 'FIXED' $py } catch { Add-Result ('注册 ' + $script:cfg.tasks.geoProvider) 'FAIL' $_.Exception.Message }
        }
    } else {
        Add-Result '注册 DNS/坐标服务' 'WARN' '未找到 python.exe（可只装 python3，跳过这两项也能用）'
    }
}

function Get-PythonPath {
    foreach ($p in @(
        '%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe',
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe')
    )) { if (Test-Path $p) { return $p } }
    $c = Get-Command python -ErrorAction SilentlyContinue
    if ($c -and $c.Source -notlike '*WindowsApps*') { return $c.Source }
    return $null
}

# ---------------- Migrate：把增强配置装进新的 Clash Verge ----------------
function Invoke-Migrate {
    $src = Join-Path $Root '02-browser\enhancements'
    if (-not (Test-Path $src)) { Add-Result 'Migrate' 'FAIL' ('缺少模板目录: ' + $src); return }
    $pd = $script:cfg.profilesDir
    if (-not (Test-Path $pd)) { Add-Result 'Migrate' 'FAIL' ('profiles 目录不存在: ' + $pd); return }
    $profilesYaml = Join-Path (Split-Path $pd -Parent) 'profiles.yaml'
    if (Test-Path $profilesYaml) { Copy-Item $profilesYaml ($profilesYaml + '.bak-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) -Force }

    $map = @(
        @{ uid = 'ClaudeMerge';   type = 'merge';   file = 'ClaudeMerge.yaml' },
        @{ uid = 'ClaudeRules';   type = 'rules';   file = 'ClaudeRules.yaml' },
        @{ uid = 'ClaudeProxies'; type = 'proxies'; file = 'ClaudeProxies.yaml' },
        @{ uid = 'ClaudeGroups';  type = 'groups';  file = 'ClaudeGroups.yaml' }
    )
    foreach ($m in $map) {
        $from = Join-Path $src $m.file
        $to   = Join-Path $pd  $m.file
        if ((Test-Path $from) -and -not (Test-Path $to)) { Copy-Item $from $to -Force }
    }

    if (Test-Path $profilesYaml) {
        $txt = Get-Content $profilesYaml -Raw -Encoding UTF8
        $now = [int][double]::Parse((Get-Date -UFormat %s))
        foreach ($m in $map) {
            if ($txt -notmatch ('uid:\s*' + $m.uid + '\b')) {
                $block = "`n- uid: $($m.uid)`n  type: $($m.type)`n  name: null`n  file: $($m.file)`n  updated: $now"
                if ($txt -match '(?m)^items:\s*$') { $txt = [regex]::Replace($txt, '(?m)^(items:\s*)$', '$1' + $block.Replace('$','$$'), 1) }
                else { $txt += "`nitems:" + $block }
            }
        }
        $cur = [regex]::Match($txt, '(?m)^current:\s*(\S+)').Groups[1].Value
        if ($cur) {
            $idx = $txt.IndexOf('- uid: ' + $cur)
            if ($idx -ge 0) {
                $next = $txt.IndexOf("`n- uid: ", $idx + 1)
                $blockEnd = if ($next -lt 0) { $txt.Length } else { $next }
                $blockTxt = $txt.Substring($idx, $blockEnd - $idx)
                if ($blockTxt -match '(?m)^  option:') {
                    foreach ($m in $map) {
                        $line = '    ' + $m.type + ': ' + $m.uid
                        if ($blockTxt -match ('(?m)^    ' + $m.type + ':\s*\S+')) { $blockTxt = [regex]::Replace($blockTxt, ('(?m)^    ' + $m.type + ':\s*\S+'), $line, 1) }
                        elseif ($blockTxt -match '(?m)^  option:\s*$') { $blockTxt = [regex]::Replace($blockTxt, '(?m)^(  option:\s*)$', '$1' + "`n" + $line, 1) }
                    }
                    $txt = $txt.Substring(0, $idx) + $blockTxt + $txt.Substring($blockEnd)
                }
            }
        }
        Set-Content -Path $profilesYaml -Value $txt -Encoding UTF8
    }

    $ok = Invoke-ClashReload
    Add-Result 'Migrate' ($(if ($ok) { 'PASS' } else { 'WARN' })) ('已安装 4 个增强配置并绑定到当前订阅' + $(if ($ok) { '，Clash 已重载' } else { '，请手动重启 Clash Verge' }))
}

# ---------------- 主流程 ----------------
Write-Log ('=== guardian v2 start (Init={0} Check={1} Apply={2} UpdateRules={3} Rollback={4} Setup={5} Migrate={6}) ===' -f $Init, $Check, $Apply, $UpdateRules, $Rollback, $Setup, $Migrate)
Write-Log ('runtime=' + $RT)
Write-Log ('group=' + $Group + ' controller=' + $script:cfg.controller + ' claudeExe=' + $script:cfg.claudeExe)

if ($Init) {
    Add-Result '配置探测' 'PASS' ("runtime=" + $RT + "; claude=" + $script:cfg.claudeExe + "; rulesEnh=" + $script:cfg.rulesEnhanceFile)
}

if ($Rollback) { Invoke-Rollback; if (-not $Silent) { $script:results | Format-Table -AutoSize | Out-String | Write-Host }; exit 0 }
if ($Migrate) { Invoke-Migrate }
if ($Setup) { Invoke-Setup }

# 1. 控制器
$mode = Get-ClashMode
if ($null -eq $mode) {
    Add-Result 'Clash 控制器' 'FAIL' ("$Ctrl 无响应（检查 Clash 是否启动 / guardian.config.json 里的 controller 与 secret）")
} elseif ($mode -ne 'rule') {
    if ($Apply) {
        $fixed = Set-ClashMode 'rule'
        Add-Result 'Clash 模式' ($(if ($fixed) { 'FIXED' } else { 'FAIL' })) ("当前 $mode，已尝试改回 rule")
        $script:changed = $true
    } else { Add-Result 'Clash 模式' 'WARN' "当前 $mode（应为 rule）" }
} else { Add-Result 'Clash 模式' 'PASS' 'rule' }

# 2. 出口组
$grp = $null
try { $grp = Invoke-RestMethod ("$Ctrl/proxies/" + [uri]::EscapeDataString($Group)) -Headers $Auth -TimeoutSec 6 } catch {}
if ($grp) {
    Add-Result ('出口组 ' + $Group) 'PASS' ("当前节点: " + $grp.now)
} else {
    $hint = ''
    try {
        $all = Invoke-RestMethod "$Ctrl/proxies" -Headers $Auth -TimeoutSec 8
        $names = @($all.proxies.PSObject.Properties.Name | Where-Object { $_ -like ('*' + $script:cfg.groupFallbackHint + '*') })
        if ($names) { $hint = '；发现疑似组: ' + ($names -join ', ') }
    } catch {}
    Add-Result ('出口组 ' + $Group) 'FAIL' ('不存在' + $hint + '（改 guardian.config.json 的 group 字段，或导入 02-browser\clash-*.yaml）')
}

# 3. 核心规则覆盖
try {
    $rulesNow = Get-YamlList $RT 'rules'
    $need = @('anthropic.com', 'claude.ai', 'claude.com', 'clau.de', 'claudemcpclient.com', 'claudemcpcontent.com', 'claudeusercontent.com')
    $missing = @($need | Where-Object { $n = $_; -not ($rulesNow | Where-Object { $_ -like ('*' + $n + '*') }) })
    if ($missing.Count -eq 0) { Add-Result '核心分流规则' 'PASS' '7 个核心域名均已覆盖' }
    else { Add-Result '核心分流规则' 'FAIL' ('缺少: ' + ($missing -join ', ')) }
} catch { Add-Result '核心分流规则' 'FAIL' '读取运行态失败' }

# 4. 规则在线更新
if (-not $NoRulesUpdate -and ($Apply -or $UpdateRules)) {
    $webRules = Get-RulesFromWeb
    if ($webRules) {
        Add-Result '规则拉取' 'PASS' ("从 " + $script:cfg.ruleUrl + " 取到 " + $webRules.Count + " 条")
        $okApply = Apply-Rules $webRules
        Add-Result '规则应用' ($(if ($okApply) { 'FIXED' } else { 'FAIL' })) ("写入并重载，API 规则数=" + (Get-RuleCount))
        if ($okApply) { $script:changed = $true }
    } else {
        Add-Result '规则拉取' 'WARN' '拉取失败（页面改版或网络不通），保留现有规则'
    }
}

# 5. DNS 配置（文本解析，不依赖 python）
try {
    $txt = Get-Content $RT -Raw -Encoding UTF8
    $dnsBlock = [regex]::Match($txt, '(?ms)^dns:\r?\n(.*?)(?=^[A-Za-z\-]+:)').Groups[1].Value
    $nsLine = [regex]::Match($dnsBlock, '(?m)^\s+nameserver:\s*\r?\n?\s*-\s*(\S+)')
    if (-not $nsLine.Success) { $nsLine = [regex]::Match($dnsBlock, '(?m)^\s+nameserver:\s*\[?([^\]\r\n]+)') }
    $nsVal = $nsLine.Groups[1].Value.Trim()
    $polCount = ([regex]::Matches($dnsBlock, '(?m)^\s{4}\S+:\s*$')).Count
    if ($nsVal -match 'dns-query') { Add-Result 'DNS 上游' 'PASS' ('DoH: ' + $nsVal) } else { Add-Result 'DNS 上游' 'WARN' ('当前: ' + $nsVal) }
    Add-Result 'DNS 策略' ($(if ($polCount -ge 5) { 'PASS' } else { 'WARN' })) ("$polCount 组策略")
} catch { Add-Result 'DNS 配置' 'WARN' '解析失败（不影响运行）' }

# 6. 本地服务（DNS 过滤器 / 坐标）
foreach ($svc in @(@('dnsFilter', 53), @('geoProvider', 8899))) {
    $key = $svc[0]; $port = $svc[1]; $task = $script:cfg.tasks.$key
    $listening = if ($port -eq 53) { @(Get-NetUDPEndpoint -LocalPort 53 -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -eq '127.0.0.1' }).Count -gt 0 }
                 else { @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue).Count -gt 0 }
    if ($listening) { Add-Result $task 'PASS' ("端口 $port 监听中") }
    else {
        $exists = $null -ne (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue)
        if ($exists) { Start-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue; Start-Sleep -Seconds 3 }
        $again = if ($port -eq 53) { @(Get-NetUDPEndpoint -LocalPort 53 -ErrorAction SilentlyContinue | Where-Object { $_.LocalAddress -eq '127.0.0.1' }).Count -gt 0 }
                 else { @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue).Count -gt 0 }
        $st = if ($again) { 'FIXED' } elseif ($exists) { 'FAIL' } else { 'WARN' }
        Add-Result $task $st ("任务=" + $task + "; 端口 $port " + $(if ($again) { '已监听' } elseif ($exists) { '仍失败' } else { '任务不存在（新电脑需先装对应脚本）' }))
    }
}

# 7. IPv6
$dc = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -ErrorAction SilentlyContinue).DisabledComponents
$boundList = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' })
if ($dc -eq 255 -and $boundList.Count -eq 0) { Add-Result 'IPv6 禁用' 'PASS' 'DisabledComponents=0xFF，所有网卡已解绑' }
elseif ($Apply) {
    foreach ($b in $boundList) { try { Disable-NetAdapterBinding -Name $b.Name -ComponentID ms_tcpip6 -ErrorAction Stop } catch {} }
    try { Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -Value 255 -Type DWord } catch {}
    $left = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' }).Count
    Add-Result 'IPv6 禁用' ($(if ($left -eq 0) { 'FIXED' } else { 'WARN' })) ("已解绑 $($boundList.Count) 个网卡，剩余 $left 个")
    $script:changed = $true
} else { Add-Result 'IPv6 禁用' 'WARN' "DisabledComponents=$dc，仍绑定网卡 $($boundList.Count) 个" }

# 8. 时区 / 区域 / 语言
$tz = (Get-TimeZone).Id; $culture = (Get-Culture).Name; $langs = ((Get-WinUserLanguageList).LanguageTag -join ',')
$tzOk = ($tz -eq 'Europe/London' -or $tz -eq 'GMT Standard Time')
Add-Result '时区/区域' ($(if ($tzOk -and $culture -eq 'en-GB') { 'PASS' } else { 'WARN' })) "$tz / $culture"
Add-Result '语言列表' ($(if ($langs -match 'zh-Hans-CN') { 'WARN' } else { 'PASS' })) $langs

# 9. Claude 出口
$exit = Get-ExitInfo
Add-Result 'Claude 出口' ($(if ($exit.ok) { 'PASS' } else { 'FAIL' })) ("ip=" + $exit.ip + " loc=" + $exit.loc)

# 10. 守护任务
foreach ($t in @($script:cfg.tasks.guard, $script:cfg.tasks.wsWatch, $script:cfg.tasks.watchdog)) {
    if (-not $t) { continue }
    $st = (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue).State
    if (-not $st) { Add-Result $t 'WARN' '任务不存在（新电脑需先注册）'; continue }
    if ($t -eq $script:cfg.tasks.watchdog) { Add-Result $t 'PASS' ("状态: " + $st); continue }
    if ($st -eq 'Running') { Add-Result $t 'PASS' 'Running' }
    else {
        Start-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2
        $st2 = (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue).State
        Add-Result $t ($(if ($st2 -eq 'Running') { 'FIXED' } else { 'FAIL' })) ("原状态 $st，现在 $st2")
    }
}

# 11. 桌面端
Add-Result 'Claude 桌面端' ($(if ($script:cfg.claudeExe -and (Test-Path $script:cfg.claudeExe)) { 'PASS' } else { 'WARN' })) ($(if ($script:cfg.claudeExe) { $script:cfg.claudeExe } else { '未找到 claude.exe' }))

# ---------------- 汇总 ----------------
$pass = @($script:results | Where-Object Status -eq 'PASS').Count
$fixed = @($script:results | Where-Object Status -eq 'FIXED').Count
$warn = @($script:results | Where-Object Status -eq 'WARN').Count
$fail = @($script:results | Where-Object Status -eq 'FAIL').Count
Write-Log ("PASS=$pass FIXED=$fixed WARN=$warn FAIL=$fail")
if (-not $Silent) { $script:results | Format-Table -AutoSize | Out-String | Write-Host }
if ($script:changed) { Write-Log '已做修改（已生成快照，可 -Rollback 回滚）' }
exit 0
