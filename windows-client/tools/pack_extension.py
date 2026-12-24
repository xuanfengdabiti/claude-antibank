"""Pack the bundled Chrome extension into a CRX and print its Extension ID.

Usage (from the windows-client folder, using the build venv python):
    python tools/pack_extension.py
    python tools/pack_extension.py --update-url https://your.domain/ext/update.xml

Steps performed:
  1. Locate chrome.exe (or use --chrome).
  2. Run `chrome.exe --pack-extension=<dir> --pack-extension-key=<pem>`.
     The first run creates chrome-extension.pem next to the folder; keep it,
     it defines the extension ID and must be reused for every future build.
  3. Derive the 32-character Extension ID from the public key.
  4. Optionally write an update.xml manifest for self-hosted distribution.

The resulting Extension ID is what you put into `chromeExtensionId` in
client_config.json (or the GUI field). For self-hosted updates also set
`chromeExtensionUpdateUrl` to the update.xml URL.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization

ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "chrome-extension"
DEFAULT_PEM = ROOT / "chrome-extension.pem"


def find_chrome(explicit: str = "") -> Path:
    if explicit:
        path = Path(explicit)
        if not path.exists():
            raise SystemExit(f"chrome.exe not found: {path}")
        return path
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise SystemExit("Chrome not found. Pass --chrome <path to chrome.exe>.")


def extension_id_from_pem(pem_path: Path) -> str:
    key = serialization.load_pem_private_key(pem_path.read_bytes(), password=None)
    public_der = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    digest = hashlib.sha256(public_der).hexdigest()[:32]
    return "".join("abcdefghijklmnop"[int(ch, 16)] for ch in digest)


def read_version(manifest: Path) -> str:
    import json
    return str(json.loads(manifest.read_text(encoding="utf-8")).get("version") or "1.0.0")


def pack(chrome: Path, ext_dir: Path, pem: Path) -> Path:
    crx = ext_dir.with_suffix(".crx")
    if crx.exists():
        crx.unlink()
    args = [str(chrome), f"--pack-extension={ext_dir}"]
    if pem.exists():
        args.append(f"--pack-extension-key={pem}")
    result = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if not crx.exists():
        detail = (result.stderr or result.stdout or "").strip()
        raise SystemExit(f"Chrome did not produce {crx}. {detail}")
    if not pem.exists():
        raise SystemExit(f"Chrome did not create {pem}.")
    return crx


def main() -> int:
    parser = argparse.ArgumentParser(description="Pack chrome-extension into CRX and compute its Extension ID")
    parser.add_argument("--chrome", default="", help="Path to chrome.exe")
    parser.add_argument("--pem", type=Path, default=DEFAULT_PEM, help="Private key file (created on first run, keep it safe)")
    parser.add_argument("--update-url", default="", help="Public URL of update.xml for self-hosted installs")
    parser.add_argument("--crx-url", default="", help="Public URL of the .crx file (used with --update-url)")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "server_data" / "extension", help="Where update.xml is written")
    args = parser.parse_args()

    if not (EXT_DIR / "manifest.json").exists():
        raise SystemExit(f"Missing {EXT_DIR / 'manifest.json'}")

    chrome = find_chrome(args.chrome)
    crx = pack(chrome, EXT_DIR, args.pem)
    extension_id = extension_id_from_pem(args.pem)
    version = read_version(EXT_DIR / "manifest.json")

    print(f"CRX:          {crx}")
    print(f"Key:          {args.pem}")
    print(f"Extension ID: {extension_id}")
    print(f"Version:      {version}")

    if args.update_url:
        crx_url = args.crx_url or f"{args.update_url.rsplit('/', 1)[0]}/{crx.name}"
        args.out_dir.mkdir(parents=True, exist_ok=True)
        target = args.out_dir / "update.xml"
        target.write_text(
            "<?xml version='1.0' encoding='UTF-8'?>\n"
            "<gupdate xmlns='http://www.google.com/update2/response' protocol='2.0'>\n"
            f"  <app appid='{extension_id}'>\n"
            f"    <updatecheck codebase='{crx_url}' version='{version}' />\n"
            "  </app>\n"
            "</gupdate>\n",
            encoding="utf-8",
        )
        print(f"update.xml:   {target}")
        print(f"Update URL:   {args.update_url}")
        print("Set chromeExtensionId and chromeExtensionUpdateUrl in client_config.json accordingly.")
    else:
        print("Tip: pass --update-url https://your.domain/ext/update.xml to also generate a self-hosted update manifest.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
