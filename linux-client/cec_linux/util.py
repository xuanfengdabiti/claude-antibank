from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # POSIX only
    import pwd
except ImportError:  # pragma: no cover - Windows dev machine
    pwd = None  # type: ignore[assignment]


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return default


def read_text(path: Path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def atomic_write_text(path: Path, text: str, mode: int | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".cec-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_write_json(path: Path, data: Any, mode: int | None = None) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", mode)


def which(name: str) -> str:
    return shutil.which(name) or ""


def run(cmd: list[str], timeout: int = 30, input_text: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=input_text, text=True, capture_output=True, timeout=timeout)


def is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def user_home() -> Path:
    override = os.environ.get("CLAUDE_ENV_USER_HOME")
    if override:
        return Path(override)
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and sudo_user != "root" and pwd is not None:
        try:
            return Path(pwd.getpwnam(sudo_user).pw_dir)
        except KeyError:
            pass
    return Path.home()


def user_uid() -> int | None:
    override = os.environ.get("CLAUDE_ENV_OWNER_UID")
    if override and override.isdigit():
        return int(override)
    if is_root() and os.environ.get("SUDO_USER") and pwd is not None:
        try:
            return pwd.getpwnam(os.environ["SUDO_USER"]).pw_uid
        except KeyError:
            return None
    if hasattr(os, "getuid"):
        return os.getuid()
    return None


def sysroot() -> Path:
    """Filesystem root; override with CLAUDE_ENV_SYSROOT for tests."""
    value = os.environ.get("CLAUDE_ENV_SYSROOT") or "/"
    return Path(value)


def chown_if_root(path: Path, uid: int | None, gid: int = -1) -> None:
    """Chown only when running as root on POSIX (no-op on Windows dev hosts)."""
    if uid is None or not is_root() or not hasattr(os, "chown"):
        return
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


def chown_tree(path: Path, uid: int | None) -> None:
    if uid is None or not hasattr(os, "chown"):
        return
    path = Path(path)
    if not path.exists():
        return
    for root, dirs, files in os.walk(path):
        for name in [root] + [os.path.join(root, item) for item in files]:
            try:
                os.chown(name, uid, uid)
            except OSError:
                pass
