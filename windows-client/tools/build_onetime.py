"""Build a self-contained, self-deleting one-time Windows script.

Usage (from windows-client):
    python tools/build_onetime.py
    python tools/build_onetime.py --output dist-onetime/ClaudeEnvClient-OneTime.ps1

The generated .ps1 embeds the whole runtime payload (client + scripts + config)
as an obfuscated zip (XOR + base64), extracts it to a temp folder, runs
scripts/setup.ps1 (restore point first, fail-closed), then removes the temp
folder and deletes itself so nothing is left behind to copy.
"""
from __future__ import annotations

import argparse
import base64
import io
import zipfile
from pathlib import Path

KEY = b"CEC-ONETIME-2026-KEY!"
INCLUDE_FILES = ["main.py", "requirements.txt", "client_config.json", "license_public_key.pem"]
INCLUDE_DIRS = ["client", "scripts", "chrome-extension"]
REQUIRED = ["main.py", "license_public_key.pem", "scripts/setup.ps1"]
SKIP_SUFFIXES = {".pyc", ".pyo"}
SKIP_PARTS = {"__pycache__"}
LINE_WIDTH = 200


def collect_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for name in INCLUDE_FILES:
        path = root / name
        if path.is_file():
            files.append(path)
    for dirname in INCLUDE_DIRS:
        base = root / dirname
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix in SKIP_SUFFIXES or any(part in SKIP_PARTS for part in path.parts):
                continue
            files.append(path)
    return files


def build_payload(root: Path) -> str:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in collect_files(root):
            archive.write(path, path.relative_to(root).as_posix())
    raw = buffer.getvalue()
    obfuscated = bytes(byte ^ KEY[index % len(KEY)] for index, byte in enumerate(raw))
    encoded = base64.b64encode(obfuscated).decode("ascii")
    return "\r\n".join(encoded[i : i + LINE_WIDTH] for i in range(0, len(encoded), LINE_WIDTH))


def main() -> int:
    parser = argparse.ArgumentParser(description="Build self-deleting one-time Windows script")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--template", type=Path, default=None)
    args = parser.parse_args()

    root = args.root.resolve()
    output = args.output or (root / "dist-onetime" / "ClaudeEnvClient-OneTime.ps1")
    template = args.template or (root / "tools" / "onetime_template.ps1")

    missing = [name for name in REQUIRED if not (root / name).is_file()]
    if missing:
        raise SystemExit("缺少必需文件：" + ", ".join(missing))
    if not template.is_file():
        raise SystemExit(f"找不到模板：{template}")

    payload = build_payload(root)
    text = template.read_text(encoding="utf-8-sig")
    text = text.replace("%%PAYLOAD_KEY%%", KEY.decode("ascii")).replace("%%PAYLOAD%%", payload)
    if "%%PAYLOAD" in text:
        raise SystemExit("模板占位符未被替换。")
    normalized = text.replace("\r\n", "\n").replace("\n", "\r\n")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b"\xef\xbb\xbf" + normalized.encode("utf-8"))
    print(f"built: {output} ({output.stat().st_size} bytes; payload {len(payload)} base64 chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
