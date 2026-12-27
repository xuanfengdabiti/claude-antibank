from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from cec_linux.logs import get_logger
from cec_linux.regions import RegionProfile
from cec_linux.util import atomic_write_text, read_text, run, sysroot, which, chown_if_root

log = get_logger("system")
ENV_D_NAME = "90-claude-env-client.conf"


def _etc() -> Path:
    return sysroot() / "etc"


def locale_conf_path() -> Path:
    return _etc() / "locale.conf"


def env_d_path(home: Path) -> Path:
    return home / ".config" / "environment.d" / ENV_D_NAME


def read_timezone() -> str:
    root = sysroot()
    if str(root) == "/" and which("timedatectl"):
        try:
            result = run(["timedatectl", "show", "-p", "Timezone", "--value"], timeout=5)
        except (OSError, Exception):
            result = None
        if result is not None and result.returncode == 0:
            value = (result.stdout or "").strip()
            if value:
                return value
    text = read_text(_etc() / "timezone")
    if text and text.strip():
        return text.strip()
    try:
        target = os.readlink(_etc() / "localtime")
        if "zoneinfo/" in target:
            return target.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return ""


def write_timezone(tz: str) -> None:
    root = sysroot()
    if str(root) == "/" and which("timedatectl"):
        try:
            result = run(["timedatectl", "set-timezone", tz], timeout=10)
            if result.returncode == 0:
                # timedatectl updates /etc/localtime but can leave /etc/timezone
                # (read by some tools and by our own read_timezone) stale.
                if not _timezone_conf_matches(tz):
                    try:
                        atomic_write_text(_etc() / "timezone", tz + "\n", mode=0o644)
                    except OSError:
                        pass
                return
        except (OSError, Exception):
            pass
    etc = _etc()
    etc.mkdir(parents=True, exist_ok=True)
    atomic_write_text(etc / "timezone", tz + "\n", mode=0o644)
    localtime = etc / "localtime"
    try:
        if localtime.is_symlink() or localtime.exists():
            localtime.unlink()
        os.symlink(f"/usr/share/zoneinfo/{tz}", localtime)
    except OSError:
        pass


def _timezone_conf_matches(tz: str) -> bool:
    text = read_text(_etc() / "timezone")
    if text is None:
        return False
    try:
        localtime_target = os.readlink(_etc() / "localtime")
    except OSError:
        localtime_target = ""
    localtime_ok = localtime_target.endswith("/" + tz)
    return localtime_ok and text.strip() == tz


def parse_locale_conf(text: str | None) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def read_locale() -> str:
    values = parse_locale_conf(read_text(locale_conf_path()))
    return values.get("LANG") or values.get("LC_ALL") or ""


def write_locale(lang: str, home: Path) -> None:
    existing = parse_locale_conf(read_text(locale_conf_path()))
    existing["LANG"] = lang
    atomic_write_text(
        locale_conf_path(), "".join(f"{key}={value}\n" for key, value in existing.items()), mode=0o644
    )
    # Per-user fallback for desktop sessions (environment.d is honoured by systemd user session).
    env_path = env_d_path(home)
    atomic_write_text(env_path, f"LANG={lang}\nLC_ALL={lang}\n", mode=0o600)
    chown_if_root(env_path, home.stat().st_uid)


def capture_system(home: Path) -> dict[str, Any]:
    lc = locale_conf_path()
    ed = env_d_path(home)
    tz_file = _etc() / "timezone"
    localtime = _etc() / "localtime"
    link_target = None
    try:
        link_target = os.readlink(localtime)
    except OSError:
        link_target = None
    return {
        "timezone": read_timezone(),
        "timezoneConf": {"exists": tz_file.exists(), "text": read_text(tz_file)},
        "localtime": {
            "exists": localtime.exists() or localtime.is_symlink(),
            "isLink": localtime.is_symlink(),
            "target": link_target,
            "text": None if localtime.is_symlink() else read_text(localtime),
        },
        "localeConf": {"exists": lc.exists(), "text": read_text(lc)},
        "envD": {"exists": ed.exists(), "text": read_text(ed)},
    }


def apply_system(profile: RegionProfile, home: Path) -> None:
    log.info("apply system identity: timezone=%s locale=%s", profile.timezone, profile.linux_locale)
    write_timezone(profile.timezone)
    write_locale(profile.linux_locale, home)


def restore_system(backup: dict[str, Any], home: Path) -> None:
    tz = str(backup.get("timezone") or "")
    if tz:
        write_timezone(tz)
    else:
        tz_conf = backup.get("timezoneConf") or {}
        tz_file = _etc() / "timezone"
        if tz_conf.get("exists") and tz_conf.get("text") is not None:
            atomic_write_text(tz_file, str(tz_conf["text"]))
        elif tz_file.exists():
            tz_file.unlink()
        localtime = _etc() / "localtime"
        info = backup.get("localtime") or {}
        try:
            if localtime.is_symlink() or localtime.exists():
                localtime.unlink()
            if info.get("exists"):
                if info.get("isLink") and info.get("target"):
                    os.symlink(str(info["target"]), localtime)
                elif info.get("text") is not None:
                    atomic_write_text(localtime, str(info["text"]))
        except OSError:
            pass
    for key, path in (("localeConf", locale_conf_path()), ("envD", env_d_path(home))):
        item = backup.get(key) or {}
        if item.get("exists") and item.get("text") is not None:
            atomic_write_text(path, str(item["text"]), mode=0o644 if key == "localeConf" else 0o600)
            if key == "envD":
                chown_if_root(path, home.stat().st_uid)
        elif path.exists():
            path.unlink()


def system_matches(profile: RegionProfile, home: Path) -> bool:
    if read_timezone() != profile.timezone or not _timezone_conf_matches(profile.timezone):
        return False
    if read_locale() != profile.linux_locale:
        return False
    env_d = read_text(env_d_path(home)) or ""
    return f"LANG={profile.linux_locale}" in env_d
