from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from cec_linux.logs import get_logger
from cec_linux.util import atomic_write_text, read_text, run, sysroot, user_home, user_uid, which

log = get_logger("fonts")

# (glob relative to <sysroot>/usr/share/fonts, clone family name)
SOURCE_PATTERNS = [
    ("**/NotoSansCJK*.ttc", "CEC Sans"),
    ("**/NotoSansCJK*.otf", "CEC Sans"),
    ("**/NotoSansCJK*.ttf", "CEC Sans"),
    ("**/NotoSerifCJK*.ttc", "CEC Serif"),
    ("**/NotoSerifCJK*.otf", "CEC Serif"),
    ("**/SourceHanSans*.ttc", "CEC Sans"),
    ("**/SourceHanSans*.otf", "CEC Sans"),
    ("**/SourceHanSerif*.ttc", "CEC Serif"),
    ("**/SourceHanSerif*.otf", "CEC Serif"),
    ("**/wqy-microhei*.ttc", "CEC Hei"),
    ("**/wqy-zenhei*.ttc", "CEC Hei"),
    ("**/DroidSansFallback*.ttf", "CEC Sans"),
]

FONTCONF_NAME = "60-claude-env-client.conf"
CJK_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x20000, 0x2FA1F))
CLONE_DIR_NAMES = ("ClaudeEnvClient", "ClaudeEnvClient-user")
CLONE_DIR_NAME = "ClaudeEnvClient-user"
_DISCOVER_CACHE: dict[tuple[Any, ...], list[tuple[Path, str]]] = {}


def font_root() -> Path:
    return sysroot() / "usr" / "share" / "fonts"


def font_roots() -> list[Path]:
    """Include system fonts and per-user fonts installed by package managers."""
    roots = [font_root()]
    user_fonts = user_home() / ".local" / "share" / "fonts"
    if user_fonts != roots[0] and user_fonts.exists():
        roots.append(user_fonts)
    return roots


def _font_tools():
    try:
        from fontTools.ttLib import TTCollection, TTFont
    except ImportError as exc:
        raise RuntimeError("缺少 fontTools 依赖，请先安装：pip install fonttools（或 apt install python3-fonttools）") from exc
    return TTFont, TTCollection


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def discover_sources() -> list[tuple[Path, str]]:
    roots = font_roots()
    signature = tuple(
        (str(root), root.exists(), root.stat().st_mtime_ns if root.exists() else 0)
        for root in roots
    )
    cached = _DISCOVER_CACHE.get(signature)
    if cached is not None:
        return cached
    found: dict[Path, str] = {}
    cjk_files = _fc_list_cjk() if str(sysroot()) == "/" else set()
    for base in roots:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in (".ttf", ".ttc", ".otf"):
                continue
            if any(part in CLONE_DIR_NAMES for part in path.parts):
                continue
            resolved = path.resolve()
            if resolved in found:
                continue
            family = _pattern_family(path)
            if not family and resolved not in cjk_files and not _is_cjk_font(path):
                continue
            found[resolved] = family or _family_for_extra(path)
    result = sorted(found.items(), key=lambda item: str(item[0]))
    _DISCOVER_CACHE.clear()
    _DISCOVER_CACHE[signature] = result
    return result


def _fc_list_cjk() -> set[Path]:
    """Files fontconfig currently tags as Chinese (fast; avoids parsing every font)."""
    if not which("fc-list"):
        return set()
    try:
        result = run(["fc-list", ":lang=zh", "-f", "%{file}\\n"], timeout=20)
    except (OSError, Exception):
        return set()
    if result.returncode != 0:
        return set()
    return {Path(line.strip()).resolve() for line in (result.stdout or "").splitlines() if line.strip()}


def _pattern_family(path: Path) -> str:
    name = path.name
    for pattern, family in SOURCE_PATTERNS:
        if Path(name).match(pattern.rsplit("/", 1)[-1]):
            return family
    return ""


def _family_for_extra(path: Path) -> str:
    name = path.name.lower()
    if any(word in name for word in ("song", "sun", "ming", "serif", "kai")):
        return "CEC Serif"
    return "CEC Sans"


def _is_cjk_font(path: Path) -> bool:
    try:
        TTFont, TTCollection = _font_tools()
    except RuntimeError:
        return False
    collection = None
    try:
        if path.suffix.lower() == ".ttc":
            collection = TTCollection(str(path), lazy=True)
            fonts = collection.fonts[:1]
        else:
            fonts = [TTFont(str(path), lazy=True)]
        for font in fonts:
            cmap = font.getBestCmap() or {}
            if any(any(start <= cp <= end for start, end in CJK_RANGES) for cp in cmap):
                return True
        return False
    except Exception:
        return False
    finally:
        for font in locals().get("fonts", []):
            try:
                font.close()
            except Exception:
                pass
        if collection is not None:
            try:
                collection.close()
            except Exception:
                pass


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
    descriptions: list[dict[str, str]] = []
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
        try:
            if not collection.fonts:
                raise RuntimeError(f"克隆字体集合为空：{path}")
        finally:
            collection.close()
    else:
        font = TTFont(str(path), lazy=True)
        font.close()


def describe_clone(path: Path) -> list[dict[str, str]]:
    TTFont, TTCollection = _font_tools()
    fonts = []
    if path.suffix.lower() == ".ttc":
        collection = TTCollection(str(path), lazy=True)
        fonts.extend(collection.fonts)
    else:
        fonts.append(TTFont(str(path), lazy=True))
    descriptions: list[dict[str, str]] = []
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


def _fc_cache() -> None:
    if str(sysroot()) == "/" and which("fc-cache"):
        try:
            run(["fc-cache", "-f"], timeout=120)
        except (OSError, Exception):
            pass


class FontManager:
    def __init__(self, home: Path | None = None) -> None:
        self.home = home or user_home()
        self.font_dir = self.home / ".local" / "share" / "fonts" / CLONE_DIR_NAME

    def destination(self, source: Path) -> Path:
        base = "cec_" + source.name.lower()
        # Two copies of the same font in different directories (e.g. ~/.local/share/fonts
        # and a package-managed subdirectory) must not overwrite each other.
        same_name = [
            path for path, _family in discover_sources()
            if path.name.lower() == source.name.lower()
        ]
        if len(same_name) > 1 and source in same_name:
            # Keep the family prefix stable ("CEC_") so a re-run maps to the same
            # destination for the same source even if system fonts change.
            digest = hashlib.sha256(str(source).encode("utf-8")).hexdigest()[:8]
            base = f"CEC_{digest}_{source.name.lower()}"
        return self.font_dir / base

    def install_all(self) -> dict[str, Any]:
        sources = discover_sources()
        entries: list[dict[str, Any]] = []
        if not sources:
            return {"fonts": [], "note": "未发现可克隆的中文字体，已跳过"}
        log.info("font sources discovered: %s", [(str(source), family) for source, family in sources])
        try:
            for source, family in sources:
                destination = self.destination(source)
                created = not destination.exists()
                log.info("font clone %s -> %s (family=%s created=%s)", source, destination, family, created)
                if created:
                    descriptions = clone_font(source, destination, family)
                    try:
                        uid = user_uid()
                        if uid is not None and os.geteuid() == 0:
                            os.chown(destination, uid, -1)
                    except OSError:
                        pass
                else:
                    validate_clone(destination)
                    descriptions = describe_clone(destination)
                entries.append({
                    "source": str(source),
                    "sourceSha256": _sha256(source),
                    "destination": str(destination),
                    "destinationSha256": _sha256(destination),
                    "family": family,
                    "descriptions": descriptions,
                    "fileCreated": created,
                    "status": "installed" if created else "existing",
                })
            _fc_cache()
            return {"fonts": entries}
        except Exception:
            self.rollback({"fonts": entries})
            raise

    def matches(self) -> bool:
        sources = discover_sources()
        if not sources:
            return False
        for source, family in sources:
            destination = self.destination(source)
            if not destination.exists():
                return False
            try:
                descriptions = describe_clone(destination)
            except Exception:
                return False
            if not descriptions or any(item["family"] != family for item in descriptions):
                return False
        return True

    def rollback(self, manifest: dict[str, Any]) -> None:
        errors: list[str] = []
        for item in reversed(manifest.get("fonts") or []):
            destination = Path(str(item.get("destination") or ""))
            try:
                if item.get("fileCreated") and destination.exists():
                    if destination.parent != self.font_dir:
                        raise RuntimeError("拒绝删除字体目录之外的文件。")
                    destination.unlink()
            except OSError as exc:
                errors.append(str(exc))
        _fc_cache()
        if errors:
            raise RuntimeError("字体回滚未完全成功：" + "；".join(errors))


# ---------------------------------------------------------------- fontconfig

def fontconfig_conf_path(home: Path | None = None) -> Path:
    base = home or user_home()
    return base / ".config" / "fontconfig" / "conf.d" / FONTCONF_NAME


def build_fontconfig_conf(sources: list[tuple[Path, str]]) -> str:
    """Hide original CJK families from fontconfig and alias them to clones."""
    originals: list[tuple[str, str]] = []
    for source, family in sources:
        try:
            descriptions = describe_clone(source)
        except Exception:
            descriptions = []
        for item in descriptions:
            name = str(item.get("family") or "").strip()
            if name and (name, family) not in originals:
                originals.append((name, family))
    lines = [
        '<?xml version="1.0"?>',
        '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">',
        "<!-- managed by claude-env-client -->",
        "<fontconfig>",
        "  <selectfont>",
        "    <rejectfont>",
    ]
    for source, _family in sources:
        lines.append(f"      <glob>{source}</glob>")
    lines += [
        "    </rejectfont>",
        "  </selectfont>",
    ]
    for original, family in originals:
        lines += [
            f"  <alias>",
            f"    <family>{_xml_escape(original)}</family>",
            f"    <prefer><family>{_xml_escape(family)}</family></prefer>",
            f"  </alias>",
        ]
    lines.append("</fontconfig>")
    return "\n".join(lines) + "\n"


def _xml_escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def apply_fontconfig(home: Path | None = None) -> dict[str, Any]:
    sources = discover_sources()
    path = fontconfig_conf_path(home)
    backup = {"path": str(path), "exists": path.exists(), "text": read_text(path)}
    atomic_write_text(path, build_fontconfig_conf(sources), mode=0o644)
    try:
        if os.geteuid() == 0:
            os.chown(path, (home or user_home()).stat().st_uid, -1)
    except OSError:
        pass
    _fc_cache()
    return backup


def restore_fontconfig(backup: dict[str, Any]) -> None:
    path = Path(str(backup.get("path") or ""))
    if not path:
        return
    if backup.get("exists") and backup.get("text") is not None:
        atomic_write_text(path, str(backup["text"]), mode=0o644)
    elif path.exists():
        path.unlink()
    _fc_cache()


def fontconfig_matches(home: Path | None = None) -> bool:
    path = fontconfig_conf_path(home)
    text = read_text(path)
    if not text:
        return False
    sources = discover_sources()
    if not sources:
        return False
    for source, family in sources:
        if f"<glob>{source}</glob>" not in text:
            return False
        if f"<family>{_xml_escape(family)}</family>" not in text:
            return False
    return True
