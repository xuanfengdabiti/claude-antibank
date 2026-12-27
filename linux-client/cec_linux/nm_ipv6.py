from __future__ import annotations

from typing import Any

from cec_linux.logs import get_logger
from cec_linux.util import run, sysroot, which

log = get_logger("nm_ipv6")
TYPES = ("802-11-wireless", "802-3-ethernet", "802-11-wireless-security")


def available() -> bool:
    return str(sysroot()) == "/" and bool(which("nmcli"))


def _connections() -> list[dict[str, str]]:
    try:
        result = run(
            ["nmcli", "-t", "-f", "NAME,TYPE,UUID,IPV6.METHOD", "connection", "show"],
            timeout=10,
        )
    except (OSError, Exception):
        return []
    if result.returncode != 0:
        return []
    rows: list[dict[str, str]] = []
    for line in result.stdout.splitlines():
        parts = line.split(":")
        if len(parts) < 4:
            continue
        name, ctype, uuid_, method = parts[0], parts[1], parts[2], parts[3]
        if ctype not in TYPES:
            continue
        rows.append({"name": name, "type": ctype, "uuid": uuid_, "method": method or "auto"})
    return rows


def capture() -> dict[str, Any]:
    """Store original ipv6.method for every wired/wireless NM connection."""
    if not available():
        return {"supported": False, "connections": []}
    rows = _connections()
    return {"supported": True, "connections": rows}


def apply(backup: dict[str, Any] | None = None) -> list[str]:
    """Disable IPv6 on every wired/wireless NetworkManager connection."""
    if not available():
        return []
    rows = _connections()
    changed: list[str] = []
    for row in rows:
        name = row["name"]
        if row["method"] == "disabled":
            continue
        try:
            result = run(["nmcli", "connection", "modify", name, "ipv6.method", "disabled"], timeout=15)
        except (OSError, Exception) as exc:
            log.warning("nmcli modify failed for %s: %s", name, exc)
            continue
        if result.returncode == 0:
            changed.append(name)
            log.info("nmcli: %s ipv6.method %s -> disabled", name, row["method"])
        else:
            log.warning("nmcli modify failed for %s: %s", name, (result.stderr or "").strip())
    return changed


def restore(backup: dict[str, Any] | None) -> list[str]:
    """Restore original ipv6.method values captured before apply."""
    if not available() or not backup or not backup.get("supported"):
        return []
    by_uuid = {row["uuid"]: row for row in backup.get("connections") or []}
    current = {row["uuid"]: row for row in _connections()}
    restored: list[str] = []
    for uuid_, row in by_uuid.items():
        target = row.get("method") or "auto"
        if target == "disabled":
            continue
        cur = current.get(uuid_)
        if not cur or cur.get("method") == target:
            continue
        try:
            result = run(["nmcli", "connection", "modify", cur["name"], "ipv6.method", target], timeout=15)
        except (OSError, Exception):
            continue
        if result.returncode == 0:
            restored.append(cur["name"])
    return restored


def matches(captured: dict[str, Any] | None = None) -> bool:
    if not available():
        return True
    rows = _connections()
    if not rows:
        return True
    return all(row["method"] == "disabled" for row in rows)
