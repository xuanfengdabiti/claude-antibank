from __future__ import annotations

import json
from typing import Any

from client.regions import RegionProfile
from client.util import run_powershell

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None


LOCATION_POLICY_PATH = r"SOFTWARE\Policies\Microsoft\Windows\LocationAndSensors"
LFSVC_PATH = r"SYSTEM\CurrentControlSet\Services\lfsvc\Service\Configuration"
CONSENT_PATH = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location"
IPV6_PATH = r"SYSTEM\CurrentControlSet\Services\Tcpip6\Parameters"


def location_specs(profile: RegionProfile) -> list[dict[str, Any]]:
    default_location = json.dumps({
        "Status": 1,
        "DefaultLocation": {
            "Latitude": profile.latitude,
            "Longitude": profile.longitude,
            "Altitude": 0,
            "Accuracy": 50,
        },
    }, separators=(",", ":"))
    string_type = winreg.REG_SZ if winreg else 1
    dword_type = winreg.REG_DWORD if winreg else 4
    return [
        {"root": "HKLM", "path": LOCATION_POLICY_PATH, "name": "DisableLocation", "data": 1, "type": dword_type},
        {"root": "HKLM", "path": LFSVC_PATH, "name": "Configuration", "data": default_location, "type": string_type},
        {"root": "HKCU", "path": CONSENT_PATH, "name": "Value", "data": "Deny", "type": string_type},
        {"root": "HKCU", "path": CONSENT_PATH + r"\NonPackaged", "name": "Value", "data": "Deny", "type": string_type},
    ]


def ipv6_spec() -> dict[str, Any]:
    return {"root": "HKLM", "path": IPV6_PATH, "name": "DisabledComponents", "data": 255, "type": winreg.REG_DWORD if winreg else 4}


def get_system_state() -> dict[str, str]:
    script = r"""
$ErrorActionPreference = 'Stop'
$ui = Get-WinUILanguageOverride
$o = [ordered]@{
  timezone = (Get-TimeZone).Id
  culture = (Get-Culture).Name
  systemLocale = (Get-WinSystemLocale).Name
  uiLanguage = ''
}
if ($ui) { $o.uiLanguage = $ui.Name }
$o | ConvertTo-Json -Compress
"""
    result = run_powershell(script, timeout=30)
    if result.returncode != 0:
        raise RuntimeError("读取系统区域设置失败：" + (result.stderr or result.stdout).strip())
    return json.loads(result.stdout.strip())


def apply_system_state(profile: RegionProfile) -> None:
    commands = [
        f"Set-TimeZone -Id '{profile.windows_timezone}' -ErrorAction Stop",
        f"Set-Culture '{profile.locale}' -ErrorAction Stop",
        f"Set-WinSystemLocale '{profile.locale}' -ErrorAction Stop",
        f"Set-WinUILanguageOverride -Language '{profile.locale}' -ErrorAction Stop",
    ]
    script = "$ErrorActionPreference = 'Stop'\n" + "\n".join(commands)
    result = run_powershell(script, timeout=90)
    if result.returncode != 0:
        raise RuntimeError("应用系统区域设置失败：" + (result.stderr or result.stdout).strip())


def restore_system_state(state: dict[str, str]) -> None:
    commands = [
        f"Set-TimeZone -Id '{state['timezone']}' -ErrorAction Stop",
        f"Set-Culture '{state['culture']}' -ErrorAction Stop",
        f"Set-WinSystemLocale '{state['systemLocale']}' -ErrorAction Stop",
    ]
    if state.get("uiLanguage"):
        commands.append(f"Set-WinUILanguageOverride -Language '{state['uiLanguage']}' -ErrorAction Stop")
    else:
        commands.append("Set-WinUILanguageOverride -ErrorAction Stop")
    script = "$ErrorActionPreference = 'Stop'\n" + "\n".join(commands)
    result = run_powershell(script, timeout=90)
    if result.returncode != 0:
        raise RuntimeError("恢复系统区域设置失败：" + (result.stderr or result.stdout).strip())


def system_state_matches(state: dict[str, str], profile: RegionProfile) -> bool:
    return (
        state.get("timezone") == profile.windows_timezone
        and state.get("culture") == profile.locale
        and state.get("systemLocale") == profile.locale
        and state.get("uiLanguage", "") == profile.locale
    )


def capture_adapter_bindings() -> list[dict[str, Any]]:
    script = r"""
$items = @(Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction Stop | ForEach-Object {
  [ordered]@{ name = $_.Name; enabled = [bool]$_.Enabled; description = $_.InterfaceDescription }
})
[ordered]@{ items = $items } | ConvertTo-Json -Depth 4 -Compress
"""
    result = run_powershell(script, timeout=30)
    if result.returncode != 0:
        raise RuntimeError("读取 IPv6 网卡绑定失败：" + (result.stderr or result.stdout).strip())
    return list(json.loads(result.stdout.strip()).get("items") or [])


def apply_adapter_bindings() -> None:
    script = r"""
$ErrorActionPreference = 'Stop'
Get-NetAdapterBinding -ComponentID ms_tcpip6 -ErrorAction Stop |
  Where-Object { $_.Enabled -and $_.Name -notlike 'Meta*' -and $_.Name -notlike 'Loopback*' -and $_.InterfaceDescription -notmatch 'Wintun|Clash' } |
  ForEach-Object { Disable-NetAdapterBinding -Name $_.Name -ComponentID ms_tcpip6 -ErrorAction Stop }
"""
    result = run_powershell(script, timeout=90)
    if result.returncode != 0:
        raise RuntimeError("禁用 IPv6 网卡绑定失败：" + (result.stderr or result.stdout).strip())


def restore_adapter_bindings(bindings: list[dict[str, Any]]) -> None:
    for item in reversed(bindings):
        name = str(item.get("name") or "").replace("'", "''")
        action = "Enable" if item.get("enabled") else "Disable"
        script = f"{action}-NetAdapterBinding -Name '{name}' -ComponentID ms_tcpip6 -ErrorAction Stop"
        result = run_powershell(script, timeout=30)
        if result.returncode != 0:
            raise RuntimeError(f"恢复网卡 {item.get('name')} 的 IPv6 状态失败：" + (result.stderr or result.stdout).strip())


def restore_point_description(tag: str) -> str:
    """Build a safe restore point description (ASCII only, bounded length)."""
    cleaned = "".join(ch for ch in str(tag or "") if ch.isascii() and (ch.isalnum() or ch in " -_."))
    cleaned = cleaned.strip()[:60] or "pre-apply"
    return f"ClaudeEnvClient {cleaned}"


_RESTORE_POINT_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
$result = [ordered]@{
  created = $false
  description = '%DESC%'
  sequenceNumber = $null
  creationTime = ''
  createdLocal = ''
  error = ''
  problems = @()
}
$problems = New-Object System.Collections.Generic.List[string]
$srKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore'
$policyKey = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\SystemRestore'
foreach ($key in @($policyKey, $srKey)) {
  $props = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
  if ($null -ne $props) {
    if (($props.PSObject.Properties.Name -contains 'DisableSR') -and ($props.DisableSR -eq 1)) {
      $problems.Add("系统还原被注册表/组策略禁用（$key\DisableSR=1）")
    }
    if (($props.PSObject.Properties.Name -contains 'DisableConfig') -and ($props.DisableConfig -eq 1)) {
      $problems.Add("系统保护配置被禁用（$key\DisableConfig=1）")
    }
  }
}
if (-not (Test-Path -LiteralPath (Join-Path $env:SystemRoot 'System32\srclient.dll'))) {
  $problems.Add('缺少系统还原组件 srclient.dll（系统还原被精简或移除）')
}
$provider = $null
try {
  $provider = Get-CimInstance -Namespace root/default -ClassName __Win32Provider -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -eq 'SystemRestoreProv' } | Select-Object -First 1
} catch {}
if (-not $provider) {
  $problems.Add('未注册 SystemRestore WMI 提供程序（SystemRestoreProv）')
} elseif ($provider.Clsid -and (-not (Test-Path -LiteralPath ('HKLM:\SOFTWARE\Classes\CLSID\' + $provider.Clsid)))) {
  $problems.Add("SystemRestore WMI 提供程序的 COM 类未注册（$($provider.Clsid)）")
}
try {
  $driveInfo = Get-CimInstance -ClassName Win32_LogicalDisk -Filter ("DeviceID='" + $env:SystemDrive + "'") -ErrorAction SilentlyContinue
  if ($driveInfo -and (($driveInfo.FreeSpace / 1GB) -lt 1)) {
    $problems.Add(("系统盘可用空间不足 1GB（当前 {0:N1} GB）" -f ($driveInfo.FreeSpace / 1GB)))
  }
} catch {}
$result.problems = @($problems)

$hard = @($problems | Where-Object { $_ -match 'srclient\.dll|WMI 提供程序|COM 类' })
if ($hard.Count -gt 0) {
  $result.error = '系统还原组件缺失或未注册'
  $result | ConvertTo-Json -Compress
  exit 1
}

$drive = ($env:SystemDrive + '\')
foreach ($svc in @('VSS', 'swprv')) { try { Start-Service -Name $svc -ErrorAction SilentlyContinue } catch {} }
# Windows throttles Checkpoint-Computer to one restore point per 24h by default;
# set the frequency to 0 so every run creates a fresh one.
try {
  if (-not (Test-Path -LiteralPath $srKey)) { New-Item -Path $srKey -Force | Out-Null }
  New-ItemProperty -Path $srKey -Name 'SystemRestorePointCreationFrequency' -Value 0 -PropertyType DWord -Force | Out-Null
} catch {}

try {
  $before = @(Get-ComputerRestorePoint -ErrorAction Stop | ForEach-Object { $_.SequenceNumber })
  Enable-ComputerRestore -Drive $drive -ErrorAction Stop
  Checkpoint-Computer -Description '%DESC%' -RestorePointType 'MODIFY_SETTINGS' -ErrorAction Stop
  $created = $null
  for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Seconds 2
    $all = @(Get-ComputerRestorePoint -ErrorAction Stop)
    $created = $all | Where-Object { $before -notcontains $_.SequenceNumber } |
      Sort-Object SequenceNumber -Descending | Select-Object -First 1
    if ($created) { break }
  }
  if (-not $created) {
    $result.error = 'Checkpoint-Computer 返回成功，但 40 秒内未查询到新还原点（系统保护可能未生效）'
    $result | ConvertTo-Json -Compress
    exit 1
  }
  $result.created = $true
  $result.sequenceNumber = $created.SequenceNumber
  $result.creationTime = [string]$created.CreationTime
  $result.createdLocal = $created.ConvertToDateTime($created.CreationTime).ToString('yyyy-MM-dd HH:mm:ss')
  $result | ConvertTo-Json -Compress
  exit 0
} catch {
  $msg = $_.Exception.Message
  if ($msg -match 'Provider load failure|0x80040154|0x80041013|not registered') {
    $msg = $msg + '（系统还原 WMI 提供程序无法加载：组件缺失或未注册）'
  }
  $result.error = $msg
  $result | ConvertTo-Json -Compress
  exit 1
}
"""


def create_restore_point(transaction_id: str) -> dict[str, Any]:
    """Create a Windows System Restore point (enables protection + lifts the
    24h frequency limit first so the backup really happens every run).

    Fails loudly when the machine has no usable System Restore component, and
    verifies the new restore point really shows up before reporting success.
    """
    description = restore_point_description(transaction_id)
    script = _RESTORE_POINT_SCRIPT.replace("%DESC%", description)
    result = run_powershell(script, timeout=240)
    stdout = (result.stdout or "").strip()
    data: dict[str, Any] = {}
    if stdout:
        try:
            data = json.loads(stdout.splitlines()[-1])
        except ValueError:
            data = {}
    if result.returncode != 0 or not data.get("created"):
        error = str(data.get("error") or (result.stderr or result.stdout or "").strip() or "未知错误")
        problems = [str(item) for item in (data.get("problems") or [])]
        detail = error
        if problems:
            detail += "；诊断：" + "；".join(problems)
        raise RuntimeError("创建系统还原点失败：" + detail)
    data["created"] = True
    data["description"] = description
    return data
