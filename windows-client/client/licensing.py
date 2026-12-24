from __future__ import annotations

import ctypes
import json
import os
import platform
import urllib.error
import urllib.request
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from client.config import ClientConfig, local_root
from client.util import atomic_write_json, iso_now, parse_time, read_json
from server.license_core import load_public, verify_payload


class LicenseError(RuntimeError):
    pass


class LicenseTransportError(LicenseError):
    pass


class LicenseRejectedError(LicenseError):
    pass


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _make_blob(data: bytes) -> tuple[DATA_BLOB, Any]:
    buffer = ctypes.create_string_buffer(data, len(data))
    blob = DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_byte)))
    return blob, buffer


def _dpapi_protect(data: bytes) -> bytes:
    if os.name != "nt":
        raise LicenseError("许可证安全存储要求 Windows DPAPI。")
    source, source_buffer = _make_blob(data)
    entropy, entropy_buffer = _make_blob(b"ClaudeEnvClient.License.v1")
    output = DATA_BLOB()
    protect = ctypes.windll.crypt32.CryptProtectData
    protect.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_wchar_p, ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(DATA_BLOB)]
    protect.restype = ctypes.c_int
    if not protect(ctypes.byref(source), "ClaudeEnvClient", ctypes.byref(entropy), None, None, 1, ctypes.byref(output)):
        raise LicenseError(f"DPAPI 加密失败：{ctypes.GetLastError()}")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(output.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        raise LicenseError("许可证安全存储要求 Windows DPAPI。")
    source, source_buffer = _make_blob(data)
    entropy, entropy_buffer = _make_blob(b"ClaudeEnvClient.License.v1")
    output = DATA_BLOB()
    unprotect = ctypes.windll.crypt32.CryptUnprotectData
    unprotect.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(DATA_BLOB)]
    unprotect.restype = ctypes.c_int
    if not unprotect(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(output)):
        raise LicenseError(f"DPAPI 解密失败：{ctypes.GetLastError()}")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(output.pbData)


class LicenseManager:
    def __init__(self, config: ClientConfig | None = None):
        self.config = config or ClientConfig.load()
        self.root = local_root()
        self.storage = self.root / "license.bin"
        self.installation_path = self.root / "installation.json"

    def installation_id(self) -> str:
        data = read_json(self.installation_path, {})
        installation_id = str(data.get("installationId") or "")
        if not installation_id:
            installation_id = uuid.uuid4().hex
            atomic_write_json(self.installation_path, {"installationId": installation_id, "createdAt": iso_now()})
        return installation_id

    def _save(self, record: dict[str, Any]) -> None:
        encrypted = _dpapi_protect(json.dumps(record, ensure_ascii=False).encode("utf-8"))
        temporary = self.storage.with_suffix(".tmp")
        temporary.write_bytes(encrypted)
        os.replace(temporary, self.storage)

    def _load(self) -> dict[str, Any]:
        if not self.storage.exists():
            return {}
        try:
            record = json.loads(_dpapi_unprotect(self.storage.read_bytes()).decode("utf-8"))
            return record if isinstance(record, dict) else {}
        except (OSError, ValueError, json.JSONDecodeError, LicenseError) as exc:
            raise LicenseError("本地许可证无法读取，请重新激活。") from exc

    def _post(self, path: str, request_data: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(request_data, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.config.license_server + path,
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "ClaudeEnvClient/0.1"},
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
            raise LicenseRejectedError(str(detail)) from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise LicenseTransportError("无法连接授权服务器：" + str(exc)) from exc
        except json.JSONDecodeError as exc:
            raise LicenseTransportError("授权服务器返回了无效 JSON。") from exc
        if not result.get("ok"):
            raise LicenseRejectedError(str(result.get("error") or "授权请求失败。"))
        return result

    def _verified(self, record: dict[str, Any]) -> dict[str, Any]:
        public_path = self.config.public_key_path()
        if not public_path.exists():
            raise LicenseError(f"缺少许可证公钥：{public_path}")
        try:
            payload = verify_payload(str(record.get("license") or ""), load_public(public_path))
        except Exception as exc:
            raise LicenseError("许可证签名无效。") from exc
        if payload.get("installationId") != self.installation_id():
            raise LicenseError("许可证不属于当前安装实例。")
        return payload

    def activate(self, activation_code: str) -> dict[str, Any]:
        code = activation_code.strip()
        if not code:
            raise ValueError("请输入激活码。")
        result = self._post("/v1/activate", {
            "activationCode": code,
            "installationId": self.installation_id(),
            "deviceName": platform.node(),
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
        return {"state": "active", "license": payload, "lastValidatedAt": record["lastValidatedAt"]}

    def _refresh(self, record: dict[str, Any]) -> dict[str, Any]:
        payload = self._verified(record)
        result = self._post("/v1/refresh", {
            "licenseId": payload["licenseId"],
            "deviceId": payload["deviceId"],
            "refreshToken": record.get("refreshToken", ""),
        })
        updated = {"license": result["license"], "refreshToken": result["refreshToken"], "lastValidatedAt": result.get("serverTime") or iso_now()}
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
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        expires = parse_time(payload["exp"])
        if expires <= now:
            return {"state": "expired", "license": payload}
        revalidate_after = parse_time(payload["revalidateAfter"])
        if now <= revalidate_after:
            return {"state": "active", "license": payload, "lastValidatedAt": record.get("lastValidatedAt")}
        if allow_network:
            try:
                return self._refresh(record)
            except LicenseRejectedError as exc:
                return {"state": "rejected", "error": str(exc), "license": payload}
            except LicenseTransportError as exc:
                transport_error = str(exc)
            else:
                transport_error = ""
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
        return result
