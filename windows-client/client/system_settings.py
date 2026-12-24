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


def create_restore_point(transaction_id: str) -> dict[str, Any]:
    description = f"ClaudeEnvClient {transaction_id}"
    script = f"""
$ErrorActionPreference = 'Stop'
Enable-ComputerRestore -Drive ($env:SystemDrive + '\\') -ErrorAction Stop
Checkpoint-Computer -Description '{description}' -RestorePointType 'APPLICATION_INSTALL' -ErrorAction Stop
[ordered]@{{ created = $true; description = '{description}' }} | ConvertTo-Json -Compress
"""
    result = run_powershell(script, timeout=180)
    if result.returncode != 0:
        raise RuntimeError("创建系统还原点失败：" + (result.stderr or result.stdout).strip())
    return json.loads(result.stdout.strip())
