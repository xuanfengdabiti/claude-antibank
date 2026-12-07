# claude-env-verify.ps1 —— 校验系统层目标是否达成
# 退出码 0 = 全部通过；1 = 有未达成项
param(
    [string]$Targets = '',
    [string]$Lang = 'en-GB',
    [string]$Tz = 'GMT Standard Time',
    [string]$Culture = 'en-GB',
    [int]$MaxWaitSec = 0
)

$deadline = (Get-Date).AddSeconds($MaxWaitSec)
while ($true) {
    $fails = @()

    # 1) 时区 / 区域
    if ((Get-TimeZone).Id -ne $Tz) { $fails += "timezone=$((Get-TimeZone).Id)" }
    if ((Get-Culture).Name -ne $Culture) { $fails += "culture=$((Get-Culture).Name)" }

    # 2) IPv6
    $dc = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters' -Name DisabledComponents -ErrorAction SilentlyContinue).DisabledComponents
    if ($dc -ne 255) { $fails += "DisabledComponents=$dc" }
    $bound = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue |
               Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' -and $_.InterfaceDescription -notmatch 'Wintun|Clash' })
    if ($bound.Count -gt 0) { $fails += ('ipv6-bound=' + (($bound | ForEach-Object Name) -join ',')) }

    # 2.5) 定位：默认位置=伯明翰，真实定位关闭
    $dl = (Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\LocationAndSensors' -Name DisableLocation -ErrorAction SilentlyContinue).DisableLocation
    if ($dl -ne 1) { $fails += "DisableLocation=$dl" }
    $cfg = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Services\lfsvc\Service\Configuration' -Name Configuration -ErrorAction SilentlyContinue).Configuration
    if ($cfg -notmatch '52\.4814') { $fails += 'DefaultLocation!=Birmingham' }

    # 3) 浏览器
    if ($Targets) {
        $out = & (Join-Path $PSScriptRoot 'claude-env-browser.ps1') -Verify -Targets $Targets -Lang $Lang
        if ($LASTEXITCODE -ne 0) { $fails += "browser=$out" }
    }

    if ($fails.Count -eq 0) { Write-Output 'OK'; exit 0 }
    if ((Get-Date) -ge $deadline) { Write-Output ('FAIL: ' + ($fails -join '; ')); exit 1 }
    Start-Sleep -Seconds 2
}
