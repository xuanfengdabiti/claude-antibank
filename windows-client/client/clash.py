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

from client.config import ClientConfig, bundle_root
from client.models import CheckItem
from client.util import read_json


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


def _candidate_configs(config: ClientConfig) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if config.clash_controller != "auto":
        candidates.append({
            "controller": config.clash_controller,
            "secret": "" if config.clash_secret == "auto" else config.clash_secret,
            "proxyPort": config.proxy_port,
        })
    roots = {Path.cwd(), bundle_root(), Path(__file__).resolve().parent}
    try:
        roots.add(Path(__file__).resolve().parents[2])
    except IndexError:
        pass
    for root in roots:
        guardian = root / "guardian.config.json"
        data = read_json(guardian, None)
        if data:
            candidates.append({
                "controller": data.get("controller", ""),
                "secret": data.get("secret", ""),
                "proxyPort": data.get("proxyPort", config.proxy_port),
            })
    program_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    runtime_root = program_data / "clash-verge-service" / "users"
    if runtime_root.exists():
        runtimes = sorted(runtime_root.glob("*/runtime/config.yaml"), key=lambda p: p.stat().st_mtime, reverse=True)
        for runtime in runtimes[:3]:
            try:
                text = runtime.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            mixed = _yaml_scalar(text, "mixed-port")
            port = _yaml_scalar(text, "port")
            candidates.append({
                "controller": _yaml_scalar(text, "external-controller"),
                "secret": _yaml_scalar(text, "secret"),
                "proxyPort": int(mixed or port or config.proxy_port),
            })
    app_data = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    verge = app_data / "io.github.clash-verge-rev.clash-verge-rev" / "verge.yaml"
    if verge.exists():
        text = verge.read_text(encoding="utf-8-sig", errors="replace")
        candidates.append({
            "controller": _yaml_scalar(text, "external-controller"),
            "secret": _yaml_scalar(text, "secret"),
            "proxyPort": config.proxy_port,
        })
    candidates.append({"controller": "127.0.0.1:9097", "secret": "", "proxyPort": config.proxy_port})
    candidates.append({"controller": "127.0.0.1:9090", "secret": "", "proxyPort": config.proxy_port})
    unique = []
    seen = set()
    for item in candidates:
        controller = str(item.get("controller") or "").removeprefix("http://").removesuffix("/")
        if not controller:
            continue
        key = (controller, item.get("secret", ""), int(item.get("proxyPort", config.proxy_port)))
        if key in seen:
            continue
        seen.add(key)
        item["controller"] = controller
        unique.append(item)
    return unique


class ClashClient:
    def __init__(self, controller: str, secret: str, proxy_port: int, group: str, timeout: int = 10):
        self.controller = controller.removeprefix("http://").removesuffix("/")
        self.secret = secret
        self.proxy_port = int(proxy_port)
        self.group = group
        self.timeout = timeout

    @classmethod
    def discover(cls, config: ClientConfig) -> "ClashClient":
        errors = []
        for candidate in _candidate_configs(config):
            client = cls(
                candidate["controller"],
                str(candidate.get("secret") or ""),
                int(candidate.get("proxyPort") or config.proxy_port),
                config.group,
                config.request_timeout_sec,
            )
            try:
                client.get_json("/configs")
                return client
            except ClashError as exc:
                errors.append(str(exc))
        raise ClashError("无法连接 Clash 控制器。请确认 Verge 正在运行、外部控制器已开启，并检查配置。" + ("；" + errors[-1] if errors else ""))

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "ClaudeEnvClient/0.1"}
        if self.secret:
            headers["Authorization"] = "Bearer " + self.secret
        return headers

    def get_json(self, path: str) -> dict[str, Any]:
        url = f"http://{self.controller}{path}"
        request = urllib.request.Request(url, headers=self._headers())
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ClashError(f"Clash API {path} 请求失败：{exc}") from exc

    def request_json(self, method: str, path: str, body: bytes | None = None) -> dict[str, Any]:
        url = f"http://{self.controller}{path}"
        headers = self._headers()
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise ClashError(f"Clash API {method} {path} 请求失败：{exc}") from exc

    def reload_config(self, config_path: Path | str) -> None:
        """Ask the running core to reload the given runtime config file."""
        body = json.dumps({"path": str(config_path)}).encode("utf-8")
        self.request_json("PUT", "/configs?force=true", body)

    def trace(self) -> dict[str, str]:
        proxy = f"http://127.0.0.1:{self.proxy_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        request = urllib.request.Request("https://claude.ai/cdn-cgi/trace", headers={"User-Agent": "ClaudeEnvClient/0.1"})
        try:
            with opener.open(request, timeout=self.timeout) as response:
                text = response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError) as exc:
            raise ClashError(f"出口检测失败：{exc}") from exc
        values = {}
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
        observed_chains = []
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
    checks = [
        CheckItem("os", "pass" if os.name == "nt" else "fail", f"操作系统：{platform.platform()}"),
    ]
    chrome_candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    chrome = next((str(path) for path in chrome_candidates if path.exists()), "")
    checks.append(CheckItem("chrome", "pass" if chrome else "fail", "Chrome：" + (chrome or "未找到")))
    result: dict[str, Any] = {
        "checks": [item.to_dict() for item in checks],
        "chromePath": chrome,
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
