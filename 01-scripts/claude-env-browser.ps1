# claude-env-browser.ps1 —— 单个浏览器的语言设置 / 校验
param(
    [string]$Name = '',
    [string]$Exe = '',
    [string]$Type = '',
    [string]$Lang = 'en-GB',
    [switch]$Verify,
    [string]$Targets = ''
)

function VendorOf([string]$n) {
    switch -Regex ($n) {
        'Chrome'  { return 'Google\Chrome' }
        'Edge'    { return 'Microsoft\Edge' }
        'Brave'   { return 'BraveSoftware\Brave' }
        'Vivaldi' { return 'Vivaldi' }
        'Opera'   { return 'Opera Software\Opera' }
        default   { return $n }
    }
}

function GetCurrent([string]$n, [string]$t) {
    if ($t -eq 'firefox') {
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
        return ''
    }
    $key = "HKLM:\SOFTWARE\Policies\$(VendorOf $n)"
    return (Get-ItemProperty $key -Name 'ApplicationLocaleValue' -ErrorAction SilentlyContinue).'ApplicationLocaleValue'
}

if ($Verify) {
    $names = $Targets -split ',' | Where-Object { $_ }
    $bad = @()
    foreach ($n in $names) {
        # 简化：verify 时按名字推断类型
        $t = if ($n -match 'firefox') { 'firefox' } else { 'chromium' }
        $cur = GetCurrent $n $t
        if ($t -eq 'firefox') {
            # firefox 校验看 user.js
            $ok = $false
            $profiles = Join-Path $env:APPDATA 'Mozilla\Firefox\Profiles'
            if (Test-Path $profiles) {
                foreach ($p in Get-ChildItem $profiles -Directory) {
                    $uj = Join-Path $p.FullName 'user.js'
                    if ((Test-Path $uj) -and ((Get-Content $uj -Raw) -match [regex]::Escape($Lang))) { $ok = $true }
                }
            }
            if (-not $ok) { $bad += $n }
        } else {
            if ($cur -ne $Lang) { $bad += $n }
        }
    }
    if ($bad.Count -gt 0) { Write-Output ('FAIL: ' + ($bad -join ',')); exit 1 }
    Write-Output 'OK'; exit 0
}

# Apply
if ($Type -eq 'firefox') {
    $profiles = Join-Path $env:APPDATA 'Mozilla\Firefox\Profiles'
    if (-not (Test-Path $profiles)) { Write-Output 'no firefox profiles'; exit 1 }
    foreach ($p in Get-ChildItem $profiles -Directory) {
        $uj = Join-Path $p.FullName 'user.js'
        $lines = @()
        if (Test-Path $uj) {
            $lines = Get-Content $uj | Where-Object { $_ -notmatch 'intl\.locale\.requested|general\.useragent\.locale' }
        }
        $lines += ('user_pref("intl.locale.requested", "' + $Lang + '");')
        $lines += ('user_pref("general.useragent.locale", "' + $Lang + '");')
        Set-Content -Path $uj -Value $lines -Encoding UTF8
    }
    exit 0
}

$key = "HKLM:\SOFTWARE\Policies\$(VendorOf $Name)"
New-Item -Path $key -Force | Out-Null
Set-ItemProperty -Path $key -Name 'ApplicationLocaleValue' -Value $Lang -Type String
# 同时设置 Accept-Language
Set-ItemProperty -Path $key -Name 'AcceptLanguages' -Value 'en-GB,en' -Type String -ErrorAction SilentlyContinue
exit 0
