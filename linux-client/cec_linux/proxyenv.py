from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from cec_linux.logs import get_logger
from cec_linux.util import atomic_write_text, read_text, user_uid

log = get_logger("proxyenv")
FILE_NAME = "95-claude-env-proxy.conf"


def conf_path(home: Path) -> Path:
    return home / ".config" / "environment.d" / FILE_NAME


def conf_text(proxy_port: int) -> str:
    proxy = f"http://127.0.0.1:{int(proxy_port)}"
    return (
        "# managed by claude-env-client\n"
        f"HTTP_PROXY={proxy}\n"
        f"HTTPS_PROXY={proxy}\n"
        f"ALL_PROXY={proxy}\n"
        "NO_PROXY=127.0.0.1,localhost,::1\n"
    )


def proxyenv_matches(home: Path, proxy_port: int) -> bool:
    return (read_text(conf_path(home)) or "") == conf_text(proxy_port)


def apply_proxyenv(home: Path, proxy_port: int) -> dict[str, Any]:
    path = conf_path(home)
    backup = {"path": str(path), "exists": path.exists(), "text": read_text(path)}
    log.info("write proxy env: %s (port=%s)", path, proxy_port)
    atomic_write_text(path, conf_text(proxy_port), mode=0o644)
    try:
        uid = user_uid()
        if os.geteuid() == 0 and uid is not None:
            os.chown(path, uid, -1)
    except OSError:
        pass
    return backup


def restore_proxyenv(backup: dict[str, Any] | None) -> None:
    if not backup:
        return
    path = Path(str(backup.get("path") or ""))
    if not path:
        return
    if backup.get("exists") and backup.get("text") is not None:
        atomic_write_text(path, str(backup["text"]), mode=0o644)
    elif path.exists():
        path.unlink()
