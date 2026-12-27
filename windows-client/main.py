from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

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


def print_human(text: str) -> None:
    """Print a human-readable summary to stderr (stdout stays pure JSON)."""
    stream = sys.stderr
    if stream is None:
        return
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError, OSError):
        pass
    try:
        stream.write(text + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


STATUS_LABELS = {
    "COMMITTED": "已提交",
    "NO_CHANGES": "无需修改",
    "ROLLED_BACK": "已按快照回滚",
    "ROLLBACK_FAILED": "回滚失败",
    "APPLYING": "应用中",
    "PLANNED": "仅计划",
}

ITEM_RESULT_LABELS = {
    "success": "成功",
    "failed": "失败",
    "rolled_back": "已回滚",
    "not_run": "未执行",
    "unchanged": "无需修改",
}


def build_apply_summary(plan: dict[str, Any] | None, state: dict[str, Any]) -> dict[str, Any]:
    """Per-item outcome of an apply (or plan) for human-readable reporting."""
    plan = plan or {}
    status = str(state.get("status") or "")
    errors = [str(item) for item in (state.get("errors") or [])]
    completed_ops = {
        str(entry.get("operation"))
        for entry in (state.get("completed") or [])
        if isinstance(entry, dict)
    }
    items: list[dict[str, Any]] = []
    failed_marked = False
    for raw in plan.get("items") or []:
        operation = str(raw.get("operation") or "")
        title = str(raw.get("title") or operation)
        changed = bool(raw.get("changed"))
        detail = ""
        if not changed or status in ("NO_CHANGES", "PLANNED"):
            result = "unchanged"
            detail = "已是目标状态"
        elif status == "COMMITTED":
            if operation in completed_ops:
                result = "success"
            else:
                result = "failed"
                detail = errors[0] if errors else "未记录完成"
        elif status in ("ROLLED_BACK", "ROLLBACK_FAILED"):
            if operation in completed_ops:
                result = "rolled_back"
                detail = "已应用，随后按快照回滚"
            elif not failed_marked:
                result = "failed"
                detail = errors[0] if errors else ""
                failed_marked = True
            else:
                result = "not_run"
        else:
            result = "not_run"
        items.append({
            "operation": operation,
            "title": title,
            "changed": changed,
            "result": result,
            "detail": detail,
        })
    ok = status in ("COMMITTED", "NO_CHANGES", "PLANNED")
    return {
        "ok": ok,
        "status": status,
        "statusLabel": STATUS_LABELS.get(status, status or "未知"),
        "transactionId": str(state.get("transactionId") or plan.get("transactionId") or ""),
        "errors": errors,
        "warnings": [str(item) for item in (plan.get("warnings") or [])],
        "items": items,
    }


def format_apply_summary(summary: dict[str, Any], restore: dict[str, Any] | None = None) -> str:
    lines: list[str] = ["---------- 应用结果 ----------"]
    restore = restore or {}
    if restore.get("created"):
        seq = restore.get("sequenceNumber")
        lines.append("系统还原点：已创建" + (f"（序号 {seq}）" if seq else ""))
    elif restore.get("skipped"):
        lines.append("系统还原点：已跳过")
    for item in summary.get("items") or []:
        label = ITEM_RESULT_LABELS.get(str(item.get("result")), str(item.get("result")))
        detail = f"（{item['detail']}）" if item.get("detail") else ""
        lines.append(f"  [{label}] {item.get('title')}{detail}")
    for warning in summary.get("warnings") or []:
        lines.append(f"  [提示] {warning}")
    for error in summary.get("errors") or []:
        lines.append(f"  [错误] {error}")
    lines.append(f"总体：{summary.get('statusLabel')}（事务 {summary.get('transactionId') or '-'}）")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ClaudeEnvClient")
    parser.add_argument("--worker-plan", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--worker-rollback", help=argparse.SUPPRESS)
    parser.add_argument("--worker-restore-point", help=argparse.SUPPRESS)
    parser.add_argument("--restore-point-done", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--preflight", action="store_true", help="只读预检")
    parser.add_argument("--dry-run", action="store_true", help="预检 + 生成变更计划（不落盘、不修改）")
    parser.add_argument("--apply", action="store_true", help="还原点 → 预检 → 计划 → 提权应用（免授权，除非配置要求）")
    parser.add_argument("--skip-restore-point", action="store_true", help="跳过第一步的系统还原点（不推荐）")
    parser.add_argument("--rollback", nargs="?", const="latest", default=None, metavar="TRANSACTION",
                        help="回滚最近一次事务（或指定事务编号），自动提权")
    parser.add_argument("--status", action="store_true", help="查看当前状态（授权/最近事务/环境预检）")
    parser.add_argument("--country", default="AUTO", choices=["AUTO", "GB", "US"])
    parser.add_argument("--us-timezone", default="")
    parser.add_argument("--activate")
    parser.add_argument("--license-status", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--allow-ipv6", action="store_true")
    parser.add_argument("--no-dns", action="store_true", help="不对齐 Clash DNS 防泄漏配置（不推荐）")
    parser.add_argument("--dns-check", action="store_true", help="检查 Clash DNS 防泄漏对齐状态与实际解析")
    parser.add_argument("--no-fonts", action="store_true")
    parser.add_argument("--no-chrome", action="store_true")
    parser.add_argument("--no-location", action="store_true")
    return parser


def _options(args: argparse.Namespace) -> dict[str, bool]:
    return {
        "system": True,
        "location": not args.no_location,
        "fonts": not args.no_fonts,
        "chrome": not args.no_chrome,
        "ipv6": args.allow_ipv6,
        "dns": not args.no_dns,
    }


def _ensure_restore_point(args: argparse.Namespace, engine) -> dict[str, Any]:
    """First step before any change: create a Windows System Restore point."""
    from client.elevation import run_elevated
    from client.system_settings import create_restore_point
    from client.util import atomic_write_json, is_admin, read_json

    if os.environ.get("CLAUDE_ENV_RESTORE_POINT_DONE") == "1":
        return {"created": True, "reused": True}
    if getattr(args, "skip_restore_point", False):
        return {"created": False, "skipped": True}
    tag = "pre-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        if is_admin():
            data = create_restore_point(tag)
            atomic_write_json(engine.root / "restore-point.json", data)
            return data
        exit_code = run_elevated(["--worker-restore-point", tag])
        data = read_json(engine.root / "restore-point.json", {}) or {}
        data["workerExitCode"] = exit_code
        if exit_code != 0:
            data["created"] = False
            data.setdefault("error", f"提权创建还原点失败（exit={exit_code}）")
        return data
    except Exception as exc:  # noqa: BLE001
        return {"created": False, "error": str(exc)}


def _cmd_apply(args: argparse.Namespace, config, engine) -> int:
    from client.clash import preflight
    from client.elevation import run_elevated
    from client.util import is_admin, read_json

    restore = _ensure_restore_point(args, engine)
    if not restore.get("created") and not restore.get("skipped"):
        print_json({
            "ok": False,
            "stage": "restore-point",
            "restorePoint": restore,
            "hint": "系统还原点创建失败，未做任何修改。修复系统保护后重试；确需跳过可加 --skip-restore-point（不推荐）。",
        })
        return 1
    if restore.get("created"):
        os.environ["CLAUDE_ENV_RESTORE_POINT_DONE"] = "1"
    elif restore.get("skipped"):
        os.environ["CLAUDE_ENV_SKIP_RESTORE_POINT"] = "1"

    current = preflight(config)
    if not current.get("ok") or not current.get("clash"):
        print_json({"ok": False, "stage": "preflight", "preflight": current})
        return 1
    plan = engine.create_plan(current, args.country, args.us_timezone, _options(args), save=True)
    if plan.get("status") == "NO_CHANGES" or not plan.get("planPath"):
        summary = build_apply_summary(plan, {"status": "NO_CHANGES", "transactionId": plan.get("transactionId", "")})
        print_json({"ok": True, "stage": "plan", "restorePoint": restore, "plan": plan,
                    "state": {"status": "NO_CHANGES"}, "summary": summary})
        return 0
    plan_path = Path(plan["planPath"])
    if is_admin():
        state = engine.apply_plan(plan_path)
    else:
        worker_args = ["--worker-plan", str(plan_path)]
        if restore.get("created"):
            worker_args.append("--restore-point-done")
        elif restore.get("skipped"):
            worker_args.append("--skip-restore-point")
        exit_code = run_elevated(worker_args)
        state = read_json(plan_path.parent / "state.json", {}) or {}
        state["workerExitCode"] = exit_code
    ok = state.get("status") in ("COMMITTED", "NO_CHANGES")
    summary = build_apply_summary(plan, state)
    print_json({"ok": ok, "stage": "apply", "restorePoint": restore, "plan": plan,
                "state": state, "summary": summary})
    if sys.stdout is not None and getattr(sys.stdout, "isatty", lambda: False)():
        print_human(format_apply_summary(summary, restore))
    return 0 if ok else 1


def _cmd_rollback(args: argparse.Namespace, config, engine) -> int:
    from client.elevation import run_elevated
    from client.util import is_admin, read_json

    transaction_id = str(args.rollback or "latest")
    if transaction_id in ("", "latest"):
        transaction_id = engine.latest_transaction()
    if is_admin():
        state = engine.rollback(transaction_id)
    else:
        exit_code = run_elevated(["--worker-rollback", transaction_id])
        state = read_json(engine.transactions / transaction_id / "state.json", {}) or {}
        state["workerExitCode"] = exit_code
    ok = state.get("status") == "ROLLED_BACK"
    print_json({"ok": ok, "state": state})
    return 0 if ok else 1


def _cmd_status(config, engine) -> int:
    from client import __version__
    from client.clash import preflight
    from client.clash_dns import dns_status
    from client.licensing import LicenseManager
    from client.util import is_admin, read_json

    latest = read_json(engine.root / "latest.json", {}) or {}
    transaction_id = str(latest.get("transactionId") or "")
    state = read_json(engine.transactions / transaction_id / "state.json", {}) if transaction_id else {}
    if config.require_license:
        license_status: dict[str, Any] = LicenseManager(config).status(allow_network=False)
    else:
        license_status = {"state": "not_required"}
    current = preflight(config)
    print_json({
        "ok": True,
        "version": __version__,
        "admin": is_admin(),
        "requireLicense": config.require_license,
        "license": license_status,
        "latestTransaction": transaction_id,
        "latestState": state.get("status"),
        "lastRestorePoint": read_json(engine.root / "restore-point.json", None),
        "dns": dns_status(config, include_live=True),
        "stateDir": str(engine.root),
        "preflight": {
            "ok": current.get("ok"),
            "error": current.get("error"),
            "clash": current.get("clash"),
            "extensionConfigured": current.get("extensionConfigured"),
        },
    })
    return 0


def run_cli(args: argparse.Namespace) -> int:
    from client.clash import preflight
    from client.config import ClientConfig
    from client.engine import Engine
    from client.fonts import FontManager, discover_sources
    from client.licensing import LicenseManager

    config = ClientConfig.load()
    engine = Engine(config)

    if args.worker_plan:
        if args.restore_point_done:
            os.environ["CLAUDE_ENV_RESTORE_POINT_DONE"] = "1"
        elif args.skip_restore_point:
            os.environ["CLAUDE_ENV_SKIP_RESTORE_POINT"] = "1"
        result = engine.apply_plan(args.worker_plan.resolve())
        print_json(result)
        return 0 if result.get("status") in ("COMMITTED", "NO_CHANGES") else 1
    if args.worker_rollback:
        result = engine.rollback(args.worker_rollback)
        print_json(result)
        return 0 if result.get("status") == "ROLLED_BACK" else 1
    if args.worker_restore_point:
        from client.system_settings import create_restore_point
        from client.util import atomic_write_json

        try:
            result = create_restore_point(args.worker_restore_point)
        except Exception as exc:  # noqa: BLE001
            result = {"created": False, "error": str(exc)}
            atomic_write_json(engine.root / "restore-point.json", result)
            print_json(result)
            return 1
        atomic_write_json(engine.root / "restore-point.json", result)
        print_json(result)
        return 0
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
    if args.dns_check:
        from client.clash_dns import dns_status

        status = dns_status(config, include_live=True)
        print_json(status)
        return 0 if status.get("ok") and status.get("aligned") else 1
    if args.dry_run:
        current = preflight(config)
        plan = engine.create_plan(current, args.country, args.us_timezone, _options(args), save=False)
        print_json({"preflight": current, "plan": plan})
        return 0
    if args.apply:
        return _cmd_apply(args, config, engine)
    if args.rollback is not None:
        return _cmd_rollback(args, config, engine)
    if args.status:
        return _cmd_status(config, engine)
    if args.self_test:
        from client.util import is_admin

        print_json({
            "ok": True,
            "version": __version__,
            "admin": is_admin(),
            "requireLicense": config.require_license,
            "licenseState": (
                LicenseManager(config).status(allow_network=False).get("state")
                if config.require_license else "not_required"
            ),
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
        args.worker_restore_point,
        args.activate,
        args.license_status,
        args.preflight,
        args.dns_check,
        args.dry_run,
        args.apply,
        args.rollback is not None,
        args.status,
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
