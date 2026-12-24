from __future__ import annotations

import json
import platform
import socket
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cec_linux import __version__, chrome as chrome_mod, firefox as firefox_mod, fonts as fonts_mod, ipv6 as ipv6_mod
from cec_linux import logs as logs_mod, system_identity as sysid
from cec_linux.clash import ClashClient, ClashError, candidate_configs
from cec_linux.config import ClientConfig, bundle_root, config_root, state_root
from cec_linux.util import is_root, read_json, read_text, run, sysroot, user_home, which

log = logs_mod.get_logger("diagnose")

TOOL_NAMES = ("curl", "timedatectl", "localectl", "fc-cache", "fc-list", "fc-match", "nft", "sudo", "systemctl", "ip", "pgrep", "python3")


def _distro() -> str:
    text = read_text(sysroot() / "etc" / "os-release") or ""
    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"')
    return values.get("PRETTY_NAME") or values.get("NAME") or ""


def _dep_version(module: str) -> str | None:
    try:
        imported = __import__(module)
    except Exception:
        return None
    return str(getattr(imported, "__version__", "installed"))


def _http_get(url: str, timeout: int = 8) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": "ClaudeEnvClient-Linux/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(4096).decode("utf-8", errors="replace")
            return {"ok": True, "status": response.status, "body": body[:500]}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": exc.code, "error": f"HTTP {exc.code}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "status": 0, "error": str(exc)}


def clash_diagnose(config: ClientConfig) -> dict[str, Any]:
    """Try every controller candidate and record what happened (no secrets)."""
    candidates: list[dict[str, Any]] = []
    for candidate in candidate_configs(config):
        entry: dict[str, Any] = {
            "controller": candidate["controller"],
            "proxyPort": candidate["proxyPort"],
            "hasSecret": bool(candidate.get("secret")),
        }
        client = ClashClient(
            candidate["controller"],
            str(candidate.get("secret") or ""),
            int(candidate.get("proxyPort") or config.proxy_port),
            config.group,
            min(config.request_timeout_sec, 5),
        )
        try:
            runtime = client.get_json("/configs")
            entry["reachable"] = True
            entry["mode"] = runtime.get("mode")
            entry["tun"] = runtime.get("tun") or {}
            try:
                probe = client.probe()
                entry["probe"] = probe
            except ClashError as exc:
                entry["probeError"] = str(exc)
        except ClashError as exc:
            entry["reachable"] = False
            entry["error"] = str(exc)
        candidates.append(entry)
    reachable = [item for item in candidates if item.get("reachable")]
    return {
        "candidates": candidates,
        "reachable": bool(reachable),
        "working": reachable[0] if reachable else None,
    }


def guard_config() -> dict[str, Any]:
    """Locate guardian.config.json used by scripts/guard (never returns secrets in reports)."""
    candidates = [
        bundle_root() / "guardian.config.json",
        config_root() / "guardian.config.json",
        Path("/etc/claude-env-client/guardian.config.json"),
    ]
    for path in candidates:
        data = read_json(path, None)
        if isinstance(data, dict) and data:
            return {"path": str(path), **data}
    return {}


def _split_list(value: Any, default: list[str]) -> list[str]:
    if value is None or value == "":
        return list(default)
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [item.strip() for item in str(value).split(",") if item.strip()]


def process_scan(guard_cfg: dict[str, Any]) -> dict[str, Any]:
    """Which processes would the guard treat as Claude (desktop / Claude Code CLI)?"""
    procs = _split_list(guard_cfg.get("claudeProcs") or guard_cfg.get("claudeProc"), ["claude"])
    patterns = _split_list(guard_cfg.get("claudeCmdPatterns"), ["@anthropic-ai/claude-code", "claude-code/cli.js"])
    result: dict[str, Any] = {
        "guardConfigPath": guard_cfg.get("path") or "",
        "configuredProcs": procs,
        "configuredPatterns": patterns,
        "scanAvailable": bool(which("ps")),
        "detected": [],
        "claudeLike": [],
    }
    if not result["scanAvailable"]:
        return result
    try:
        output = run(["ps", "-eo", "pid=,comm=,args="], timeout=5).stdout
    except Exception as exc:  # noqa: BLE001
        result["scanError"] = str(exc)
        return result
    node_like = {"node", "nodejs", "claude", "claude-code", "bun"}
    for line in output.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2:
            continue
        pid, comm = parts[0], parts[1]
        args = parts[2] if len(parts) > 2 else ""
        entry = {"pid": pid, "comm": comm, "args": args[:220]}
        if "claude" in comm.lower() or "claude" in args.lower():
            if len(result["claudeLike"]) < 20:
                result["claudeLike"].append(entry)
        matched = comm in procs or (comm in node_like and any(pattern in args for pattern in patterns))
        if matched:
            result["detected"].append(entry)
    return result


def _browser_files(config: ClientConfig) -> dict[str, Any]:
    result: dict[str, Any] = {"policyDirs": {}, "firefox": []}
    for name, directory in chrome_mod.browser_policy_dirs().items():
        path = directory / chrome_mod.POLICY_FILE
        result["policyDirs"][name] = {
            "dir": str(directory),
            "file": str(path),
            "exists": path.exists(),
            "content": read_text(path),
        }
    for profile_dir in firefox_mod.firefox_profiles(user_home()):
        user_js = profile_dir / "user.js"
        result["firefox"].append({
            "profile": str(profile_dir),
            "userJsExists": user_js.exists(),
            "hasBlock": (read_text(user_js) or "").find(firefox_mod.BLOCK_START) != -1,
        })
    return result


def collect(config: ClientConfig | None = None, include_network: bool = True) -> dict[str, Any]:
    config = config or ClientConfig.load()
    report: dict[str, Any] = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "version": __version__,
        "os": {
            "system": platform.system(),
            "platform": platform.platform(),
            "kernel": platform.release(),
            "machine": platform.machine(),
            "distro": _distro(),
            "hostname": socket.gethostname(),
        },
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "isLinux": platform.system() == "Linux",
        },
        "user": {
            "uid": getattr(__import__("os"), "getuid", lambda: None)(),
            "isRoot": is_root(),
            "home": str(user_home()),
            "sudoUser": __import__("os").environ.get("SUDO_USER", ""),
        },
        "paths": {
            "bundleRoot": str(bundle_root()),
            "stateRoot": str(state_root()),
            "configRoot": str(config_root()),
            "logFile": str(logs_mod.log_file()),
            "sysroot": str(sysroot()),
        },
        "tools": {name: which(name) for name in TOOL_NAMES},
        "deps": {"fontTools": _dep_version("fontTools"), "cryptography": _dep_version("cryptography")},
        "config": {
            "licenseServer": config.license_server,
            "group": config.group,
            "proxyPort": config.proxy_port,
            "clashController": config.clash_controller,
            "hasClashSecret": config.clash_secret not in ("", "auto"),
            "chromeExtensionId": config.chrome_extension_id,
            "extensionConfigured": config.extension_id_valid(),
            "requireLicense": config.require_license,
            "publicKeyPath": str(config.public_key_path()),
            "publicKeyExists": config.public_key_path().exists(),
            "userConfigFile": str(config_root() / "client_config.json"),
            "userConfigExists": (config_root() / "client_config.json").exists(),
        },
        "environment": {
            "timezone": sysid.read_timezone(),
            "locale": sysid.read_locale(),
            "ipv6Disabled": ipv6_mod.ipv6_matches(),
            "fontsInstalled": fonts_mod.FontManager(user_home()).matches() if fonts_mod.discover_sources() else None,
            "fontSources": [str(source) for source, _family in fonts_mod.discover_sources()],
            "fontconfigHidden": fonts_mod.fontconfig_matches(user_home()),
            "firefoxProfiles": [str(path) for path in firefox_mod.firefox_profiles(user_home())],
            "browsers": sorted(chrome_mod.browser_policy_dirs()),
        },
        "browsers": _browser_files(config),
        "clash": clash_diagnose(config),
        "processes": process_scan(guard_config()),
        "envOverrides": {
            key: ("***" if "SECRET" in key else value)
            for key, value in sorted(__import__("os").environ.items())
            if key.startswith("CLAUDE_ENV_")
        },
    }
    # License (offline, never raises)
    try:
        from cec_linux.licensing import LicenseManager

        license_status = LicenseManager(config).status(allow_network=False)
        report["license"] = {
            "state": license_status.get("state"),
            "customerId": (license_status.get("license") or {}).get("customerId"),
            "exp": (license_status.get("license") or {}).get("exp"),
            "error": license_status.get("error"),
        }
    except Exception as exc:  # noqa: BLE001
        report["license"] = {"state": "error", "error": str(exc)}

    if include_network:
        report["network"] = {
            "licenseHealth": _http_get(config.license_server + "/v1/health", timeout=min(config.request_timeout_sec, 8)),
        }
        working = report["clash"].get("working")
        if working and working.get("probe"):
            report["network"]["proxyTrace"] = {
                "ok": True,
                "country": working["probe"].get("country"),
                "exitIp": working["probe"].get("exitIp"),
                "chainVerified": working["probe"].get("chainVerified"),
            }
    report["recentLog"] = logs_mod.tail_lines(logs_mod.log_file(), 80)
    return report


def _tag(ok: bool | None, warn_only: bool = False) -> str:
    if ok is True:
        return "PASS"
    if ok is False:
        return "WARN" if warn_only else "FAIL"
    return "WARN"


def format_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    add = lines.append
    os_info = report["os"]
    add("== Claude Environment Client · Linux 环境诊断 ==")
    add(f"生成时间: {report['generatedAt']}  版本: {report['version']}")
    add(f"系统: {os_info['distro'] or os_info['system']} | {os_info['platform']} | kernel {os_info['kernel']} | {os_info['machine']}")
    add(f"Python: {report['python']['version']} ({report['python']['executable']})")
    user = report["user"]
    add(f"用户: uid={user['uid']} root={user['isRoot']} home={user['home']} sudoUser={user['sudoUser'] or '-'}")
    add(f"路径: state={report['paths']['stateRoot']}")
    add(f"      config={report['paths']['configRoot']}")
    add(f"      log={report['paths']['logFile']}")

    add("")
    add("-- 依赖与工具 --")
    for name, version in report["deps"].items():
        add(f"  [{_tag(version is not None, warn_only=True)}] {name}: {version or '未安装（可选）'}")
    for name, path in report["tools"].items():
        add(f"  [{'PASS' if path else 'WARN'}] {name}: {path or '未找到'}")

    add("")
    add("-- 配置 --")
    cfg = report["config"]
    add(f"  licenseServer: {cfg['licenseServer']}   requireLicense: {cfg['requireLicense']}")
    add(f"  group: {cfg['group']}   proxyPort: {cfg['proxyPort']}   controller: {cfg['clashController']}   secret: {'已配置' if cfg['hasClashSecret'] else '未配置'}")
    add(f"  [{_tag(cfg['publicKeyExists'])}] 公钥: {cfg['publicKeyPath']}")
    add(f"  [{'PASS' if cfg['extensionConfigured'] else 'WARN'}] Extension ID: {cfg['chromeExtensionId']}")

    add("")
    add("-- Clash / 代理 --")
    clash = report["clash"]
    for candidate in clash["candidates"]:
        if candidate.get("reachable"):
            probe = candidate.get("probe") or {}
            add(f"  [PASS] 控制器 {candidate['controller']} 可达 | mode={candidate.get('mode')} | tun={bool((candidate.get('tun') or {}).get('enable'))}")
            if probe:
                add(f"         分组 {probe.get('group')} -> {probe.get('currentNode')} | 出口 {probe.get('country')} {probe.get('exitIp')} | 链路校验={probe.get('chainVerified')}")
                add(f"         观测链路: {probe.get('observedChains')}")
            elif candidate.get("probeError"):
                add(f"         [FAIL] 探测失败: {candidate.get('probeError')}")
        else:
            add(f"  [----] 控制器 {candidate['controller']} 不可达: {candidate.get('error')}")
    if not clash["reachable"]:
        add("  [FAIL] 没有可用的 Clash 控制器（检查 Clash 是否运行、外部控制器/secret/端口）")

    add("")
    add("-- 系统环境 --")
    env = report["environment"]
    add(f"  时区: {env['timezone'] or '(未知)'}")
    add(f"  系统语言: {env['locale'] or '(未知)'}")
    add(f"  [{'PASS' if env['ipv6Disabled'] else 'WARN'}] IPv6 已禁用: {env['ipv6Disabled']}")
    add(f"  [{'PASS' if env['fontsInstalled'] else 'WARN'}] 字体克隆已安装: {env['fontsInstalled']}（字体源 {len(env['fontSources'])} 个）")
    for source in env["fontSources"]:
        add(f"        源: {source}")
    add(f"  [{'PASS' if env['fontconfigHidden'] else 'WARN'}] fontconfig 隐藏原名: {env['fontconfigHidden']}")
    add(f"  浏览器策略目录: {', '.join(env['browsers']) or '(无)'}")
    add(f"  Firefox profile: {len(env['firefoxProfiles'])} 个")

    add("")
    add("-- 浏览器策略 --")
    for name, item in report["browsers"]["policyDirs"].items():
        add(f"  [{_tag(item['exists'], warn_only=True)}] {name}: {item['file']}")
        if item["content"]:
            add("        " + item["content"].replace("\n", " ")[:300])
    for item in report["browsers"]["firefox"]:
        add(f"  [{'PASS' if item['hasBlock'] else 'WARN'}] Firefox {item['profile']} user.js 区块: {item['hasBlock']}")

    add("")
    add("-- 进程 / 守护匹配（Claude 桌面端 + Claude Code）--")
    proc = report.get("processes") or {}
    add(f"  guard 配置: {proc.get('guardConfigPath') or '(未找到 guardian.config.json，使用默认值)'}")
    add(f"  精确进程名 claudeProcs: {', '.join(proc.get('configuredProcs') or []) or '-'}")
    add(f"  命令行匹配 claudeCmdPatterns: {', '.join(proc.get('configuredPatterns') or []) or '-'}")
    if not proc.get("scanAvailable"):
        add("  [WARN] 未找到 ps，无法列出进程（仅 Linux 环境支持）")
    else:
        detected = proc.get("detected") or []
        add(f"  [{'PASS' if detected else 'WARN'}] 守护会匹配到的 Claude 进程: {len(detected)} 个")
        for item in detected:
            add(f"        pid={item['pid']} comm={item['comm']} args={item['args']}")
        claude_like = proc.get("claudeLike") or []
        if claude_like:
            add(f"  含 claude 字样的进程（参考，不一定被守护匹配）: {len(claude_like)} 个")
            for item in claude_like:
                add(f"        pid={item['pid']} comm={item['comm']} args={item['args']}")
        add("  提示: Claude Code 若为 npm 版，进程是 node 跑 claude-code/cli.js；若上面的 args 没被匹配到，把它加进 guardian.config.json 的 claudeCmdPatterns")

    add("")
    add("-- 授权 --")
    lic = report.get("license") or {}
    state = lic.get("state")
    add(f"  状态: {state}  客户: {lic.get('customerId') or '-'}  到期: {lic.get('exp') or '-'}")
    if lic.get("error"):
        add(f"  说明: {lic['error']}")

    if "network" in report:
        add("")
        add("-- 网络 --")
        health = report["network"]["licenseHealth"]
        add(f"  [{'PASS' if health.get('ok') else 'FAIL'}] 授权服务器 /v1/health: {health.get('status') or '-'} {health.get('body') or health.get('error') or ''}".rstrip())
        trace = report["network"].get("proxyTrace")
        if trace:
            add(f"  [{'PASS' if trace.get('ok') else 'WARN'}] 经代理 trace: country={trace.get('country')} ip={trace.get('exitIp')} chainVerified={trace.get('chainVerified')}")

    overrides = report.get("envOverrides") or {}
    if overrides:
        add("")
        add("-- 环境变量覆盖 --")
        for key, value in overrides.items():
            add(f"  {key}={value}")

    recent = report.get("recentLog") or []
    add("")
    add(f"-- 最近日志（{len(recent)} 行，完整见 {report['paths']['logFile']}）--")
    for line in recent[-40:]:
        add("  " + line)
    return "\n".join(lines)


def save_report(report: dict[str, Any], text: str) -> dict[str, str]:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    directory = logs_mod.log_dir()
    json_path = directory / f"diagnose-{stamp}.json"
    txt_path = directory / f"diagnose-{stamp}.txt"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    txt_path.write_text(text + "\n", encoding="utf-8")
    return {"json": str(json_path), "txt": str(txt_path)}
