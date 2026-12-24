from __future__ import annotations

import json
import os
import platform
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from cec_linux.config import ClientConfig, bundle_root
from cec_linux.logs import get_logger
from cec_linux.models import CheckItem
from cec_linux.util import read_json, read_text, sysroot, user_home

log = get_logger("clash")


class ClashError(RuntimeError):
    pass


def _yaml_scalar(text: str, key: str) -> str:
    match = re.search(rf"(?m)^\s*{re.escape(key)}\s*:\s*(.*?)\s*$", text)
    if not match:
        return ""
    value = match.group(1).split(" #", 1)[0].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value


def _verge_data_dir() -> Path:
    return user_home() / ".local" / "share" / "io.github.clash-verge-rev.clash-verge-rev"


def _candidate_configs(config: ClientConfig) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if config.clash_controller != "auto":
        candidates.append({
            "controller": config.clash_controller,
            "secret": "" if config.clash_secret == "auto" else config.clash_secret,
            "proxyPort": config.proxy_port,
        })
    roots = {Path.cwd(), bundle_root(), bundle_root().parent, user_home(), Path.home()}
    for root in roots:
        data = read_json(root / "guardian.config.json", None)
        if data:
            candidates.append({
                "controller": data.get("controller", ""),
                "secret": data.get("secret", ""),
                "proxyPort": data.get("proxyPort", config.proxy_port),
            })

    # Clash Verge Rev data dir (same layout as macOS): verge.yaml + runtime config
    verge_dir = _verge_data_dir()
    for name in ("verge.yaml", "clash-verge.yaml", "config.yaml"):
        path = verge_dir / name
        text = read_text(path)
        if text:
            candidates.append({
                "controller": _yaml_scalar(text, "external-controller"),
                "secret": _yaml_scalar(text, "secret"),
                "proxyPort": int(_yaml_scalar(text, "mixed-port") or _yaml_scalar(text, "port") or config.proxy_port),
            })
    runtime_candidates = [
        verge_dir / "runtime" / "config.yaml",
        user_home() / ".config" / "clash" / "config.yaml",
        user_home() / ".config" / "mihomo" / "config.yaml",
        user_home() / ".config" / "clash-verge" / "config.yaml",
        Path("/etc/mihomo/config.yaml"),
    ]
    for path in runtime_candidates:
        text = read_text(path)
        if not text:
            continue
        candidates.append({
            "controller": _yaml_scalar(text, "external-controller"),
            "secret": _yaml_scalar(text, "secret"),
            "proxyPort": int(_yaml_scalar(text, "mixed-port") or _yaml_scalar(text, "port") or config.proxy_port),
        })
    candidates.append({"controller": "127.0.0.1:9097", "secret": "", "proxyPort": config.proxy_port})
    candidates.append({"controller": "127.0.0.1:9090", "secret": "", "proxyPort": config.proxy_port})

    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()
    for item in candidates:
        controller = str(item.get("controller") or "").removeprefix("http://").removeprefix("https://").removesuffix("/")
        if not controller:
            continue
        key = (controller, str(item.get("secret") or ""), int(item.get("proxyPort") or config.proxy_port))
        if key in seen:
            continue
        seen.add(key)
        item["controller"] = controller
        unique.append(item)
    return unique


def candidate_configs(config: ClientConfig) -> list[dict[str, Any]]:
    """Public alias used by diagnostics."""
    return _candidate_configs(config)


class ClashClient:
    def __init__(self, controller: str, secret: str, proxy_port: int, group: str, timeout: int = 10):
        self.controller = controller.removeprefix("http://").removesuffix("/")
        self.secret = secret
        self.proxy_port = int(proxy_port)
        self.group = group
        self.timeout = timeout

    @classmethod
    def discover(cls, config: ClientConfig) -> "ClashClient":
        errors: list[str] = []
        candidates = _candidate_configs(config)
        log.debug("clash discover: %d candidate(s): %s", len(candidates), [c["controller"] for c in candidates])
        for candidate in candidates:
            client = cls(
                candidate["controller"],
                str(candidate.get("secret") or ""),
                int(candidate.get("proxyPort") or config.proxy_port),
                config.group,
                config.request_timeout_sec,
            )
            try:
                client.get_json("/configs")
                log.info("clash controller connected: %s (proxyPort=%s)", client.controller, client.proxy_port)
                return client
            except ClashError as exc:
                errors.append(str(exc))
                log.debug("clash candidate failed: %s -> %s", candidate["controller"], exc)
        log.error("clash controller not reachable; last error: %s", errors[-1] if errors else "-")
        raise ClashError(
            "无法连接 Clash 控制器。请确认 Clash Verge/mihomo 正在运行、外部控制器已开启，并检查配置。"
            + ("；" + errors[-1] if errors else "")
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "ClaudeEnvClient-Linux/0.1"}
        if self.secret:
            headers["Authorization"] = "Bearer " + self.secret
        return headers

    def get_json(self, path: str) -> dict[str, Any]:
        url = f"http://{self.controller}{path}"
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            raise ClashError(f"Clash API {path} 请求失败：{exc}") from exc

    def trace(self) -> dict[str, str]:
        proxy = f"http://127.0.0.1:{self.proxy_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        request = urllib.request.Request(
            "https://claude.ai/cdn-cgi/trace", headers={"User-Agent": "ClaudeEnvClient-Linux/0.1"}
        )
        try:
            with opener.open(request, timeout=self.timeout) as response:
                text = response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ClashError(f"出口检测失败：{exc}") from exc
        values: dict[str, str] = {}
        for line in text.splitlines():
            if line.startswith("ip="):
                values["ip"] = line[3:].strip()
            elif line.startswith("loc="):
                values["country"] = line[4:].strip().upper()
        if not values.get("country"):
            raise ClashError("出口检测未返回明确国家代码，已停止配置。")
        return values

    def probe(self) -> dict[str, Any]:
        runtime = self.get_json("/configs")
        if runtime.get("mode") != "rule":
            raise ClashError(f"Clash 当前模式为 {runtime.get('mode')!r}，必须先切换到 rule。")
        group_path = "/proxies/" + urllib.parse.quote(self.group, safe="")
        group = self.get_json(group_path)
        current_node = str(group.get("now") or "")
        if not current_node:
            raise ClashError(f"Clash 分组 {self.group!r} 没有当前选中节点。")
        trace = self.trace()
        chain_verified = False
        observed_chains: list[list[str]] = []
        try:
            connections = self.get_json("/connections").get("connections", [])
            for connection in connections:
                metadata = connection.get("metadata") or {}
                host = str(metadata.get("host") or "")
                if "claude.ai" not in host:
                    continue
                chains = [str(x) for x in (connection.get("chains") or [])]
                if chains:
                    observed_chains.append(chains)
                if self.group in chains:
                    chain_verified = True
                    break
        except ClashError:
            pass
        log.info(
            "clash probe: mode=%s group=%s node=%s country=%s ip=%s chainVerified=%s",
            runtime.get("mode"), self.group, current_node, trace.get("country"), trace.get("ip", ""), chain_verified,
        )
        return {
            "controller": self.controller,
            "proxyPort": self.proxy_port,
            "mode": runtime.get("mode"),
            "group": self.group,
            "currentNode": current_node,
            "exitIp": trace.get("ip", ""),
            "country": trace["country"],
            "chainVerified": chain_verified,
            "observedChains": observed_chains[:3],
            "tun": runtime.get("tun") or {},
        }


def preflight(config: ClientConfig) -> dict[str, Any]:
    is_linux = platform.system() == "Linux"
    checks = [
        CheckItem("os", "pass" if is_linux else "warn", f"操作系统：{platform.platform()}"),
    ]
    if not is_linux:
        checks.append(CheckItem("platform", "warn", "当前不是 Linux；预检/应用在 Linux 上才有意义。"))

    # Browser policy directories (deb/rpm installs); flatpak/snap have none.
    policy_bases = {
        "chrome": Path("/etc/opt/chrome"),
        "chromium": Path("/etc/chromium"),
        "edge": Path("/etc/opt/edge"),
    }
    root = sysroot()
    installed = {name: str(root / base.relative_to("/")) for name, base in policy_bases.items() if (root / base.relative_to("/")).exists()}
    checks.append(CheckItem(
        "browsers",
        "pass" if installed else "warn",
        "检测到浏览器策略目录：" + (", ".join(installed) if installed else "无（Chrome/Chromium/Edge 项将被跳过）"),
    ))
    result: dict[str, Any] = {
        "checks": [item.to_dict() for item in checks],
        "browsers": installed,
        "extensionConfigured": config.extension_id_valid(),
        "clash": None,
    }
    try:
        clash = ClashClient.discover(config)
        result["clash"] = clash.probe()
        result["checks"].append(CheckItem(
            "clash",
            "pass",
            f"{clash.group} → {result['clash']['currentNode']}；出口 {result['clash']['country']}",
            {"chainVerified": result["clash"]["chainVerified"]},
        ).to_dict())
        if not result["clash"]["chainVerified"]:
            result["checks"].append(CheckItem("chain", "warn", "连接快照未捕获 Claude 链路，将在应用前再次检查。").to_dict())
    except ClashError as exc:
        result["error"] = str(exc)
        result["checks"].append(CheckItem("clash", "fail", str(exc)).to_dict())
    result["ok"] = not any(item["status"] == "fail" for item in result["checks"])
    return result
