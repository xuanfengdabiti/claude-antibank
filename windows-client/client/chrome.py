from __future__ import annotations

from typing import Any

from client.config import ClientConfig
from client.regions import RegionProfile
from client.registry import capture_value, capture_values, restore_values, set_value

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None


CHROME_POLICY_PATH = r"SOFTWARE\Policies\Google\Chrome"
FORCE_LIST_PATH = CHROME_POLICY_PATH + r"\ExtensionInstallForcelist"


def chrome_policy_specs(profile: RegionProfile) -> list[dict[str, Any]]:
    sz = winreg.REG_SZ if winreg else 1
    dword = winreg.REG_DWORD if winreg else 4
    return [
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "ApplicationLocaleValue", "data": profile.locale, "type": sz},
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "AcceptLanguages", "data": profile.chrome_languages, "type": sz},
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "DnsOverHttpsMode", "data": "off", "type": sz},
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "BuiltInDnsClientEnabled", "data": 0, "type": dword},
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "WebRtcIPHandling", "data": "disable_non_proxied_udp", "type": sz},
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "WebRtcIPHandlingPolicy", "data": "disable_non_proxied_udp", "type": sz},
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "DefaultGeolocationSetting", "data": 2, "type": dword},
        {"root": "HKLM", "path": CHROME_POLICY_PATH, "name": "QuicAllowed", "data": 0, "type": dword},
    ]


def _force_entries() -> dict[str, tuple[Any, int]]:
    if not winreg:
        raise RuntimeError("Chrome 策略仅支持 Windows。")
    entries = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, FORCE_LIST_PATH, 0, winreg.KEY_READ) as key:
            index = 0
            while True:
                try:
                    name, data, value_type = winreg.EnumValue(key, index)
                    entries[name] = (data, value_type)
                    index += 1
                except OSError:
                    break
    except FileNotFoundError:
        pass
    return entries


def extension_policy_present(extension_id: str) -> bool:
    prefix = extension_id.lower() + ";"
    return any(str(data).lower().startswith(prefix) for data, _ in _force_entries().values())


def apply_chrome(profile: RegionProfile, config: ClientConfig) -> list[dict[str, Any]]:
    """Write Chrome policies; install the extension only when an ID is set."""
    specs = chrome_policy_specs(profile)
    backups = capture_values(specs)
    try:
        for item in specs:
            set_value(item["root"], item["path"], item["name"], item["data"], int(item["type"]))
        if config.extension_id_valid() and not extension_policy_present(config.chrome_extension_id):
            entries = _force_entries()
            index = 1
            while str(index) in entries:
                index += 1
            name = str(index)
            backups.append(capture_value("HKLM", FORCE_LIST_PATH, name))
            value = f"{config.chrome_extension_id};{config.chrome_extension_update_url}"
            set_value("HKLM", FORCE_LIST_PATH, name, value, winreg.REG_SZ)
        return backups
    except Exception:
        restore_values(backups)
        raise


def chrome_matches(profile: RegionProfile, config: ClientConfig) -> bool:
    for spec in chrome_policy_specs(profile):
        current = capture_value(spec["root"], spec["path"], spec["name"])
        if not current.get("exists") or current.get("data") != spec["data"] or current.get("type") != spec["type"]:
            return False
    if not config.extension_id_valid():
        return True  # policies only; extension install is optional
    return extension_policy_present(config.chrome_extension_id)


def restore_chrome(backups: list[dict[str, Any]]) -> None:
    restore_values(backups)
