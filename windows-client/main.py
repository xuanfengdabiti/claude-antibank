from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from client import __version__


def print_json(value) -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2)
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass
    try:
        stream.write(text + "\n")
        stream.flush()
    except UnicodeEncodeError:
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            return
        buffer.write(text.encode("utf-8", errors="replace") + b"\n")
        buffer.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ClaudeEnvClient")
    parser.add_argument("--worker-plan", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-rollback", help=argparse.SUPPRESS)
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--country", default="AUTO", choices=["AUTO", "GB", "US"])
    parser.add_argument("--us-timezone", default="")
    parser.add_argument("--activate")
    parser.add_argument("--license-status", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--allow-ipv6", action="store_true")
    parser.add_argument("--no-fonts", action="store_true")
    parser.add_argument("--no-chrome", action="store_true")
    parser.add_argument("--no-location", action="store_true")
    return parser


def run_cli(args: argparse.Namespace) -> int:
    from client.clash import preflight
    from client.config import ClientConfig
    from client.engine import Engine
    from client.fonts import FontManager, discover_sources
    from client.licensing import LicenseManager

    config = ClientConfig.load()
    engine = Engine(config)

    if args.worker_plan:
        result = engine.apply_plan(args.worker_plan.resolve())
        print_json(result)
        return 0 if result.get("status") in ("COMMITTED", "NO_CHANGES") else 1
    if args.worker_rollback:
        result = engine.rollback(args.worker_rollback)
        print_json(result)
        return 0 if result.get("status") == "ROLLED_BACK" else 1
    if args.activate:
        result = LicenseManager(config).activate(args.activate)
        print_json(result)
        return 0 if result.get("state") == "active" else 1
    if args.license_status:
        print_json(LicenseManager(config).status(allow_network=True))
        return 0
    if args.preflight:
        print_json(preflight(config))
        return 0
    if args.dry_run:
        current = preflight(config)
        plan = engine.create_plan(
            current,
            args.country,
            args.us_timezone,
            {"system": True, "location": not args.no_location, "fonts": not args.no_fonts, "chrome": not args.no_chrome, "ipv6": args.allow_ipv6},
            save=False,
        )
        print_json({"preflight": current, "plan": plan})
        return 0
    if args.self_test:
        print_json({
            "ok": True,
            "version": __version__,
            "licenseState": LicenseManager(config).status(allow_network=False).get("state"),
            "fontSources": [str(path) for path in discover_sources()],
            "fontDestination": str(FontManager().font_dir),
            "python": sys.version,
        })
        return 0
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    cli_mode = any((
        args.worker_plan,
        args.worker_rollback,
        args.activate,
        args.license_status,
        args.preflight,
        args.dry_run,
        args.self_test,
    ))
    if not cli_mode:
        from client.gui import ClientWindow
        ClientWindow().mainloop()
        return 0
    try:
        return run_cli(args)
    except Exception as exc:  # CLI / worker mode always answers with JSON
        print_json({"ok": False, "error": str(exc)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
