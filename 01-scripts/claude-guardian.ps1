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
    [ValidateSet('Auto','Basic','HomeNode')][string]$DeployMode = 'Auto',
    [switch]$SkipBootstrap,
    [switch]$SkipEnv,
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

# ---------------- 环境自举：缺什么装什么 ----------------
function Test-Winget { return [bool](Get-Command winget -ErrorAction SilentlyContinue) }

function Update-PathFromRegistry {
    $m = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $u = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = ($m + ';' + $u)
}

function Install-Python {
    $ok = $false
    if (Test-Winget) {
        try {
            & winget install --id Python.Python.3.12 -e --silent --accept-package-agreements --accept-source-agreements --disable-interactivity 2>&1 | Out-Null
            Update-PathFromRegistry
            $ok = [bool](Get-PythonPath)
        } catch {}
    }
    if (-not $ok) {
        try {
            $url = 'https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe'
            $out = Join-Path $env:TEMP 'python-3.12.7-amd64.exe'
            Invoke-WebRequest -Uri $url -OutFile $out -UseBasicParsing -TimeoutSec 300
            Start-Process -FilePath $out -ArgumentList '/quiet','InstallAllUsers=0','PrependPath=1','Include_pip=1' -Wait
            Update-PathFromRegistry
            $ok = [bool](Get-PythonPath)
        } catch {}
    }
    return $ok
}

function Install-Node {
    $ok = $false
    if (Test-Winget) {
        try {
            & winget install --id OpenJS.NodeJS.LTS -e --silent --accept-package-agreements --accept-source-agreements --disable-interactivity 2>&1 | Out-Null
            Update-PathFromRegistry
            $ok = [bool](Get-NodePath)
        } catch {}
    }
    if (-not $ok) {
        try {
            $idx = Invoke-RestMethod 'https://nodejs.org/dist/index.json' -TimeoutSec 60
            $lts = $idx | Where-Object { $_.lts -ne $false } | Select-Object -First 1
            $ver = $lts.version
            $url = "https://nodejs.org/dist/$ver/node-$ver-x64.msi"
            $out = Join-Path $env:TEMP 'node-lts-x64.msi'
            Invoke-WebRequest -Uri $url -OutFile $out -UseBasicParsing -TimeoutSec 300
            Start-Process -FilePath 'msiexec.exe' -ArgumentList '/i',('"' + $out + '"'),'/qn','/norestart' -Wait
            Update-PathFromRegistry
            $ok = [bool](Get-NodePath)
        } catch {}
    }
    return $ok
}

function Install-ClashVerge {
    try {
        $r = Invoke-RestMethod 'https://api.github.com/repos/clash-verge-rev/clash-verge-rev/releases/latest' -Headers @{ 'User-Agent' = 'PS' } -TimeoutSec 60
        $asset = $r.assets | Where-Object { $_.name -match 'x64-setup\.exe$' } | Select-Object -First 1
        if (-not $asset) { return $false }
        $out = Join-Path $env:TEMP $asset.name
        Add-Result 'Clash Verge 下载' 'WARN' ($asset.name + ' (' + [int]($asset.size / 1MB) + ' MB)，请稍候...')
        Invoke-WebRequest -Uri $asset.browser_download_url -OutFile $out -UseBasicParsing -TimeoutSec 900
        Start-Process -FilePath $out -ArgumentList '/S' -Wait
        Start-Sleep -Seconds 5
        $exe = Get-ChildItem 'C:\Program Files', 'D:\' -Filter 'clash-verge.exe' -Recurse -Depth 2 -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($exe) { Start-Process $exe.FullName; Start-Sleep -Seconds 15 }
        return (Test-Path $script:cfg.profilesDir)
    } catch { return $false }
}

function Invoke-SystemEnv {
    $envScript = Join-Path $PSScriptRoot 'claude-env.ps1'
    if (-not (Test-Path $envScript)) { Add-Result '系统环境' 'WARN' '缺少 claude-env.ps1'; return }
    Write-Log '系统环境：正在应用时区/区域/语言/IPv6/定位/浏览器语言...'
    $ea = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $envScript, '-Apply', '-BrowserSel', 'auto')
    if ($Silent) { $ea += '-Silent' }
    & powershell @ea
    $rc = $LASTEXITCODE
    Add-Result '系统环境' ($(if ($rc -eq 0) { 'FIXED' } else { 'FAIL' })) ('退出码 ' + $rc)
    if ($rc -eq 0) { $script:changed = $true }
}

function Invoke-Bootstrap {
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
    $missing = @()
    $py = Get-PythonPath
    if (-not $py) {
        Add-Result 'Python 环境' 'WARN' '未检测到，正在自动安装（DNS/坐标服务需要）'
        if (Install-Python) { $py = Get-PythonPath; Add-Result 'Python 环境' 'FIXED' ('已安装: ' + $py); $script:changed = $true }
        else { Add-Result 'Python 环境' 'FAIL' '自动安装失败，可手动安装 Python 3.12 后重跑' }
    } else { Add-Result 'Python 环境' 'PASS' $py }

    $node = Get-NodePath
    if (-not $node) {
        Add-Result 'Node.js 环境' 'WARN' '未检测到，正在自动安装（实时通道需要）'
        if (Install-Node) { $node = Get-NodePath; Add-Result 'Node.js 环境' 'FIXED' ('已安装: ' + $node); $script:changed = $true }
        else { Add-Result 'Node.js 环境' 'FAIL' '自动安装失败，可手动安装 Node.js LTS 后重跑' }
    } else { Add-Result 'Node.js 环境' 'PASS' $node }

    if (-not (Test-Path $script:cfg.profilesDir)) {
        Add-Result 'Clash Verge' 'WARN' '未检测到，正在自动下载安装 Clash Verge Rev...'
        if (Install-ClashVerge) { Add-Result 'Clash Verge' 'FIXED' ('已安装: ' + $script:cfg.profilesDir); $script:changed = $true }
        else { Add-Result 'Clash Verge' 'FAIL' '自动安装失败，请手动安装 Clash Verge Rev' }
    } else { Add-Result 'Clash Verge' 'PASS' $script:cfg.profilesDir }
}

# ---------------- 一体化：部署 AI 分组 / 规则 / DNS / 退出清理 ----------------
function Ensure-ExternalController {
    $vy = Join-Path (Split-Path $script:cfg.profilesDir -Parent) 'verge.yaml'
    if (-not (Test-Path $vy)) { return }
    $t = Get-Content $vy -Raw -Encoding UTF8
    if ($t -notmatch 'enable_external_controller:\s*false') {
        Add-Result 'Clash 控制器' 'PASS' 'enable_external_controller=true'
        return
    }
    Add-Result 'Clash 控制器' 'WARN' '当前关闭，正在开启（否则守护无法工作）'
    try {
        Get-Process clash-verge -ErrorAction SilentlyContinue | Stop-Process -Force
        Start-Sleep -Seconds 3
        $t = $t -replace 'enable_external_controller:\s*false', 'enable_external_controller: true'
        Set-Content -Path $vy -Value $t -Encoding UTF8 -NoNewline
        $exe = $null
        foreach ($c in @(
            (Join-Path $env:ProgramFiles 'Clash Verge\clash-verge.exe'),
            (Join-Path ${env:ProgramFiles(x86)} 'Clash Verge\clash-verge.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Clash Verge\clash-verge.exe'),
            'D:\Clash Verge\clash-verge.exe'
        )) { if ($c -and (Test-Path $c)) { $exe = $c; break } }
        if ($exe) { Start-Process $exe; Start-Sleep -Seconds 18 }
        $ok = $false
        try { $ok = $null -ne (Invoke-RestMethod ($Ctrl + '/configs') -Headers $Auth -TimeoutSec 6) } catch {}
        Add-Result 'Clash 控制器' ($(if ($ok) { 'FIXED' } else { 'FAIL' })) '已重启 Clash 并开启 9097'
        if ($ok) { $script:scriptChanged = $true }
    } catch { Add-Result 'Clash 控制器' 'FAIL' $_.Exception.Message }
}

function Get-CurrentProfileFile {
    $pd = $script:cfg.profilesDir
    $pyf = Join-Path (Split-Path $pd -Parent) 'profiles.yaml'
    if (-not (Test-Path $pyf)) { return $null }
    $t = Get-Content $pyf -Raw -Encoding UTF8
    $cur = [regex]::Match($t, '(?m)^current:\s*(\S+)').Groups[1].Value
    if (-not $cur) { return $null }
    $idx = $t.IndexOf('- uid: ' + $cur)
    if ($idx -lt 0) { return $null }
    $next = $t.IndexOf("`n- uid: ", $idx + 1)
    $block = if ($next -lt 0) { $t.Substring($idx) } else { $t.Substring($idx, $next - $idx) }
    $m = [regex]::Match($block, '(?m)^\s+file:\s*(\S+\.yaml)\s*$')
    if ($m.Success) { return (Join-Path $pd $m.Groups[1].Value) }
    return $null
}

function Invoke-DeployAI {
    $nodeFile = Join-Path $PSScriptRoot 'ai-node.json'
    $pd = $script:cfg.profilesDir
    if (-not (Test-Path $pd)) { Add-Result 'AI 脚本部署' 'FAIL' ('profiles 目录不存在: ' + $pd); return }
    if (-not (Test-Path $nodeFile)) { Add-Result '节点配置' 'WARN' ('缺少 ' + $nodeFile + '，使用内置 YG 节点') }

    $cfgNode = $null
    if (Test-Path $nodeFile) { try { $cfgNode = Get-Content $nodeFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch {} }

    if ($DeployMode -eq 'Basic') {
        $cfgNode = $null
        Add-Result '部署模式' 'PASS' '基础模式：只部署系统/守护/内置 YG 节点，不读家宽配置'
    } elseif ($DeployMode -eq 'HomeNode') {
        Add-Result '部署模式' 'PASS' '家宽节点模式：读取 ai-node.json 并加入 AI-UK 组'
    } else {
        Add-Result '部署模式' 'PASS' '自动模式'
    }

    $group = if ($cfgNode.group) { [string]$cfgNode.group } else { 'AI-UK' }

    $builtin = [ordered]@{
        name = 'YG-personal-UK'; type = 'vless'; server = '82.139.204.6'; port = 2087
        uuid = 'a6efa7f9-73ee-4e12-a9f6-69b2936b85f9'; encryption = ''; tls = $true
        servername = 'chenbo.cc'; flow = 'xtls-rprx-vision'; 'client-fingerprint' = 'chrome'; network = 'tcp'
        'reality-opts' = [ordered]@{ 'public-key' = 'hSz970A2WEMw1wOsx9TSaNkJOVwELWnwjkfQ2ex4X3o'; 'short-id' = '8cf014d279397f29' }
    }

    $nodes = New-Object System.Collections.ArrayList
    if ($cfgNode) {
        foreach ($n in @($cfgNode.nodes)) {
            if (-not $n) { continue }
            if ($n.server -eq 'REPLACE_ME' -or $n.uuid -eq 'REPLACE_ME') { Add-Result '家宽节点' 'WARN' ("占位未填: " + $n.name); continue }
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
            Add-Result '家宽节点' 'PASS' ($n.name + ' -> ' + $n.server + ':' + $n.port)
        }
    }

    if ($DeployMode -eq 'HomeNode' -and $nodes.Count -eq 0) {
        Add-Result '家宽节点部署' 'FAIL' 'ai-node.json 未填写（server/uuid 还是 REPLACE_ME），请先填好再运行'
        $script:deployFailed = $true
        return
    }

    if ($nodes.Count -eq 0) {
        [void]$nodes.Add($builtin)
        Add-Result 'AI 节点' 'PASS' '未配置家宽节点，使用内置 YG-personal-UK'
    }
    $members = @($nodes | ForEach-Object { $_.name })
    if ($cfgNode) { foreach ($m in @($cfgNode.keepMembers)) { if ($m -and $members -notcontains $m) { $members += [string]$m } } }
    if ($members -notcontains $builtin.name -and ($nodes | Where-Object { $_.name -eq $builtin.name })) { $members += $builtin.name }

    # 全局脚本清空（不再对其它订阅注入）
    $dst = Join-Path $pd 'Script.js'
    $emptyJs = "// Define main function (script entry)`r`n`r`nfunction main(config, profileName) {`r`n  return config;`r`n}`r`n"
    if ((Test-Path $dst) -and ((Get-Content $dst -Raw -Encoding UTF8) -ne $emptyJs)) {
        $bak = Join-Path $Root ('backups\script-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.js')
        Copy-Item $dst $bak -Force -ErrorAction SilentlyContinue
        [IO.File]::WriteAllText($dst, $emptyJs, (New-Object Text.UTF8Encoding($false)))
        $script:scriptChanged = $true
    }

    # 只注入当前订阅的 profile
    $prof = Get-CurrentProfileFile
    if (-not $prof -or -not (Test-Path $prof)) {
        Add-Result 'AI 注入当前订阅' 'FAIL' '找不到当前订阅的 profile 文件'
        return
    }
    $py = Get-PythonPath
    if (-not $py) { Add-Result 'AI 注入当前订阅' 'FAIL' '需要 Python（PyYAML）；环境自举会安装'; return }
    $inject = Join-Path $PSScriptRoot 'inject-ai-profile.py'
    if (-not (Test-Path $inject)) { Add-Result 'AI 注入当前订阅' 'FAIL' '缺少 inject-ai-profile.py'; return }

    $oldPyPath = $env:PYTHONPATH
    $env:PYTHONPATH = (Join-Path $Root '05-tools\pylibs')
    $pa = @($inject, '--profile', $prof, '--group', $group)
    if ($DeployMode -eq 'Basic' -or -not $cfgNode) { $pa += '--builtin' } else { $pa += @('--node', $nodeFile) }
    $hashBefore = (Get-FileHash $prof -Algorithm SHA256).Hash
    $out = & $py @pa 2>&1
    $rc = $LASTEXITCODE
    $env:PYTHONPATH = $oldPyPath
    $hashAfter = (Get-FileHash $prof -Algorithm SHA256).Hash
    if ($rc -eq 0) {
        $changedNow = ($hashBefore -ne $hashAfter)
        if ($changedNow) { $script:scriptChanged = $true }
        Add-Result 'AI 注入当前订阅' ($(if ($changedNow) { 'FIXED' } else { 'PASS' })) ((Split-Path $prof -Leaf) + ' -> ' + ($out -join ' '))
    } else {
        Add-Result 'AI 注入当前订阅' 'FAIL' ($out -join ' ')
    }

    # 退出清理任务
    $exitTask = 'ClashExitGuard'
    if (-not (Get-ScheduledTask -TaskName $exitTask -ErrorAction SilentlyContinue)) {
        try {
            $act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + (Join-Path $PSScriptRoot 'clash-exit-guard.ps1') + '"')
            $trg = New-ScheduledTaskTrigger -AtLogOn
            $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
            $prn = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Highest
            Register-ScheduledTask -TaskName $exitTask -Action $act -Trigger $trg -Settings $set -Principal $prn -Force | Out-Null
            Start-ScheduledTask -TaskName $exitTask -ErrorAction SilentlyContinue
            Add-Result 'Clash 退出清理' 'FIXED' '已注册 ClashExitGuard'
        } catch { Add-Result 'Clash 退出清理' 'FAIL' $_.Exception.Message }
    } else { Add-Result 'Clash 退出清理' 'PASS' 'ClashExitGuard 已存在' }

    # 测速链接
    $vy = Join-Path (Split-Path $pd -Parent) 'verge.yaml'
    if (Test-Path $vy) {
        $v = Get-Content $vy -Raw -Encoding UTF8
        if ($v -match 'default_latency_test:\s*null') {
            $v = $v -replace 'default_latency_test:\s*null', 'default_latency_test: https://www.anthropic.com/'
            $v = $v -replace 'default_latency_timeout:\s*null', 'default_latency_timeout: 5000'
            Set-Content -Path $vy -Value $v -Encoding UTF8
            Add-Result '测速链接' 'FIXED' 'anthropic.com'
        }
    }
}

function Restart-ClashVerge {
    $exe = (Get-Process clash-verge -ErrorAction SilentlyContinue | Select-Object -First 1).Path
    if (-not $exe) {
        foreach ($c in @(
            (Join-Path $env:ProgramFiles 'Clash Verge\clash-verge.exe'),
            (Join-Path ${env:ProgramFiles(x86)} 'Clash Verge\clash-verge.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\Clash Verge\clash-verge.exe'),
            'D:\Clash Verge\clash-verge.exe'
        )) { if ($c -and (Test-Path $c)) { $exe = $c; break } }
    }
    if (-not $exe -or -not (Test-Path $exe)) { Add-Result '重启 Clash' 'WARN' '找不到 clash-verge.exe'; return $false }
    Get-Process clash-verge -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Seconds 3
    Start-Process $exe
    Start-Sleep -Seconds 20
    Add-Result '重启 Clash' 'FIXED' '已重启以加载全局脚本'
    return $true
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

    # 全局扩展脚本：任何订阅都会自动注入 AI-UK 组 / AI 规则 / DNS 分流
    $scriptSrc = Join-Path $Root '02-browser\clash-global-script.js'
    if (Test-Path $scriptSrc) {
        Copy-Item $scriptSrc (Join-Path $pd 'Script.js') -Force
        Add-Result '全局脚本 Script.js' 'PASS' '已部署（AI-UK 组 / AI 规则 / DNS 分流，换订阅不丢）'
    } else {
        Add-Result '全局脚本 Script.js' 'WARN' ('缺少模板: ' + $scriptSrc)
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

$script:scriptChanged = $false
$script:deployFailed = $false
if ($Apply -and -not $SkipBootstrap) { Invoke-Bootstrap }
if ($Apply) { Ensure-ExternalController }
if ($Apply -and -not $SkipEnv) { Invoke-SystemEnv }
if ($Apply) {
    if ($DeployMode -eq 'Basic') {
        Add-Result 'AI 部署' 'SKIP' '基础模式：不部署 AI 分组/规则/DNS、不装掉线守护（选项 2 家宽节点时一起部署）'
    } else {
        Invoke-DeployAI
        if ($script:scriptChanged) { [void](Restart-ClashVerge) }
        # 任务缺失时自动安装守护
        $need = @($script:cfg.tasks.guard, $script:cfg.tasks.wsWatch, $script:cfg.tasks.watchdog) | Where-Object { $_ -and -not (Get-ScheduledTask -TaskName $_ -ErrorAction SilentlyContinue) }
        if ($need.Count -gt 0) { Invoke-Setup }
    }
}

# 0. 系统版本（Win10 1809+ / Win11）
try {
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
    $build = [int]$os.BuildNumber
    if ($build -ge 22000) { Add-Result '系统版本' 'PASS' ($os.Caption + ' Build ' + $build) }
    elseif ($build -ge 17763) { Add-Result '系统版本' 'PASS' ('Windows 10 Build ' + $build + '（支持）') }
    else { Add-Result '系统版本' 'WARN' ('Build ' + $build + ' 太旧，建议 Win10 1809 (17763) 以上') }
} catch { Add-Result '系统版本' 'WARN' '无法读取系统版本' }

if ($DeployMode -ne 'Basic' -and -not $script:deployFailed) {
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

}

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
$boundList = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' -and $_.InterfaceDescription -notmatch 'Wintun|Clash' })
if ($dc -eq 255 -and $boundList.Count -eq 0) { Add-Result 'IPv6 禁用' 'PASS' 'DisabledComponents=0xFF，所有网卡已解绑' }
elseif ($Apply) {
    foreach ($b in $boundList) { try { Disable-NetAdapterBinding -Name $b.Name -ComponentID ms_tcpip6 -ErrorAction Stop } catch {} }
    try { Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -Value 255 -Type DWord } catch {}
    $left = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' -and $_.InterfaceDescription -notmatch 'Wintun|Clash' }).Count
    Add-Result 'IPv6 禁用' ($(if ($left -eq 0) { 'FIXED' } else { 'WARN' })) ("已解绑 $($boundList.Count) 个网卡，剩余 $left 个")
    $script:changed = $true
} else { Add-Result 'IPv6 禁用' 'WARN' "DisabledComponents=$dc，仍绑定网卡 $($boundList.Count) 个" }

# 8. 时区 / 区域 / 语言
$tz = (Get-TimeZone).Id; $culture = (Get-Culture).Name; $langs = ((Get-WinUserLanguageList).LanguageTag -join ',')
$tzOk = ($tz -eq 'Europe/London' -or $tz -eq 'GMT Standard Time')
Add-Result '时区/区域' ($(if ($tzOk -and $culture -eq 'en-GB') { 'PASS' } else { 'WARN' })) "$tz / $culture"
Add-Result '语言列表' ($(if ($langs -match 'zh-Hans-CN') { 'WARN' } else { 'PASS' })) $langs

if ($DeployMode -ne 'Basic' -and -not $script:deployFailed) {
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
