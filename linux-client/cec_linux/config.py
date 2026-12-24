from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cec_linux.util import atomic_write_json, read_json, user_home

APP_ID = "claude-env-client"
# licenseServer is intentionally NOT user-overridable (env var only) so a stale
# local config can never redirect the client to a dev server.
USER_CONFIG_KEYS = {
    "clashController",
    "clashSecret",
    "proxyPort",
    "group",
    "chromeExtensionId",
    "chromeExtensionUpdateUrl",
}


def bundle_root() -> Path:
    return Path(__file__).resolve().parent.parent


def state_root() -> Path:
    override = os.environ.get("CLAUDE_ENV_HOME")
    if override:
        root = Path(override)
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or (user_home() / ".local" / "state"))
        root = base / APP_ID
    root.mkdir(parents=True, exist_ok=True)
    return root


def config_root() -> Path:
    override = os.environ.get("CLAUDE_ENV_CONFIG_HOME")
    if override:
        root = Path(override)
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (user_home() / ".config"))
        root = base / APP_ID
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class ClientConfig:
    app_name: str = "Claude Environment Client (Linux CLI)"
    license_server: str = "https://new.chenbo.cc:18443"
    license_public_key_file: str = "license_public_key.pem"
    clash_controller: str = "auto"
    clash_secret: str = "auto"
    proxy_port: int = 7897
    group: str = "Claude"
    chrome_extension_id: str = "REPLACE_WITH_EXTENSION_ID"
    chrome_extension_update_url: str = "https://clients2.google.com/service/update2/crx"
    offline_grace_hours: int = 168
    request_timeout_sec: int = 10
    require_license: bool = False

    @classmethod
    def load(cls) -> "ClientConfig":
        raw: dict[str, Any] = {}
        bundled = bundle_root() / "client_config.json"
        if bundled.exists():
            raw.update(read_json(bundled, {}) or {})
        user_file = config_root() / "client_config.json"
        if user_file.exists():
            user = read_json(user_file, {}) or {}
            raw.update({k: v for k, v in user.items() if k in USER_CONFIG_KEYS})
        env_map = {
            "CLAUDE_ENV_LICENSE_SERVER": "licenseServer",
            "CLAUDE_ENV_CLASH_CONTROLLER": "clashController",
            "CLAUDE_ENV_CLASH_SECRET": "clashSecret",
            "CLAUDE_ENV_PROXY_PORT": "proxyPort",
            "CLAUDE_ENV_CLASH_GROUP": "group",
            "CLAUDE_ENV_EXTENSION_ID": "chromeExtensionId",
            "CLAUDE_ENV_REQUIRE_LICENSE": "requireLicense",
        }
        for env_name, key in env_map.items():
            if os.environ.get(env_name):
                raw[key] = os.environ[env_name]
        obj = cls(
            app_name=str(raw.get("appName", cls.app_name)),
            license_server=str(raw.get("licenseServer", cls.license_server)).rstrip("/"),
            license_public_key_file=str(raw.get("licensePublicKeyFile", cls.license_public_key_file)),
            clash_controller=str(raw.get("clashController", cls.clash_controller)),
            clash_secret=str(raw.get("clashSecret", cls.clash_secret)),
            proxy_port=int(raw.get("proxyPort", cls.proxy_port)),
            group=str(raw.get("group", cls.group)),
            chrome_extension_id=str(raw.get("chromeExtensionId", cls.chrome_extension_id)),
            chrome_extension_update_url=str(raw.get("chromeExtensionUpdateUrl", cls.chrome_extension_update_url)),
            offline_grace_hours=int(raw.get("offlineGraceHours", cls.offline_grace_hours)),
            request_timeout_sec=int(raw.get("requestTimeoutSec", cls.request_timeout_sec)),
            require_license=_as_bool(raw.get("requireLicense", cls.require_license)),
        )
        if not (
            obj.license_server.startswith("https://")
            or obj.license_server.startswith("http://127.0.0.1")
            or obj.license_server.startswith("http://localhost")
        ):
            raise ValueError("授权服务器必须使用 HTTPS；仅本机调试允许 HTTP。")
        return obj

    def public_key_path(self) -> Path:
        candidate = Path(self.license_public_key_file)
        if candidate.is_absolute():
            return candidate
        user_candidate = state_root() / candidate
        if user_candidate.exists():
            return user_candidate
        return bundle_root() / candidate

    def save_user_overrides(self, values: dict[str, Any]) -> None:
        allowed = {k: v for k, v in values.items() if k in USER_CONFIG_KEYS}
        atomic_write_json(config_root() / "client_config.json", allowed)

    def extension_id_valid(self) -> bool:
        return bool(re.fullmatch(r"[a-p]{32}", self.chrome_extension_id))


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")
