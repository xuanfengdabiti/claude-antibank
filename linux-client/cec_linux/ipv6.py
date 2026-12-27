from __future__ import annotations

from pathlib import Path
from typing import Any

from cec_linux import nm_ipv6
from cec_linux.logs import get_logger
from cec_linux.util import atomic_write_text, read_text, run, sysroot, which

log = get_logger("ipv6")
CONF_NAME = "99-claude-ipv6.conf"
KEYS = ("all", "default", "lo")


def conf_path() -> Path:
    return sysroot() / "etc" / "sysctl.d" / CONF_NAME


def _proc_path(name: str) -> Path:
    return sysroot() / "proc" / "sys" / "net" / "ipv6" / "conf" / name / "disable_ipv6"


def conf_text() -> str:
    lines = ["# managed by claude-env-client"] + [f"net.ipv6.conf.{key}.disable_ipv6=1" for key in KEYS]
    return "\n".join(lines) + "\n"


def read_values() -> dict[str, str | None]:
    values: dict[str, str | None] = {}
    for key in KEYS:
        try:
            values[key] = _proc_path(key).read_text().strip()
        except OSError:
            values[key] = None
    return values


def _apply_runtime() -> None:
    if str(sysroot()) == "/" and which("sysctl"):
        try:
            result = run(["sysctl", "--system"], timeout=20)
            if result.returncode == 0:
                return
        except (OSError, Exception):
            pass
    for key in KEYS:
        path = _proc_path(key)
        if path.exists():
            try:
                path.write_text("1\n")
            except OSError:
                pass


def apply_ipv6() -> None:
    log.info("apply ipv6 disable: %s", conf_path())
    atomic_write_text(conf_path(), conf_text(), mode=0o644)
    _apply_runtime()
    nm_ipv6.apply()


def capture_ipv6() -> dict[str, Any]:
    path = conf_path()
    return {
        "values": read_values(),
        "conf": {"exists": path.exists(), "text": read_text(path)},
        "networkManager": nm_ipv6.capture(),
    }


def restore_ipv6(backup: dict[str, Any]) -> None:
    conf = backup.get("conf") or {}
    path = conf_path()
    if conf.get("exists") and conf.get("text") is not None:
        atomic_write_text(path, str(conf["text"]), mode=0o644)
    elif path.exists():
        path.unlink()
    values = backup.get("values") or {}
    if str(sysroot()) == "/" and which("sysctl"):
        try:
            run(["sysctl", "--system"], timeout=20)
        except (OSError, Exception):
            pass
    for key, value in values.items():
        if value in ("0", "1"):
            proc = _proc_path(key)
            if proc.exists():
                try:
                    proc.write_text(str(value) + "\n")
                except OSError:
                    pass
    nm_ipv6.restore(backup.get("networkManager"))


def ipv6_matches() -> bool:
    text = read_text(conf_path()) or ""
    if text:
        for key in KEYS:
            if f"net.ipv6.conf.{key}.disable_ipv6=1" not in text:
                return False
    elif not conf_path().exists():
        return False
    values = read_values()
    for key in KEYS:
        value = values.get(key)
        if value is not None and value != "1":
            return False
    return nm_ipv6.matches()
