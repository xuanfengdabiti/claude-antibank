<#
claude-guard.ps1 — Windows 事件驱动防封守护（fail-closed）

实时检测（不靠轮询）：
  1. WMI Win32_ProcessStartTrace / Win32_ProcessStopTrace — 内核进程事件；被守护进程
     （claude.exe / claude-desktop / Claude Code CLI / Agentero 及其进程树）启动的瞬间
     立即做一次健康校验。
  2. NetworkChange.NetworkAvailabilityChanged / NetworkAddressChanged — 链路断开/恢复
     立即校验（断网 fail-closed）。
  3. mihomo WebSocket /connections — 被守护进程的 Anthropic 连接未经过 Claude 分组 →
     立即封锁；有连接活动时重新校验出口。
  4. mihomo WebSocket /logs?level=warning — Claude 分组/Anthropic 域名拨号失败达到阈值
     → 封锁。
  5. WebSocket 断开超过 wsDeadSec 且被守护进程在跑（或已封锁）→ 封锁。
  6. 低频对账（reconcileSec，默认 10s）只是兜底；不是检测路径。

封锁动作：先关闭窗口/强杀被守护进程（含进程树），再用 Windows 防火墙（组 ClaudeGuard）
按目的地址（解析出的 Anthropic IP + 静态 CIDR）与可执行文件路径（claude.exe 等）出站阻止。
退出/崩溃时若处于 blocked 状态会保留防火墙规则（fail-closed），只有健康复检通过或显式
运行 unblock-guard.ps1 才解除。

用法：
  powershell -ExecutionPolicy Bypass -File claude-guard.ps1            # 守护循环（需管理员）
  powershell -ExecutionPolicy Bypass -File claude-guard.ps1 -Once      # 只读体检（JSON）
  powershell -ExecutionPolicy Bypass -File claude-guard.ps1 -Dry       # 只记录，不杀不封
  powershell -ExecutionPolicy Bypass -File claude-guard.ps1 -ConfigPath <path>
#>
param(
    [switch]$Once,
    [switch]$Dry,
    [string]$ConfigPath = ""
)

$ErrorActionPreference = 'Stop'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

$script:GuardRoot = if ($env:CLAUDE_GUARD_ROOT) { $env:CLAUDE_GUARD_ROOT } else { Join-Path $env:ProgramData 'ClaudeEnvClient' }
$script:ConfigFile = if ($ConfigPath) { $ConfigPath } elseif ($env:CLAUDE_GUARD_CONFIG) { $env:CLAUDE_GUARD_CONFIG } else { Join-Path $script:GuardRoot 'guardian.config.json' }
if (-not (Test-Path -LiteralPath $script:ConfigFile)) {
    $alt = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClient'
    if (Test-Path -LiteralPath (Join-Path $alt 'guardian.config.json')) {
        $script:GuardRoot = $alt
        $script:ConfigFile = Join-Path $alt 'guardian.config.json'
    }
}
$script:LogDir = Join-Path $script:GuardRoot 'logs'
$script:LogFile = Join-Path $script:LogDir 'claude-guard.log'
$script:StateFile = Join-Path $script:LogDir 'claude-guard.state'
$script:HeartbeatFile = Join-Path $script:LogDir 'claude-guard.heartbeat'
$script:FwGroup = 'ClaudeGuard'
$script:DryRun = [bool]$Dry
$script:StopRequested = $false

$ANTHROPIC_HOSTS = @('claude.ai', 'anthropic.com', 'claude.com', 'claudeusercontent.com', 'clau.de', 'claudemcpclient.com', 'claudemcpcontent.com', 'anthropic.auth0.com')
$ANTHROPIC_RESOLVE_HOSTS = @('claude.ai', 'api.anthropic.com', 'claude.com', 'claudeusercontent.com')
$DEFAULT_BLOCK_CIDRS = @('160.79.104.0/21', '2607:6bc0::/32')
$DIAL_ERROR_WORDS = @('error', 'timeout', 'refused', 'failed', 'reset', 'no route', 'unreachable', 'eof')
$NODE_LIKE = @('node.exe', 'nodejs.exe', 'bun.exe', 'claude.exe', 'claude-code.exe')

# --------------------------------------------------------------------- helpers

function ConvertTo-List {
    param($Value, [string[]]$Default = @())
    if ($null -eq $Value) { return @($Default) }
    if ($Value -is [string]) {
        if ($Value.Trim() -eq '') { return @($Default) }
        return @($Value -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    }
    $items = @($Value | ForEach-Object { [string]$_ } | Where-Object { $_.Trim() })
    if ($items.Count -eq 0) { return @($Default) }
    return $items
}

function ConvertTo-Bool {
    param($Value, [bool]$Default = $false)
    if ($null -eq $Value) { return $Default }
    if ($Value -is [bool]) { return $Value }
    return @('1', 'true', 'yes', 'on') -contains ([string]$Value).Trim().ToLowerInvariant()
}

function Read-GuardConfig {
    if (-not (Test-Path -LiteralPath $script:ConfigFile)) {
        throw "缺少守护配置：$($script:ConfigFile)（复制 scripts\guard\guardian.config.example.json 后填写）"
    }
    $raw = Get-Content -LiteralPath $script:ConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $cfg = @{
        Controller          = if ($raw.controller) { ([string]$raw.controller -replace '^https?://', '').TrimEnd('/') } else { 'auto' }
        Secret              = if ($null -ne $raw.secret) { [string]$raw.secret } else { '' }
        Group               = if ($raw.group) { [string]$raw.group } else { 'Claude' }
        ProxyPort           = if ($raw.proxyPort) { [int]$raw.proxyPort } else { 7897 }
        ExpectCountry       = if ($raw.expectCountry) { ([string]$raw.expectCountry).ToUpperInvariant() } else { 'GB' }
        ClaudeProcs         = @(ConvertTo-List ($raw.claudeProcs) @('claude.exe', 'claude-desktop.exe', 'claude') | ForEach-Object { $_.ToLowerInvariant() })
        ClaudeCmdPatterns   = @(ConvertTo-List ($raw.claudeCmdPatterns) @('@anthropic-ai/claude-code', 'claude-code\cli.js', 'claude-code/cli.js'))
        ClientProcs         = @(ConvertTo-List ($raw.clientProcs) @('agentero.exe', 'Agentero.exe') | ForEach-Object { $_.ToLowerInvariant() })
        StrictNetwork       = ConvertTo-Bool $raw.strictNetwork $true
        RequireTun          = ConvertTo-Bool $raw.requireTun $false
        BlockMode           = if ($raw.blockMode -and ([string]$raw.blockMode).ToLowerInvariant() -eq 'full') { 'full' } else { 'dest' }
        BlockCidrs          = @(ConvertTo-List ($raw.blockCidrs) $DEFAULT_BLOCK_CIDRS)
        ResolveTimeoutSec   = if ($raw.resolveTimeoutSec) { [double]$raw.resolveTimeoutSec } else { 2.0 }
        FailThreshold       = if ($raw.failThreshold) { [int]$raw.failThreshold } else { 2 }
        OkThreshold         = if ($raw.okThreshold) { [int]$raw.okThreshold } else { 2 }
        TraceTimeoutSec     = if ($raw.traceTimeoutSec) { [double]$raw.traceTimeoutSec } else { 3.0 }
        TraceMinIntervalSec = if ($raw.traceMinIntervalSec) { [double]$raw.traceMinIntervalSec } else { 1.0 }
        DialFailWindowSec   = if ($raw.dialFailWindowSec) { [double]$raw.dialFailWindowSec } else { 10.0 }
        DialFailThreshold   = if ($raw.dialFailThreshold) { [int]$raw.dialFailThreshold } else { 2 }
        WsDeadSec           = if ($raw.wsDeadSec) { [double]$raw.wsDeadSec } else { 3.0 }
        WsReconnectSec      = if ($raw.wsReconnectSec) { [double]$raw.wsReconnectSec } else { 2.0 }
        BlockedRecheckSec   = if ($raw.blockedRecheckSec) { [double]$raw.blockedRecheckSec } else { 3.0 }
        ReconcileSec        = if ($raw.reconcileSec) { [double]$raw.reconcileSec } else { 10.0 }
    }
    return $cfg
}

function Write-GuardLog {
    param([string]$Message)
    $line = "{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    try {
        if (-not (Test-Path -LiteralPath $script:LogDir)) { New-Item -ItemType Directory -Path $script:LogDir -Force | Out-Null }
        Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
    } catch {}
    if (-not $Once) { try { Write-Host $line } catch {} }
}

function Write-Heartbeat {
    try {
        if (-not (Test-Path -LiteralPath $script:LogDir)) { New-Item -ItemType Directory -Path $script:LogDir -Force | Out-Null }
        Set-Content -LiteralPath $script:HeartbeatFile -Value (Get-Date -Format 'yyyy-MM-ddTHH:mm:sszzz') -Encoding ASCII
    } catch {}
}

function Get-GuardState {
    try {
        if (Test-Path -LiteralPath $script:StateFile) { return (Get-Content -LiteralPath $script:StateFile -Raw).Trim() }
    } catch {}
    return 'open'
}

function Set-GuardState {
    param([string]$Value)
    if ($script:DryRun) { return }
    try {
        if (-not (Test-Path -LiteralPath $script:LogDir)) { New-Item -ItemType Directory -Path $script:LogDir -Force | Out-Null }
        Set-Content -LiteralPath $script:StateFile -Value $Value -Encoding ASCII
    } catch {}
}

function Get-YamlScalar {
    param([string]$Text, [string]$Key)
    if (-not $Text) { return '' }
    $m = [regex]::Match($Text, "(?m)^\s*$([regex]::Escape($Key))\s*:\s*(.*?)\s*$")
    if (-not $m.Success) { return '' }
    $v = $m.Groups[1].Value
    $v = ($v -split ' #', 2)[0].Trim()
    if ($v.Length -ge 2 -and ($v[0] -eq '"' -or $v[0] -eq "'") -and $v[-1] -eq $v[0]) { $v = $v.Substring(1, $v.Length - 2) }
    return $v
}

function Get-CandidateControllers {
    param($Cfg)
    $list = New-Object System.Collections.ArrayList
    if ($Cfg.Controller -and $Cfg.Controller -ne 'auto') {
        [void]$list.Add(@{ Controller = $Cfg.Controller; Secret = $Cfg.Secret; ProxyPort = [int]$Cfg.ProxyPort })
    } else {
        $rtRoot = Join-Path $env:ProgramData 'clash-verge-service\users'
        if (Test-Path -LiteralPath $rtRoot) {
            Get-ChildItem -LiteralPath $rtRoot -Directory -ErrorAction SilentlyContinue | ForEach-Object {
                $f = Join-Path $_.FullName 'runtime\config.yaml'
                if (Test-Path -LiteralPath $f) {
                    $t = Get-Content -LiteralPath $f -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
                    $ctrl = Get-YamlScalar $t 'external-controller'
                    if ($ctrl) {
                        $port = Get-YamlScalar $t 'mixed-port'
                        if (-not $port) { $port = Get-YamlScalar $t 'port' }
                        [void]$list.Add(@{
                            Controller = $ctrl
                            Secret     = (Get-YamlScalar $t 'secret')
                            ProxyPort  = if ($port -match '^\d+$') { [int]$port } else { [int]$Cfg.ProxyPort }
                        })
                    }
                }
            }
        }
        $verge = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev\verge.yaml'
        if (Test-Path -LiteralPath $verge) {
            $t = Get-Content -LiteralPath $verge -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
            $ctrl = Get-YamlScalar $t 'external-controller'
            if ($ctrl) { [void]$list.Add(@{ Controller = $ctrl; Secret = (Get-YamlScalar $t 'secret'); ProxyPort = [int]$Cfg.ProxyPort }) }
        }
        [void]$list.Add(@{ Controller = '127.0.0.1:9097'; Secret = $Cfg.Secret; ProxyPort = [int]$Cfg.ProxyPort })
        [void]$list.Add(@{ Controller = '127.0.0.1:9090'; Secret = $Cfg.Secret; ProxyPort = [int]$Cfg.ProxyPort })
    }
    $unique = New-Object System.Collections.ArrayList
    $seen = @{}
    foreach ($item in $list) {
        $key = "{0}|{1}" -f $item.Controller, $item.Secret
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        [void]$unique.Add($item)
    }
    return @($unique)
}

function Invoke-Api {
    param([string]$Controller, [string]$Secret, [string]$Path, [string]$Method = 'GET', [string]$Body = '', [int]$TimeoutMs = 1000)
    $result = @{ status = 0; text = '' }
    try {
        $req = [System.Net.HttpWebRequest]::Create("http://$Controller$Path")
        $req.Proxy = $null
        $req.Timeout = $TimeoutMs
        $req.ReadWriteTimeout = $TimeoutMs
        $req.Method = $Method
        $req.Accept = 'application/json'
        $req.UserAgent = 'ClaudeEnvClient-Win/0.1'
        if ($Secret) { $req.Headers.Add('Authorization', "Bearer $Secret") }
        if ($Body) {
            $req.ContentType = 'application/json'
            $bytes = [System.Text.Encoding]::UTF8.GetBytes($Body)
            $req.ContentLength = $bytes.Length
            $stream = $req.GetRequestStream()
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.Close()
        }
        $resp = $req.GetResponse()
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $result.text = $reader.ReadToEnd()
        $result.status = [int]$resp.StatusCode
        $reader.Close()
        $resp.Close()
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) {
            try { $result.status = [int]$_.Exception.Response.StatusCode } catch { $result.status = 0 }
        }
    } catch {
        $result.status = 0
    }
    return $result
}

function Test-PortOpen {
    param([int]$Port, [int]$TimeoutMs = 600)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) {
            $client.EndConnect($iar)
            return $true
        }
        return $false
    } catch {
        return $false
    } finally {
        try { $client.Close() } catch {}
    }
}

function Get-TraceLoc {
    param([int]$Port, [double]$TimeoutSec)
    try {
        $req = [System.Net.HttpWebRequest]::Create('https://claude.ai/cdn-cgi/trace')
        $req.Proxy = New-Object System.Net.WebProxy("http://127.0.0.1:$Port")
        $ms = [int]([Math]::Max(500, $TimeoutSec * 1000))
        $req.Timeout = $ms
        $req.ReadWriteTimeout = $ms
        $req.UserAgent = 'ClaudeEnvClient-Win/0.1'
        $resp = $req.GetResponse()
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $text = $reader.ReadToEnd()
        $reader.Close()
        $resp.Close()
        foreach ($line in ($text -split "`n")) {
            if ($line -match '^loc=(.+)$') { return $matches[1].Trim().ToUpperInvariant() }
        }
        return ''
    } catch {
        return ''
    }
}

function Test-Health {
    param($Cfg, $Controller)
    $r = Invoke-Api -Controller $Controller.Controller -Secret $Controller.Secret -Path '/configs' -TimeoutMs 1000
    if ($r.status -eq 0) { return @{ ok = $false; problem = 'controller unreachable'; hard = $true; neutral = $false; loc = '' } }
    if ($r.status -ge 400) { return @{ ok = $false; problem = "controller HTTP $($r.status)"; hard = $true; neutral = $false; loc = '' } }
    try { $runtime = $r.text | ConvertFrom-Json } catch {
        return @{ ok = $false; problem = 'controller bad JSON'; hard = $true; neutral = $false; loc = '' }
    }
    $mode = [string]$runtime.mode
    if ($mode -ne 'rule') {
        [void](Invoke-Api -Controller $Controller.Controller -Secret $Controller.Secret -Path '/configs' -Method 'PATCH' -Body '{"mode":"rule"}' -TimeoutMs 1500)
        return @{ ok = $false; problem = "mode=$mode"; hard = $false; neutral = $false; loc = '' }
    }
    $livePort = 0
    try {
        if ($runtime.'mixed-port' -and [int]$runtime.'mixed-port' -gt 0) { $livePort = [int]$runtime.'mixed-port' }
        elseif ($runtime.port -and [int]$runtime.port -gt 0) { $livePort = [int]$runtime.port }
    } catch { $livePort = 0 }
    if ($livePort -le 0) { $livePort = [int]$Cfg.ProxyPort }
    if (-not (Test-PortOpen -Port $livePort)) {
        return @{ ok = $false; problem = "proxy port $livePort closed"; hard = $true; neutral = $false; loc = '' }
    }
    if ($Cfg.RequireTun) {
        $tunOn = $false
        try { if ($null -ne $runtime.tun -and $runtime.tun.enable -eq $true) { $tunOn = $true } } catch {}
        if (-not $tunOn) { return @{ ok = $false; problem = 'TUN not enabled'; hard = $true; neutral = $false; loc = '' } }
    }
    $loc = Get-TraceLoc -Port $livePort -TimeoutSec $Cfg.TraceTimeoutSec
    if ($loc -eq $Cfg.ExpectCountry) { return @{ ok = $true; problem = ''; hard = $false; neutral = $false; loc = $loc } }
    if ($loc) { return @{ ok = $false; problem = "exit $loc != $($Cfg.ExpectCountry)"; hard = $true; neutral = $false; loc = $loc } }
    if ($Cfg.StrictNetwork) {
        return @{ ok = $false; problem = 'trace failed (proxy/exit unreachable)'; hard = $false; neutral = $false; loc = '' }
    }
    return @{ ok = $false; problem = 'trace unavailable (record only)'; hard = $false; neutral = $true; loc = '' }
}

# ------------------------------------------------------------------ processes

function Get-ProcessTable {
    $table = @{}
    try {
        Get-CimInstance -ClassName Win32_Process -ErrorAction Stop | ForEach-Object {
            $table[[int]$_.ProcessId] = $_
        }
    } catch {}
    return $table
}

function Get-GuardedReason {
    param($Proc, $Table, $Cfg, [int]$SelfPid)
    $procId = [int]$Proc.ProcessId
    if ($procId -eq $SelfPid) { return $null }
    $name = ([string]$Proc.Name).ToLowerInvariant()
    $cmd = [string]$Proc.CommandLine
    $cmdLow = $cmd.ToLowerInvariant()
    if ($cmdLow -match 'claude-guard\.ps1|unblock-guard\.ps1|install-guard\.ps1') { return $null }
    if ($Cfg.ClaudeProcs -contains $name) { return 'claudeProcs' }
    if ($NODE_LIKE -contains $name) {
        foreach ($pattern in $Cfg.ClaudeCmdPatterns) {
            if ($pattern -and $cmdLow.Contains($pattern.ToLowerInvariant())) { return 'claudeCmdPatterns' }
        }
    }
    if ($Cfg.ClientProcs -contains $name) { return 'clientProcs' }
    $cur = [int]$Proc.ParentProcessId
    $hops = 0
    while ($cur -and $hops -lt 64) {
        $parent = $Table[$cur]
        if (-not $parent) { break }
        if ($Cfg.ClientProcs -contains ([string]$parent.Name).ToLowerInvariant()) { return 'clientProcs-tree' }
        $cur = [int]$parent.ParentProcessId
        $hops++
    }
    return $null
}

function Get-GuardedProcesses {
    param($Cfg)
    $table = Get-ProcessTable
    $selfPid = $PID
    $found = New-Object System.Collections.ArrayList
    foreach ($proc in $table.Values) {
        $reason = Get-GuardedReason -Proc $proc -Table $table -Cfg $Cfg -SelfPid $selfPid
        if ($reason) {
            [void]$found.Add(@{
                Pid = [int]$proc.ProcessId
                Name = [string]$proc.Name
                Path = [string]$proc.ExecutablePath
                CommandLine = [string]$proc.CommandLine
                Via = $reason
            })
        }
    }
    return @($found)
}

function Get-GuardedTreeIds {
    param($Cfg)
    $table = Get-ProcessTable
    $selfPid = $PID
    $keep = New-Object 'System.Collections.Generic.HashSet[int]'
    foreach ($proc in $table.Values) {
        $reason = Get-GuardedReason -Proc $proc -Table $table -Cfg $Cfg -SelfPid $selfPid
        if ($reason) { [void]$keep.Add([int]$proc.ProcessId) }
    }
    $changed = $true
    while ($changed) {
        $changed = $false
        foreach ($proc in $table.Values) {
            $procId = [int]$proc.ProcessId
            if (-not $keep.Contains($procId) -and $keep.Contains([int]$proc.ParentProcessId)) {
                [void]$keep.Add($procId)
                $changed = $true
            }
        }
    }
    return @($keep)
}

function Stop-GuardedProcesses {
    param($Cfg)
    if ($script:DryRun) { return @() }
    $ids = @(Get-GuardedTreeIds -Cfg $Cfg)
    if ($ids.Count -eq 0) { return @() }
    foreach ($procId in $ids) {
        try {
            $gp = Get-Process -Id $procId -ErrorAction Stop
            [void]$gp.CloseMainWindow()
        } catch {}
    }
    Start-Sleep -Milliseconds 250
    foreach ($procId in $ids) {
        try { Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue } catch {}
    }
    return $ids
}

# ------------------------------------------------------------------ firewall

function Resolve-AnthropicIps {
    param($Cfg)
    $found = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($hostName in $ANTHROPIC_RESOLVE_HOSTS) {
        try {
            [System.Net.Dns]::GetHostAddresses($hostName) | ForEach-Object {
                $addr = $_.IPAddressToString
                if ($addr -and $addr -notmatch '^(127\.|0\.0\.0\.0|::1$|fe80:|169\.254\.)') { [void]$found.Add($addr) }
            }
        } catch {}
    }
    return @($found)
}

function Remove-FirewallBlock {
    try {
        Get-NetFirewallRule -Group $script:FwGroup -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
    } catch {}
}

function Set-FirewallBlock {
    param($Cfg, [string[]]$Ips, [string[]]$Paths)
    if ($script:DryRun) { return }
    Remove-FirewallBlock
    $addrs = New-Object System.Collections.ArrayList
    foreach ($cidr in $Cfg.BlockCidrs) { if ($cidr) { [void]$addrs.Add([string]$cidr) } }
    foreach ($ip in $Ips) { if ($ip) { [void]$addrs.Add([string]$ip) } }
    if ($addrs.Count -gt 0) {
        try {
            New-NetFirewallRule -Group $script:FwGroup -DisplayName 'ClaudeGuard-Block-Anthropic-IPs' `
                -Direction Outbound -Action Block -RemoteAddress ([string[]]$addrs) -Profile Any -Enabled True -ErrorAction Stop | Out-Null
        } catch {
            Write-GuardLog "firewall destination rule failed: $($_.Exception.Message)"
        }
    }
    $index = 0
    $seen = @{}
    foreach ($exe in $Paths) {
        if (-not $exe) { continue }
        $base = [System.IO.Path]::GetFileName($exe).ToLowerInvariant()
        if ($base -in @('node.exe', 'nodejs.exe', 'bun.exe', 'powershell.exe', 'pwsh.exe', 'cmd.exe')) { continue }
        if ($seen.ContainsKey($exe)) { continue }
        $seen[$exe] = $true
        $index++
        try {
            New-NetFirewallRule -Group $script:FwGroup -DisplayName "ClaudeGuard-Block-Program-$index" `
                -Direction Outbound -Action Block -Program $exe -Profile Any -Enabled True -ErrorAction Stop | Out-Null
        } catch {
            Write-GuardLog "firewall program rule failed ($exe): $($_.Exception.Message)"
        }
    }
}

# ---------------------------------------------------------------- ws payloads

function Test-AnthropicHost {
    param([string]$HostName)
    $value = ([string]$HostName).Trim().ToLowerInvariant().TrimEnd('.')
    if (-not $value) { return $false }
    foreach ($suffix in $ANTHROPIC_HOSTS) {
        if ($value -eq $suffix -or $value.EndsWith('.' + $suffix)) { return $true }
    }
    return $false
}

function Test-GuardedMeta {
    param($Meta, $Cfg)
    if ($null -eq $Meta) { return $false }
    $name = ([string]$Meta.process).ToLowerInvariant()
    $path = ([string]$Meta.processPath).ToLowerInvariant().Replace('/', '\')
    $base = ''
    try { $base = [System.IO.Path]::GetFileName($path).ToLowerInvariant() } catch {}
    $names = @($Cfg.ClaudeProcs) + @($Cfg.ClientProcs)
    if ($name -and ($names -contains $name)) { return $true }
    if ($base -and ($names -contains $base)) { return $true }
    foreach ($candidate in $names) { if ($path.EndsWith('\' + $candidate)) { return $true } }
    return $false
}

function Test-ClaudeMeta {
    param($Meta, $Cfg)
    if ($null -eq $Meta) { return $false }
    $name = ([string]$Meta.process).ToLowerInvariant()
    $path = ([string]$Meta.processPath).ToLowerInvariant().Replace('/', '\')
    $base = ''
    try { $base = [System.IO.Path]::GetFileName($path).ToLowerInvariant() } catch {}
    if ($Cfg.ClaudeProcs -contains $name -or ($base -and ($Cfg.ClaudeProcs -contains $base))) { return $true }
    foreach ($pattern in $Cfg.ClaudeCmdPatterns) {
        if ($pattern -and $path.Contains($pattern.ToLowerInvariant().Replace('/', '\'))) { return $true }
    }
    return $false
}

function Test-DialFailure {
    param([string]$Payload, $Cfg)
    $low = ([string]$Payload).ToLowerInvariant()
    if ($low -notmatch 'dial') { return $false }
    $hasError = $false
    foreach ($word in $DIAL_ERROR_WORDS) { if ($low.Contains($word)) { $hasError = $true; break } }
    if (-not $hasError) { return $false }
    if ($low.Contains($Cfg.Group.ToLowerInvariant())) { return $true }
    foreach ($hostName in $ANTHROPIC_HOSTS) { if ($low.Contains($hostName)) { return $true } }
    foreach ($name in (@($Cfg.ClaudeProcs) + @($Cfg.ClientProcs))) { if ($name -and $low.Contains($name.ToLowerInvariant())) { return $true } }
    return $false
}

# -------------------------------------------------------------- ws background

function Start-WsWorker {
    param([string]$Controller, [string]$Secret, [string]$Path, [string]$Tag, $Queue)
    $rs = [runspacefactory]::CreateRunspace()
    $rs.Open()
    $ps = [powershell]::Create()
    $ps.Runspace = $rs
    [void]$ps.AddScript({
        param($Controller, $Secret, $Path, $Tag, $Queue)
        $token = [System.Threading.CancellationToken]::None
        $uriPath = $Path
        if ($Secret) {
            if ($uriPath.Contains('?')) { $uriPath = $uriPath + '&token=' + [Uri]::EscapeDataString($Secret) }
            else { $uriPath = $uriPath + '?token=' + [Uri]::EscapeDataString($Secret) }
        }
        while ($true) {
            $ws = $null
            try {
                $ws = New-Object System.Net.WebSockets.ClientWebSocket
                if ($Secret) { $ws.Options.SetRequestHeader('Authorization', "Bearer $Secret") }
                $uri = [Uri]("ws://" + $Controller + $uriPath)
                $ws.ConnectAsync($uri, $token).GetAwaiter().GetResult()
                [void]$Queue.Add(@{ tag = 'ws_up'; source = $Tag })
                $buf = New-Object byte[] 65536
                $sb = New-Object System.Text.StringBuilder
                while ($ws.State -eq [System.Net.WebSockets.WebSocketState]::Open) {
                    $seg = New-Object 'System.ArraySegment[byte]' -ArgumentList (,$buf)
                    $res = $ws.ReceiveAsync($seg, $token).GetAwaiter().GetResult()
                    if ($res.MessageType -eq [System.Net.WebSockets.WebSocketMessageType]::Close) { break }
                    if ($res.MessageType -eq [System.Net.WebSockets.WebSocketMessageType]::Text) {
                        [void]$sb.Append([System.Text.Encoding]::UTF8.GetString($buf, 0, $res.Count))
                        if ($res.EndOfMessage) {
                            [void]$Queue.Add(@{ tag = 'ws_text'; source = $Tag; text = $sb.ToString() })
                            [void]$sb.Clear()
                        }
                    }
                }
            } catch {
                [void]$Queue.Add(@{ tag = 'ws_error'; source = $Tag; text = $_.Exception.Message })
            } finally {
                if ($ws) { try { $ws.Dispose() } catch {} }
                [void]$Queue.Add(@{ tag = 'ws_down'; source = $Tag })
            }
            Start-Sleep -Milliseconds 2000
        }
    }).AddArgument($Controller).AddArgument($Secret).AddArgument($Path).AddArgument($Tag).AddArgument($Queue)
    $handle = $ps.BeginInvoke()
    return @{ ps = $ps; rs = $rs; handle = $handle; tag = $Tag }
}

function Stop-WsWorkers {
    param($Workers)
    foreach ($w in @($Workers)) {
        if ($null -eq $w) { continue }
        try { $w.ps.Stop() } catch {}
        try { $w.ps.Dispose() } catch {}
        try { $w.rs.Close() } catch {}
    }
}

# -------------------------------------------------------------------- engine

$script:Cfg = $null
$script:Controllers = @()
$script:ActiveController = $null
$script:OkCount = 0
$script:FailTimes = @()
$script:DialTimes = @()
$script:RetryAt = $null
$script:LastTrace = [DateTime]::MinValue
$script:WsConn = @{ connections = $false; logs = $false }
$script:WsConnected = $false
$script:WsLostAt = Get-Date
$script:WsBlocked = $false

function Get-ActiveController {
    param([switch]$Force)
    if ($script:ActiveController -and -not $Force) { return $script:ActiveController }
    $candidates = @(Get-CandidateControllers -Cfg $script:Cfg)
    foreach ($candidate in $candidates) {
        $r = Invoke-Api -Controller $candidate.Controller -Secret $candidate.Secret -Path '/configs' -TimeoutMs 800
        if ($r.status -gt 0 -and $r.status -lt 400) {
            $script:ActiveController = $candidate
            return $candidate
        }
    }
    return $null
}

function Invoke-Evaluate {
    param([string]$Trigger, [switch]$Quick)
    $cfg = $script:Cfg
    $state = Get-GuardState
    $guarded = @(Get-GuardedProcesses -Cfg $cfg)
    if ($guarded.Count -eq 0 -and $state -ne 'blocked') {
        $script:OkCount = 0
        $script:FailTimes = @()
        return 'idle'
    }
    $controller = Get-ActiveController
    if (-not $controller) {
        $res = @{ ok = $false; problem = 'controller unreachable'; hard = $true; neutral = $false; loc = '' }
    } else {
        $res = Test-Health -Cfg $cfg -Controller $controller
        if ($res.problem -eq 'controller unreachable' -and $cfg.Controller -eq 'auto') {
            $fresh = Get-ActiveController -Force
            if ($fresh -and ($fresh.Controller -ne $controller.Controller -or $fresh.Secret -ne $controller.Secret)) {
                $controller = $fresh
                Write-GuardLog ("controller auto re-resolved: {0}" -f $fresh.Controller)
                $res = Test-Health -Cfg $cfg -Controller $controller
            }
        }
    }
    if ($res.ok) {
        $script:FailTimes = @()
        $script:RetryAt = $null
        $script:OkCount++
        if ($state -eq 'blocked' -and $script:OkCount -ge $cfg.OkThreshold) {
            Invoke-Unblock
            $script:OkCount = 0
        }
        return 'healthy'
    }
    $script:OkCount = 0
    if ($res.neutral) {
        Write-GuardLog "trace unavailable ($Trigger`: $($res.problem)); recorded only (strictNetwork=false)"
        if ($Quick) { $script:RetryAt = (Get-Date).AddMilliseconds(400) }
        return 'failed'
    }
    if ($res.hard) {
        $script:FailTimes = @()
        Invoke-Block "$Trigger`: $($res.problem)"
        return 'blocked'
    }
    $now = Get-Date
    $script:FailTimes = @(@($script:FailTimes | Where-Object { ($now - $_).TotalSeconds -le $cfg.DialFailWindowSec }) + @($now))
    if ($script:FailTimes.Count -ge $cfg.FailThreshold) {
        $count = $script:FailTimes.Count
        $script:FailTimes = @()
        Invoke-Block "$Trigger`: $($res.problem) (x$count)"
        return 'blocked'
    }
    if ($Quick) { $script:RetryAt = (Get-Date).AddMilliseconds(400) }
    return 'failed'
}

function Invoke-Block {
    param([string]$Reason)
    if ($script:DryRun) {
        Write-GuardLog "DRY-RUN would block: $Reason"
        return
    }
    $cfg = $script:Cfg
    $state = Get-GuardState
    $guarded = @(Get-GuardedProcesses -Cfg $cfg)
    $paths = @($guarded | ForEach-Object { $_.Path } | Where-Object { $_ })
    $ids = @(Stop-GuardedProcesses -Cfg $cfg)
    if ($ids.Count -gt 0) { Write-GuardLog ("KILLED guarded pids: " + ($ids -join ' ')) }
    $existing = @(Get-NetFirewallRule -Group $script:FwGroup -ErrorAction SilentlyContinue).Count
    $ips = @()
    if ($state -ne 'blocked' -or $existing -eq 0) {
        $ips = @(Resolve-AnthropicIps -Cfg $cfg)
        Set-FirewallBlock -Cfg $cfg -Ips $ips -Paths $paths
    } else {
        # Already blocked with rules in place: keep them (no Remove->New gap).
        $ips = @('kept')
    }
    Set-GuardState 'blocked'
    Write-GuardLog "BLOCKED: $Reason [$($cfg.BlockMode) drop ips=$($ips -join ',')]"
}

function Invoke-Unblock {
    if ($script:DryRun) {
        Write-GuardLog 'DRY-RUN would unblock'
        return
    }
    Remove-FirewallBlock
    Set-GuardState 'open'
    Write-GuardLog 'UNBLOCKED'
}

function Invoke-OnGuardedStart {
    param([int]$ProcId, $Cfg)
    Start-Sleep -Milliseconds 30
    $table = Get-ProcessTable
    $proc = $table[$ProcId]
    if (-not $proc) { return }
    $reason = Get-GuardedReason -Proc $proc -Table $table -Cfg $Cfg -SelfPid $PID
    if (-not $reason) { return }
    Write-GuardLog ("event proc-start: pid=$ProcId via=$reason comm=$($proc.Name) cmd=" + ([string]$proc.CommandLine).Substring(0, [Math]::Min(160, ([string]$proc.CommandLine).Length)))
    $now = Get-Date
    if ((Get-GuardState) -ne 'blocked' -and ($now - $script:LastActivationEval).TotalSeconds -lt $Cfg.TraceMinIntervalSec) { return }
    $script:LastActivationEval = $now
    [void](Invoke-Evaluate -Trigger "guarded process start" -Quick)
}

function Invoke-OnConnections {
    param([string]$Text, $Cfg)
    try { $data = $Text | ConvertFrom-Json } catch { return }
    if ($null -eq $data -or $null -eq $data.connections) { return }
    $violation = $false
    $details = @()
    $activity = $false
    foreach ($conn in @($data.connections)) {
        if ($null -eq $conn) { continue }
        $meta = $conn.metadata
        if (-not (Test-GuardedMeta -Meta $meta -Cfg $Cfg)) { continue }
        $chains = @($conn.chains | ForEach-Object { [string]$_ })
        if ($chains.Count -eq 0) { continue }
        $hostName = if ($meta.host) { [string]$meta.host } elseif ($meta.destinationIP) { [string]$meta.destinationIP } else { '' }
        $anthropic = Test-AnthropicHost -HostName $hostName
        $claudeProc = Test-ClaudeMeta -Meta $meta -Cfg $Cfg
        if (-not $anthropic -and -not $claudeProc) { continue }
        $activity = $true
        if ($anthropic -and ($chains -notcontains $Cfg.Group)) {
            $violation = $true
            $details += ("{0}->{1} chains={2}" -f $meta.process, $(if ($hostName) { $hostName } else { '?' }), ($chains -join '>'))
        }
    }
    if ($violation) {
        Invoke-Block ("connection chain missing group: " + (($details | Select-Object -First 5) -join '; '))
        return
    }
    if ($activity) {
        $now = Get-Date
        if (($now - $script:LastTrace).TotalSeconds -ge $Cfg.TraceMinIntervalSec) {
            $script:LastTrace = $now
            [void](Invoke-Evaluate -Trigger 'connection activity')
        }
    }
}

function Invoke-OnLogEntry {
    param([string]$Text, $Cfg)
    try { $entry = $Text | ConvertFrom-Json } catch { return }
    if ($null -eq $entry) { return }
    $level = ([string]$entry.type).ToLowerInvariant()
    if ($level -eq 'debug' -or $level -eq 'info') { return }
    $payload = [string]$entry.payload
    if (-not (Test-DialFailure -Payload $payload -Cfg $Cfg)) { return }
    $now = Get-Date
    $script:DialTimes = @(@($script:DialTimes | Where-Object { ($now - $_).TotalSeconds -le $Cfg.DialFailWindowSec }) + @($now))
    Write-GuardLog ("dial failure {0}/{1} in {2}s: {3}" -f $script:DialTimes.Count, $Cfg.DialFailThreshold, $Cfg.DialFailWindowSec, $payload.Substring(0, [Math]::Min(200, $payload.Length)))
    if ($script:DialTimes.Count -ge $Cfg.DialFailThreshold) {
        $script:DialTimes = @()
        $guarded = @(Get-GuardedProcesses -Cfg $Cfg)
        if ($guarded.Count -eq 0 -and (Get-GuardState) -ne 'blocked') {
            Write-GuardLog 'dial failures while no guarded process runs; not blocking'
            return
        }
        Invoke-Block ("dial failures x$($Cfg.DialFailThreshold): " + $payload.Substring(0, [Math]::Min(160, $payload.Length)))
    }
}

function Invoke-CheckWsDeadline {
    if ($script:WsConnected -or $script:WsBlocked) { return }
    if (((Get-Date) - $script:WsLostAt).TotalSeconds -lt $script:Cfg.WsDeadSec) { return }
    $guarded = @(Get-GuardedProcesses -Cfg $script:Cfg)
    if ($guarded.Count -gt 0 -or (Get-GuardState) -eq 'blocked') {
        $script:WsBlocked = $true
        Invoke-Block ("controller ws disconnected >{0}s" -f $script:Cfg.WsDeadSec)
    }
}

function Invoke-NetworkDown {
    Write-GuardLog 'event network down (NetworkAvailabilityChanged=false)'
    $outcome = Invoke-Evaluate -Trigger 'network down'
    $guarded = @(Get-GuardedProcesses -Cfg $script:Cfg)
    if ($outcome -eq 'failed' -and ($guarded.Count -gt 0 -or (Get-GuardState) -eq 'blocked')) {
        Invoke-Block 'network down (link lost)'
    }
}

# ------------------------------------------------------------------- -Once

function Invoke-Once {
    $cfg = Read-GuardConfig
    $script:Cfg = $cfg
    $controller = Get-ActiveController
    if ($controller) {
        $health = Test-Health -Cfg $cfg -Controller $controller
    } else {
        $health = @{ ok = $false; problem = 'controller unreachable'; hard = $true; neutral = $false; loc = '' }
    }
    $guarded = @(Get-GuardedProcesses -Cfg $cfg)
    $wsOk = $true
    $wsError = ''
    if ($controller) {
        $token = [System.Threading.CancellationToken]::None
        foreach ($path in @('/connections', '/logs?level=warning')) {
            $ws = $null
            try {
                $ws = New-Object System.Net.WebSockets.ClientWebSocket
                if ($controller.Secret) { $ws.Options.SetRequestHeader('Authorization', "Bearer $($controller.Secret)") }
                $uri = [Uri]("ws://" + $controller.Controller + $path)
                $task = $ws.ConnectAsync($uri, $token)
                if (-not $task.Wait(2000)) { throw 'timeout' }
                $task.GetAwaiter().GetResult()
                if ($ws.State -ne [System.Net.WebSockets.WebSocketState]::Open) { throw "state=$($ws.State)" }
            } catch {
                $wsOk = $false
                $wsError = "${path}: $($_.Exception.Message)"
                break
            } finally {
                if ($ws) { try { $ws.Dispose() } catch {} }
            }
        }
    } else {
        $wsOk = $false
        $wsError = 'controller unreachable'
    }
    $state = Get-GuardState
    $ok = (($health.ok -or $health.neutral) -and $wsOk)
    $result = @{
        ok          = $ok
        config      = $script:ConfigFile
        state       = $state
        dry         = $script:DryRun
        health      = $health
        ws          = @{ ok = $wsOk; error = $wsError }
        guarded     = @($guarded | ForEach-Object { @{ pid = $_.Pid; via = $_.Via; comm = $_.Name; cmdline = ([string]$_.CommandLine) } })
        group       = $cfg.Group
        expectCountry = $cfg.ExpectCountry
        proxyPort   = $cfg.ProxyPort
        controller  = if ($controller) { $controller.Controller } else { $cfg.Controller }
    }
    [Console]::Out.WriteLine(($result | ConvertTo-Json -Depth 6))
    if ($ok) { return 0 } else { return 1 }
}

# -------------------------------------------------------------------- main

if ($Once) {
    try {
        exit (Invoke-Once)
    } catch {
        [Console]::Out.WriteLine((@{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json))
        exit 1
    }
}

$script:Cfg = Read-GuardConfig
$cfg = $script:Cfg
Write-Heartbeat
Write-GuardLog ("guard started (event-driven) group={0} country={1} port={2} procs={3} clients={4} cmdPatterns={5} strictNetwork={6} requireTun={7} blockMode={8} wsDeadSec={9} reconcileSec={10} dry={11}" -f `
    $cfg.Group, $cfg.ExpectCountry, $cfg.ProxyPort, ($cfg.ClaudeProcs -join ','), ($cfg.ClientProcs -join ','), `
    ($cfg.ClaudeCmdPatterns -join ','), $cfg.StrictNetwork, $cfg.RequireTun, $cfg.BlockMode, $cfg.WsDeadSec, $cfg.ReconcileSec, $script:DryRun)

# Fail-closed startup: re-apply a previous block instead of lifting it.
if ((Get-GuardState) -eq 'blocked') {
    if (-not $script:DryRun) {
        $ips = @(Resolve-AnthropicIps -Cfg $cfg)
        Set-FirewallBlock -Cfg $cfg -Ips $ips -Paths @()
        Write-GuardLog 'STARTUP: state=blocked from previous run; block re-applied (fail-closed)'
    } else {
        Write-GuardLog 'DRY-RUN would re-apply stale block state'
    }
} else {
    if (-not $script:DryRun) { Remove-FirewallBlock }
    Write-GuardLog 'STARTUP: state=open; ensured no stale ClaudeGuard firewall rules'
}

$queue = [System.Collections.ArrayList]::Synchronized((New-Object System.Collections.ArrayList))
$script:WsWorkers = @()
$controller = Get-ActiveController -Force
if ($controller) {
    $script:WsWorkers = @(
        (Start-WsWorker -Controller $controller.Controller -Secret $controller.Secret -Path '/connections' -Tag 'connections' -Queue $queue),
        (Start-WsWorker -Controller $controller.Controller -Secret $controller.Secret -Path '/logs?level=warning' -Tag 'logs' -Queue $queue)
    )
} else {
    Write-GuardLog 'controller not reachable at startup; ws workers will start after discovery'
}

# WMI process events (kernel trace, real-time)
$procStart = $null; $procStop = $null; $netAvail = $null; $netAddr = $null; $tickSub = $null
try {
    $procStart = Register-WmiEvent -Query 'SELECT * FROM Win32_ProcessStartTrace' -SourceIdentifier 'cg-proc-start'
    $procStop = Register-WmiEvent -Query 'SELECT * FROM Win32_ProcessStopTrace' -SourceIdentifier 'cg-proc-stop'
    Write-GuardLog 'proc events: listening (Win32_ProcessStartTrace/StopTrace, real-time)'
} catch {
    Write-GuardLog "proc events unavailable ($($_.Exception.Message)); reconcile sweep will cover process detection"
}
try {
    $netAvail = Register-ObjectEvent -InputObject ([System.Net.NetworkInformation.NetworkChange]) -EventName NetworkAvailabilityChanged -SourceIdentifier 'cg-net-avail'
    $netAddr = Register-ObjectEvent -InputObject ([System.Net.NetworkInformation.NetworkChange]) -EventName NetworkAddressChanged -SourceIdentifier 'cg-net-addr'
    Write-GuardLog 'network events: listening (NetworkChange, real-time)'
} catch {
    Write-GuardLog "network events unavailable ($($_.Exception.Message))"
}
$timer = New-Object System.Timers.Timer 500
$timer.AutoReset = $true
$tickSub = Register-ObjectEvent -InputObject $timer -EventName Elapsed -SourceIdentifier 'cg-tick'
$timer.Start()

$script:LastActivationEval = [DateTime]::MinValue
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$nextHeartbeat = 2.0
$nextWsDead = $cfg.WsDeadSec
$nextReconcile = $cfg.ReconcileSec
$nextRecheck = $cfg.BlockedRecheckSec
$nextDiscovery = 5.0

try {
    [void](Invoke-Evaluate -Trigger 'startup')
    while (-not $script:StopRequested) {
        $null = Wait-Event -Timeout 0.5
        foreach ($evt in @(Get-Event)) {
            try {
                switch ($evt.SourceIdentifier) {
                    'cg-proc-start' {
                        $procId = 0
                        try { $procId = [int]$evt.SourceEventArgs.NewEvent.ProcessID } catch {}
                        if ($procId -gt 0) { Invoke-OnGuardedStart -ProcId $procId -Cfg $cfg }
                    }
                    'cg-proc-stop' { }
                    'cg-net-avail' {
                        $available = $true
                        try { $available = [bool]$evt.SourceEventArgs.IsAvailable } catch {}
                        if (-not $available) { Invoke-NetworkDown }
                    }
                    'cg-net-addr' {
                        $script:RetryAt = (Get-Date).AddMilliseconds(400)
                    }
                    'cg-tick' { }
                }
            } catch {
                Write-GuardLog "event handler error: $($_.Exception.Message)"
            }
            try { Remove-Event -EventIdentifier $evt.EventIdentifier } catch {}
        }

        # drain WebSocket queue
        while ($queue.Count -gt 0) {
            $item = $queue[0]
            try { $queue.RemoveAt(0) } catch { break }
            try {
                switch ($item.tag) {
                    'ws_up' {
                        $script:WsConn[$item.source] = $true
                        if ($script:WsConn['connections'] -and $script:WsConn['logs']) {
                            if (-not $script:WsConnected) {
                                $script:WsConnected = $true
                                $script:WsBlocked = $false
                                Write-GuardLog ("ws connected: {0} (/connections + /logs)" -f $controller.Controller)
                                [void](Invoke-Evaluate -Trigger 'controller ws reconnected')
                            }
                        }
                    }
                    'ws_down' {
                        $script:WsConn[$item.source] = $false
                        if ($script:WsConnected) {
                            $script:WsConnected = $false
                            $script:WsLostAt = Get-Date
                            Write-GuardLog ("ws {0} disconnected" -f $item.source)
                        }
                    }
                    'ws_error' {
                        if ($script:WsConnected) {
                            Write-GuardLog ("ws {0} error: {1}" -f $item.source, $item.text)
                        }
                    }
                    'ws_text' {
                        if ($item.source -eq 'connections') { Invoke-OnConnections -Text $item.text -Cfg $cfg }
                        else { Invoke-OnLogEntry -Text $item.text -Cfg $cfg }
                    }
                }
            } catch {
                Write-GuardLog "ws handler error: $($_.Exception.Message)"
            }
        }

        $now = $sw.Elapsed.TotalSeconds
        if ($now -ge $nextHeartbeat) {
            Write-Heartbeat
            $nextHeartbeat = $now + 2.0
        }
        if ($now -ge $nextWsDead) {
            Invoke-CheckWsDeadline
            $nextWsDead = $now + 0.5
        }
        if ($script:RetryAt -and (Get-Date) -ge $script:RetryAt) {
            $script:RetryAt = $null
            [void](Invoke-Evaluate -Trigger 'retry')
        }
        if ($now -ge $nextReconcile) {
            [void](Invoke-Evaluate -Trigger 'reconcile')
            $nextReconcile = $now + $cfg.ReconcileSec
        }
        if ($now -ge $nextRecheck) {
            if ((Get-GuardState) -eq 'blocked') { [void](Invoke-Evaluate -Trigger 'recovery check') }
            $nextRecheck = $now + $cfg.BlockedRecheckSec
        }
        if ($now -ge $nextDiscovery) {
            $nextDiscovery = $now + 5.0
            $restart = $false
            if (-not $controller) {
                $controller = Get-ActiveController -Force
                if ($controller) { $restart = $true; Write-GuardLog ("controller discovered: {0}" -f $controller.Controller) }
            } elseif ($cfg.Controller -eq 'auto' -and -not $script:WsConnected) {
                $fresh = Get-ActiveController -Force
                if ($fresh -and ($fresh.Controller -ne $controller.Controller -or $fresh.Secret -ne $controller.Secret)) {
                    $controller = $fresh
                    $restart = $true
                    Write-GuardLog ("controller auto re-resolved: {0}" -f $fresh.Controller)
                }
            }
            if ($restart -and $controller) {
                Stop-WsWorkers -Workers $script:WsWorkers
                $script:WsConn = @{ connections = $false; logs = $false }
                $script:WsWorkers = @(
                    (Start-WsWorker -Controller $controller.Controller -Secret $controller.Secret -Path '/connections' -Tag 'connections' -Queue $queue),
                    (Start-WsWorker -Controller $controller.Controller -Secret $controller.Secret -Path '/logs?level=warning' -Tag 'logs' -Queue $queue)
                )
            }
        }
    }
    Write-GuardLog 'watch stopped'
} catch {
    Write-GuardLog "watch crashed: $($_.Exception.Message)"
} finally {
    # Fail-closed: keep an active block in place; only remove rules when open.
    if ((Get-GuardState) -eq 'blocked') {
        Write-GuardLog "EXIT: state=blocked kept in place (fail-closed); run unblock-guard.ps1 to restore the network"
    } else {
        if (-not $script:DryRun) { Remove-FirewallBlock }
        Write-GuardLog 'EXIT: ClaudeGuard firewall rules removed'
    }
    try { $timer.Stop() } catch {}
    try { Unregister-Event -SourceIdentifier 'cg-proc-start' -ErrorAction SilentlyContinue } catch {}
    try { Unregister-Event -SourceIdentifier 'cg-proc-stop' -ErrorAction SilentlyContinue } catch {}
    try { Unregister-Event -SourceIdentifier 'cg-net-avail' -ErrorAction SilentlyContinue } catch {}
    try { Unregister-Event -SourceIdentifier 'cg-net-addr' -ErrorAction SilentlyContinue } catch {}
    try { Unregister-Event -SourceIdentifier 'cg-tick' -ErrorAction SilentlyContinue } catch {}
    Stop-WsWorkers -Workers $script:WsWorkers
}
