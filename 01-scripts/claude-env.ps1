# claude-env.ps1 —— 只改 Windows 系统层（不碰 Clash）
#
#   -Check            只读体检
#   -Backup           采集当前系统原值
#   -Apply            按目标值修改（自动先 Backup，走 safe-apply 死手开关）
#   -Restore          从最近备份还原
#   -Browsers "1,3"   指定要改语言的浏览器序号；all=全部；留空=交互选择
#   -Silent           静默（开机任务用）

param(
    [switch]$Check,
    [switch]$Backup,
    [switch]$Apply,
    [switch]$Restore,
    [string]$BrowserSel = '',
    [switch]$Silent,
    [int]$TimeoutSec = 120
)

$ErrorActionPreference = 'Continue'
$Root = Split-Path $PSScriptRoot -Parent
$BakRoot = Join-Path $Root 'backups'
$LogPath = Join-Path $Root 'logs\env.log'

# ===== 目标值 =====
$TargetTz      = 'GMT Standard Time'      # Europe/London
$TargetCulture = 'en-GB'
$TargetLang    = 'en-GB'

function Log($m) {
    $line = '{0} {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m
    New-Item -ItemType Directory -Force -Path (Split-Path $LogPath -Parent) | Out-Null
    Add-Content -Path $LogPath -Value $line -Encoding UTF8
    if (-not $Silent) { Write-Host $line }
}

# ===== 浏览器探测 =====
function Get-Browsers {
    $out = New-Object System.Collections.ArrayList
    $seen = @{}
    $cands = @(
        @{ Name = 'Google Chrome';  Paths = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe", "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"); Type = 'chromium' },
        @{ Name = 'Microsoft Edge'; Paths = @("$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe", "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe"); Type = 'chromium' },
        @{ Name = 'Mozilla Firefox'; Paths = @("$env:ProgramFiles\Mozilla Firefox\firefox.exe", "${env:ProgramFiles(x86)}\Mozilla Firefox\firefox.exe"); Type = 'firefox' },
        @{ Name = 'Brave';          Paths = @("$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe", "${env:ProgramFiles(x86)}\BraveSoftware\Brave-Browser\Application\brave.exe"); Type = 'chromium' },
        @{ Name = 'Vivaldi';        Paths = @("$env:ProgramFiles\Vivaldi\Application\vivaldi.exe", "$env:LOCALAPPDATA\Vivaldi\Application\vivaldi.exe"); Type = 'chromium' },
        @{ Name = 'Opera';          Paths = @("$env:LOCALAPPDATA\Programs\Opera\opera.exe", "$env:ProgramFiles\Opera\opera.exe"); Type = 'chromium' }
    )
    foreach ($c in $cands) {
        foreach ($p in $c.Paths) {
            if ($p -and (Test-Path $p)) {
                $key = $p.ToLower()
                if ($seen.ContainsKey($key)) { continue }
                $seen[$key] = 1
                [void]$out.Add([pscustomobject]@{
                    Name = $c.Name; Exe = $p; Type = $c.Type
                    Current = (Get-BrowserLanguage $c.Name $p $c.Type)
                })
                break
            }
        }
    }
    return $out
}

function Get-BrowserLanguage($name, $exe, $type) {
    if ($type -eq 'firefox') {
        $profiles = Join-Path $env:APPDATA 'Mozilla\Firefox\Profiles'
        if (Test-Path $profiles) {
            foreach ($p in Get-ChildItem $profiles -Directory) {
                $prefs = Join-Path $p.FullName 'prefs.js'
                if (Test-Path $prefs) {
                    $m = Select-String -Path $prefs -Pattern 'user_pref\("intl\.locale\.requested",\s*"([^"]+)"' -ErrorAction SilentlyContinue | Select-Object -First 1
                    if ($m) { return $m.Matches[0].Groups[1].Value }
                }
            }
        }
        return '(默认)'
    }
    $vendor = switch -Regex ($name) {
        'Chrome'   { 'Google\Chrome' }
        'Edge'     { 'Microsoft\Edge' }
        'Brave'    { 'BraveSoftware\Brave' }
        'Vivaldi'  { 'Vivaldi' }
        'Opera'    { 'Opera Software\Opera' }
        default    { $name }
    }
    $key = "HKLM:\SOFTWARE\Policies\$vendor"
    $v = (Get-ItemProperty $key -Name 'ApplicationLocaleValue' -ErrorAction SilentlyContinue).'ApplicationLocaleValue'
    if ($v) { return $v }
    return '(未设置)'
}

function Set-BrowserLanguage($browser, $lang) {
    if ($browser.Type -eq 'firefox') {
        $profiles = Join-Path $env:APPDATA 'Mozilla\Firefox\Profiles'
        if (-not (Test-Path $profiles)) { return $false }
        $ok = $false
        foreach ($p in Get-ChildItem $profiles -Directory) {
            $userJs = Join-Path $p.FullName 'user.js'
            $content = ''
            if (Test-Path $userJs) { $content = Get-Content $userJs -Raw }
            $lines = @()
            if ($content) { $lines = $content -split "`r?`n" | Where-Object { $_ -notmatch 'intl\.locale\.requested|general\.useragent\.locale' } }
            $lines += ('user_pref("intl.locale.requested", "{0}");' -f $lang)
            $lines += ('user_pref("general.useragent.locale", "{0}");' -f $lang)
            Set-Content -Path $userJs -Value $lines -Encoding UTF8
            $ok = $true
        }
        return $ok
    } else {
        $vendor = switch -Regex ($browser.Name) {
            'Chrome'   { 'Google\Chrome' }
            'Edge'     { 'Microsoft\Edge' }
            'Brave'    { 'BraveSoftware\Brave' }
            'Vivaldi'  { 'Vivaldi' }
            'Opera'    { 'Opera Software\Opera' }
            default    { $browser.Name }
        }
        $key = "HKLM:\SOFTWARE\Policies\$vendor"
        New-Item -Path $key -Force | Out-Null
        Set-ItemProperty -Path $key -Name 'ApplicationLocaleValue' -Value $lang -Type String
        return $true
    }
}

# ===== 备份 / 恢复 =====
function New-EnvBackup {
    $dir = Join-Path $BakRoot ('env-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $state = [ordered]@{
        timezone     = (Get-TimeZone).Id
        culture      = (Get-Culture).Name
        systemLocale = (Get-WinSystemLocale).Name
        uiOverride   = (Get-WinUILanguageOverride)
        languages    = @((Get-WinUserLanguageList) | ForEach-Object { $_.LanguageTag })
        disabledComponents = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -ErrorAction SilentlyContinue).DisabledComponents
        ipv6Bindings = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | ForEach-Object { @{ name = $_.Name; enabled = $_.Enabled } })
        dns          = @(Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object { $_.ServerAddresses } | ForEach-Object { @{ iface = $_.InterfaceAlias; servers = @($_.ServerAddresses) } })
        browsers     = @(Get-Browsers | ForEach-Object { @{ name = $_.Name; exe = $_.Exe; type = $_.Type; lang = $_.Current } })
        firefoxUserJs = @{}
    }
    $profiles = Join-Path $env:APPDATA 'Mozilla\Firefox\Profiles'
    if (Test-Path $profiles) {
        foreach ($p in Get-ChildItem $profiles -Directory) {
            $uj = Join-Path $p.FullName 'user.js'
            if (Test-Path $uj) { $state.firefoxUserJs[$uj] = (Get-Content $uj -Raw) }
        }
    }
    $state | ConvertTo-Json -Depth 8 | Set-Content (Join-Path $dir 'state.json') -Encoding UTF8
    Log "备份完成 -> $dir"
    return $dir
}

function Restore-Env($dir) {
    $f = Join-Path $dir 'state.json'
    if (-not (Test-Path $f)) { Log '备份不存在'; return $false }
    $s = Get-Content $f -Raw | ConvertFrom-Json
    try { Set-TimeZone -Id $s.timezone -ErrorAction SilentlyContinue } catch {}
    try { Set-Culture $s.culture -ErrorAction SilentlyContinue } catch {}
    try { Set-WinSystemLocale $s.systemLocale -ErrorAction SilentlyContinue } catch {}
    try { if ($s.uiOverride) { Set-WinUILanguageOverride -Language $s.uiOverride } else { Set-WinUILanguageOverride } } catch {}
    try {
        $list = New-WinUserLanguageList $s.languages[0]
        foreach ($l in $s.languages | Select-Object -Skip 1) { $list.Add($l) }
        Set-WinUserLanguageList $list -Force
    } catch {}
    try { Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -Value ([int]$s.disabledComponents) -Type DWord } catch {}
    foreach ($b in $s.ipv6Bindings) {
        try { if ($b.enabled) { Enable-NetAdapterBinding -Name $b.name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue } else { Disable-NetAdapterBinding -Name $b.name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue } } catch {}
    }
    foreach ($p in $s.firefoxUserJs.PSObject.Properties) {
        Set-Content -Path $p.Name -Value $p.Value -Encoding UTF8
    }
    Log "已按备份还原: $dir（时区/语言需注销重登生效）"
    return $true
}

# ===== 主流程 =====
$latest = Get-ChildItem $BakRoot -Directory -Filter 'env-*' -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
if ($Restore) {
    if (-not $latest) { Log '没有可用备份'; exit 1 }
    Restore-Env $latest.FullName | Out-Null
    exit 0
}

if ($Backup) { New-EnvBackup | Out-Null; exit 0 }

$detected = @(Get-Browsers)

if ($Check -or (-not $Apply)) {
    Log '=== 环境体检（只读）==='
    Log ("时区: {0}（目标 {1}）" -f (Get-TimeZone).Id, $TargetTz)
    Log ("区域格式: {0}（目标 {1}）" -f (Get-Culture).Name, $TargetCulture)
    Log ("系统区域: {0}" -f (Get-WinSystemLocale).Name)
    $langs = (Get-WinUserLanguageList).LanguageTag -join ','
    Log ("语言列表: {0}" -f $langs)
    $dc = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -ErrorAction SilentlyContinue).DisabledComponents
    $bound = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -and $_.Name -notlike 'Loopback*' })
    Log ("IPv6: DisabledComponents={0}, 仍绑定 {1} 个网卡" -f $dc, $bound.Count)
    # strict-route（只读，从 mihomo 运行态读取）
    try {
        $rtPath = 'C:\ProgramData\clash-verge-service\users\<USER-HASH>\runtime\config.yaml'
        $strict = Select-String -Path $rtPath -Pattern '^\s+strict-route:\s*(\w+)' -ErrorAction SilentlyContinue | Select-Object -First 1
        Log ("TUN strict-route: {0}" -f $(if ($strict) { $strict.Matches[0].Groups[1].Value } else { '未设置' }))
    } catch {}
    $dnsList = @(Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object { $_.ServerAddresses -and $_.InterfaceAlias -notmatch 'Meta' })
    foreach ($d in $dnsList) { Log ("DNS [{0}]: {1}" -f $d.InterfaceAlias, ($d.ServerAddresses -join ', ')) }
    Log '=== 浏览器 ==='
    $i = 0
    foreach ($b in $detected) { $i++; Log ("  [{0}] {1}  {2}  语言={3}" -f $i, $b.Name, $b.Exe, $b.Current) }
    Log ("共 {0} 个浏览器" -f $detected.Count)
    exit 0
}

# ===== Apply =====
if (-not $Silent -and -not $BrowserSel) {
    Write-Host ''
    Write-Host '检测到以下浏览器：'
    $i = 0
    foreach ($b in $detected) { $i++; Write-Host ("  [{0}] {1}  当前语言={2}" -f $i, $b.Name, $b.Current) }
    $sel = Read-Host '要改哪些浏览器？（逗号分隔序号，all=全部，直接回车=跳过）'
} else {
    $sel = $BrowserSel
}

$targets = @()
if ($sel -eq 'all') { $targets = $detected }
elseif ($sel) {
    foreach ($n in ($sel -split ',')) {
        $idx = 0
        if ([int]::TryParse($n.Trim(), [ref]$idx) -and $idx -ge 1 -and $idx -le $detected.Count) {
            $targets += $detected[$idx - 1]
        }
    }
}

$backupDir = New-EnvBackup
$applyScript = Join-Path $env:TEMP ('env-apply-' + [guid]::NewGuid().ToString('N') + '.ps1')
$lines = @()
$lines += "Set-TimeZone -Id '$TargetTz' -ErrorAction SilentlyContinue"
$lines += "Set-Culture '$TargetCulture' -ErrorAction SilentlyContinue"
$lines += "Set-WinSystemLocale '$TargetCulture' -ErrorAction SilentlyContinue"
$lines += "Set-WinUILanguageOverride -Language '$TargetLang' -ErrorAction SilentlyContinue"
$lines += "Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | "
$lines += "  Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' } | "
$lines += "  ForEach-Object { Disable-NetAdapterBinding -Name $($_.Name) -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue }"
$lines += "Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -Value 255 -Type DWord -ErrorAction SilentlyContinue"
foreach ($t in $targets) {
    $exe = $t.Exe.Replace("'", "''")
    $lines += "& '$PSScriptRoot\..\claude-env-browser.ps1' -Name '$($t.Name)' -Exe '$exe' -Type '$($t.Type)' -Lang '$TargetLang'"
}
Set-Content -Path $applyScript -Value $lines -Encoding UTF8

$verify = "& '$PSScriptRoot\..\claude-env-browser.ps1' -Verify -Targets '$((($targets | ForEach-Object { $_.Name }) -join ','))' -Lang '$TargetLang'"

$safe = Join-Path $PSScriptRoot 'safe-apply.ps1'
& $safe -Name 'env-apply' -Files @((Join-Path $backupDir 'state.json')) `
    -ApplyCommand "powershell -NoProfile -ExecutionPolicy Bypass -File `"$applyScript`"" `
    -VerifyCommand "powershell -NoProfile -ExecutionPolicy Bypass -File `"$PSScriptRoot\..\claude-env-browser.ps1`" -Verify -Targets `"$(($targets | ForEach-Object { $_.Name }) -join ',')`" -Lang $TargetLang" `
    -TimeoutSec $TimeoutSec

Log '完成（时区/语言需注销重登生效）'
