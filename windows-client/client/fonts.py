from __future__ import annotations

import ctypes
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from client.registry import capture_value, restore_values, set_value

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None


FONT_REGISTRY_PATH = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"
FONT_SOURCES = {
    "msyh.ttc": "CEC Sans",
    "msyhbd.ttc": "CEC Sans",
    "msyhl.ttc": "CEC Sans Light",
    "simsun.ttc": "CEC Serif",
    "simhei.ttf": "CEC Hei",
    "simkai.ttf": "CEC Kai",
    "simfang.ttf": "CEC Fang",
    "Deng.ttf": "CEC Deng",
    "Dengb.ttf": "CEC Deng Bold",
    "Dengl.ttf": "CEC Deng Light",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _font_tools():
    try:
        from fontTools.ttLib import TTCollection, TTFont
    except ImportError as exc:
        raise RuntimeError("缺少 fontTools 依赖，请重新运行构建脚本。") from exc
    return TTFont, TTCollection


def discover_sources() -> list[Path]:
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    font_dir = windows / "Fonts"
    return [font_dir / name for name in FONT_SOURCES if (font_dir / name).exists()]


def _safe_postscript(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9-]", "", value)[:63]


def _rename_font(font: Any, family: str, source_stem: str, index: int) -> dict[str, str]:
    names = font["name"]
    subfamily = names.getDebugName(2) or "Regular"
    full_name = family if subfamily.lower() in ("regular", "normal") else f"{family} {subfamily}"
    ps_name = _safe_postscript(f"{family}-{subfamily}-{source_stem}-{index}")
    unique_id = f"ClaudeEnvClient:{ps_name}"
    for record in list(names.names):
        if record.nameID in (1, 16):
            names.setName(family, record.nameID, record.platformID, record.platEncID, record.langID)
        elif record.nameID == 4:
            names.setName(full_name, record.nameID, record.platformID, record.platEncID, record.langID)
        elif record.nameID == 6:
            names.setName(ps_name, record.nameID, record.platformID, record.platEncID, record.langID)
        elif record.nameID == 3:
            names.setName(unique_id, record.nameID, record.platformID, record.platEncID, record.langID)
    return {"family": family, "fullName": full_name, "postScriptName": ps_name, "sfntVersion": str(font.sfntVersion)}


def clone_font(source: Path, destination: Path, family: str) -> list[dict[str, str]]:
    TTFont, TTCollection = _font_tools()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".tmp")
    descriptions = []
    try:
        if source.suffix.lower() == ".ttc":
            collection = TTCollection(str(source), lazy=False)
            try:
                for index, font in enumerate(collection.fonts):
                    descriptions.append(_rename_font(font, family, source.stem, index))
                collection.save(str(temporary))
            finally:
                collection.close()
        else:
            font = TTFont(str(source), lazy=False)
            try:
                descriptions.append(_rename_font(font, family, source.stem, 0))
                font.save(str(temporary))
            finally:
                font.close()
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    validate_clone(destination)
    return descriptions


def validate_clone(path: Path) -> None:
    TTFont, TTCollection = _font_tools()
    if path.suffix.lower() == ".ttc":
        collection = TTCollection(str(path), lazy=True)
        if not collection.fonts:
            raise RuntimeError(f"克隆字体集合为空：{path}")
        collection.close()
    else:
        font = TTFont(str(path), lazy=True)
        font.close()


def _broadcast_font_change() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001D, 0, 0, 0, 1000, None)
    except OSError:
        pass


def describe_clone(path: Path) -> list[dict[str, str]]:
    TTFont, TTCollection = _font_tools()
    fonts = []
    if path.suffix.lower() == ".ttc":
        collection = TTCollection(str(path), lazy=True)
        fonts.extend(collection.fonts)
    else:
        fonts.append(TTFont(str(path), lazy=True))
    descriptions = []
    try:
        for font in fonts:
            names = font["name"]
            descriptions.append({
                "family": names.getDebugName(16) or names.getDebugName(1) or "CEC Font",
                "fullName": names.getDebugName(4) or names.getDebugName(1) or "CEC Font",
                "postScriptName": names.getDebugName(6) or "CECFont",
                "sfntVersion": str(font.sfntVersion),
            })
    finally:
        for font in fonts:
            font.close()
    return descriptions


class FontManager:
    def __init__(self) -> None:
        if os.name != "nt":
            raise RuntimeError("字体安装仅支持 Windows。")
        local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        self.font_dir = local / "Microsoft" / "Windows" / "Fonts" / "ClaudeEnvClient"

    def registry_name(self, source: Path, descriptions: list[dict[str, str]]) -> str:
        names = []
        for item in descriptions:
            full = item["fullName"]
            if full not in names:
                names.append(full)
        kind = "(OpenType)" if descriptions and descriptions[0].get("sfntVersion") == "OTTO" else "(TrueType)"
        return " & ".join(names) + " " + kind

    def install_all(self) -> dict[str, Any]:
        entries: list[dict[str, Any]] = []
        backups: list[dict[str, Any]] = []
        try:
            for source in discover_sources():
                destination = self.font_dir / ("cec_" + source.name.lower())
                family = FONT_SOURCES[source.name]
                file_created = not destination.exists()
                if file_created:
                    descriptions = clone_font(source, destination, family)
                else:
                    validate_clone(destination)
                    descriptions = describe_clone(destination)
                value_name = self.registry_name(source, descriptions)
                entry = {
                    "source": str(source),
                    "sourceSha256": _sha256(source),
                    "destination": str(destination),
                    "destinationSha256": _sha256(destination),
                    "family": family,
                    "registryName": value_name,
                    "fileCreated": file_created,
                    "registryAdded": False,
                    "resourceAdded": False,
                    "status": "existing",
                }
                entries.append(entry)
                current = capture_value("HKCU", FONT_REGISTRY_PATH, value_name)
                registry_added = not current.get("exists") or current.get("data") != str(destination)
                entry["registryAdded"] = registry_added
                if registry_added:
                    backups.append(current)
                    set_value("HKCU", FONT_REGISTRY_PATH, value_name, str(destination), winreg.REG_SZ)
                if registry_added or file_created:
                    flags = 0x10  # FR_PRIVATE
                    added = ctypes.windll.gdi32.AddFontResourceExW(str(destination), flags, 0)
                    if not added:
                        raise RuntimeError(f"Windows 未能加载克隆字体：{destination}")
                    entry["resourceAdded"] = True
                    _broadcast_font_change()
                entry["status"] = "installed" if (file_created or registry_added) else "existing"
            return {"fonts": entries, "registryBackups": backups}
        except Exception:
            self.rollback({"fonts": entries, "registryBackups": backups})
            raise

    def matches(self) -> bool:
        for source in discover_sources():
            destination = self.font_dir / ("cec_" + source.name.lower())
            if not destination.exists():
                return False
            try:
                descriptions = describe_clone(destination)
                value_name = self.registry_name(source, descriptions)
                current = capture_value("HKCU", FONT_REGISTRY_PATH, value_name)
                if not current.get("exists") or current.get("data") != str(destination):
                    return False
            except Exception:
                return False
        return True

    def rollback(self, manifest: dict[str, Any]) -> None:
        errors = []
        for item in reversed(manifest.get("fonts") or []):
            destination = Path(item["destination"])
            try:
                if item.get("resourceAdded"):
                    ctypes.windll.gdi32.RemoveFontResourceExW(str(destination), 0x10, 0)
            except OSError as exc:
                errors.append(str(exc))
            try:
                if item.get("fileCreated") and destination.exists():
                    if destination.parent != self.font_dir:
                        raise RuntimeError("拒绝删除字体目录之外的文件。")
                    destination.unlink()
            except OSError as exc:
                errors.append(str(exc))
        try:
            restore_values(manifest.get("registryBackups") or [])
        except Exception as exc:
            errors.append(str(exc))
        _broadcast_font_change()
        if errors:
            raise RuntimeError("字体回滚未完全成功：" + "；".join(errors))
