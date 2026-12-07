# claude-guard-v5.ps1 —— 实时出口守护（1 秒级）
#
# 相比 v4 的升级：
#   1) 检测频率 20s → 1s（廉价检查：代理端口 + Clash 模式），深度校验（trace 要求 GB）每 15s 一次
#   2) 监控 Clash 模式：一旦不是 rule（被切成 direct/global），立刻记日志并自动改回 rule
#   3) 监控 TUN 网卡：Meta 消失（Clash 挂了）即刻判定故障
#   4) 故障时：防火墙封 claude.exe + 杀进程 + 关闭浏览器 Claude 标签页（不动浏览器本身）
#
# 配合（另有脚本写入）：Clash 规则里 PROCESS-NAME,claude.exe,AI-UK
#   → 只要还在规则模式，Claude 的流量永远走英国，不受域名规则影响
#
# 日志：<INSTALL_DIR>\logs\claude-guard.log
# 心跳：<INSTALL_DIR>\logs\claude-guard.heartbeat

param(
    [int]$FastSec        = 1,     # 廉价检查间隔（秒）
    [int]$DeepEverySec   = 15,    # 深度校验间隔（秒）
    [int]$TunEverySec    = 5,     # TUN 检查间隔（秒）
    [int]$FailThreshold  = 2,     # 连续失败几次触发封锁
    [int]$OkThreshold    = 4,     # 连续成功几次解除封锁
    [string]$ExpectCountry = 'GB',
    [switch]$NoAutoFixMode,       # 不自动把 Clash 改回 rule
    [switch]$DryRun
)

$ErrorActionPreference = 'Continue'

# 读取 guardian.config.json（换机器/改端口/改密钥都能自动跟上）
$Root = Split-Path $PSScriptRoot -Parent
$cfgPath = Join-Path $Root 'guardian.config.json'
$cfg = $null
if (Test-Path $cfgPath) { try { $cfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch {} }

$logPath   = Join-Path $Root 'logs\claude-guard.log'
$statePath = Join-Path $Root 'logs\claude-guard.state'
$hbPath    = Join-Path $Root 'logs\claude-guard.heartbeat'
$claudeExe = if ($cfg -and $cfg.claudeExe) { $cfg.claudeExe } else { Join-Path $env:LOCALAPPDATA 'AnthropicClaude\claude.exe' }
$proxyPort = if ($cfg -and $cfg.proxyPort) { [int]$cfg.proxyPort } else { 7897 }
$ctrlHost  = if ($cfg -and $cfg.controller) { $cfg.controller } else { '127.0.0.1:9097' }
$ctrl      = 'http://' + $ctrlHost
$secret    = if ($cfg -and $cfg.secret) { $cfg.secret } else { '' }
$ctrlAuth  = 'Bearer ' + $secret
$fwRule    = 'ClaudeGuard-Block-claude'
$tunName   = 'Meta'
# Win10/Win11 兼容：按名字没找到时，按 Wintun/Clash 描述找 TUN 网卡
try {
    $tunAdapter = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { $_.Name -eq 'Meta' -or $_.InterfaceDescription -match 'Wintun|Clash' } | Select-Object -First 1
    if ($tunAdapter) { $tunName = $tunAdapter.Name }
} catch {}

Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes -ErrorAction SilentlyContinue
Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue

function Write-Log($msg) {
    $line = ('{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff'), $msg)
    try { Add-Content -Path $logPath -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue } catch {}
}

function Test-Tcp([string]$h, [int]$p, [int]$timeoutMs = 800) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $iar = $c.BeginConnect($h, $p, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne($timeoutMs)) { $c.Close(); return $false }
        $c.EndConnect($iar); $c.Close(); return $true
    } catch { return $false }
}

function Get-ClashMode {
    try {
        $r = Invoke-RestMethod "$ctrl/configs" -Headers @{ Authorization = $ctrlAuth } -TimeoutSec 1
        return $r.mode
    } catch { return $null }   # null = 控制器都连不上
}

function Set-ClashRuleMode {
    try {
        $body = '{"mode":"rule"}'
        $r = Invoke-RestMethod "$ctrl/configs" -Method Patch -Headers @{ Authorization = $ctrlAuth; 'Content-Type' = 'application/json' } -Body $body -TimeoutSec 2
        return $true
    } catch { return $false }
}

function Get-RuntimeConfig {
    $f = Get-ChildItem 'C:\ProgramData\clash-verge-service\users\*\runtime\config.yaml' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($f) { return $f.FullName }
    return $null
}

function Repair-TunConfig {
    $rt = Get-RuntimeConfig
    if (-not $rt) { return $false }
    try {
        $txt = Get-Content $rt -Raw -Encoding UTF8
        $orig = $txt
        $txt = [regex]::Replace($txt, '(?m)^(\s{2})strict-route:\s*false', '$1strict-route: true')
        $txt = [regex]::Replace($txt, '(?m)^ipv6:\s*true', 'ipv6: false')
        if ($txt -eq $orig) { return $true }   # already correct
        Set-Content -Path $rt -Value $txt -Encoding UTF8 -NoNewline
        $body = @{ path = $rt } | ConvertTo-Json
        Invoke-RestMethod ('http://' + $ctrlHost + '/configs?force=true') -Method Put -Headers @{ Authorization = $ctrlAuth; 'Content-Type' = 'application/json' } -Body $body -TimeoutSec 10 | Out-Null
        Write-Log 'AUTO-FIX: tun.strict-route/ipv6 restored'
        return $true
    } catch {
        Write-Log ('AUTO-FIX tun failed: ' + $_.Exception.Message)
        return $false
    }
}

function Test-Tun {
    try {
        $ip = Get-NetIPAddress -InterfaceAlias $tunName -AddressFamily IPv4 -ErrorAction Stop
        return ($null -ne $ip)
    } catch { return $false }
}

function Test-Deep {
    try {
        $r = Invoke-WebRequest 'https://claude.ai/cdn-cgi/trace' -Proxy ("http://127.0.0.1:{0}" -f $proxyPort) -TimeoutSec 8 -UseBasicParsing
        $ip = ''; $loc = ''
        foreach ($l in ($r.Content -split "`n")) {
            if ($l -like 'ip=*')  { $ip  = $l.Substring(3).Trim() }
            if ($l -like 'loc=*') { $loc = $l.Substring(4).Trim() }
        }
        if ($loc -ne $ExpectCountry) { return @{ ok = $false; why = "exit $loc != $ExpectCountry (ip=$ip)" } }
        return @{ ok = $true; why = "ok ip=$ip loc=$loc" }
    } catch {
        return @{ ok = $false; why = ('trace failed: ' + $_.Exception.Message) }
    }
}

function Get-ClaudeProcs { return @(Get-Process -Name 'claude' -ErrorAction SilentlyContinue) }

function Close-ClaudeTabs {
    $closed = 0
    foreach ($browser in @('firefox', 'chrome', 'msedge')) {
        $procs = @(Get-Process -Name $browser -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 })
        foreach ($p in $procs) {
            try {
                $root = [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
                if (-not $root) { continue }
                $cond = New-Object System.Windows.Automation.PropertyCondition(
                    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                    [System.Windows.Automation.ControlType]::TabItem)
                $tabs = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
                foreach ($t in $tabs) {
                    $n = $t.Current.Name
                    if ($n -and ($n -match '(?i)^\s*claude(\b|\.)|claude\.ai|anthropic')) {
                        if ($DryRun) { Write-Log ("[dry] would close tab: {0} — {1}" -f $browser, $n); $closed++; continue }
                        try {
                            $t.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
                            Start-Sleep -Milliseconds 200
                            [System.Windows.Forms.SendKeys]::SendWait('^{w}')
                            Start-Sleep -Milliseconds 200
                            $closed++
                            Write-Log ("closed tab: {0} — {1}" -f $browser, $n)
                        } catch {}
                    }
                }
            } catch {}
        }
    }
    return $closed
}

function Block-Claude([string]$why) {
    if ($DryRun) { Write-Log ("[dry] would block+kill: {0}" -f $why); return }
    if (Test-Path $claudeExe) {
        try {
            if (-not (Get-NetFirewallRule -DisplayName $fwRule -ErrorAction SilentlyContinue)) {
                New-NetFirewallRule -DisplayName $fwRule -Direction Outbound -Program $claudeExe -Action Block -Profile Any -Enabled True -ErrorAction Stop | Out-Null
                Write-Log 'firewall block added: claude.exe'
            }
        } catch { Write-Log ('firewall rule failed: ' + $_.Exception.Message) }
    }
    $procs = Get-ClaudeProcs
    foreach ($p in $procs) { try { Stop-Process -Id $p.Id -Force -ErrorAction Stop } catch {} }
    if ($procs.Count -gt 0) { Write-Log ("KILLED {0} claude process(es)" -f $procs.Count) }
    $n = Close-ClaudeTabs
    if ($n -gt 0) { Write-Log ("closed {0} Claude tab(s)" -f $n) }
    Write-Log ("BLOCKED: {0}" -f $why)
    Set-Content -Path $statePath -Value 'blocked' -Encoding ASCII
}

function Unblock-Claude {
    if ($DryRun) { Write-Log '[dry] would unblock'; return }
    try {
        if (Get-NetFirewallRule -DisplayName $fwRule -ErrorAction SilentlyContinue) {
            Remove-NetFirewallRule -DisplayName $fwRule -ErrorAction Stop
            Write-Log 'firewall block removed: claude.exe'
        }
    } catch { Write-Log ('unblock failed: ' + $_.Exception.Message) }
    Set-Content -Path $statePath -Value 'open' -Encoding ASCII
}

# 清掉 v3 遗留
foreach ($r in @('ClaudeGuard-Block-chrome', 'ClaudeGuard-Block-firefox')) {
    Get-NetFirewallRule -DisplayName $r -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
}

Write-Log ('guard v5 started: fast={0}s deep={1}s tun={2}s fail={3} ok={4} expect={5} autofix={6}' -f $FastSec, $DeepEverySec, $TunEverySec, $FailThreshold, $OkThreshold, $ExpectCountry, (-not $NoAutoFixMode))

$fail = 0; $ok = 0; $tick = 0
$lastDeepOk = (Get-Date)
$deepFail = 0

while ($true) {
    $tick++
    try { Set-Content -Path $hbPath -Value ((Get-Date).ToString('o')) -Encoding ASCII -ErrorAction SilentlyContinue } catch {}

    $problem = $null

    # ---- 1) Clash 模式 ----
    $mode = Get-ClashMode
    if ($null -eq $mode) {
        $problem = 'controller unreachable'
    } elseif ($mode -ne 'rule') {
        $problem = "clash mode=$mode"
        if (-not $NoAutoFixMode -and -not $DryRun) {
            if (Set-ClashRuleMode) { Write-Log ("AUTO-FIX: clash mode $mode -> rule") }
            else { Write-Log ("AUTO-FIX failed: mode $mode") }
        }
    }

    # ---- 2) 代理端口 ----
    if (-not $problem -and -not (Test-Tcp '127.0.0.1' $proxyPort 800)) {
        $problem = 'proxy port closed'
    }

    # ---- 3) TUN 网卡（每 TunEverySec 秒）----
    if (-not $problem -and ($tick % [Math]::Max(1, $TunEverySec)) -eq 0) {
        if (-not (Test-Tun)) { $problem = "TUN adapter '$tunName' missing" }
        else { [void](Repair-TunConfig) }
    }

    # ---- 4) 深度校验（每 DeepEverySec 秒）----
    if (-not $problem -and ($tick % [Math]::Max(1, $DeepEverySec)) -eq 0) {
        $d = Test-Deep
        if ($d.ok) { $deepFail = 0; $lastDeepOk = Get-Date }
        else {
            $deepFail++
            if ($deepFail -ge $FailThreshold) { $problem = $d.why } else { Write-Log ("deep check failed ({0}/{1}): {2}" -f $deepFail, $FailThreshold, $d.why) }
        }
    }

    if ($problem) {
        $fail++; $ok = 0
        if ($fail -le 3) { Write-Log ("FAIL {0}/{1}: {2}" -f $fail, $FailThreshold, $problem) }
        if ($fail -ge $FailThreshold) {
            Block-Claude $problem
            $fail = 0; $deepFail = 0
            # 封锁后稍等，避免 1 秒循环里连刷日志
            Start-Sleep -Seconds 3
        }
    } else {
        $fail = 0
        $ok++
        if ($ok -ge $OkThreshold) {
            $state = ''
            if (Test-Path $statePath) { $state = (Get-Content $statePath -Raw).Trim() }
            if ($state -eq 'blocked') { Unblock-Claude }
            $ok = 0
        }
    }

    Start-Sleep -Seconds $FastSec
}
