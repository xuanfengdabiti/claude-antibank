from __future__ import annotations

from pathlib import Path
from typing import Any

from cec_linux.config import ClientConfig
from cec_linux.logs import get_logger
from cec_linux.regions import RegionProfile
from cec_linux.util import atomic_write_json, atomic_write_text, read_json, read_text, sysroot

log = get_logger("chrome")

POLICY_FILE = "claude-env-client.json"

# browser name -> (base dir under /etc that indicates the browser is installed, policy managed dir)
BROWSERS = {
    "chrome": ("etc/opt/chrome", "etc/opt/chrome/policies/managed"),
    "chromium": ("etc/chromium", "etc/chromium/policies/managed"),
    "edge": ("etc/opt/edge", "etc/opt/edge/policies/managed"),
}


def browser_policy_dirs() -> dict[str, Path]:
    root = sysroot()
    result: dict[str, Path] = {}
    for name, (base_rel, managed_rel) in BROWSERS.items():
        if (root / base_rel).exists():
            result[name] = root / managed_rel
    return result


def policy_dict(profile: RegionProfile, config: ClientConfig) -> dict[str, Any]:
    policy: dict[str, Any] = {
        "AcceptLanguages": profile.chrome_languages,
        "DnsOverHttpsMode": "off",
        "BuiltInDnsClientEnabled": False,
        "WebRtcIPHandling": "disable_non_proxied_udp",
        # Legacy/alternate key name kept in sync for older Chromium builds.
        "WebRtcIPHandlingPolicy": "disable_non_proxied_udp",
        "DefaultGeolocationSetting": 2,
        "QuicAllowed": False,
    }
    if config.extension_id_valid():
        policy["ExtensionInstallForcelist"] = [
            f"{config.chrome_extension_id};{config.chrome_extension_update_url}"
        ]
    return policy


def chrome_matches(profile: RegionProfile, config: ClientConfig) -> bool:
    dirs = browser_policy_dirs()
    if not dirs:
        return False
    expected = policy_dict(profile, config)
    for directory in dirs.values():
        if read_json(directory / POLICY_FILE, None) != expected:
            return False
    return True


def apply_chrome(profile: RegionProfile, config: ClientConfig) -> list[dict[str, Any]]:
    dirs = browser_policy_dirs()
    log.info("chrome policy dirs: %s", {name: str(path) for name, path in dirs.items()})
    backups: list[dict[str, Any]] = []
    try:
        for _name, directory in dirs.items():
            path = directory / POLICY_FILE
            log.info("write chrome policy: %s", path)
            backups.append({"path": str(path), "exists": path.exists(), "text": read_text(path)})
            atomic_write_json(path, policy_dict(profile, config), mode=0o644)
        return backups
    except Exception:
        restore_chrome(backups)
        raise


def restore_chrome(backups: list[dict[str, Any]] | None) -> None:
    for item in reversed(backups or []):
        path = Path(str(item.get("path") or ""))
        if not path:
            continue
        if item.get("exists") and item.get("text") is not None:
            atomic_write_text(path, str(item["text"]), mode=0o644)
        elif path.exists():
            path.unlink()
