from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
from pathlib import Path
from typing import Any

from cec_linux.config import ClientConfig, state_root
from cec_linux.logs import get_logger
from cec_linux.util import atomic_write_text, read_json, read_text, sysroot, user_home

log = get_logger("align")

try:  # optional dependency; install via python3-yaml
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

APP_ID = "io.github.clash-verge-rev.clash-verge-rev"

# Canonical rules from docs/跨平台防封环境改造指导.md §3.2, rendered with {g}.
AI_RULES = [
    "PROCESS-NAME,claude-desktop,{g}",
    "PROCESS-NAME,claude,{g}",
    "DOMAIN-SUFFIX,statsig.com,{g}",
    "DOMAIN-SUFFIX,withpersona.com,{g}",
    "DOMAIN-SUFFIX,frompersona.com,{g}",
    "DOMAIN-SUFFIX,anthropic.com,{g}",
    "DOMAIN-SUFFIX,claude.ai,{g}",
    "DOMAIN-SUFFIX,claude.com,{g}",
    "DOMAIN-SUFFIX,clau.de,{g}",
    "DOMAIN-SUFFIX,claudemcpclient.com,{g}",
    "DOMAIN-SUFFIX,claudemcpcontent.com,{g}",
    "DOMAIN-SUFFIX,claudeusercontent.com,{g}",
    "DOMAIN,anthropic.auth0.com,{g}",
    "DOMAIN,anthropic.com.cdn.cloudflare.net,{g}",
    "DOMAIN,servd-anthropic-website.b-cdn.net,{g}",
    "DOMAIN-SUFFIX,sentry.io,{g}",
    "DOMAIN-KEYWORD,sentry,{g}",
    "DOMAIN-SUFFIX,statsigapi.net,{g}",
    "DOMAIN,browser-intake-us5-datadoghq.com,{g}",
    "DOMAIN-KEYWORD,datadog,{g}",
    "DOMAIN-KEYWORD,sift,{g}",
    "DOMAIN-SUFFIX,intercom.io,{g}",
    "DOMAIN-SUFFIX,intercomcdn.com,{g}",
    "DOMAIN,cdn.usefathom.com,{g}",
    "IP-CIDR,160.79.104.0/21,{g},no-resolve",
    "IP-CIDR6,2607:6bc0::/32,{g},no-resolve",
]

WINDOWS_ONLY_RULES = (
    "PROCESS-NAME,claude.exe,",
    "PROCESS-PATH-REGEX,(?i)\\\\AnthropicClaude\\\\claude\\.exe$,",
)

DNS_BLOCK = {
    "enable": True,
    "listen": "127.0.0.1:1053",
    "enhanced-mode": "fake-ip",
    "fake-ip-range": "198.18.0.1/16",
    "ipv6": False,
    "respect-rules": False,
    "nameserver-policy": {
        "geosite:cn": "system",
        "geosite:anthropic": "https://1.1.1.1/dns-query#Claude",
    },
    "proxy-server-nameserver": ["223.5.5.5", "119.29.29.29"],
    "default-nameserver": ["223.5.5.5", "119.29.29.29"],
    "nameserver": ["https://1.1.1.1/dns-query"],
    "direct-nameserver": ["223.5.5.5", "119.29.29.29"],
    "direct-nameserver-follow-policy": False,
}

FAKE_IP_FILTER_DEFAULT = [
    "*.lan", "*.local", "*.arpa", "time.*.com", "ntp.*.com",
    "+.market.xiaomi.com", "localhost.ptlogin2.qq.com",
    "*.msftncsi.com", "www.msftconnecttest.com",
]

# Clash Verge GUI/control-plane keys that the GUI owns and rewrites on restart.
# We align the persistent base config (`config.yaml`) as well as the generated
# snapshots so a reboot/Verge restart cannot silently drop strict-route.
CONTROL_TUN_KEYS = ("ipv6", "strict-route")


def verge_data_dir() -> Path:
    return user_home() / ".local" / "share" / APP_ID


def runtime_config_path() -> Path:
    """Service-mode runtime config; None-safe (permissions may hide it)."""
    override = os.environ.get("CLAUDE_ENV_RUNTIME_CONFIG")
    if override:
        return Path(override)
    uid = os.environ.get("CLAUDE_ENV_OWNER_UID") or os.environ.get("SUDO_UID") or str(getattr(os, "getuid", lambda: 0)())
    return Path("/var/lib/clash-verge-service/users") / str(uid) / "runtime" / "config.yaml"


def _load_yaml(path: Path) -> dict[str, Any]:
    text = read_text(path)
    if not text:
        return {}
    data = yaml.safe_load(text)
    return data if isinstance(data, dict) else {}


def _dump_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    """Write YAML keeping the file's original mode and owner.

    ``atomic_write_text`` replaces the file (new inode, root-owned under
    sudo); without restoring mode/owner, ``sudo cec align`` would widen the
    user's Clash files to 0644 root:root and break Clash Verge's own writes.
    """
    try:
        stat = path.stat()
        mode = stat.st_mode & 0o777
        uid, gid = stat.st_uid, stat.st_gid
    except OSError:
        mode, uid, gid = 0o644, None, None
    atomic_write_text(path, _dump_yaml(data), mode=mode)
    if uid is not None and hasattr(os, "chown"):
        try:
            os.chown(path, uid, gid)
        except OSError:
            pass


def _ai_rules(group: str) -> list[str]:
    return [rule.format(g=group) for rule in AI_RULES]


def _is_ai_claude_rule(rule: str, group: str) -> bool:
    parts = rule.split(",")
    return len(parts) >= 3 and parts[-1] == group or (len(parts) >= 4 and parts[-2] == group and parts[-1] == "no-resolve")


def _clean_rules(rules: list[Any], group: str, keep_local: bool = True) -> list[Any]:
    def norm(rule: str) -> str:
        return rule.strip().strip('"').strip("'")

    canonical = _ai_rules(group)
    # Preserve other Claude rules (GEOSITE anthropic, IP-ASN etc.) that are not
    # in the canonical list, right after the canonical block.
    extras: list[str] = []
    local: list[Any] = []
    seen_local: set[str] = set()
    for item in rules:
        if not isinstance(item, str):
            local.append(item)  # dict/logic rules are preserved untouched
            continue
        rule = norm(item)
        if not rule:
            continue
        if any(rule.startswith(prefix) for prefix in WINDOWS_ONLY_RULES):
            continue
        if rule in canonical:
            continue
        if _is_ai_claude_rule(rule, group):
            if rule not in extras:
                extras.append(rule)
            continue
        # Keep the user's host-specific DIRECT/other rules but never above the
        # exit-group rules (guide §7 #6: first rule must be a Claude rule).
        if rule not in seen_local:
            seen_local.add(rule)
            local.append(rule)
    return canonical + extras + (local if keep_local else [])


def _ensure_dns(config: dict[str, Any], group: str = "Claude") -> None:
    dns = config.get("dns") if isinstance(config.get("dns"), dict) else {}
    settings = json.loads(json.dumps(DNS_BLOCK))
    settings["fake-ip-filter"] = dns.get("fake-ip-filter") or list(FAKE_IP_FILTER_DEFAULT)
    settings["fake-ip-range6"] = dns.get("fake-ip-range6") or "2001:2::0/64"
    settings["hosts"] = dns.get("hosts") if isinstance(dns.get("hosts"), dict) else {}
    # The DNS server must dial through the exit group too (dynamic group name).
    settings["nameserver"] = [f"https://1.1.1.1/dns-query#{group}"]
    settings["nameserver-policy"] = {
        "geosite:cn": "system",
        "geosite:anthropic": f"https://1.1.1.1/dns-query#{group}",
    }
    config["dns"] = settings


def _apply_global_fields(config: dict[str, Any], group: str, platform: str = "linux") -> None:
    config["find-process-mode"] = "strict"
    config["ipv6"] = False
    _ensure_dns(config, group)
    tun = config.get("tun") if isinstance(config.get("tun"), dict) else {}
    tun["strict-route"] = True
    tun["ipv6"] = False
    config["tun"] = tun
    if "rules" in config and isinstance(config["rules"], list):
        config["rules"] = _clean_rules(config["rules"], group)


def _align_runtime_yaml(path: Path, group: str) -> bool:
    """Align the service runtime snapshot (root-owned) to the same invariants."""
    data = _load_yaml(path)
    if not data:
        return False
    before = _dump_yaml(data)
    _apply_global_fields(data, group)
    after = _dump_yaml(data)
    if after != before:
        try:
            mode = path.stat().st_mode & 0o777 or 0o600
        except OSError:
            mode = 0o600
        atomic_write_text(path, after, mode=mode)
        return True
    return False


def _backup(paths: list[Path], ts: str) -> tuple[Path, list[dict[str, str]]]:
    root = state_root() / "backups" / f"clash-align-{ts}"
    root.mkdir(parents=True, exist_ok=True)
    mapping: list[dict[str, str]] = []
    for index, path in enumerate(paths):
        if not path or not path.exists():
            continue
        target = root / f"{index:02d}-{path.name}"
        try:
            shutil.copy2(path, target)
            mapping.append({"path": str(path), "backup": str(target)})
        except OSError:
            pass
    return root, mapping


def restore_clash(files: list[dict[str, str]] | None) -> list[str]:
    """Restore files saved by align_clash (used by engine rollback)."""
    errors: list[str] = []
    for item in files or []:
        src = Path(str(item.get("backup") or ""))
        dst = Path(str(item.get("path") or ""))
        if not src.exists() or not str(dst):
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)  # copy2 also restores the original mode
        except OSError as exc:
            errors.append(f"{dst}: {exc}")
    return errors


def align_clash(config: ClientConfig, reload_clash: bool = True) -> dict[str, Any]:
    """One-click alignment of the current Clash Verge profile/config.

    Edits (with backups, idempotent):
      * merge + subscription + Clash Verge base config.yaml + service runtime:
        find-process-mode strict, ipv6 false, dns split + ipv6 false,
        tun strict-route true + ipv6 false, Claude rules at top, Windows-only
        process rules removed.
      * profiles.yaml: disable auto-update for the current subscription.
      * rules enhancement prepend cleaned (only host-specific rules not already
        present in the subscription).
    """
    if yaml is None:
        raise RuntimeError("需要 PyYAML：sudo apt install python3-yaml，或 pip3 install pyyaml")
    data_dir = verge_data_dir()
    profiles_path = data_dir / "profiles.yaml"
    if not profiles_path.exists():
        raise RuntimeError(f"未找到 Clash Verge 配置：{profiles_path}")
    ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    profiles = _load_yaml(profiles_path)
    current = str(profiles.get("current") or "")
    items = [item for item in (profiles.get("items") or []) if isinstance(item, dict)]
    current_item = next((item for item in items if str(item.get("uid") or "") == current), None)
    if current_item is None:
        raise RuntimeError(f"profiles.yaml 中没有当前订阅 {current!r}")
    profile_file = data_dir / "profiles" / str(current_item.get("file") or f"{current}.yaml")
    option = current_item.get("option") if isinstance(current_item.get("option"), dict) else {}
    merge_uid = str(option.get("merge") or "")
    rules_uid = str(option.get("rules") or "")
    merge_file = (data_dir / "profiles" / f"{merge_uid}.yaml") if merge_uid else None
    rules_file = (data_dir / "profiles" / f"{rules_uid}.yaml") if rules_uid else None
    base_config = data_dir / "config.yaml"
    generated_config = data_dir / "clash-verge.yaml"
    runtime_config = runtime_config_path()
    group = config.group

    targets = [profiles_path, profile_file, base_config, generated_config]
    if merge_file:
        targets.append(merge_file)
    if rules_file:
        targets.append(rules_file)
    if runtime_config.exists():
        targets.append(runtime_config)
    backup_dir, backup_map = _backup(targets, ts)

    changed: list[str] = []

    # 1) subscription (contains nodes/groups/rules; keep everything else intact)
    sub = _load_yaml(profile_file)
    if sub:
        before = _dump_yaml(sub)
        _apply_global_fields(sub, group)
        if _dump_yaml(sub) != before:
            _write_yaml(profile_file, sub)
            changed.append(profile_file.name)

    # 2) merge profile (DNS/tun/fp, no need to duplicate rules here)
    if merge_file is not None:
        merge = _load_yaml(merge_file)
        before = _dump_yaml(merge)
        merge["find-process-mode"] = "strict"
        merge["ipv6"] = False
        _ensure_dns(merge, group)
        tun = merge.get("tun") if isinstance(merge.get("tun"), dict) else {}
        tun["ipv6"] = False
        tun["strict-route"] = True
        merge["tun"] = tun
        if _dump_yaml(merge) != before:
            _write_yaml(merge_file, merge)
            changed.append(merge_file.name)

    # 3) rules enhancement: remove duplicated AI rules; host-specific rule comes
    # after the subscription's Claude rules when rewritten into the rules list.
    if rules_file is not None:
        enhancement = _load_yaml(rules_file)
        before = _dump_yaml(enhancement)
        prepend = [str(r) for r in (enhancement.get("prepend") or [])]
        cleaned_prepend: list[str] = []
        for rule in prepend:
            if any(rule.startswith(prefix) for prefix in WINDOWS_ONLY_RULES):
                continue
            if _is_ai_claude_rule(rule, group):
                continue
            if rule not in cleaned_prepend:
                cleaned_prepend.append(rule)
        # Move host-specific rules from the enhancement prepend into the
        # subscription right AFTER the Claude rule block (guide §7 #6: first
        # rule must be a Claude rule).  Keeping them in prepend would place
        # them above the injected rules; dropping them would lose user rules.
        if cleaned_prepend:
            sub_rules = list(sub.get("rules") or [])
            ai = _ai_rules(group)
            extras = [r for r in sub_rules if isinstance(r, str) and _is_ai_claude_rule(r, group) and r not in ai]
            rest: list[Any] = []
            seen = set(ai) | set(extras) | set(cleaned_prepend)
            for item in sub_rules:
                if isinstance(item, str):
                    if item in seen:
                        continue
                    seen.add(item)
                rest.append(item)
            sub["rules"] = ai + extras + cleaned_prepend + rest
            _write_yaml(profile_file, sub)
            if profile_file.name not in changed:
                changed.append(profile_file.name)
        enhancement["prepend"] = []
        enhancement.setdefault("append", [])
        enhancement.setdefault("delete", [])
        if _dump_yaml(enhancement) != before:
            _write_yaml(rules_file, enhancement)
            changed.append(rules_file.name)

    # 4) Clash Verge base config (persists across reboot/Verge restart)
    base = _load_yaml(base_config)
    if base:
        before = _dump_yaml(base)
        _apply_global_fields(base, group)
        tun = base.get("tun") if isinstance(base.get("tun"), dict) else {}
        for key in CONTROL_TUN_KEYS:
            tun[key] = True if key == "strict-route" else False
        base["tun"] = tun
        if _dump_yaml(base) != before:
            _write_yaml(base_config, base)
            changed.append(base_config.name)

    # 5) generated config snapshot (Clash Verge regenerates it; align anyway)
    generated = _load_yaml(generated_config)
    if generated:
        before = _dump_yaml(generated)
        _apply_global_fields(generated, group)
        if _dump_yaml(generated) != before:
            _write_yaml(generated_config, generated)
            changed.append(generated_config.name)

    # 6) service runtime config (root-owned in service mode)
    runtime_changed = False
    try:
        if runtime_config.exists():
            runtime_changed = _align_runtime_yaml(runtime_config, group)
            if runtime_changed:
                changed.append(str(runtime_config))
    except PermissionError:
        log.warning("runtime config not writable (run as root): %s", runtime_config)

    # 7) profiles.yaml: disable auto-update for current profile
    before = _dump_yaml(profiles)
    if isinstance(current_item.get("option"), dict):
        current_item["option"]["allow_auto_update"] = False
        current_item["option"]["update_interval"] = 0
    if _dump_yaml(profiles) != before:
        _write_yaml(profiles_path, profiles)
        changed.append(profiles_path.name)

    # 8) reload the running core with the aligned runtime config
    reloaded = False
    reload_error = ""
    if reload_clash and runtime_changed:
        try:
            from cec_linux.clash import ClashClient

            client = ClashClient.discover(config)
            body = json.dumps({"path": str(runtime_config)}).encode()
            client.request_json("PUT", "/configs?force=true", body)
            reloaded = True
        except Exception as exc:  # noqa: BLE001
            reload_error = str(exc)
            log.warning("Clash reload after align failed: %s", exc)
    return {
        "ok": True,
        "backup": str(backup_dir),
        "backupMap": backup_map,
        "changed": changed,
        "runtimeChanged": runtime_changed,
        "reloaded": reloaded,
        "reloadError": reload_error,
        "dataDir": str(data_dir),
        "profile": str(profile_file),
        "group": group,
        "platform": "linux",
    }


def clash_needs_alignment(config: ClientConfig) -> bool:
    """True when any persisted Clash layer is not already aligned."""
    if yaml is None:
        log.debug("clash alignment probe skipped: PyYAML not installed")
        return False
    try:
        data_dir = verge_data_dir()
        profiles_path = data_dir / "profiles.yaml"
        if not profiles_path.exists():
            return False
        profiles = _load_yaml(profiles_path)
        items = [item for item in (profiles.get("items") or []) if isinstance(item, dict)]
        current = next((item for item in items if str(item.get("uid") or "") == str(profiles.get("current") or "")), None)
        if current is None:
            return True
        option = current.get("option") if isinstance(current.get("option"), dict) else {}
        if option.get("allow_auto_update") or int(option.get("update_interval") or 0) != 0:
            return True
        profile_file = data_dir / "profiles" / str(current.get("file") or f"{current.get('uid')}.yaml")
        sub = _load_yaml(profile_file)
        if not sub:
            return False
        if sub.get("find-process-mode") != "strict" or sub.get("ipv6") is not False:
            return True
        dns = sub.get("dns") if isinstance(sub.get("dns"), dict) else {}
        if dns.get("ipv6") is not False or (dns.get("nameserver-policy") or {}).get("geosite:cn") != "system":
            return True
        rules = [r for r in (sub.get("rules") or []) if isinstance(r, str)]
        if not rules or not rules[0].startswith("PROCESS-NAME,claude-desktop,"):
            return True
        if any("claude.exe" in r for r in rules):
            return True
        merge_uid = str(option.get("merge") or "")
        merge = _load_yaml(data_dir / "profiles" / f"{merge_uid}.yaml") if merge_uid else {}
        if merge and ((merge.get("tun") or {}).get("strict-route") is not True or (merge.get("tun") or {}).get("ipv6") is not False):
            return True
        base = _load_yaml(data_dir / "config.yaml")
        if base and ((base.get("tun") or {}).get("strict-route") is not True or (base.get("tun") or {}).get("ipv6") is not False):
            return True
        runtime = runtime_config_path()
        if runtime.exists():
            rt = _load_yaml(runtime)
            if rt and ((rt.get("tun") or {}).get("strict-route") is not True or (rt.get("tun") or {}).get("ipv6") is not False):
                return True
    except Exception as exc:  # noqa: BLE001
        log.warning("clash alignment probe failed: %s", exc)
        return False
    return False
