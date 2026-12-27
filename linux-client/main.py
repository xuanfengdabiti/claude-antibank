#!/usr/bin/env python3
"""Claude Environment Client — Linux CLI (preflight / plan / apply / rollback / license)."""
from __future__ import annotations

import argparse
import json
import subprocess
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from cec_linux import __version__  # noqa: E402
from cec_linux import diagnose as diagnose_mod  # noqa: E402
from cec_linux import logs as logs_mod  # noqa: E402
from cec_linux.config import ClientConfig, config_root, state_root  # noqa: E402
from cec_linux.engine import Engine  # noqa: E402
from cec_linux.regions import get_region, us_timezone_choices  # noqa: E402
from cec_linux.util import is_root, user_home, user_uid, which  # noqa: E402

logger = logs_mod.get_logger("cli")

LICENSE_LABELS = {
    "unactivated": "未激活",
    "active": "已激活",
    "offline_grace": "离线宽限",
    "expired": "已过期",
    "rejected": "授权被拒绝",
    "revalidation_required": "需联网复查",
}

_RAW_ARGV: list[str] = []


def configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def emit(data: Any, as_json: bool, text: str) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(text)


# --------------------------------------------------------------------- root

def ensure_root(argv: list[str]) -> None:
    if is_root():
        return
    if os.environ.get("CLAUDE_ENV_NO_SUDO") == "1":
        raise RuntimeError("该操作需要 root 权限，请使用 sudo 运行。")
    sudo = which("sudo")
    pkexec = which("pkexec")
    use_pkexec = False
    if sudo:
        try:
            check = subprocess.run([sudo, "-n", "true"], capture_output=True, timeout=3, check=False)
            use_pkexec = check.returncode != 0
        except (OSError, subprocess.SubprocessError):
            use_pkexec = True
    elif pkexec:
        use_pkexec = True
    if use_pkexec:
        if not pkexec:
            raise RuntimeError("该操作需要 root 权限，但未找到 sudo/pkexec，请以 root 身份运行。")
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise RuntimeError("该操作需要 root 权限。sudo 无法免密时请在图形桌面中运行，或直接用 sudo 运行。")
    elif not sudo:
        raise RuntimeError("该操作需要 root 权限，但未找到 sudo/pkexec，请以 root 身份运行。")
    env_args = [
        f"CLAUDE_ENV_HOME={state_root()}",
        f"CLAUDE_ENV_USER_HOME={user_home()}",
        f"CLAUDE_ENV_CONFIG_HOME={config_root()}",
    ]
    uid = user_uid()
    if uid is not None:
        env_args.append(f"CLAUDE_ENV_OWNER_UID={uid}")
    passthrough = (
        "CLAUDE_ENV_SYSROOT",
        "CLAUDE_ENV_LICENSE_SERVER",
        "CLAUDE_ENV_CLASH_CONTROLLER",
        "CLAUDE_ENV_CLASH_SECRET",
        "CLAUDE_ENV_PROXY_PORT",
        "CLAUDE_ENV_CLASH_GROUP",
        "CLAUDE_ENV_EXTENSION_ID",
        "CLAUDE_ENV_REQUIRE_LICENSE",
        "CLAUDE_ENV_SKIP_LICENSE",
    )
    for key in passthrough:
        if os.environ.get(key):
            env_args.append(f"{key}={os.environ[key]}")
    script = str(Path(__file__).resolve())
    if use_pkexec:
        cmd = [pkexec, "env", *env_args, sys.executable, script, *argv]
        os.execvp(pkexec, cmd)
    cmd = [sudo, "-E", "env", *env_args, sys.executable, script, *argv]
    os.execvp(sudo, cmd)


# ------------------------------------------------------------------ helpers

def options_from_args(args: argparse.Namespace) -> dict[str, bool]:
    full = bool(getattr(args, "full", False))
    return {
        "system": not getattr(args, "no_system", False),
        "clash": not getattr(args, "no_clash", False),
        "ipv6": full or bool(getattr(args, "ipv6", False)),
        "proxyenv": full or bool(getattr(args, "proxy_env", False)),
        "fonts": not getattr(args, "no_fonts", False),
        "fontconfig": full or bool(getattr(args, "hide_fonts", False)),
        "chrome": not getattr(args, "no_chrome", False),
        "firefox": not getattr(args, "no_firefox", False),
    }


def mask_argv(argv: list[str]) -> str:
    """Hide the activation code when logging the command line."""
    masked: list[str] = []
    hide_next = False
    for token in argv:
        if hide_next:
            masked.append("***")
            hide_next = False
            continue
        masked.append(token)
        if token == "activate":
            hide_next = True
    return " ".join(masked)


def format_preflight(result: dict[str, Any]) -> str:
    lines = []
    for item in result.get("checks", []):
        tag = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}.get(item.get("status", ""), "INFO")
        lines.append(f"[{tag}] {item.get('name')}: {item.get('message')}")
    clash = result.get("clash")
    if clash:
        lines.append(
            f"出口: {clash.get('country')}  IP: {clash.get('exitIp')}  节点: {clash.get('currentNode')}"
            f"  链路校验: {'是' if clash.get('chainVerified') else '否'}"
        )
    lines.append("预检结果: " + ("通过" if result.get("ok") else "未通过"))
    return "\n".join(lines)


def format_plan(plan: dict[str, Any]) -> str:
    profile = plan.get("profile") or {}
    lines = [
        f"事务: {plan.get('transactionId')}",
        f"目标: {profile.get('country')} | 时区 {profile.get('timezone')} | 语言 {profile.get('locale')} ({profile.get('linux_locale')})",
        f"状态: {plan.get('status')}  有变更: {'是' if plan.get('changed') else '否'}",
    ]
    for warning in plan.get("warnings") or []:
        lines.append(f"[WARN] {warning}")
    for item in plan.get("items") or []:
        mark = "需要修改" if item.get("changed") else "已符合"
        lines.append(f"  - [{mark}] {item.get('operation')}: {item.get('description')}")
    if plan.get("planPath"):
        lines.append(f"计划文件: {plan.get('planPath')}")
    return "\n".join(lines)


def format_state(state: dict[str, Any], title: str) -> str:
    lines = [f"{title}: {state.get('status')}  事务 {state.get('transactionId')}"]
    for key in ("finishedAt", "rollbackFinishedAt", "licenseState"):
        if state.get(key):
            lines.append(f"  {key}: {state[key]}")
    for error in state.get("errors") or []:
        lines.append(f"  [ERROR] {error}")
    if state.get("status") == "COMMITTED":
        if state.get("needsLogoffOrRestart"):
            lines.append("  提示: 系统语言/时区/字体改动需要重新登录桌面（或重启）后对图形会话完全生效。")
        if state.get("needsBrowserRestart"):
            lines.append("  提示: 浏览器策略与 Firefox user.js 需重启浏览器后生效。")
    return "\n".join(lines)


def format_license(result: dict[str, Any]) -> str:
    state = str(result.get("state") or "unknown")
    label = LICENSE_LABELS.get(state, state)
    lines = [f"授权状态: {label}"]
    license_info = result.get("license") or {}
    if license_info:
        lines.append(f"  客户: {license_info.get('customerId')}")
        lines.append(f"  到期: {license_info.get('exp')}")
        lines.append(f"  功能: {', '.join(license_info.get('features') or [])}")
    if result.get("graceUntil"):
        lines.append(f"  离线宽限至: {result['graceUntil']}")
    if result.get("error"):
        lines.append(f"  说明: {result['error']}")
    return "\n".join(lines)


def format_status(status: dict[str, Any]) -> str:
    def yn(value: Any) -> str:
        if value is None:
            return "不适用（未发现字体源）"
        return "是" if value else "否"

    lines = [
        f"平台: {status['os']['platform']}",
        f"时区: {status.get('timezone') or '(未知)'}",
        f"系统语言: {status.get('locale') or '(未知)'}",
        f"IPv6 已禁用: {yn(status.get('ipv6Disabled'))}",
        f"字体克隆已安装: {yn(status.get('fontsInstalled'))}",
        f"fontconfig 隐藏原名: {yn(status.get('fontconfigHidden'))}",
        f"浏览器策略目录: {', '.join(status.get('browsers') or []) or '(无)'}",
        f"Firefox 配置: {len(status.get('firefoxProfiles') or [])} 个",
        f"状态目录: {status.get('stateRoot')}",
        f"用户目录: {status.get('userHome')}",
        f"Clash 分组: {status['config']['group']}  端口: {status['config']['proxyPort']}",
        f"授权服务器: {status['config']['licenseServer']}",
        f"强制授权: {'是' if status['config']['requireLicense'] else '否'}",
    ]
    return "\n".join(lines)


# ----------------------------------------------------------------- commands

def cmd_preflight(args: argparse.Namespace) -> int:
    config = ClientConfig.load()
    result = Engine(config).preflight()
    emit(result, args.json, format_preflight(result))
    return 0 if result.get("ok") else 2


def cmd_plan(args: argparse.Namespace) -> int:
    config = ClientConfig.load()
    engine = Engine(config)
    preflight = engine.preflight()
    if not preflight.get("ok"):
        emit(preflight, args.json, format_preflight(preflight))
        return 2
    plan = engine.create_plan(
        preflight,
        country=args.country,
        timezone=args.timezone,
        options=options_from_args(args),
        save=False,
    )
    emit(plan, args.json, format_plan(plan))
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    ensure_root(_RAW_ARGV)
    config = ClientConfig.load()
    engine = Engine(config)
    preflight = engine.preflight()
    if not preflight.get("ok"):
        emit(preflight, args.json, format_preflight(preflight))
        return 2
    plan = engine.create_plan(
        preflight,
        country=args.country,
        timezone=args.timezone,
        options=options_from_args(args),
        save=True,
    )
    if not plan.get("changed"):
        text = format_plan(plan)
        emit({"plan": plan, "state": {"status": "NO_CHANGES"}}, args.json, text)
        return 0
    state = engine.apply_plan(Path(plan["planPath"]))
    text = format_plan(plan) + "\n\n" + format_state(state, "应用结果")
    emit({"plan": plan, "state": state}, args.json, text)
    return 0 if state.get("status") in ("COMMITTED", "NO_CHANGES") else 1


def cmd_rollback(args: argparse.Namespace) -> int:
    engine = Engine(ClientConfig.load())
    if args.list:
        rows = engine.list_transactions()
        text = "\n".join(
            f"{row['transactionId']}  {row['status']:<14} {row['country']:<3} {row['createdAt']}" for row in rows
        ) or "没有事务记录。"
        emit(rows, args.json, text)
        return 0
    ensure_root(_RAW_ARGV)
    state = engine.rollback(args.transaction)
    emit(state, args.json, format_state(state, "回滚结果"))
    return 0 if state.get("status") == "ROLLED_BACK" else 1


def cmd_status(args: argparse.Namespace) -> int:
    engine = Engine(ClientConfig.load())
    status = engine.status()
    emit(status, args.json, format_status(status))
    return 0


def cmd_activate(args: argparse.Namespace) -> int:
    from cec_linux.licensing import LicenseManager

    manager = LicenseManager(ClientConfig.load())
    result = manager.activate(args.code)
    emit(result, args.json, format_license(result))
    return 0


def cmd_license_status(args: argparse.Namespace) -> int:
    from cec_linux.licensing import LicenseManager

    result = LicenseManager(ClientConfig.load()).status(allow_network=not args.offline)
    emit(result, args.json, format_license(result))
    return 0


def cmd_deactivate(args: argparse.Namespace) -> int:
    from cec_linux.licensing import LicenseManager

    result = LicenseManager(ClientConfig.load()).deactivate()
    emit(result, args.json, "已解除本机授权绑定。" if result.get("ok") else "当前未激活，无需解除。")
    return 0


def cmd_diagnose(args: argparse.Namespace) -> int:
    config = ClientConfig.load()
    report = diagnose_mod.collect(config, include_network=not args.no_network)
    text = diagnose_mod.format_report(report)
    paths = diagnose_mod.save_report(report, text)
    report["saved"] = paths
    logger.info("diagnose report saved: %s", paths)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(text)
        print()
        print("诊断文件已保存：")
        print(f"  文本: {paths['txt']}")
        print(f"  JSON: {paths['json']}")
        print("把上面的 .txt 文件（或整个文件内容）发给开发者即可排查问题。")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    path = logs_mod.log_file()
    lines = logs_mod.tail_lines(path, args.lines)
    if args.json:
        print(json.dumps({"logFile": str(path), "lines": lines}, ensure_ascii=False, indent=2))
    else:
        print(f"日志文件: {path}")
        if lines:
            print("\n".join(lines))
        else:
            print("(暂无日志)")
    return 0


def cmd_align(args: argparse.Namespace) -> int:
    from cec_linux import clash_align

    ensure_root(_RAW_ARGV)
    config = ClientConfig.load()
    result = clash_align.align_clash(config, reload_clash=not args.no_reload)
    lines = [
        "已对齐当前 Clash 订阅/配置（备份可在失败时恢复）",
        f"数据目录: {result['dataDir']}",
        f"当前订阅: {result['profile']}",
        f"备份目录: {result['backup']}",
        f"修改文件: {', '.join(result['changed']) or '(无变更，已符合)'}",
        f"运行时配置已重载: {'是' if result['reloaded'] else '否'}" + (f"（{result['reloadError']}）" if result.get("reloadError") else ""),
    ]
    emit(result, args.json, "\n".join(lines))
    return 0 if result.get("ok") else 1


def cmd_watch(args: argparse.Namespace) -> int:
    from cec_linux import watcher as watcher_mod

    root = watcher_mod.guard_root()
    if args.once:
        result = watcher_mod.run_once(root, dry=args.dry)
        health = result.get("health") or {}
        ws = result.get("ws") or {}
        lines = [
            f"守护配置: {result['config']}",
            f"状态: {result['state']}（dry={result['dry']}）",
            f"健康检查: {'通过' if health.get('ok') else '异常 - ' + str(health.get('problem') or '')}"
            + (f"（出口 {health.get('loc')}）" if health.get("loc") else ""),
            f"Clash WebSocket: {'连接正常（/connections + /logs 实时事件可用）' if ws.get('ok') else '失败 - ' + str(ws.get('error') or '')}",
            f"被守护进程: {len(result.get('guarded') or [])} 个",
        ]
        for item in result.get("guarded") or []:
            lines.append(f"  pid={item['pid']} via={item['via']} comm={item['comm']} cmd={item['cmdline'][:120]}")
        emit(result, args.json, "\n".join(lines))
        return 0 if result.get("ok") else 1
    if not args.dry and not is_root():
        raise RuntimeError(
            "守护需要 root 权限（nft 封锁、内核进程事件）：请用 sudo cec watch，"
            "或 sudo bash scripts/guard/install-guard.sh 安装为 systemd 服务。"
        )
    return watcher_mod.run_watch(root, dry=args.dry)


def cmd_self_test(args: argparse.Namespace) -> int:
    import platform

    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    add("python", sys.version_info >= (3, 9), f"Python {platform.python_version()}（需要 >= 3.9）")
    try:
        config = ClientConfig.load()
        add("config", True, f"配置加载成功；授权服务器 {config.license_server}；分组 {config.group}；端口 {config.proxy_port}")
        add("publicKey", config.public_key_path().exists(), f"许可证公钥：{config.public_key_path()}")
    except Exception as exc:
        add("config", False, f"配置加载失败：{exc}")
    try:
        import fontTools  # noqa: F401

        add("fontTools", True, "fontTools 可用（字体克隆）")
    except ImportError:
        add("fontTools", False, "未安装 fontTools：pip install fonttools（字体克隆需要）")
    try:
        import cryptography  # noqa: F401

        add("cryptography", True, "cryptography 可用（授权验签）")
    except ImportError:
        add("cryptography", False, "未安装 cryptography：pip install cryptography（授权功能需要）")
    try:
        state_root().mkdir(parents=True, exist_ok=True)
        probe = state_root() / ".selftest"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("stateDir", True, f"状态目录可写：{state_root()}")
    except Exception as exc:
        add("stateDir", False, f"状态目录不可写：{exc}")
    add("root", is_root(), "当前" + ("为 root" if is_root() else "非 root（apply/rollback 会自动使用 sudo）"))

    ok = all(item["ok"] for item in checks if item["name"] not in ("fontTools", "root"))
    payload = {"ok": ok, "checks": checks}
    text = "\n".join(f"[{'OK' if item['ok'] else 'WARN'}] {item['name']}: {item['detail']}" for item in checks)
    emit(payload, args.json, text)
    return 0 if ok else 1


# ------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cec",
        description="Claude Environment Client — Linux 命令行版（防封环境预检 / 预览 / 应用 / 回滚 / 授权）",
    )
    parser.add_argument("--version", action="version", version=f"cec {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志到终端（同时写入日志文件）")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_json(p: argparse.ArgumentParser) -> None:
        p.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    def add_verbose(p: argparse.ArgumentParser) -> None:
        p.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help="输出调试日志到终端（同时写入日志文件）")

    def add_plan_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--full", action="store_true", help="Linux 一键完整配置：包含 --ipv6、--hide-fonts、--proxy-env")
        p.add_argument("--country", default="AUTO", choices=["AUTO", "GB", "US"], help="目标地区，默认跟随 Clash 出口")
        p.add_argument("--timezone", default="", help="美国出口必填的 IANA 时区，例如 " + "、".join(us_timezone_choices()[:3]))
        p.add_argument("--no-system", action="store_true", help="不修改时区与系统语言")
        p.add_argument("--no-clash", action="store_true", help="不自动对齐 Clash 配置（默认会先对齐）")
        p.add_argument("--no-fonts", action="store_true", help="不生成字体克隆")
        p.add_argument("--hide-fonts", action="store_true", help="额外写入 fontconfig rejectfont/alias 隐藏中文原名（有风险，默认关）")
        p.add_argument("--no-chrome", action="store_true", help="不写 Chrome/Chromium/Edge 策略")
        p.add_argument("--no-firefox", action="store_true", help="不写 Firefox user.js")
        p.add_argument("--ipv6", action="store_true", help="同时系统层禁用 IPv6（可选）")
        p.add_argument("--proxy-env", action="store_true", help="写入 ~/.config/environment.d 代理环境变量，供 Claude Code / 第三方客户端使用（不用 TUN 时有用）")
        add_json(p)
        add_verbose(p)

    p = sub.add_parser("preflight", help="只读预检：Clash 控制器 / 模式 / 分组 / 出口国家 / 连接链")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("plan", help="预检并生成变更预览（不写系统）")
    add_plan_options(p)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("apply", help="预检 + 生成计划 + 应用（需要 root，自动 sudo）")
    add_plan_options(p)
    p.add_argument("--skip-license", action="store_true", help="仅本次跳过授权检查（等同 CLAUDE_ENV_SKIP_LICENSE=1）")
    p.add_argument("--no-sudo", action="store_true", help="非 root 时直接报错，不自动 sudo")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("rollback", help="按最近事务快照回滚（需要 root，自动 sudo）")
    p.add_argument("--transaction", default=None, help="指定事务 ID；默认最近一次")
    p.add_argument("--list", action="store_true", help="列出所有事务")
    p.add_argument("--no-sudo", action="store_true", help="非 root 时直接报错，不自动 sudo")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_rollback)

    p = sub.add_parser("status", help="查看当前环境与配置状态")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("diagnose", help="完整环境诊断（推荐出错时先跑这个，把生成的 txt 发出来）")
    p.add_argument("--no-network", action="store_true", help="跳过网络检测（授权服务器健康检查）")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_diagnose)

    p = sub.add_parser("logs", help="查看最近日志（日志文件路径 + 末尾若干行）")
    p.add_argument("-n", "--lines", type=int, default=60, help="显示末尾多少行（默认 60）")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_logs)

    p = sub.add_parser("activate", help="用授权码激活本机")
    p.add_argument("code")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_activate)

    p = sub.add_parser("license-status", help="查看/刷新授权状态")
    p.add_argument("--offline", action="store_true", help="不联网复查")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_license_status)

    p = sub.add_parser("deactivate", help="解除本机授权绑定")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_deactivate)

    p = sub.add_parser("align", help="一键对齐 Clash 配置（规则/DNS/TUN/IPv6/进程识别/自动更新）")
    p.add_argument("--no-reload", action="store_true", help="只改文件，不重载运行中的 Clash")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_align)

    p = sub.add_parser("watch", help="事件驱动守护（实时：内核进程事件 + 路由事件 + Clash WebSocket）")
    p.add_argument("--dry", action="store_true", help="只记录不动作（不杀进程、不写 nft、不改 state）")
    p.add_argument("--once", action="store_true", help="只做一次只读检查并输出（进程 / 健康 / WebSocket），不进入守护循环")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("self-test", help="环境自检")
    add_json(p)
    add_verbose(p)
    p.set_defaults(func=cmd_self_test)

    return parser


def main(argv: list[str] | None = None) -> int:
    global _RAW_ARGV
    configure_stdout()
    parser = build_parser()
    raw = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(raw)
    _RAW_ARGV = raw
    log_path = logs_mod.setup_logging(bool(getattr(args, "verbose", False)))
    started = time.time()
    command = getattr(args, "command", "?")
    logger.info("---- cec %s | %s ----", command, mask_argv(raw))
    logger.info(
        "context: platform=%s python=%s uid=%s root=%s home=%s state=%s",
        platform.platform(), platform.python_version(),
        user_uid(), is_root(), user_home(), state_root(),
    )
    exit_code = 1
    try:
        if getattr(args, "skip_license", False):
            os.environ["CLAUDE_ENV_SKIP_LICENSE"] = "1"
        if getattr(args, "no_sudo", False):
            os.environ["CLAUDE_ENV_NO_SUDO"] = "1"
        exit_code = int(args.func(args))
        return exit_code
    except Exception as exc:  # noqa: BLE001
        logger.exception("command %s failed: %s", command, exc)
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc), "logFile": str(log_path)}, ensure_ascii=False, indent=2))
        else:
            print(f"错误：{exc}", file=sys.stderr)
            print(f"详细日志已写入：{log_path}", file=sys.stderr)
            print("可以把 `cec diagnose` 生成的 txt 或上面这个日志文件发给开发者排查。", file=sys.stderr)
        return 1
    finally:
        logger.info("---- cec %s finished: exit=%s elapsed=%.2fs ----", command, exit_code, time.time() - started)


if __name__ == "__main__":
    raise SystemExit(main())
