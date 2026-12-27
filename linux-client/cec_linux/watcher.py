"""Event-driven egress guard (Linux).

No polling loop for detection: every decision is triggered by a kernel or
socket event.

  1. netlink proc connector (CN_IDX_PROC)  — FORK/EXEC/COMM/EXIT events from the
     kernel; a guarded process (Claude desktop, Claude Code CLI, Agentero or any
     of its descendants) is seen the moment it starts, and the environment is
     verified right then (fail-closed: unverifiable = block).
  2. rtnetlink (link/route/addr)           — interface loses carrier or default
     route disappears -> verify immediately; link/route comes back -> unblock
     once healthy again.
  3. mihomo WebSocket /connections         — a guarded process opens a
     connection whose chain does not contain the exit group -> block now; any
     guarded connection activity triggers a trace check.
  4. mihomo WebSocket /logs?level=warning  — dial failures for the exit group /
     Anthropic hosts -> block after dialFailThreshold failures in the window.
  5. WebSocket disconnect > wsDeadSec while a guarded process runs -> block
     (the controller cannot be verified = fail-closed).

A low-frequency reconcile sweep (reconcileSec, default 10s) is only a safety
net in case the kernel lacks the proc connector or an event was dropped; it is
not the detection path.  If the proc connector is unavailable the sweep falls
back to a faster interval so behaviour degrades gracefully.
"""
from __future__ import annotations

import base64
import errno
import http.client
import ipaddress
import json
import os
import selectors
import signal
import socket
import struct
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from cec_linux.config import bundle_root
from cec_linux.clash import _UnixSocketHTTPConnection, controller_parts
from cec_linux.logs import get_logger
from cec_linux.util import read_json

log = get_logger("watch")

# ------------------------------------------------------------------ constants

NETLINK_ROUTE = 0
NETLINK_CONNECTOR = 11
CN_IDX_PROC = 1
CN_VAL_PROC = 1
PROC_CN_MCAST_LISTEN = 1
NLMSG_DONE = 3
PROC_EVENT_FORK = 0x00000001
PROC_EVENT_EXEC = 0x00000002
PROC_EVENT_COMM = 0x00000200
PROC_EVENT_EXIT = 0x80000000

RTM_NEWLINK = 16
RTM_DELLINK = 17
RTM_NEWADDR = 20
RTM_DELADDR = 21
RTM_NEWROUTE = 24
RTM_DELROUTE = 25
IFF_UP = 0x1
IFF_RUNNING = 0x40

RTMGRP_LINK = 0x1
RTMGRP_IPV4_ROUTE = 0x40
RTMGRP_IPV6_ROUTE = 0x400
RTMGRP_IPV4_IFADDR = 0x10
RTMGRP_IPV6_IFADDR = 0x100
ROUTE_GROUPS = RTMGRP_LINK | RTMGRP_IPV4_ROUTE | RTMGRP_IPV6_ROUTE | RTMGRP_IPV4_IFADDR | RTMGRP_IPV6_IFADDR

NODE_LIKE_COMMS = {"node", "nodejs", "claude", "claude-code", "bun"}
SELF_CMD_MARKERS = (
    "guard.sh",
    "watchdog.sh",
    "block.sh",
    "claude-ws-watch",
    "cec_linux/watcher.py",
    "cec_linux\\watcher.py",
    "cec_linux/watcher",
    "cec diagnose",
    "cec watch",
)
ANTHROPIC_HOSTS = (
    "claude.ai",
    "anthropic.com",
    "claude.com",
    "claudeusercontent.com",
    "clau.de",
    "claudemcpclient.com",
    "claudemcpcontent.com",
    "anthropic.auth0.com",
)
# Hosts actually resolved for the destination block.  The static CIDRs below
# cover the rest even when DNS fails or TUN fake-IP hides the real address.
ANTHROPIC_RESOLVE_HOSTS = ("claude.ai", "api.anthropic.com", "claude.com", "claudeusercontent.com")
DEFAULT_BLOCK_CIDRS = ("160.79.104.0/21", "2607:6bc0::/32")
DIAL_ERROR_WORDS = ("error", "timeout", "refused", "failed", "reset", "no route", "unreachable", "eof")


# -------------------------------------------------------------------- config


def _as_list(value: Any, default: list[str]) -> list[str]:
    if value is None or value == "":
        return list(default)
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return list(default)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class GuardConfig:
    controller: str = "auto"
    secret: str = ""
    group: str = "Claude"
    proxy_port: int = 7897
    expect_country: str = "GB"
    claude_procs: list[str] = field(default_factory=lambda: ["claude", "claude-desktop"])
    claude_cmd_patterns: list[str] = field(default_factory=lambda: ["@anthropic-ai/claude-code", "claude-code/cli.js"])
    client_procs: list[str] = field(default_factory=lambda: ["agentero", "Agentero"])
    # Fail-closed by default: a guarded process may not run when the exit
    # cannot be verified (trace timeout counts as a soft failure).
    strict_network: bool = True
    require_tun: bool = False
    allow_root: bool = False
    block_mode: str = "dest"
    block_cidrs: list[str] = field(default_factory=lambda: list(DEFAULT_BLOCK_CIDRS))
    resolve_timeout_sec: float = 2.0
    controller_auto: bool = False
    fail_threshold: int = 2
    ok_threshold: int = 2
    trace_timeout_sec: float = 3.0
    trace_min_interval_sec: float = 1.0
    dial_fail_window_sec: float = 10.0
    dial_fail_threshold: int = 2
    ws_dead_sec: float = 3.0
    blocked_recheck_sec: float = 3.0
    reconcile_sec: float = 10.0
    ws_reconnect_sec: float = 2.0
    exit_ip: str = ""
    exit_port: int = 0
    dry: bool = False

    def __post_init__(self) -> None:
        self.controller = self.controller.removeprefix("http://").removeprefix("https://").rstrip("/")
        self.expect_country = self.expect_country.upper()
        self.block_mode = self.block_mode if self.block_mode in ("dest", "full") else "dest"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, dry: bool | None = None) -> "GuardConfig":
        raw = data or {}
        cfg = cls(
            controller=str(raw.get("controller") or cls.controller).removeprefix("http://").removeprefix("https://").rstrip("/"),
            secret=str(raw.get("secret") or ""),
            group=str(raw.get("group") or cls.group),
            proxy_port=int(raw.get("proxyPort") or cls.proxy_port),
            expect_country=str(raw.get("expectCountry") or cls.expect_country).upper(),
            claude_procs=_as_list(raw.get("claudeProcs") or raw.get("claudeProc"), ["claude", "claude-desktop"]),
            claude_cmd_patterns=_as_list(
                raw.get("claudeCmdPatterns"),
                ["@anthropic-ai/claude-code", "claude-code/cli.js"],
            ),
            client_procs=_as_list(raw.get("clientProcs"), ["agentero", "Agentero"]),
            strict_network=_as_bool(raw.get("strictNetwork"), True),
            require_tun=_as_bool(raw.get("requireTun"), False),
            allow_root=_as_bool(raw.get("allowRoot"), False),
            block_mode=str(raw.get("blockMode") or "dest").strip().lower(),
            block_cidrs=_as_list(raw.get("blockCidrs"), list(DEFAULT_BLOCK_CIDRS)),
            resolve_timeout_sec=float(raw.get("resolveTimeoutSec") or 2.0),
            fail_threshold=max(1, int(raw.get("failThreshold") or 2)),
            ok_threshold=max(1, int(raw.get("okThreshold") or 2)),
            trace_timeout_sec=float(raw.get("traceTimeoutSec") or 3.0),
            trace_min_interval_sec=float(raw.get("traceMinIntervalSec") or 1.0),
            dial_fail_window_sec=float(raw.get("dialFailWindowSec") or 10.0),
            dial_fail_threshold=max(1, int(raw.get("dialFailThreshold") or 2)),
            ws_dead_sec=float(raw.get("wsDeadSec") or 3.0),
            blocked_recheck_sec=float(raw.get("blockedRecheckSec") or 3.0),
            reconcile_sec=float(raw.get("reconcileSec") or 10.0),
            ws_reconnect_sec=float(raw.get("wsReconnectSec") or 2.0),
            exit_ip=str(raw.get("exitEndpointIp") or ""),
            exit_port=int(raw.get("exitEndpointPort") or 0),
            dry=bool(dry) if dry is not None else _as_bool(raw.get("dry"), False),
        )
        return cfg

    @classmethod
    def from_file(cls, path: Path, dry: bool | None = None) -> "GuardConfig":
        data = read_json(Path(path), None)
        if not isinstance(data, dict):
            raise FileNotFoundError(f"缺少或无法解析守护配置：{path}")
        return cls.from_dict(data, dry=dry)

    def controller_host_port(self) -> tuple[str, int]:
        scheme, target, parsed_port = controller_parts(self.controller)
        if scheme == "unix":
            return target, 9097
        host = self.controller
        port = 9097
        if ":" in host:
            host, _, tail = host.rpartition(":")
            if tail.isdigit():
                port = int(tail)
        return host or "127.0.0.1", port

    def guarded_names(self) -> set[str]:
        return {name.lower() for name in (*self.claude_procs, *self.client_procs) if name}


def resolve_guard_controller(controller: str) -> str:
    """Resolve ``auto`` through the same Clash discovery that preflight uses."""
    value = str(controller or "").strip()
    if value.lower() not in ("", "auto"):
        return value
    try:
        from cec_linux.clash import ClashClient
        from cec_linux.config import ClientConfig

        return ClashClient.discover(ClientConfig.load()).controller
    except Exception as exc:  # noqa: BLE001
        log.warning("guard controller auto resolve failed: %s", exc)
        return "127.0.0.1:9097"


def guard_root() -> Path:
    return Path(os.environ.get("CLAUDE_GUARD_ROOT") or bundle_root())


def guard_config_path(root: Path | None = None) -> Path:
    env = os.environ.get("CLAUDE_GUARD_CONFIG")
    if env:
        return Path(env)
    base = Path(root) if root else guard_root()
    local = base / "guardian.config.json"
    if local.exists():
        return local
    system = Path("/etc/claude-env-client/guardian.config.json")
    if system.exists():
        return system
    return local


def load_guard_config(root: Path | None = None, dry: bool | None = None) -> GuardConfig:
    path = guard_config_path(root)
    try:
        cfg = GuardConfig.from_file(path, dry=dry)
        # Remember that the controller came from "auto" so the event loop can
        # re-discover it when Clash starts later or changes its socket/port.
        cfg.controller_auto = str(cfg.controller).strip().lower() in ("", "auto")
        cfg.controller = resolve_guard_controller(cfg.controller)
        return cfg
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"缺少守护配置 {path}：请复制 scripts/guard/guardian.config.example.json 到该位置，"
            "填写 controller/secret/group 后再运行"
        ) from exc


# ----------------------------------------------------------- process matching


@dataclass
class ProcInfo:
    pid: int
    ppid: int
    comm: str
    cmdline: str


def _read_proc_stat_ppid(pid: int) -> int:
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    # comm may contain spaces/parens; ppid is the field right after the last ')'
    tail = text.rsplit(")", 1)[-1].split()
    if len(tail) >= 2:
        try:
            return int(tail[1])
        except ValueError:
            return 0
    return 0


def read_proc(pid: int) -> ProcInfo | None:
    try:
        comm = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
    return ProcInfo(pid=pid, ppid=_read_proc_stat_ppid(pid), comm=comm, cmdline=cmdline)


def list_procs() -> dict[int, ProcInfo]:
    table: dict[int, ProcInfo] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return table
    for entry in entries:
        if not entry.isdigit():
            continue
        info = read_proc(int(entry))
        if info is not None:
            table[info.pid] = info
    return table


def _is_self_cmd(cmdline: str) -> bool:
    return any(marker in cmdline for marker in SELF_CMD_MARKERS)


def _has_client_ancestor(pid: int, ppid: int, cfg: GuardConfig) -> bool:
    clients = {name for name in cfg.client_procs}
    current = ppid
    hops = 0
    while current and hops < 64:
        info = read_proc(current)
        if info is None:
            return False
        if info.comm in clients:
            return True
        current = info.ppid
        hops += 1
    return False


def classify(info: ProcInfo, cfg: GuardConfig, self_pid: int | None = None) -> str | None:
    """Return why this process is guarded (or None).  Mirrors scripts/guard/_common.sh."""
    if self_pid is not None and info.pid == self_pid:
        return None
    if _is_self_cmd(info.cmdline):
        return None
    if info.comm in cfg.claude_procs:
        return "claudeProcs"
    if info.comm in NODE_LIKE_COMMS and any(pattern in info.cmdline for pattern in cfg.claude_cmd_patterns):
        return "claudeCmdPatterns"
    if info.comm in cfg.client_procs:
        return "clientProcs"
    if _has_client_ancestor(info.pid, info.ppid, cfg):
        return "clientProcs-tree"
    return None


def match_pid(pid: int, cfg: GuardConfig, self_pid: int | None = None) -> tuple[str, ProcInfo] | None:
    info = read_proc(pid)
    if info is None:
        return None
    via = classify(info, cfg, self_pid=self_pid)
    return (via, info) if via else None


def scan_guarded(cfg: GuardConfig, self_pid: int | None = None) -> dict[int, tuple[str, ProcInfo]]:
    result: dict[int, tuple[str, ProcInfo]] = {}
    for pid, info in list_procs().items():
        via = classify(info, cfg, self_pid=self_pid)
        if via:
            result[pid] = (via, info)
    return result


def collect_tree(table: dict[int, ProcInfo], roots: set[int]) -> set[int]:
    """Roots plus all descendants (parents before children in /proc)."""
    keep = set(roots)
    changed = True
    while changed:
        changed = False
        for pid, info in table.items():
            if pid not in keep and info.ppid in keep:
                keep.add(pid)
                changed = True
    return keep


# --------------------------------------------------------------- health check


@dataclass
class CheckResult:
    ok: bool
    problem: str = ""
    hard: bool = False
    loc: str = ""
    neutral: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "problem": self.problem,
            "hard": self.hard,
            "loc": self.loc,
            "neutral": self.neutral,
        }


class HealthChecker:
    def __init__(self, cfg: GuardConfig, timeout: float = 1.0):
        self.cfg = cfg
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "ClaudeEnvClient-Linux/0.1"}
        if self.cfg.secret:
            headers["Authorization"] = "Bearer " + self.cfg.secret
        return headers

    def _api(self, path: str, method: str = "GET", body: bytes | None = None, timeout: float | None = None) -> tuple[int, str]:
        scheme, target, port = controller_parts(self.cfg.controller)
        request_timeout = timeout or self.timeout
        headers = self._headers()
        if body is not None:
            headers["Content-Type"] = "application/json"
        if scheme == "unix":
            connection = _UnixSocketHTTPConnection(target, int(request_timeout))
            try:
                connection.request(method, path, body=body, headers=headers)
                response = connection.getresponse()
                return int(response.status), response.read().decode("utf-8", errors="replace")
            except (OSError, http.client.HTTPException, TimeoutError):
                return 0, ""
            finally:
                connection.close()
        host = f"{scheme}://{target}" + (f":{port}" if port and ((scheme == "http" and port != 80) or (scheme == "https" and port != 443)) else "")
        request = urllib.request.Request(host + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=request_timeout) as response:
                return int(response.status), response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return int(exc.code), ""
        except (urllib.error.URLError, TimeoutError, OSError):
            return 0, ""

    def port_open(self, port: int | None = None) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", int(port or self.cfg.proxy_port)), timeout=0.6):
                return True
        except OSError:
            return False

    def _runtime_port(self, runtime: dict[str, Any]) -> int:
        """Prefer the live mixed/port from /configs over the static config."""
        for key in ("mixed-port", "port"):
            value = runtime.get(key)
            if isinstance(value, int) and 0 < value < 65536:
                return value
        return self.cfg.proxy_port

    def tun_enabled(self, configs_text: str) -> bool:
        try:
            data = json.loads(configs_text or "{}")
        except json.JSONDecodeError:
            data = {}
        tun = data.get("tun")
        if isinstance(tun, dict) and "enable" in tun:
            return bool(tun.get("enable"))
        try:
            output = subprocess.run(
                ["ip", "link", "show"], capture_output=True, text=True, timeout=2, check=False
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return any(word in output for word in ("tun", "Meta", "utun"))

    def trace_loc(self, port: int | None = None) -> str:
        proxy = f"http://127.0.0.1:{int(port or self.cfg.proxy_port)}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        request = urllib.request.Request(
            "https://claude.ai/cdn-cgi/trace", headers={"User-Agent": "ClaudeEnvClient-Linux/0.1"}
        )
        try:
            with opener.open(request, timeout=self.cfg.trace_timeout_sec) as response:
                text = response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, OSError):
            return ""
        for line in text.splitlines():
            if line.startswith("loc="):
                return line[4:].strip().upper()
        return ""

    def check(self) -> CheckResult:
        status, text = self._api("/configs", timeout=self.timeout)
        if status == 0:
            return CheckResult(False, "controller unreachable", hard=True)
        if status >= 400:
            return CheckResult(False, f"controller HTTP {status}", hard=True)
        try:
            runtime = json.loads(text or "{}")
        except json.JSONDecodeError:
            return CheckResult(False, "controller bad JSON", hard=True)
        mode = runtime.get("mode")
        if mode != "rule":
            self._api("/configs", method="PATCH", body=b'{"mode":"rule"}', timeout=1.5)
            return CheckResult(False, f"mode={mode}", hard=False)
        live_port = self._runtime_port(runtime)
        if not self.port_open(live_port):
            return CheckResult(False, f"proxy port {live_port} closed", hard=True)
        if self.cfg.require_tun and not self.tun_enabled(text):
            return CheckResult(False, "TUN not enabled", hard=True)
        loc = self.trace_loc(live_port)
        if loc == self.cfg.expect_country:
            return CheckResult(True, loc=loc)
        if loc:
            return CheckResult(False, f"exit {loc} != {self.cfg.expect_country}", hard=True, loc=loc)
        if self.cfg.strict_network:
            # A single timed-out trace is not proof of a leak (Clash can be
            # briefly busy).  Count it as a soft failure so failThreshold /
            # the dial-fail window apply and a transient blip does not kill
            # every Claude process.
            return CheckResult(False, "trace failed (proxy/exit unreachable)", hard=False)
        # Guide §4.2: a trace timeout/probe failure is not proof of a leak.
        # Record it, but neither block nor count it as healthy.
        return CheckResult(False, "trace unavailable (record only)", hard=False, neutral=True)


# ------------------------------------------------------------------ netlink IO


class NetlinkListener:
    """Thin wrapper around an AF_NETLINK socket."""

    def __init__(self, protocol: int, groups: int, label: str):
        self.protocol = protocol
        self.groups = groups
        self.label = label
        self.sock: socket.socket | None = None

    def open(self) -> None:
        sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, self.protocol)
        try:
            sock.bind((0, self.groups))
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise
        self.sock = sock

    def fileno(self) -> int:
        assert self.sock is not None
        return self.sock.fileno()

    def _recv_all(self) -> list[bytes]:
        assert self.sock is not None
        chunks: list[bytes] = []
        while True:
            try:
                chunks.append(self.sock.recv(65536))
            except BlockingIOError:
                break
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                raise
        return chunks

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


class ProcListener(NetlinkListener):
    def __init__(self) -> None:
        super().__init__(NETLINK_CONNECTOR, CN_IDX_PROC, "proc-connector")

    def open(self) -> None:
        super().open()
        assert self.sock is not None
        payload = struct.pack("=I", PROC_CN_MCAST_LISTEN)
        cn_msg = struct.pack("=IIIIHH", CN_IDX_PROC, CN_VAL_PROC, 0, 0, len(payload), 0) + payload
        header = struct.pack("=IHHII", 16 + len(cn_msg), NLMSG_DONE, 0, 0, os.getpid())
        self.sock.send(header + cn_msg)

    def read(self) -> list[tuple[str, int, int]]:
        events: list[tuple[str, int, int]] = []
        for chunk in self._recv_all():
            events.extend(parse_proc_events(chunk))
        return events


class RouteListener(NetlinkListener):
    def __init__(self) -> None:
        super().__init__(NETLINK_ROUTE, ROUTE_GROUPS, "rtnetlink")

    def read(self) -> list[tuple[str, int, int]]:
        events: list[tuple[str, int, int]] = []
        for chunk in self._recv_all():
            events.extend(parse_route_events(chunk))
        return events


def _iter_nlmsgs(data: bytes):
    offset = 0
    total = len(data)
    while offset + 16 <= total:
        length, ltype, _flags, _seq, _pid = struct.unpack_from("=IHHII", data, offset)
        if length < 16 or offset + length > total:
            break
        yield ltype, data[offset:offset + length]
        offset += length


def parse_proc_events(data: bytes) -> list[tuple[str, int, int]]:
    """Parse a netlink proc-connector datagram -> [(what, pid, tgid)]."""
    out: list[tuple[str, int, int]] = []
    for _ltype, msg in _iter_nlmsgs(data):
        if len(msg) < 16 + 20 + 16:
            continue
        idx, val, _seq, _ack, _clen, _cflags = struct.unpack_from("=IIIIHH", msg, 16)
        if idx != CN_IDX_PROC or val != CN_VAL_PROC:
            continue
        pe = 36
        what, _cpu, _ts = struct.unpack_from("=IIQ", msg, pe)
        ed = pe + 16
        if len(msg) < ed + 8:
            continue
        if what & PROC_EVENT_FORK:
            if len(msg) < ed + 16:
                continue
            _ppid, _ptgid, child_pid, child_tgid = struct.unpack_from("=IIII", msg, ed)
            out.append(("fork", child_pid, child_tgid))
        elif what & PROC_EVENT_EXEC:
            pid, tgid = struct.unpack_from("=II", msg, ed)
            out.append(("exec", pid, tgid))
        elif what & PROC_EVENT_EXIT:
            if len(msg) < ed + 16:
                continue
            pid, tgid = struct.unpack_from("=II", msg, ed)
            out.append(("exit", pid, tgid))
        elif what & PROC_EVENT_COMM:
            pid, tgid = struct.unpack_from("=II", msg, ed)
            out.append(("comm", pid, tgid))
    return out


def parse_route_events(data: bytes) -> list[tuple[str, int, int]]:
    """Parse rtnetlink datagram -> [(kind, ifindex_or_family, flags_or_del)]."""
    out: list[tuple[str, int, int]] = []
    for ltype, msg in _iter_nlmsgs(data):
        if ltype in (RTM_NEWLINK, RTM_DELLINK):
            if len(msg) < 32:
                continue
            _family, _pad, _arphrd, ifindex, flags, _change = struct.unpack_from("=BBHiII", msg, 16)
            out.append(("link", ifindex, flags))
        elif ltype in (RTM_NEWROUTE, RTM_DELROUTE):
            if len(msg) < 28:
                continue
            _family, dst_len = struct.unpack_from("=BB", msg, 16)
            if dst_len == 0:
                out.append(("route", 0, 1 if ltype == RTM_DELROUTE else 0))
        elif ltype in (RTM_NEWADDR, RTM_DELADDR):
            out.append(("addr", 0, 1 if ltype == RTM_DELADDR else 0))
    return out


# ------------------------------------------------------- websocket (RFC 6455)


class WSClosed(RuntimeError):
    pass


class WSBuffer:
    """Incremental parser for server->client WebSocket frames."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._fragments: list[str] = []

    def feed(self, data: bytes) -> list[tuple[str, Any]]:
        """Return [('text', str) | ('ping', bytes) | ('pong', bytes) | ('close', b'')]."""
        self._buf.extend(data)
        events: list[tuple[str, Any]] = []
        while len(self._buf) >= 2:
            b0 = self._buf[0]
            b1 = self._buf[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            pos = 2
            if length == 126:
                if len(self._buf) < pos + 2:
                    break
                length = struct.unpack_from("!H", self._buf, pos)[0]
                pos += 2
            elif length == 127:
                if len(self._buf) < pos + 8:
                    break
                length = struct.unpack_from("!Q", self._buf, pos)[0]
                pos += 8
            mask_key = b""
            if masked:
                if len(self._buf) < pos + 4:
                    break
                mask_key = bytes(self._buf[pos:pos + 4])
                pos += 4
            if len(self._buf) < pos + length:
                break
            payload = bytes(self._buf[pos:pos + length])
            del self._buf[:pos + length]
            if masked:
                payload = bytes(byte ^ mask_key[i % 4] for i, byte in enumerate(payload))
            if opcode == 0x1:  # text
                text = payload.decode("utf-8", errors="replace")
                if fin:
                    events.append(("text", "".join(self._fragments) + text))
                    self._fragments.clear()
                else:
                    self._fragments.append(text)
            elif opcode == 0x0:  # continuation
                text = payload.decode("utf-8", errors="replace")
                self._fragments.append(text)
                if fin:
                    events.append(("text", "".join(self._fragments)))
                    self._fragments.clear()
            elif opcode == 0x8:
                events.append(("close", b""))
            elif opcode == 0x9:
                events.append(("ping", payload))
            elif opcode == 0xA:
                events.append(("pong", payload))
        return events


def _client_frame(opcode: int, payload: bytes) -> bytes:
    mask = os.urandom(4)
    header = bytes([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header += bytes([0x80 | length])
    elif length < 65536:
        header += bytes([0x80 | 126]) + struct.pack("!H", length)
    else:
        header += bytes([0x80 | 127]) + struct.pack("!Q", length)
    masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
    return header + mask + masked


class MiniWS:
    """Minimal WebSocket client (text frames) over a raw socket, stdlib only."""

    def __init__(self, host: str, port: int, path: str, secret: str = "", connect_timeout: float = 3.0, socket_path: str = ""):
        self.host = host
        self.port = int(port)
        self.path = path
        self.secret = secret
        self.connect_timeout = connect_timeout
        self.socket_path = socket_path
        self.sock: socket.socket | None = None
        self.buffer = WSBuffer()
        self._pending: list[tuple[str, Any]] = []

    def connect(self) -> None:
        if self.socket_path:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.connect_timeout)
            sock.connect(self.socket_path)
        else:
            sock = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            lines = [
                f"GET {self.path} HTTP/1.1",
                f"Host: {self.host}" + (f":{self.port}" if self.port else ""),
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {key}",
                "Sec-WebSocket-Version: 13",
            ]
            if self.secret:
                lines.append(f"Authorization: Bearer {self.secret}")
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(4096)
                if not chunk:
                    raise WSClosed("handshake closed")
                head += chunk
                if len(head) > 65536:
                    raise WSClosed("handshake too large")
            header_block, _, rest = head.partition(b"\r\n\r\n")
            status_line = header_block.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
            if " 101 " not in status_line + " ":
                raise WSClosed(f"handshake rejected: {status_line}")
            sock.setblocking(False)
            self.sock = sock
            if rest:
                self._pending.extend(self.buffer.feed(rest))
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def fileno(self) -> int:
        assert self.sock is not None
        return self.sock.fileno()

    def recv_events(self) -> list[tuple[str, Any]]:
        assert self.sock is not None
        events: list[tuple[str, Any]] = list(self._pending)
        self._pending.clear()
        while True:
            try:
                chunk = self.sock.recv(65536)
            except BlockingIOError:
                break
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    break
                raise WSClosed(str(exc))
            if not chunk:
                raise WSClosed("eof")
            events.extend(self.buffer.feed(chunk))
        return events

    def send_pong(self, payload: bytes) -> None:
        if self.sock is None:
            return
        try:
            self.sock.sendall(_client_frame(0xA, payload))
        except OSError:
            pass

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


# ----------------------------------------------------------- mihomo payloads


def is_guarded_meta(meta: dict[str, Any], cfg: GuardConfig) -> bool:
    names = cfg.guarded_names()
    name = str(meta.get("process") or "").lower()
    path = str(meta.get("processPath") or "").lower()
    if name and name in names:
        return True
    base = os.path.basename(path.replace("\\", "/"))
    if base and base in names:
        return True
    if any(path.endswith("/" + candidate) for candidate in names):
        return True
    return False


def is_anthropic_host(host: Any) -> bool:
    """True for Anthropic-owned hostnames (and their subdomains)."""
    value = str(host or "").strip().lower().rstrip(".")
    if not value:
        return False
    return any(value == suffix or value.endswith("." + suffix) for suffix in ANTHROPIC_HOSTS)


def is_claude_meta(meta: dict[str, Any], cfg: GuardConfig) -> bool:
    """True when the connection belongs to a Claude process (not a client tree)."""
    names = {str(item).lower() for item in cfg.claude_procs}
    name = str(meta.get("process") or "").lower()
    path = str(meta.get("processPath") or "").replace("\\", "/").lower()
    base = os.path.basename(path)
    if name in names or (base and base in names):
        return True
    return any(str(pattern).lower() in path for pattern in cfg.claude_cmd_patterns if pattern)


def _dns_ips(host: str, server: str, timeout: float = 1.0) -> list[str]:
    """Resolve A/AAAA for host directly against a DNS server (no stub/fake-IP)."""
    def build(qname: str, qtype: int) -> bytes:
        header = struct.pack(">HHHHHH", 0x5A17, 0x0100, 1, 0, 0, 0)
        body = b"".join(bytes([len(label)]) + label.encode("ascii") for label in qname.rstrip(".").split("."))
        return header + body + b"\x00" + struct.pack(">HH", qtype, 1)

    def parse(data: bytes) -> list[str]:
        if len(data) < 12:
            return []
        qdcount, ancount = struct.unpack(">HH", data[4:8])
        offset = 12

        def skip_name(pos: int) -> int:
            while pos < len(data):
                length = data[pos]
                if length == 0:
                    return pos + 1
                if length & 0xC0 == 0xC0:
                    return pos + 2
                pos += 1 + length
            return pos

        for _ in range(qdcount):
            offset = skip_name(offset) + 4
        found: list[str] = []
        for _ in range(ancount):
            if offset >= len(data):
                break
            offset = skip_name(offset)
            if offset + 10 > len(data):
                break
            rtype, _rclass, _ttl, rdlength = struct.unpack(">HHIH", data[offset:offset + 10])
            offset += 10
            raw = data[offset:offset + rdlength]
            offset += rdlength
            if rtype == 1 and len(raw) == 4:
                found.append(socket.inet_ntop(socket.AF_INET, raw))
            elif rtype == 28 and len(raw) == 16:
                found.append(socket.inet_ntop(socket.AF_INET6, raw))
        return found

    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    results: list[str] = []
    try:
        for qtype in (1, 28):
            sock.sendto(build(host, qtype), (server, 53))
            try:
                data, _ = sock.recvfrom(4096)
            except (socket.timeout, OSError):
                continue
            results.extend(parse(data))
    except OSError:
        pass
    finally:
        sock.close()
    return results


def _usable_ip(token: str) -> bool:
    token = token.strip().strip("[]")
    if not token or "%" in token:
        return False
    try:
        parsed = ipaddress.ip_address(token)
    except ValueError:
        return False
    if parsed.is_loopback or parsed.is_unspecified or parsed.is_multicast or parsed.is_link_local:
        return False
    if parsed.is_global:
        return True
    # Clash TUN fake-IP pool: the kernel sees these as the destination.
    return isinstance(parsed, ipaddress.IPv4Address) and parsed in ipaddress.ip_network("198.18.0.0/15")


def resolve_anthropic_ips(timeout: float = 2.0) -> list[str]:
    """Resolve Anthropic hostnames for the destination-only block ruleset.

    Bounded by a total deadline (``timeout``) so a dead resolver can never
    stall the event loop for long.  Uses the platform resolver (covers Clash
    fake-IP under TUN) and falls back to direct public DNS only when the
    platform resolver returned nothing.  Failure is non-fatal: the guard still
    kills guarded processes and still applies the static CIDRs.
    """
    deadline = time.monotonic() + max(0.3, float(timeout))
    found: set[str] = set()

    def remaining() -> float:
        return deadline - time.monotonic()

    # 1) platform resolver (covers fake-IP under TUN)
    for host in ANTHROPIC_RESOLVE_HOSTS:
        left = remaining()
        if left <= 0.05:
            break
        try:
            result = subprocess.run(
                ["getent", "ahosts", host],
                capture_output=True,
                text=True,
                timeout=min(left, 0.7),
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            result = None
        if result is not None:
            for line in (result.stdout or "").splitlines():
                token = line.split()[0] if line.split() else ""
                if _usable_ip(token):
                    found.add(token.strip("[]"))
    # 2) direct DNS only when the platform resolver gave nothing
    if not found:
        for host in ANTHROPIC_RESOLVE_HOSTS:
            for server in ("1.1.1.1", "223.5.5.5", "8.8.8.8"):
                left = remaining()
                if left <= 0.05:
                    break
                for token in _dns_ips(host, server, timeout=min(left, 0.4)):
                    if _usable_ip(token):
                        found.add(token.strip("[]"))
            if remaining() <= 0.05:
                break
    return sorted(found, key=lambda ip: (":" in ip, ip))


def check_connections(payload: dict[str, Any], cfg: GuardConfig) -> tuple[bool, list[str], bool]:
    """Inspect a /connections snapshot.

    Returns (violation, details, guarded_activity).
    Empty chains snapshots are ignored (Clash reload transient).

    Only Anthropic traffic is checked: a third-party client (clientProcs) may
    legitimately reach github.com through PROXY/DIRECT without the Claude
    group, and must not trigger a block.  Non-Anthropic connections from a
    Claude process still count as activity (so the exit is re-verified), but
    are never a chain violation by themselves.
    """
    violation = False
    activity = False
    details: list[str] = []
    connections = payload.get("connections") or []
    if not isinstance(connections, list):
        return False, [], False
    for connection in connections:
        if not isinstance(connection, dict):
            continue
        meta = connection.get("metadata") or {}
        if not is_guarded_meta(meta, cfg):
            continue
        chains = [str(item) for item in (connection.get("chains") or [])]
        if not chains:
            continue
        host = meta.get("host") or meta.get("destinationIP") or ""
        anthropic = is_anthropic_host(host)
        claude_proc = is_claude_meta(meta, cfg)
        if not anthropic and not claude_proc:
            continue
        activity = True
        if anthropic and cfg.group not in chains:
            violation = True
            details.append(f"{meta.get('process')}->{host or '?'} chains={chains}")
    return violation, details[:5], activity


def is_dial_failure(payload: str, cfg: GuardConfig) -> bool:
    low = str(payload or "").lower()
    if "dial" not in low:
        return False
    if not any(word in low for word in DIAL_ERROR_WORDS):
        return False
    if cfg.group.lower() in low:
        return True
    if any(host in low for host in ANTHROPIC_HOSTS):
        return True
    if any(name in low for name in cfg.guarded_names()):
        return True
    return False


def is_ws_log_failure(entry: dict[str, Any], cfg: GuardConfig) -> bool:
    if not isinstance(entry, dict):
        return False
    level = str(entry.get("type") or "").lower()
    if level in ("debug", "info"):
        return False
    return is_dial_failure(str(entry.get("payload") or ""), cfg)


# ------------------------------------------------------------------- actions


def nft_ruleset_text(cfg: GuardConfig, blocked_ips: list[str] | tuple[str, ...] | None = None) -> str:
    """Build the block ruleset.

    ``blockMode=dest`` (default): traffic to Anthropic addresses — resolved
    hosts plus the static Anthropic CIDRs — is dropped; everything else keeps
    working.  ``blockMode=full``: every non-root egress is dropped (only
    loopback, the configured exit endpoint and root/mihomo stay allowed so the
    guard can still verify recovery).  Root is only allowed in dest mode when
    ``allowRoot`` is explicitly enabled (default off: sudo must not bypass).
    """
    ips = [str(ip).strip() for ip in (blocked_ips or []) if str(ip).strip()]
    cidrs: list[str] = []
    for item in cfg.block_cidrs or []:
        try:
            cidrs.append(str(ipaddress.ip_network(str(item).strip(), strict=False)))
        except ValueError:
            continue
    v4 = sorted({ip for ip in (*ips, *cidrs) if ":" not in ip})
    v6 = sorted({ip for ip in (*ips, *cidrs) if ":" in ip})
    lines = [
        "table inet claude_guard {",
        "  chain output {",
        "    type filter hook output priority 0; policy accept;",
        '    oifname "lo" accept',
    ]
    if cfg.exit_ip and cfg.exit_port:
        addr = "ip6 daddr" if ":" in cfg.exit_ip else "ip daddr"
        lines.append(f"    {addr} {cfg.exit_ip} tcp dport {cfg.exit_port} accept")
        lines.append(f"    {addr} {cfg.exit_ip} udp dport {cfg.exit_port} accept")
    if cfg.block_mode == "full":
        # Root (mihomo/guard) must stay allowed or recovery can never succeed.
        lines.append("    meta skuid 0 accept")
        lines.append("    counter drop")
    else:
        if cfg.allow_root:
            lines.append("    meta skuid 0 accept")
        if v4:
            lines.append("    ip daddr { " + ", ".join(v4) + " } counter drop")
        if v6:
            lines.append("    ip6 daddr { " + ", ".join(v6) + " } counter drop")
        if not v4 and not v6:
            lines.append("    # no Anthropic addresses resolved; process kill only (no whole-machine drop)")
    lines += ["  }", "}"]
    return "\n".join(lines) + "\n"


class GuardActions:
    def __init__(self, cfg: GuardConfig, root: Path, dry: bool = False):
        self.cfg = cfg
        self.root = Path(root)
        self.dry = dry or cfg.dry
        self.log_dir = self.root / "logs"
        self.run_dir = self.root / "run"
        self.state_file = self.log_dir / "claude-guard.state"
        self.heartbeat_file = self.log_dir / "claude-guard.heartbeat"
        self.log_file = self.log_dir / "claude-guard.log"

    def _ensure_dirs(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)

    def log(self, message: str) -> None:
        self._ensure_dirs()
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n"
        try:
            with self.log_file.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass
        log.info("%s", message)

    def heartbeat(self) -> None:
        self._ensure_dirs()
        try:
            self.heartbeat_file.write_text(time.strftime("%Y-%m-%dT%H:%M:%S%z"), encoding="utf-8")
        except OSError:
            pass

    def state(self) -> str:
        try:
            return self.state_file.read_text(encoding="utf-8").strip()
        except OSError:
            return "open"

    def write_state(self, value: str) -> None:
        if self.dry:
            return
        self._ensure_dirs()
        try:
            self.state_file.write_text(value, encoding="utf-8")
        except OSError:
            pass

    def kill_guarded(self) -> list[int]:
        table = list_procs()
        matched = {
            pid: via for pid, (via, _info) in scan_guarded(self.cfg, self_pid=os.getpid()).items()
        }
        if not matched:
            return []
        targets = collect_tree(table, set(matched)) - {os.getpid()}
        killed: list[int] = []
        # SIGTERM first: an interactive TUI (Claude Code) can restore its
        # terminal settings/cursor before exiting.  A SIGKILL-only kill leaves
        # Konsole in raw/alt-screen state and can dump huge escape sequences
        # after the shell prompt.  SIGKILL is still the fallback after 0.25s.
        for pid in sorted(targets):
            try:
                os.kill(pid, signal.SIGTERM)
                killed.append(pid)
            except (ProcessLookupError, PermissionError, OSError):
                continue
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            alive = False
            for pid in targets:
                try:
                    os.kill(pid, 0)
                    alive = True
                    break
                except (ProcessLookupError, PermissionError, OSError):
                    continue
            if not alive:
                break
            time.sleep(0.02)
        for pid in sorted(targets):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                continue
        return killed

    def _nft_apply(self, ruleset: str) -> bool:
        try:
            result = subprocess.run(
                ["nft", "-f", "-"], input=ruleset, text=True, capture_output=True, timeout=5, check=False
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.error("nft apply failed: %s", exc)
            return False
        if result.returncode != 0:
            log.error("nft apply failed (%s): %s", result.returncode, (result.stderr or "").strip())
            return False
        return True

    def _nft_delete(self) -> None:
        try:
            subprocess.run(["nft", "delete", "table", "inet", "claude_guard"], capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

    def block(self, reason: str) -> None:
        if self.dry:
            self.log(f"DRY-RUN would block: {reason}")
            return
        killed = self.kill_guarded()
        if killed:
            self.log("KILLED guarded pids: " + " ".join(str(pid) for pid in killed))
        ips = resolve_anthropic_ips(self.cfg.resolve_timeout_sec)
        if not ips and not self.cfg.block_cidrs and self.cfg.block_mode != "full":
            self.log("WARN: could not resolve Anthropic addresses; block is process-kill only (no whole-machine drop)")
        self._nft_apply(nft_ruleset_text(self.cfg, ips))
        self.write_state("blocked")
        mode = "full" if self.cfg.block_mode == "full" else "dest"
        self.log(f"BLOCKED: {reason} [{mode} drop ips={','.join(ips) or 'none'}]")

    def unblock(self) -> None:
        if self.dry:
            self.log("DRY-RUN would unblock")
            return
        self._nft_delete()
        self.write_state("open")
        self.log("UNBLOCKED")

    def reset_on_start(self) -> None:
        """Keep protection across restarts instead of lifting a stale block.

        If the previous run left ``state=blocked`` (crash, force-stop, reboot
        while blocked), the block is re-applied so a guard restart can never be
        used as a window to bypass enforcement.  A block is only lifted when a
        healthy check passes (or the user runs ``unblock-network.sh``).
        """
        if self.dry:
            self.log("DRY-RUN would keep/re-apply stale block state")
            return
        if self.state() == "blocked":
            ips = resolve_anthropic_ips(self.cfg.resolve_timeout_sec)
            self._nft_apply(nft_ruleset_text(self.cfg, ips))
            self.log("STARTUP: state=blocked from previous run; block re-applied (fail-closed)")
            return
        self._nft_delete()
        self.log("STARTUP: state=open; ensured no stale claude_guard nft table")

    def cleanup_on_exit(self) -> None:
        """Fail-closed on exit: never silently lift an active block."""
        if self.dry:
            return
        if self.state() == "blocked":
            self.log(
                "EXIT: state=blocked kept in place (fail-closed); "
                "run 'unblock-network.sh' to restore the network"
            )
            return
        self._nft_delete()
        self.log("EXIT: claude_guard nft table removed")


# ------------------------------------------------------------------- watcher


class Watcher:
    """Decision core; the event loop feeds it triggers, tests drive it directly."""

    def __init__(
        self,
        cfg: GuardConfig,
        root: Path,
        dry: bool = False,
        checker: Any = None,
        actions: GuardActions | None = None,
        clock: Callable[[], float] = time.monotonic,
        scan: Callable[[], dict[int, tuple[str, ProcInfo]]] | None = None,
    ):
        self.cfg = cfg
        self.root = Path(root)
        self.dry = dry or cfg.dry
        self.actions = actions or GuardActions(cfg, root, dry=self.dry)
        self.checker = checker or HealthChecker(cfg)
        self.clock = clock
        self._scan = scan or (lambda: scan_guarded(cfg, self_pid=os.getpid()))
        self.ok_count = 0
        self.fail_times: list[float] = []
        self.dial_times: list[float] = []
        self.last_trace = 0.0
        self.ws_connected = False
        self.ws_lost_at = self.clock()
        self.ws_blocked = False
        # Informational only: set once a health check has succeeded.  It no
        # longer gates enforcement — a running guarded process is always
        # verified fail-closed.
        self.armed = False
        self.retry_at: float | None = None
        self.last_activation_eval = 0.0

    # ---- helpers

    def running(self) -> dict[int, tuple[str, ProcInfo]]:
        return self._scan()

    def _schedule_retry(self, delay: float) -> None:
        self.retry_at = self.clock() + delay

    def _note_failure(self, now: float) -> int:
        window = self.cfg.dial_fail_window_sec
        self.fail_times = [t for t in self.fail_times if now - t <= window] + [now]
        return len(self.fail_times)

    def evaluate(self, trigger: str, quick_retry: bool = False) -> str:
        """Verify health when a guarded process runs (or the guard is blocked).

        Fail-closed: as soon as a guarded process is running (or the guard is
        already blocked) an unhealthy/unverifiable environment blocks it —
        there is no "armed" grace period.  When nothing guarded runs and the
        state is open the check is skipped (idle machine is never locked).

        Returns one of: "idle", "healthy", "blocked", "failed".
        """
        running = self.running()
        state = self.actions.state()
        if not running and state != "blocked":
            self.ok_count = 0
            self.fail_times.clear()
            return "idle"
        result = self.checker.check()
        if result.ok:
            self.armed = True
            self.fail_times.clear()
            self.retry_at = None
            self.ok_count += 1
            if state == "blocked" and self.ok_count >= self.cfg.ok_threshold:
                self.actions.unblock()
                self.ok_count = 0
            return "healthy"
        self.ok_count = 0
        if result.neutral:
            self.actions.log(f"trace unavailable ({trigger}: {result.problem}); recorded only (strictNetwork=false)")
            if quick_retry:
                self._schedule_retry(0.4)
            return "failed"
        now = self.clock()
        if result.hard:
            self.fail_times.clear()
            self.actions.block(f"{trigger}: {result.problem}")
            return "blocked"
        count = self._note_failure(now)
        if count >= self.cfg.fail_threshold:
            self.fail_times.clear()
            self.actions.block(f"{trigger}: {result.problem} (x{count})")
            return "blocked"
        if quick_retry:
            self._schedule_retry(0.4)
        return "failed"

    # ---- event handlers

    def on_guarded_activation(self, what: str, via: str, info: ProcInfo) -> str:
        self.actions.log(
            f"event {what}: pid={info.pid} via={via} comm={info.comm} cmd={info.cmdline[:160]}"
        )
        now = self.clock()
        if self.actions.state() != "blocked" and now - self.last_activation_eval < self.cfg.trace_min_interval_sec:
            return "throttled"
        self.last_activation_eval = now
        return self.evaluate(f"guarded process {what}", quick_retry=True)

    def on_connections(self, payload: dict[str, Any]) -> str:
        violation, details, activity = check_connections(payload, self.cfg)
        if violation:
            # A confirmed chain violation is strong evidence; allow it to
            # arm/enforce even if a health check has not succeeded yet.
            self.armed = True
            self.actions.block("connection chain missing group: " + "; ".join(details))
            return "blocked"
        if activity:
            now = self.clock()
            if now - self.last_trace >= self.cfg.trace_min_interval_sec:
                self.last_trace = now
                return self.evaluate("connection activity", quick_retry=False)
        return "idle"

    def on_log(self, entry: dict[str, Any]) -> str:
        if not is_ws_log_failure(entry, self.cfg):
            return "idle"
        now = self.clock()
        window = self.cfg.dial_fail_window_sec
        self.dial_times = [t for t in self.dial_times if now - t <= window] + [now]
        payload = str(entry.get("payload") or "")[:200]
        self.actions.log(f"dial failure {len(self.dial_times)}/{self.cfg.dial_fail_threshold} in {window:.0f}s: {payload}")
        if len(self.dial_times) >= self.cfg.dial_fail_threshold:
            self.dial_times.clear()
            if not self.running() and self.actions.state() != "blocked":
                self.actions.log("dial failures while no guarded process runs; not blocking")
                return "failed"
            self.actions.block(f"dial failures x{self.cfg.dial_fail_threshold}: {payload}")
            return "blocked"
        return "failed"

    def on_ws_state(self, connected: bool) -> None:
        if connected:
            self.ws_connected = True
            self.ws_blocked = False
            self.evaluate("controller ws reconnected", quick_retry=False)
        else:
            self.ws_connected = False
            self.ws_lost_at = self.clock()

    def check_ws_deadline(self) -> None:
        if self.ws_connected or self.ws_blocked:
            return
        if self.clock() - self.ws_lost_at < self.cfg.ws_dead_sec:
            return
        running = self.running()
        if running or self.actions.state() == "blocked":
            self.ws_blocked = True
            self.actions.block(f"controller ws disconnected >{self.cfg.ws_dead_sec:.0f}s")

    def on_network_events(self, events: list[tuple[str, int, int]]) -> bool:
        """Returns True if the caller should schedule a quick verification."""
        down = False
        changed = False
        for kind, ifindex, flags in events:
            if kind == "link":
                if ifindex == 1:  # lo
                    continue
                changed = True
                if not (flags & IFF_RUNNING):
                    down = True
            elif kind == "route":
                changed = True
                if flags:  # default route deleted
                    down = True
            elif kind == "addr":
                changed = True
        if down:
            self.actions.log("event network down (link lost / default route removed)")
            outcome = self.evaluate("network down", quick_retry=False)
            if outcome == "failed" and (self.running() or self.actions.state() == "blocked"):
                # Guide §7 #19: a real link/route loss must still fail closed,
                # even though a bare trace timeout is record-only.
                self.actions.block("network down (link lost / default route removed)")
            return False
        return changed


# --------------------------------------------------------------- event loop


class EventLoop:
    """selectors-based loop: netlink sockets + mihomo WebSockets + timers."""

    def __init__(self, watcher: Watcher, cfg: GuardConfig):
        self.watcher = watcher
        self.cfg = cfg
        self.sel = selectors.DefaultSelector()
        self.proc_listener: ProcListener | None = None
        self.route_listener: RouteListener | None = None
        self.ws_conn: MiniWS | None = None
        self.ws_logs: MiniWS | None = None
        self.proc_ok = False
        self.stop = False
        self.next_resolve = 0.0

    # ---- sockets

    def _open_netlink(self) -> None:
        self.proc_listener = ProcListener()
        try:
            self.proc_listener.open()
            self.sel.register(self.proc_listener.fileno(), selectors.EVENT_READ, "proc")
            self.proc_ok = True
            self.watcher.actions.log("proc connector: listening (kernel events, real-time)")
        except OSError as exc:
            self.watcher.actions.log(f"proc connector unavailable ({exc}); reconcile sweep will cover process detection")
            self.proc_listener = None
            self.proc_ok = False
        self.route_listener = RouteListener()
        try:
            self.route_listener.open()
            self.sel.register(self.route_listener.fileno(), selectors.EVENT_READ, "route")
            self.watcher.actions.log("rtnetlink: listening (link/route events, real-time)")
        except OSError as exc:
            self.watcher.actions.log(f"rtnetlink unavailable ({exc})")
            self.route_listener = None

    def _connect_ws(self) -> None:
        if (
            self.cfg.controller_auto
            and self.ws_conn is None
            and self.ws_logs is None
            and self.watcher.clock() >= self.next_resolve
        ):
            self.next_resolve = self.watcher.clock() + 5.0
            resolved = resolve_guard_controller("auto")
            if resolved and resolved != self.cfg.controller:
                self.watcher.actions.log(f"controller auto re-resolved: {self.cfg.controller} -> {resolved}")
                self.cfg.controller = resolved
        scheme, target, port = controller_parts(self.cfg.controller)
        socket_path = target if scheme == "unix" else ""
        host, port = ("localhost", 0) if scheme == "unix" else self.cfg.controller_host_port()
        if self.ws_conn is None:
            ws = MiniWS(host, port, "/connections", self.cfg.secret, connect_timeout=2.0, socket_path=socket_path)
            try:
                ws.connect()
                self.ws_conn = ws
                self.sel.register(ws.fileno(), selectors.EVENT_READ, "ws_conn")
            except (OSError, WSClosed) as exc:
                ws.close()
                self.watcher.actions.log(f"ws /connections connect failed: {exc}")
        if self.ws_logs is None:
            ws = MiniWS(host, port, "/logs?level=warning", self.cfg.secret, connect_timeout=2.0, socket_path=socket_path)
            try:
                ws.connect()
                self.ws_logs = ws
                self.sel.register(ws.fileno(), selectors.EVENT_READ, "ws_logs")
            except (OSError, WSClosed) as exc:
                ws.close()
                self.watcher.actions.log(f"ws /logs connect failed: {exc}")
        connected = self.ws_conn is not None and self.ws_logs is not None
        if connected and not self.watcher.ws_connected:
            endpoint = socket_path or f"{host}:{port}"
            self.watcher.actions.log(f"ws connected: {endpoint} (/connections + /logs)")
            self.watcher.on_ws_state(True)

    def _drop_ws(self, tag: str) -> None:
        ws = self.ws_conn if tag == "ws_conn" else self.ws_logs
        if ws is None:
            return
        try:
            self.sel.unregister(ws.fileno())
        except (KeyError, ValueError, OSError):
            pass
        ws.close()
        if tag == "ws_conn":
            self.ws_conn = None
        else:
            self.ws_logs = None
        if self.watcher.ws_connected:
            self.watcher.actions.log(f"ws {tag} disconnected")
            self.watcher.on_ws_state(False)

    def _handle_ws_events(self, tag: str, ws: MiniWS) -> None:
        try:
            events = ws.recv_events()
        except WSClosed as exc:
            self.watcher.actions.log(f"ws {tag} closed: {exc}")
            self._drop_ws(tag)
            return
        for kind, payload in events:
            if kind == "ping":
                ws.send_pong(payload)
            elif kind == "close":
                self._drop_ws(tag)
                return
            elif kind == "text":
                try:
                    data = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if tag == "ws_conn":
                    if isinstance(data, dict) and "connections" in data:
                        self.watcher.on_connections(data)
                else:
                    if isinstance(data, dict):
                        self.watcher.on_log(data)

    def _handle_proc_events(self) -> None:
        assert self.proc_listener is not None
        try:
            events = self.proc_listener.read()
        except OSError as exc:
            self.watcher.actions.log(f"proc connector read failed: {exc}")
            return
        if not events:
            return
        claude_procs = set(self.cfg.claude_procs)
        client_procs = set(self.cfg.client_procs)
        for what, pid, _tgid in events:
            if what == "exit":
                continue
            info = read_proc(pid)
            if info is None:
                continue
            if what == "fork" and info.comm not in claude_procs and info.comm not in client_procs and info.comm not in NODE_LIKE_COMMS:
                # fork inherits comm/cmdline; anything interesting shows up on exec
                continue
            via = classify(info, self.cfg, self_pid=os.getpid())
            if via:
                self.watcher.on_guarded_activation(what, via, info)

    # ---- loop

    def run(self) -> int:
        def _stop(_signum, _frame):  # noqa: ANN001
            self.stop = True

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        watcher = self.watcher
        cfg = self.cfg
        watcher.actions.heartbeat()
        watcher.actions.log(
            "watch started (event-driven) "
            f"group={cfg.group} country={cfg.expect_country} port={cfg.proxy_port} "
            f"procs={','.join(cfg.claude_procs)} clients={','.join(cfg.client_procs)} "
            f"cmdPatterns={','.join(cfg.claude_cmd_patterns)} strictNetwork={cfg.strict_network} "
            f"requireTun={cfg.require_tun} failThreshold={cfg.fail_threshold} okThreshold={cfg.ok_threshold} "
            f"wsDeadSec={cfg.ws_dead_sec} reconcileSec={cfg.reconcile_sec} dry={watcher.dry}"
        )
        self._open_netlink()
        self.watcher.ws_lost_at = watcher.clock()
        watcher.actions.reset_on_start()
        watcher.evaluate("startup", quick_retry=False)
        next_ws = 0.0
        reconcile_sec = cfg.reconcile_sec if self.proc_ok else min(cfg.reconcile_sec, 2.0)
        next_reconcile = watcher.clock() + reconcile_sec
        next_recheck = watcher.clock() + cfg.blocked_recheck_sec
        next_heartbeat = watcher.clock() + 2.0
        next_ws_dead_check = watcher.clock() + cfg.ws_dead_sec

        try:
            while not self.stop:
                now = watcher.clock()
                deadlines = [next_reconcile, next_heartbeat, next_ws_dead_check]
                if watcher.actions.state() == "blocked":
                    deadlines.append(next_recheck)
                if watcher.retry_at is not None:
                    deadlines.append(watcher.retry_at)
                if self.ws_conn is None or self.ws_logs is None:
                    deadlines.append(next_ws)
                timeout = max(0.0, min(deadlines) - now)
                try:
                    ready = self.sel.select(timeout)
                except OSError:
                    ready = []
                for key, _mask in ready:
                    tag = key.data
                    if tag == "proc":
                        self._handle_proc_events()
                    elif tag == "route":
                        if self.route_listener is not None:
                            try:
                                events = self.route_listener.read()
                            except OSError:
                                events = []
                            if watcher.on_network_events(events):
                                watcher.retry_at = watcher.clock() + 0.4
                    elif tag == "ws_conn" and self.ws_conn is not None:
                        self._handle_ws_events("ws_conn", self.ws_conn)
                    elif tag == "ws_logs" and self.ws_logs is not None:
                        self._handle_ws_events("ws_logs", self.ws_logs)

                now = watcher.clock()
                if now >= next_heartbeat:
                    watcher.actions.heartbeat()
                    next_heartbeat = now + 2.0
                if (self.ws_conn is None or self.ws_logs is None) and now >= next_ws:
                    self._connect_ws()
                    next_ws = now + cfg.ws_reconnect_sec
                if now >= next_ws_dead_check:
                    watcher.check_ws_deadline()
                    next_ws_dead_check = now + 0.5
                if watcher.retry_at is not None and now >= watcher.retry_at:
                    watcher.retry_at = None
                    watcher.evaluate("retry", quick_retry=False)
                if now >= next_reconcile:
                    watcher.evaluate("reconcile", quick_retry=False)
                    next_reconcile = now + reconcile_sec
                if now >= next_recheck:
                    if watcher.actions.state() == "blocked":
                        watcher.evaluate("recovery check", quick_retry=False)
                    next_recheck = now + cfg.blocked_recheck_sec

            watcher.actions.log("watch stopped")
            return 0
        except Exception:
            watcher.actions.log("watch crashed")
            raise
        finally:
            # Fail-closed: cleanup_on_exit() keeps an active block in place
            # (an explicit unblock-network.sh restores the network).
            watcher.actions.cleanup_on_exit()
            self.close()

    def close(self) -> None:
        for ws in (self.ws_conn, self.ws_logs):
            if ws is not None:
                try:
                    self.sel.unregister(ws.fileno())
                except (KeyError, ValueError, OSError):
                    pass
                ws.close()
        self.ws_conn = None
        self.ws_logs = None
        for listener in (self.proc_listener, self.route_listener):
            if listener is not None:
                try:
                    self.sel.unregister(listener.fileno())
                except (KeyError, ValueError, OSError):
                    pass
                listener.close()
        try:
            self.sel.close()
        except OSError:
            pass


# ----------------------------------------------------------------- entrypoints


def run_watch(root: Path | None = None, dry: bool = False) -> int:
    root = Path(root) if root else guard_root()
    cfg = load_guard_config(root, dry=dry)
    watcher = Watcher(cfg, root, dry=dry)
    return EventLoop(watcher, cfg).run()


def run_once(root: Path | None = None, dry: bool = False) -> dict[str, Any]:
    """Read-only snapshot: guarded processes, health check, ws reachability."""
    root = Path(root) if root else guard_root()
    cfg = load_guard_config(root, dry=dry)
    actions = GuardActions(cfg, root, dry=dry)
    guarded = scan_guarded(cfg, self_pid=os.getpid())
    checker = HealthChecker(cfg)
    result = checker.check()
    scheme, target, _port = controller_parts(cfg.controller)
    socket_path = target if scheme == "unix" else ""
    host, port = ("localhost", 0) if scheme == "unix" else cfg.controller_host_port()
    ws_ok = True
    ws_error = ""
    for path in ("/connections", "/logs?level=warning"):
        ws = MiniWS(host, port, path, cfg.secret, connect_timeout=2.0, socket_path=socket_path)
        try:
            ws.connect()
        except (OSError, WSClosed) as exc:
            ws_ok = False
            ws_error = f"{path}: {exc}"
            break
        finally:
            ws.close()
    return {
        "ok": (result.ok or result.neutral) and ws_ok,
        "config": str(guard_config_path(root)),
        "state": actions.state(),
        "dry": bool(dry),
        "health": result.as_dict(),
        "ws": {"ok": ws_ok, "error": ws_error},
        "guarded": [
            {"pid": pid, "via": via, "comm": info.comm, "cmdline": info.cmdline[:200]}
            for pid, (via, info) in sorted(guarded.items())
        ],
        "group": cfg.group,
        "expectCountry": cfg.expect_country,
        "proxyPort": cfg.proxy_port,
        "controller": cfg.controller,
    }
