from __future__ import annotations

import base64
from typing import Any

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows development only
    winreg = None


ROOTS = {}
if winreg:
    ROOTS = {
        "HKLM": winreg.HKEY_LOCAL_MACHINE,
        "HKCU": winreg.HKEY_CURRENT_USER,
    }


def _encode_data(data: Any, value_type: int) -> Any:
    if isinstance(data, bytes):
        return {"encoding": "base64", "value": base64.b64encode(data).decode("ascii")}
    return data


def _decode_data(data: Any) -> Any:
    if isinstance(data, dict) and data.get("encoding") == "base64":
        return base64.b64decode(data["value"])
    return data


def capture_value(root_name: str, path: str, name: str) -> dict[str, Any]:
    if not winreg:
        raise RuntimeError("注册表功能仅支持 Windows。")
    result: dict[str, Any] = {"root": root_name, "path": path, "name": name, "exists": False}
    access = winreg.KEY_READ
    try:
        with winreg.OpenKey(ROOTS[root_name], path, 0, access) as key:
            data, value_type = winreg.QueryValueEx(key, name)
            result.update({"exists": True, "type": value_type, "data": _encode_data(data, value_type)})
    except FileNotFoundError:
        pass
    return result


def capture_values(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [capture_value(str(item["root"]), str(item["path"]), str(item["name"])) for item in specs]


def set_value(root_name: str, path: str, name: str, data: Any, value_type: int) -> None:
    if not winreg:
        raise RuntimeError("注册表功能仅支持 Windows。")
    with winreg.CreateKeyEx(ROOTS[root_name], path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, name, 0, value_type, _decode_data(data))


def apply_values(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    backups = capture_values(specs)
    for item in specs:
        set_value(item["root"], item["path"], item["name"], item["data"], int(item["type"]))
    return backups


def restore_values(backups: list[dict[str, Any]]) -> None:
    if not winreg:
        raise RuntimeError("注册表功能仅支持 Windows。")
    for item in reversed(backups):
        root = ROOTS[item["root"]]
        if item.get("exists"):
            set_value(item["root"], item["path"], item["name"], item.get("data"), int(item["type"]))
        else:
            try:
                with winreg.OpenKey(root, item["path"], 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, item["name"])
            except FileNotFoundError:
                pass
