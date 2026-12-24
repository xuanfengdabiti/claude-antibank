from __future__ import annotations

import base64
import json
import os
import platform
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cec_linux.config import ClientConfig, state_root
from cec_linux.logs import get_logger
from cec_linux.util import atomic_write_json, iso_now, parse_time, read_json

log = get_logger("licensing")


class LicenseError(RuntimeError):
    pass


class LicenseTransportError(LicenseError):
    pass


class LicenseRejectedError(LicenseError):
    pass


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _load_public(path: Path) -> Any:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise LicenseError("缺少 cryptography 依赖，请先安装：pip install cryptography（或 apt install python3-cryptography）") from exc
    key = serialization.load_pem_public_key(path.read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise LicenseError("公钥不是 Ed25519。")
    return key


def verify_payload(token: str, public_key: Any) -> dict[str, Any]:
    encoded, signature = token.split(".", 1)
    raw = _b64url_decode(encoded)
    public_key.verify(_b64url_decode(signature), raw)
    return json.loads(raw.decode("utf-8"))


class LicenseManager:
    """Same protocol as the Windows client.

    Linux has no DPAPI; the record is stored as a 0600 JSON file in the state dir
    (it only contains a signed license + refresh token, never the activation code).
    """

    def __init__(self, config: ClientConfig | None = None):
        self.config = config or ClientConfig.load()
        self.root = state_root()
        self.storage = self.root / "license.bin"
        self.installation_path = self.root / "installation.json"

    def installation_id(self) -> str:
        data = read_json(self.installation_path, {}) or {}
        installation_id = str(data.get("installationId") or "")
        if not installation_id:
            installation_id = uuid.uuid4().hex
            atomic_write_json(self.installation_path, {"installationId": installation_id, "createdAt": iso_now()}, mode=0o600)
        return installation_id

    def _save(self, record: dict[str, Any]) -> None:
        atomic_write_json(self.storage, record, mode=0o600)

    def _load(self) -> dict[str, Any]:
        if not self.storage.exists():
            return {}
        try:
            record = json.loads(self.storage.read_text(encoding="utf-8"))
            return record if isinstance(record, dict) else {}
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise LicenseError("本地许可证无法读取，请重新激活。") from exc

    def _post(self, path: str, request_data: dict[str, Any]) -> dict[str, Any]:
        log.info("POST %s%s", self.config.license_server, path)
        body = json.dumps(request_data, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.config.license_server + path,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "ClaudeEnvClient-Linux/0.1",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.config.request_timeout_sec) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("error", str(exc))
            except Exception:
                detail = f"服务器返回 HTTP {exc.code}"
            log.error("license request %s rejected: HTTP %s %s", path, exc.code, detail)
            raise LicenseRejectedError(str(detail)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log.error("license request %s transport error: %s", path, exc)
            raise LicenseTransportError("无法连接授权服务器：" + str(exc)) from exc
        except json.JSONDecodeError as exc:
            log.error("license request %s returned invalid JSON", path)
            raise LicenseTransportError("授权服务器返回了无效 JSON。") from exc
        if not result.get("ok"):
            log.error("license request %s not ok: %s", path, result.get("error"))
            raise LicenseRejectedError(str(result.get("error") or "授权请求失败。"))
        log.info("license request %s ok", path)
        return result

    def _verified(self, record: dict[str, Any]) -> dict[str, Any]:
        public_path = self.config.public_key_path()
        if not public_path.exists():
            raise LicenseError(f"缺少许可证公钥：{public_path}")
        try:
            payload = verify_payload(str(record.get("license") or ""), _load_public(public_path))
        except LicenseError:
            raise
        except Exception as exc:
            raise LicenseError("许可证签名无效。") from exc
        if payload.get("installationId") != self.installation_id():
            raise LicenseError("许可证不属于当前安装实例。")
        return payload

    def activate(self, activation_code: str) -> dict[str, Any]:
        code = activation_code.strip()
        if not code:
            raise ValueError("请输入激活码。")
        log.info("activate requested (code masked, installationId=%s)", self.installation_id())
        result = self._post("/v1/activate", {
            "activationCode": code,
            "installationId": self.installation_id(),
            "deviceName": platform.node() or "Linux",
            "appVersion": "0.1.0",
            "osVersion": platform.platform(),
        })
        record = {
            "license": result["license"],
            "refreshToken": result["refreshToken"],
            "lastValidatedAt": result.get("serverTime") or iso_now(),
        }
        payload = self._verified(record)
        self._save(record)
        log.info("activated: licenseId=%s customer=%s exp=%s", payload.get("licenseId"), payload.get("customerId"), payload.get("exp"))
        return {"state": "active", "license": payload, "lastValidatedAt": record["lastValidatedAt"]}

    def _refresh(self, record: dict[str, Any]) -> dict[str, Any]:
        payload = self._verified(record)
        result = self._post("/v1/refresh", {
            "licenseId": payload["licenseId"],
            "deviceId": payload["deviceId"],
            "refreshToken": record.get("refreshToken", ""),
        })
        updated = {
            "license": result["license"],
            "refreshToken": result["refreshToken"],
            "lastValidatedAt": result.get("serverTime") or iso_now(),
        }
        new_payload = self._verified(updated)
        if new_payload.get("licenseId") != payload.get("licenseId") or new_payload.get("deviceId") != payload.get("deviceId"):
            raise LicenseError("服务器返回了不匹配的许可证。")
        self._save(updated)
        return {"state": "active", "license": new_payload, "lastValidatedAt": updated["lastValidatedAt"]}

    def status(self, allow_network: bool = True) -> dict[str, Any]:
        record = self._load()
        if not record:
            return {"state": "unactivated"}
        payload = self._verified(record)
        now = datetime.now(timezone.utc)
        expires = parse_time(payload["exp"])
        if expires <= now:
            return {"state": "expired", "license": payload}
        revalidate_after = parse_time(payload["revalidateAfter"])
        if now <= revalidate_after:
            return {"state": "active", "license": payload, "lastValidatedAt": record.get("lastValidatedAt")}
        transport_error = ""
        if allow_network:
            try:
                return self._refresh(record)
            except LicenseRejectedError as exc:
                return {"state": "rejected", "error": str(exc), "license": payload}
            except LicenseTransportError as exc:
                transport_error = str(exc)
        else:
            transport_error = "尚未联网复查。"
        grace_deadline = min(expires, revalidate_after + timedelta(hours=self.config.offline_grace_hours))
        if now <= grace_deadline:
            return {
                "state": "offline_grace",
                "license": payload,
                "graceUntil": grace_deadline.isoformat(),
                "error": transport_error,
                "lastValidatedAt": record.get("lastValidatedAt"),
            }
        return {"state": "revalidation_required", "license": payload, "error": transport_error}

    def deactivate(self) -> dict[str, Any]:
        record = self._load()
        if not record:
            return {"state": "unactivated"}
        payload = self._verified(record)
        result = self._post("/v1/deactivate", {
            "licenseId": payload["licenseId"],
            "deviceId": payload["deviceId"],
            "refreshToken": record.get("refreshToken", ""),
        })
        try:
            self.storage.unlink()
        except FileNotFoundError:
            pass
        log.info("deactivated: licenseId=%s deviceId=%s", payload.get("licenseId"), payload.get("deviceId"))
        return result
