from __future__ import annotations

"""Clash DNS leak-prevention alignment for Windows (Clash Verge Rev).

Mirrors linux-client/cec_linux/clash_align.py, adapted to Clash Verge Rev on
Windows:

  * profile (subscription) YAML: fake-ip DNS + split policy + tun hardening
  * merge (profile enhancement) YAML: same DNS/tun fields so a subscription
    update cannot silently drop them
  * dns_config.yaml (Verge global DNS override): align nameserver/policy so
    enabling DNS override cannot leak to #PROXY / other groups
  * service runtime config (or clash-verge.yaml in sidecar mode): applied
    immediately and reloaded through the Clash controller API
  * profiles.yaml: disable auto-update for the current subscription

All modified files are backed up under %LOCALAPPDATA%\\ClaudeEnvClient\\backups
and restored by engine rollback.
"""

import datetime as _dt
import ipaddress
import json
import os
import shutil
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from client.config import ClientConfig, local_root

try:  # optional at import time so --self-test can report a clear error
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None  # type: ignore

VERGE_APP_ID = "io.github.clash-verge-rev.clash-verge-rev"
DOH_TEMPLATE = "https://1.1.1.1/dns-query#{group}"
FAKE_IP_RANGE = "198.18.0.1/16"
FAKE_IP_NETWORK = "198.18.0.0/16"
CN_DNS = ["223.5.5.5", "119.29.29.29"]

FAKE_IP_FILTER_DEFAULT = [
    "*.lan", "*.local", "*.arpa", "time.*.com", "ntp.*.com",
    "+.market.xiaomi.com", "localhost.ptlogin2.qq.com",
    "*.msftncsi.com", "www.msftconnecttest.com",
]

# Domains that must be resolved from the exit country through the exit group.
ANTHROPIC_DOMAINS = [
    "+.anthropic.com",
    "+.claude.ai",
    "+.claude.com",
    "+.claudeusercontent.com",
    "+.clau.de",
    "+.statsig.com",
    "+.statsigapi.net",
    "anthropic.auth0.com",
    "anthropic.com.cdn.cloudflare.net",
    "servd-anthropic-website.b-cdn.net",
]


class DnsAlignError(RuntimeError):
    pass


def _require_yaml() -> None:
    if yaml is None:
        raise DnsAlignError("需要 PyYAML：请执行 python -m pip install -r requirements.txt")


def verge_data_dir() -> Path:
    override = os.environ.get("CLAUDE_ENV_VERGE_DIR")
    if override:
        return Path(override)
    app_data = os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))
    return Path(app_data) / VERGE_APP_ID


def runtime_config_path() -> Path | None:
    override = os.environ.get("CLAUDE_ENV_RUNTIME_CONFIG")
    if override:
        return Path(override)
    program_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    root = program_data / "clash-verge-service" / "users"
    if not root.exists():
        return None
    candidates = [p for p in root.glob("*/runtime/config.yaml") if p.exists()]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path or not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    if not text.strip():
        return {}
    data = yaml.safe_load(text)
    return data if isinstance(data, dict) else {}


def _dump_yaml(data: dict[str, Any]) -> str:
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)


def _write_yaml(path: Path, data: dict[str, Any], header: str = "") -> None:
    _require_yaml()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (header + _dump_yaml(data)) if header else _dump_yaml(data)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _policy_value_has(value: Any, expected: str) -> bool:
    return any(str(item).strip() == expected for item in _as_list(value))


def doh_url(group: str) -> str:
    return DOH_TEMPLATE.format(group=group)


def dns_block(existing: dict[str, Any] | None, group: str = "Claude") -> dict[str, Any]:
    """Canonical DNS block: fake-ip + CN via system + AI/others via exit-group DoH."""
    existing = existing if isinstance(existing, dict) else {}
    doh = doh_url(group)
    policy: dict[str, Any] = {
        "geosite:cn": ["system"],
        "geosite:anthropic": [doh],
    }
    for domain in ANTHROPIC_DOMAINS:
        policy[domain] = [doh]
    block: dict[str, Any] = {
        "enable": True,
        "listen": "127.0.0.1:1053",
        "enhanced-mode": "fake-ip",
        "fake-ip-range": FAKE_IP_RANGE,
        "ipv6": False,
        "respect-rules": False,
        "default-nameserver": list(CN_DNS),
        "nameserver": [doh],
        "nameserver-policy": policy,
        "direct-nameserver": ["system"],
        "direct-nameserver-follow-policy": False,
        "proxy-server-nameserver": list(CN_DNS),
        "fake-ip-filter": list(existing.get("fake-ip-filter") or FAKE_IP_FILTER_DEFAULT),
        "hosts": existing.get("hosts") if isinstance(existing.get("hosts"), dict) else {},
    }
    for key in ("fake-ip-filter-mode", "prefer-h3", "use-hosts", "use-system-hosts"):
        if key in existing:
            block[key] = existing[key]
    return block


def dns_matches(dns: Any, group: str = "Claude") -> bool:
    if not isinstance(dns, dict):
        return False
    doh = doh_url(group)
    if dns.get("enable") is not True:
        return False
    if str(dns.get("enhanced-mode") or "").strip() != "fake-ip":
        return False
    if dns.get("ipv6") is not False:
        return False
    if str(dns.get("fake-ip-range") or "").strip() != FAKE_IP_RANGE:
        return False
    nameserver = [str(item).strip() for item in _as_list(dns.get("nameserver"))]
    if doh not in nameserver:
        return False
    policy = dns.get("nameserver-policy")
    if not isinstance(policy, dict):
        return False
    if not _policy_value_has(policy.get("geosite:cn"), "system"):
        return False
    if not _policy_value_has(policy.get("geosite:anthropic"), doh):
        return False
    if not _policy_value_has(policy.get("+.anthropic.com"), doh):
        return False
    default_ns = {str(item).strip() for item in _as_list(dns.get("default-nameserver"))}
    if not set(CN_DNS) <= default_ns:
        return False
    proxy_ns = {str(item).strip() for item in _as_list(dns.get("proxy-server-nameserver"))}
    if not set(CN_DNS) <= proxy_ns:
        return False
    direct_ns = [str(item).strip() for item in _as_list(dns.get("direct-nameserver"))]
    if "system" not in direct_ns:
        return False
    if dns.get("direct-nameserver-follow-policy") not in (False, None):
        return False
    return True


def _hijack_ok(tun: dict[str, Any]) -> bool:
    hijack = [str(item).strip().lower() for item in _as_list(tun.get("dns-hijack"))]
    return any(item in ("any:53", "0.0.0.0:53") for item in hijack)


def tun_matches(tun: Any, require_enabled: bool = False) -> bool:
    if not isinstance(tun, dict):
        return False
    if tun.get("ipv6") is not False:
        return False
    if tun.get("strict-route") is not True:
        return False
    if not _hijack_ok(tun):
        return False
    if require_enabled and tun.get("enable") is not True:
        return False
    return True


def apply_dns_fields(config: dict[str, Any], group: str = "Claude") -> None:
    existing = config.get("dns") if isinstance(config.get("dns"), dict) else {}
    config["ipv6"] = False
    config["find-process-mode"] = "strict"
    config["dns"] = dns_block(existing, group)
    tun = config.get("tun") if isinstance(config.get("tun"), dict) else {}
    tun["ipv6"] = False
    tun["strict-route"] = True
    hijack = [str(item) for item in _as_list(tun.get("dns-hijack"))]
    if not any(item.lower() in ("any:53", "0.0.0.0:53") for item in hijack):
        hijack.append("any:53")
    tun["dns-hijack"] = hijack
    config["tun"] = tun


def layer_matches(data: Any, group: str = "Claude", require_tun_enabled: bool = False) -> bool:
    if not isinstance(data, dict):
        return False
    if data.get("ipv6") is not False:
        return False
    if str(data.get("find-process-mode") or "").strip() != "strict":
        return False
    if not dns_matches(data.get("dns"), group):
        return False
    if not tun_matches(data.get("tun"), require_enabled=require_tun_enabled):
        return False
    return True


@dataclass
class DnsLayers:
    data_dir: Path
    profiles_path: Path
    profiles: dict[str, Any]
    current_uid: str
    current_item: dict[str, Any]
    profile_file: Path
    merge_file: Path | None
    dns_config_file: Path
    runtime_file: Path | None
    sidecar_runtime: bool


def load_layers() -> DnsLayers:
    _require_yaml()
    data_dir = verge_data_dir()
    profiles_path = data_dir / "profiles.yaml"
    if not profiles_path.exists():
        raise DnsAlignError(f"未找到 Clash Verge 配置：{profiles_path}")
    profiles = _load_yaml(profiles_path)
    current_uid = str(profiles.get("current") or "")
    items = [item for item in (profiles.get("items") or []) if isinstance(item, dict)]
    current_item = next((item for item in items if str(item.get("uid") or "") == current_uid), None)
    if current_item is None:
        raise DnsAlignError(f"profiles.yaml 中没有当前订阅 {current_uid!r}")
    profile_file = data_dir / "profiles" / str(current_item.get("file") or f"{current_uid}.yaml")
    option = current_item.get("option") if isinstance(current_item.get("option"), dict) else {}
    merge_uid = str(option.get("merge") or "")
    merge_file = (data_dir / "profiles" / f"{merge_uid}.yaml") if merge_uid else None
    runtime_file = runtime_config_path()
    sidecar_runtime = False
    if runtime_file is None:
        candidate = data_dir / "clash-verge.yaml"
        if candidate.exists():
            runtime_file = candidate
            sidecar_runtime = True
    return DnsLayers(
        data_dir=data_dir,
        profiles_path=profiles_path,
        profiles=profiles,
        current_uid=current_uid,
        current_item=current_item,
        profile_file=profile_file,
        merge_file=merge_file,
        dns_config_file=data_dir / "dns_config.yaml",
        runtime_file=runtime_file,
        sidecar_runtime=sidecar_runtime,
    )


def _dns_config_aligned(data: dict[str, Any], group: str) -> bool:
    return dns_matches(data.get("dns"), group)


def _align_dns_config(data: dict[str, Any], group: str) -> dict[str, Any]:
    existing = data.get("dns") if isinstance(data.get("dns"), dict) else {}
    data["dns"] = dns_block(existing, group)
    return data


def _runtime_tun_enabled(path: Path | None) -> bool:
    if not path or not path.exists():
        return False
    data = _load_yaml(path)
    tun = data.get("tun") if isinstance(data.get("tun"), dict) else {}
    return tun.get("enable") is True


def dns_status(config: ClientConfig, include_live: bool = False) -> dict[str, Any]:
    """Read-only inspection of every persisted DNS layer."""
    group = config.group
    result: dict[str, Any] = {
        "ok": True,
        "aligned": False,
        "group": group,
        "issues": [],
        "warnings": [],
    }
    try:
        layers = load_layers()
    except Exception as exc:  # noqa: BLE001
        result["ok"] = False
        result["error"] = str(exc)
        if include_live:
            result["live"] = live_dns_check()
        return result

    issues: list[str] = result["issues"]
    option = layers.current_item.get("option") if isinstance(layers.current_item.get("option"), dict) else {}
    if option.get("allow_auto_update") or int(option.get("update_interval") or 0) != 0:
        issues.append("当前订阅未关闭自动更新（更新后可能覆盖 DNS/规则）")

    profile_data = _load_yaml(layers.profile_file)
    if not layer_matches(profile_data, group):
        issues.append("当前订阅 DNS/TUN 段未对齐（fake-ip + geosite:cn→system + 分组 DoH）")

    if layers.merge_file is not None:
        merge_data = _load_yaml(layers.merge_file)
        if not layer_matches(merge_data, group):
            issues.append("merge 文件未写入 DNS 防泄漏配置（订阅更新后会被覆盖）")
    else:
        result["warnings"].append("当前订阅未绑定 merge 文件，仅对齐订阅本身；订阅更新后需重跑。")

    if layers.dns_config_file.exists():
        dns_config = _load_yaml(layers.dns_config_file)
        if not _dns_config_aligned(dns_config, group):
            issues.append("Clash Verge 全局 DNS 配置（dns_config.yaml）未对齐，可能把 DNS 指向其他分组或真实 DNS")

    runtime_data: dict[str, Any] = {}
    if layers.runtime_file and layers.runtime_file.exists():
        runtime_data = _load_yaml(layers.runtime_file)
        if not layer_matches(runtime_data, group):
            issues.append("Clash 运行时配置 DNS/TUN 未对齐（正在生效的配置）")
    else:
        result["warnings"].append("未找到 Clash 运行时配置，重载后需重启 Clash 生效。")

    tun = runtime_data.get("tun") if isinstance(runtime_data.get("tun"), dict) else {}
    tun_enabled = tun.get("enable") is True
    if runtime_data and not tun_enabled:
        result["warnings"].append("Clash TUN 未开启：系统 DNS 不会被劫持到 Clash，仍可能泄露；请在 Clash Verge 开启 TUN 模式后重跑。")

    result.update({
        "aligned": not issues,
        "dataDir": str(layers.data_dir),
        "profileUid": layers.current_uid,
        "profileFile": str(layers.profile_file),
        "mergeFile": str(layers.merge_file) if layers.merge_file else "",
        "dnsConfigFile": str(layers.dns_config_file) if layers.dns_config_file.exists() else "",
        "runtimeFile": str(layers.runtime_file) if layers.runtime_file else "",
        "tunEnabled": tun_enabled,
    })
    if include_live:
        result["live"] = live_dns_check()
    return result


def dns_needs_alignment(config: ClientConfig) -> bool:
    status = dns_status(config)
    if not status.get("ok"):
        return False
    return not status.get("aligned")


def _backup(paths: list[Path | None], ts: str) -> tuple[Path, list[dict[str, str]]]:
    root = local_root() / "backups" / f"clash-dns-{ts}"
    root.mkdir(parents=True, exist_ok=True)
    mapping: list[dict[str, str]] = []
    index = 0
    for path in paths:
        if not path or not path.exists():
            continue
        target = root / f"{index:02d}-{path.name}"
        index += 1
        try:
            shutil.copy2(path, target)
            mapping.append({"path": str(path), "backup": str(target)})
        except OSError:
            pass
    return root, mapping


def _reload_clash(config: ClientConfig, runtime_file: Path) -> tuple[bool, str]:
    from client.clash import ClashClient

    try:
        client = ClashClient.discover(config)
        client.reload_config(runtime_file)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _align_layers(layers: DnsLayers, group: str, warnings: list[str]) -> tuple[list[str], bool, dict[str, Any]]:
    changed: list[str] = []

    # 1) profiles.yaml: disable auto-update for the current subscription
    profiles = json.loads(json.dumps(layers.profiles))
    items = [item for item in (profiles.get("items") or []) if isinstance(item, dict)]
    current = next((item for item in items if str(item.get("uid") or "") == layers.current_uid), None)
    if current is not None:
        option = current.get("option") if isinstance(current.get("option"), dict) else {}
        if option.get("allow_auto_update") is not False or int(option.get("update_interval") or 0) != 0:
            option["allow_auto_update"] = False
            option["update_interval"] = 0
            current["option"] = option
            _write_yaml(layers.profiles_path, profiles)
            changed.append(str(layers.profiles_path))

    # 2) subscription profile
    if layers.profile_file.exists():
        sub = _load_yaml(layers.profile_file)
        before = _dump_yaml(sub)
        apply_dns_fields(sub, group)
        if _dump_yaml(sub) != before:
            _write_yaml(layers.profile_file, sub, header="# Aligned by ClaudeEnvClient (DNS leak prevention)\n")
            changed.append(str(layers.profile_file))
    else:
        warnings.append(f"当前订阅文件不存在：{layers.profile_file}")

    # 3) merge (profile enhancement) file: survives subscription updates
    if layers.merge_file is not None:
        merge = _load_yaml(layers.merge_file)
        before = _dump_yaml(merge)
        apply_dns_fields(merge, group)
        if _dump_yaml(merge) != before:
            _write_yaml(layers.merge_file, merge, header="# Profile Enhancement Merge Template for Clash Verge\n")
            changed.append(str(layers.merge_file))
    else:
        warnings.append("当前订阅未绑定 merge 文件：仅对齐订阅与运行时，订阅更新后可能被覆盖。")

    # 4) Clash Verge global DNS override (dns_config.yaml)
    if layers.dns_config_file.exists():
        dns_config = _load_yaml(layers.dns_config_file)
        before = _dump_yaml(dns_config)
        _align_dns_config(dns_config, group)
        if _dump_yaml(dns_config) != before:
            _write_yaml(layers.dns_config_file, dns_config, header="# Clash Verge DNS Config (aligned by ClaudeEnvClient)\n")
            changed.append(str(layers.dns_config_file))

    # 5) service runtime config (or clash-verge.yaml sidecar snapshot)
    runtime_changed = False
    runtime_data: dict[str, Any] = {}
    if layers.runtime_file and layers.runtime_file.exists():
        runtime_data = _load_yaml(layers.runtime_file)
        if runtime_data:
            before = _dump_yaml(runtime_data)
            apply_dns_fields(runtime_data, group)
            if _dump_yaml(runtime_data) != before:
                _write_yaml(layers.runtime_file, runtime_data)
                runtime_changed = True
                changed.append(str(layers.runtime_file))
    else:
        warnings.append("未找到 Clash 运行时配置：DNS 配置已写入持久层，重启 Clash 后生效。")
    return changed, runtime_changed, runtime_data


def apply_dns_align(config: ClientConfig, reload_clash: bool = True) -> dict[str, Any]:
    """Align every persisted Clash Verge DNS layer (idempotent, with backups)."""
    _require_yaml()
    layers = load_layers()
    group = config.group
    ts = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    targets: list[Path | None] = [
        layers.profiles_path,
        layers.profile_file,
        layers.merge_file,
        layers.dns_config_file,
        layers.runtime_file,
    ]
    backup_dir, backup_map = _backup(targets, ts)
    warnings: list[str] = []
    try:
        changed, runtime_changed, runtime_data = _align_layers(layers, group, warnings)
    except Exception:
        for item in backup_map:
            try:
                shutil.copy2(item["backup"], item["path"])
            except OSError:
                pass
        raise

    reloaded = False
    reload_error = ""
    if reload_clash and runtime_changed and layers.runtime_file:
        reloaded, reload_error = _reload_clash(config, layers.runtime_file)

    tun_enabled = bool(runtime_data.get("tun", {}).get("enable")) if isinstance(runtime_data.get("tun"), dict) else False
    if runtime_data and not tun_enabled:
        warnings.append("Clash TUN 未开启：系统 DNS 不会被劫持到 Clash，仍可能泄露；请在 Clash Verge 开启 TUN 模式后重跑。")

    result: dict[str, Any] = {
        "ok": not reload_error,
        "backup": str(backup_dir),
        "backupMap": backup_map,
        "changed": changed,
        "runtimeChanged": runtime_changed,
        "reloaded": reloaded,
        "reloadError": reload_error,
        "warnings": warnings,
        "group": group,
        "dataDir": str(layers.data_dir),
        "profileUid": layers.current_uid,
        "profileFile": str(layers.profile_file),
        "mergeFile": str(layers.merge_file) if layers.merge_file else "",
        "runtimeFile": str(layers.runtime_file) if layers.runtime_file else "",
        "tunEnabled": tun_enabled,
    }
    if reloaded:
        result["live"] = live_dns_check()
    return result


def restore_dns(data: dict[str, Any] | None, config: ClientConfig | None = None) -> list[str]:
    """Restore files saved by apply_dns_align (engine rollback)."""
    errors: list[str] = []
    restored_runtime = ""
    for item in (data or {}).get("backupMap") or []:
        if not isinstance(item, dict):
            continue
        src = Path(str(item.get("backup") or ""))
        dst = Path(str(item.get("path") or ""))
        if not src.exists() or not str(dst):
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        except OSError as exc:
            errors.append(f"{dst}: {exc}")
            continue
        if dst.name == "clash-verge.yaml" or dst.parent.name == "runtime":
            restored_runtime = str(dst)
    if restored_runtime and config is not None:
        reloaded, error = _reload_clash(config, Path(restored_runtime))
        if not reloaded:
            errors.append(f"回滚后重载 Clash 失败：{error}")
    return errors


def classify_dns_ip(ip: str) -> bool:
    """True when the address belongs to the fake-ip range (DNS went through Clash)."""
    try:
        return ipaddress.ip_address(ip) in ipaddress.ip_network(FAKE_IP_NETWORK)
    except ValueError:
        return False


def live_dns_check(host: str = "claude.ai") -> dict[str, Any]:
    """Resolve a Claude domain through the system resolver; fake-ip => hijacked."""
    try:
        infos = socket.getaddrinfo(host, 443, socket.AF_INET)
        ips = sorted({str(info[4][0]) for info in infos})
    except OSError as exc:
        return {"ok": False, "host": host, "ips": [], "fakeIp": False, "error": str(exc)}
    fake = [ip for ip in ips if classify_dns_ip(ip)]
    return {
        "ok": bool(fake),
        "host": host,
        "ips": ips,
        "fakeIp": bool(fake),
        "fakeIps": fake,
    }
