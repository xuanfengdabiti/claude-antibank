from __future__ import annotations

from pathlib import Path
from typing import Any

from cec_linux.logs import get_logger
from cec_linux.regions import RegionProfile
from cec_linux.util import atomic_write_text, read_text, user_home

log = get_logger("firefox")
BLOCK_START = "// >>> claude-env-client"
BLOCK_END = "// <<< claude-env-client"


def firefox_profiles(home: Path | None = None) -> list[Path]:
    base = (home or user_home()) / ".mozilla" / "firefox"
    if not base.exists():
        return []
    profiles: list[Path] = []
    for path in sorted(base.iterdir()):
        if not path.is_dir():
            continue
        if (path / "prefs.js").exists() or (path / "times.json").exists() or path.name.endswith(("default", "default-release")):
            profiles.append(path)
    return profiles


def _prefs_block(profile: RegionProfile) -> str:
    prefs = [
        f'user_pref("intl.locale.requested", "{profile.locale}");',
        f'user_pref("general.useragent.locale", "{profile.locale}");',
        'user_pref("network.trr.mode", 5);',
        'user_pref("network.dns.native_https_rr.enabled", false);',
        'user_pref("network.http.http3.enable", false);',
        'user_pref("media.peerconnection.enabled", false);',
    ]
    return "\n".join([BLOCK_START, *prefs, BLOCK_END]) + "\n"


def _merge(existing: str, block: str) -> str:
    start = existing.find(BLOCK_START)
    end = existing.find(BLOCK_END)
    if start != -1 and end != -1 and end > start:
        end += len(BLOCK_END)
        if end < len(existing) and existing[end] == "\n":
            end += 1
        return existing[:start] + block + existing[end:]
    if existing and not existing.endswith("\n"):
        existing += "\n"
    return existing + block


def firefox_matches(profile: RegionProfile, home: Path | None = None) -> bool:
    profiles = firefox_profiles(home)
    if not profiles:
        return False
    expected = _prefs_block(profile)
    for directory in profiles:
        text = read_text(directory / "user.js")
        if not text or BLOCK_START not in text:
            return False
        start = text.find(BLOCK_START)
        end = text.find(BLOCK_END, start)
        if end == -1:
            return False
        end += len(BLOCK_END)
        if end < len(text) and text[end] == "\n":
            end += 1
        if text[start:end] != expected:
            return False
    return True


def apply_firefox(profile: RegionProfile, home: Path | None = None) -> list[dict[str, Any]]:
    profiles = firefox_profiles(home)
    backups: list[dict[str, Any]] = []
    block = _prefs_block(profile)
    try:
        for directory in profiles:
            path = directory / "user.js"
            existing = read_text(path)
            log.info("write firefox user.js: %s", path)
            backups.append({"path": str(path), "exists": path.exists(), "text": existing})
            atomic_write_text(path, _merge(existing or "", block))
        return backups
    except Exception:
        restore_firefox(backups)
        raise


def restore_firefox(backups: list[dict[str, Any]] | None) -> None:
    for item in reversed(backups or []):
        path = Path(str(item.get("path") or ""))
        if not path:
            continue
        if item.get("exists") and item.get("text") is not None:
            atomic_write_text(path, str(item["text"]))
        elif path.exists():
            path.unlink()
