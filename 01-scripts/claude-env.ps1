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
    [switch]$DryRun,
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
        languages    = @((Get-WinUserLanguageList) | ForEach-Object { @{ tag = $_.LanguageTag; tips = @($_.InputMethodTips) } })
        disabledComponents = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -ErrorAction SilentlyContinue).DisabledComponents
        ipv6Bindings = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | ForEach-Object { @{ name = $_.Name; enabled = $_.Enabled } })
        dns          = @(Get-DnsClientServerAddress -AddressFamily IPv4 | Where-Object { $_.ServerAddresses } | ForEach-Object { @{ iface = $_.InterfaceAlias; servers = @($_.ServerAddresses) } })
        browsers     = @(Get-Browsers | ForEach-Object { @{ name = $_.Name; exe = $_.Exe; type = $_.Type; lang = $_.Current } })
        location     = @{
            disableLocation = (Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\LocationAndSensors' -Name DisableLocation -ErrorAction SilentlyContinue).DisableLocation
            disableProvider = (Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\LocationAndSensors' -Name DisableWindowsLocationProvider -ErrorAction SilentlyContinue).DisableWindowsLocationProvider
            consent         = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location' -Name Value -ErrorAction SilentlyContinue).Value
            nonPackaged     = (Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location\NonPackaged' -Name Value -ErrorAction SilentlyContinue).Value
            sensorState     = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Sensor\Overrides\{BFA794E4-F964-4FDB-90F6-51056BFE4B44}' -Name SensorPermissionState -ErrorAction SilentlyContinue).SensorPermissionState
            lfsvcConfig     = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\lfsvc\Service\Configuration' -Name Configuration -ErrorAction SilentlyContinue).Configuration
            chromeGeo       = (Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Google\Chrome' -Name DefaultGeolocationSetting -ErrorAction SilentlyContinue).DefaultGeolocationSetting
            edgeGeo         = (Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' -Name DefaultGeolocationSetting -ErrorAction SilentlyContinue).DefaultGeolocationSetting
        }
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
    $s = Get-Content $f -Raw -Encoding UTF8 | ConvertFrom-Json

    try { Set-TimeZone -Id $s.timezone -ErrorAction SilentlyContinue } catch {}
    try { Set-Culture $s.culture -ErrorAction SilentlyContinue } catch {}
    try { Set-WinSystemLocale $s.systemLocale -ErrorAction SilentlyContinue } catch {}
    try { if ($s.uiOverride) { Set-WinUILanguageOverride -Language $s.uiOverride } else { Set-WinUILanguageOverride } } catch {}

    # 语言列表：优先按备份里的 InputMethodTips 精确还原（否则会退回系统默认输入法）
    try {
        $langs = @($s.languages)
        if ($langs.Count -gt 0) {
            if ($langs[0] -is [string]) {
                # 旧格式：只有 tag，没有 tips
                $list = New-WinUserLanguageList $langs[0]
                if ($langs.Count -gt 1) { for ($i = 1; $i -lt $langs.Count; $i++) { $list.Add($langs[$i]) } }
            } else {
                $list = $null
                foreach ($l in $langs) {
                    if (-not $l.tag) { continue }
                    $tmp = New-WinUserLanguageList $l.tag
                    $tmp[0].InputMethodTips.Clear()
                    $tips = @($l.tips)
                    if ($tips.Count -eq 0) {
                        # 没记录 tips 时保留系统默认
                        $tmp = New-WinUserLanguageList $l.tag
                    } else {
                        foreach ($t in $tips) { if ($t) { $tmp[0].InputMethodTips.Add([string]$t) } }
                    }
                    if ($null -eq $list) { $list = $tmp } else { $list.Add($tmp[0]) }
                }
            }
            if ($list) { Set-WinUserLanguageList $list -Force }
        }
    } catch {}

    # IPv6 注册表：只有备份里确实有值才写回
    try {
        if ($null -ne $s.disabledComponents) {
            Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -Value ([int]$s.disabledComponents) -Type DWord
        }
    } catch {}

    # IPv6 每张网卡的绑定状态
    foreach ($b in @($s.ipv6Bindings)) {
        try {
            if ($b.enabled) { Enable-NetAdapterBinding -Name $b.name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue }
            else { Disable-NetAdapterBinding -Name $b.name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue }
        } catch {}
    }

    # 定位
    try {
        $loc = $s.location
        if ($loc) {
            $k = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\LocationAndSensors'
            if ($null -ne $loc.disableLocation) { Set-ItemProperty $k -Name DisableLocation -Value ([int]$loc.disableLocation) -Type DWord -ErrorAction SilentlyContinue }
            if ($null -ne $loc.disableProvider) { Set-ItemProperty $k -Name DisableWindowsLocationProvider -Value ([int]$loc.disableProvider) -Type DWord -ErrorAction SilentlyContinue }
            $ck = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location'
            if ($loc.consent) { Set-ItemProperty $ck -Name Value -Value $loc.consent -Type String -ErrorAction SilentlyContinue }
            if ($loc.nonPackaged) { Set-ItemProperty (Join-Path $ck 'NonPackaged') -Name Value -Value $loc.nonPackaged -Type String -ErrorAction SilentlyContinue }
            if ($null -ne $loc.sensorState) { Set-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Sensor\Overrides\{BFA794E4-F964-4FDB-90F6-51056BFE4B44}' -Name SensorPermissionState -Value ([int]$loc.sensorState) -Type DWord -ErrorAction SilentlyContinue }
            if ($loc.lfsvcConfig) { Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\lfsvc\Service\Configuration' -Name Configuration -Value $loc.lfsvcConfig -Type String -ErrorAction SilentlyContinue }
            if ($null -ne $loc.chromeGeo) { Set-ItemProperty 'HKLM:\SOFTWARE\Policies\Google\Chrome' -Name DefaultGeolocationSetting -Value ([int]$loc.chromeGeo) -Type DWord -ErrorAction SilentlyContinue }
            if ($null -ne $loc.edgeGeo) { Set-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Edge' -Name DefaultGeolocationSetting -Value ([int]$loc.edgeGeo) -Type DWord -ErrorAction SilentlyContinue }
        }
    } catch {}

    # Firefox user.js 原文
    foreach ($p in $s.firefoxUserJs.PSObject.Properties) {
        try { Set-Content -Path $p.Name -Value $p.Value -Encoding UTF8 } catch {}
    }

    # 浏览器语言（Chromium 系策略）
    foreach ($br in @($s.browsers)) {
        try {
            if ($br.type -eq 'firefox') { continue }
            $vendor = switch -Regex ($br.name) {
                'Chrome'  { 'Google\Chrome' }
                'Edge'    { 'Microsoft\Edge' }
                'Brave'   { 'BraveSoftware\Brave' }
                'Vivaldi' { 'Vivaldi' }
                'Opera'   { 'Opera Software\Opera' }
                default   { $br.name }
            }
            $key = "HKLM:\SOFTWARE\Policies\$vendor"
            if ($br.lang -and $br.lang -notmatch '^\(') {
                New-Item -Path $key -Force | Out-Null
                Set-ItemProperty -Path $key -Name 'ApplicationLocaleValue' -Value $br.lang -Type String
            } else {
                Remove-ItemProperty -Path $key -Name 'ApplicationLocaleValue' -ErrorAction SilentlyContinue
            }
        } catch {}
    }

    Log "已按备份还原: $dir（时区/语言需注销重登生效）"
    return $true
}

# ===== 主流程 =====
$latest = Get-ChildItem $BakRoot -Directory -Filter 'env-2*' -ErrorAction SilentlyContinue | Sort-Object Name -Descending | Select-Object -First 1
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
    $bound = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' })
    Log ("IPv6: DisabledComponents={0}, 仍绑定 {1} 个网卡" -f $dc, $bound.Count)
    # strict-route（只读，从 mihomo 运行态读取）
    try {
        $rtPath = (Get-ChildItem 'C:\ProgramData\clash-verge-service\users\*\runtime\config.yaml' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName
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
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { Log '需要管理员权限才能修改系统设置'; exit 1 }

$sel = $BrowserSel
$needPrompt = $false
if ($detected.Count -eq 0) {
    $sel = ''
    Write-Host '未检测到浏览器，跳过浏览器语言设置'
} elseif ($sel -eq 'auto') {
    if ($detected.Count -eq 1) {
        $sel = '1'
        Write-Host '检测到浏览器：'
        Write-Host ('  [1] ' + $detected[0].Name + '  当前语言=' + $detected[0].Current)
        Write-Host '只有 1 个，自动应用'
    } elseif ($Silent) { $sel = '' }
    else { $needPrompt = $true }
} elseif (-not $Silent -and -not $sel) {
    if ($detected.Count -eq 1) {
        $sel = '1'
        Write-Host '检测到浏览器：'
        Write-Host ('  [1] ' + $detected[0].Name + '  当前语言=' + $detected[0].Current)
        Write-Host '只有 1 个，自动应用'
    } else { $needPrompt = $true }
}

if ($needPrompt) {
    Write-Host ''
    Write-Host '检测到以下浏览器：'
    $i = 0
    foreach ($b in $detected) { $i++; Write-Host ("  [{0}] {1}  当前语言={2}" -f $i, $b.Name, $b.Current) }
    $sel = Read-Host '要改哪些浏览器？（逗号分隔序号，all=全部，直接回车=跳过）'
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

$browserScript = Join-Path $PSScriptRoot 'claude-env-browser.ps1'
$backupDir = New-EnvBackup
$applyScript = Join-Path $env:TEMP ('env-apply-' + [guid]::NewGuid().ToString('N') + '.ps1')

$applyLines = @()
$applyLines += "Set-TimeZone -Id '$TargetTz' -ErrorAction SilentlyContinue"
$applyLines += "Set-Culture '$TargetCulture' -ErrorAction SilentlyContinue"
$applyLines += "Set-WinSystemLocale '$TargetCulture' -ErrorAction SilentlyContinue"
$applyLines += "Set-WinUILanguageOverride -Language '$TargetLang' -ErrorAction SilentlyContinue"
# 单引号：保证 $_ 原样写入子脚本，不在父脚本里被求值
$applyLines += 'Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue | Where-Object { $_.Enabled -and $_.Name -notlike "Meta*" -and $_.Name -notlike "Loopback*" -and $_.InterfaceDescription -notmatch "Wintun|Clash" } | ForEach-Object { Disable-NetAdapterBinding -Name $_.Name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue }'
$applyLines += "Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -Value 255 -Type DWord -ErrorAction SilentlyContinue"
# 定位：默认位置=伯明翰；关闭真实定位（避免拿到中国坐标）；浏览器拒绝定位
$applyLines += "New-Item -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\LocationAndSensors' -Force | Out-Null"
$applyLines += "Set-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\LocationAndSensors' -Name DisableLocation -Value 1 -Type DWord"
$applyLines += "New-Item -Path 'HKLM:\SYSTEM\CurrentControlSet\Services\lfsvc\Service\Configuration' -Force | Out-Null"
$applyLines += 'Set-ItemProperty ''HKLM:\SYSTEM\CurrentControlSet\Services\lfsvc\Service\Configuration'' -Name Configuration -Value ''{"Status":1,"DefaultLocation":{"Latitude":52.4814,"Longitude":-1.8998,"Altitude":0,"Accuracy":50}}'' -Type String'
$applyLines += "Set-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location' -Name Value -Value 'Deny' -Type String -ErrorAction SilentlyContinue"
$applyLines += "Set-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location\NonPackaged' -Name Value -Value 'Deny' -Type String -ErrorAction SilentlyContinue"
foreach ($br in @('Google\Chrome','Microsoft\Edge')) { $applyLines += "Set-ItemProperty 'HKLM:\SOFTWARE\Policies\$br' -Name DefaultGeolocationSetting -Value 2 -Type DWord -ErrorAction SilentlyContinue" }
foreach ($t in $targets) {
    $applyLines += ('& "{0}" -Name "{1}" -Exe "{2}" -Type "{3}" -Lang "{4}"' -f $browserScript, $t.Name, $t.Exe, $t.Type, $TargetLang)
}
Set-Content -Path $applyScript -Value $applyLines -Encoding UTF8

$targetNames = ($targets | ForEach-Object { $_.Name }) -join ','
$verifyScript = Join-Path $PSScriptRoot 'claude-env-verify.ps1'
$vArgs = ('-Lang {0} -Tz "{1}" -Culture "{2}"' -f $TargetLang, $TargetTz, $TargetCulture)
if ($targetNames) { $vArgs = ('-Targets "{0}" ' -f $targetNames) + $vArgs }
$verifyCmd = ('powershell -NoProfile -ExecutionPolicy Bypass -File "{0}" {1}' -f $verifyScript, $vArgs)
$restoreCmd = ('powershell -NoProfile -ExecutionPolicy Bypass -File "{0}" -Restore' -f $PSCommandPath)

Log ("开始应用：时区/区域/语言/IPv6；浏览器 {0}" -f $(if ($targets.Count) { ($targets | ForEach-Object { $_.Name }) -join '、' } else { '无' }))
if ($DryRun) {
    Write-Host '--- 将执行的 apply 脚本 ---'
    $applyLines | ForEach-Object { Write-Host ('  ' + $_) }
    Write-Host ('--- verify: ' + $verifyCmd)
    Write-Host ('--- restore: ' + $restoreCmd)
    exit 0
}

$safe = Join-Path $PSScriptRoot 'safe-apply.ps1'
& $safe -Name 'env-apply' -Files @((Join-Path $backupDir 'state.json')) `
    -ApplyCommand ('powershell -NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $applyScript) `
    -VerifyCommand $verifyCmd `
    -RestoreCommand $restoreCmd `
    -TimeoutSec $TimeoutSec

$rc = $LASTEXITCODE
Remove-Item $applyScript -Force -ErrorAction SilentlyContinue
if ($rc -eq 0) { Log '完成（时区/语言需注销重登生效）' } else { Log '失败，已自动回滚（见 backups\env-apply-*）' }
exit $rc
