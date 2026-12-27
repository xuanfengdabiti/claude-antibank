#!/usr/bin/env bash
# guard.sh — Linux 轮询守护（对应 claude-guard-v5.ps1 / 指导文档附录 A）
# 状态机：open -> blocked（先杀 Claude，再 nft 封出口，写 state）；健康计数 >= OkThreshold -> open
# 只读检查：控制器可达、mode=rule（错误自动改回）、代理端口、TUN、trace 国家（仅 Claude 运行时/封禁态）
# 环境变量：CLAUDE_GUARD_ROOT（默认脚本上两级）、CLAUDE_GUARD_CONFIG、CLAUDE_GUARD_DRY=1（只记录不动作）
set -u
# shellcheck source=_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"
guard_require_cfg

CTRL_RAW="$(guard_cfg controller auto)"
resolve_ctrl() {
  local value="$1"
  case "$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')" in
    ""|auto)
      local resolved
      resolved="$(PYTHONPATH="$GUARD_ROOT${PYTHONPATH:+:$PYTHONPATH}" python3 - <<'PY' 2>/dev/null || true
from cec_linux.clash import ClashClient
from cec_linux.config import ClientConfig
print(ClashClient.discover(ClientConfig.load()).controller)
PY
)"
      if [ -n "$resolved" ]; then printf '%s' "$resolved"; else printf '127.0.0.1:9097'; fi
      ;;
    *) printf '%s' "$value" ;;
  esac
}
CTRL_HOST="$(resolve_ctrl "$CTRL_RAW")"
CTRL_SOCK=""; CTRL_BASE="http://$CTRL_HOST"
case "$CTRL_HOST" in
  unix://*) CTRL_SOCK="${CTRL_HOST#unix://}"; CTRL_BASE="http://localhost" ;;
esac
curl_ctrl() { if [ -n "$CTRL_SOCK" ]; then curl --unix-socket "$CTRL_SOCK" "$@"; else curl "$@"; fi; }
SECRET="$(guard_cfg secret "")"
GROUP="$(guard_cfg group Claude)"
PROXY_PORT="$(guard_cfg proxyPort 7897)"
COUNTRY="$(guard_cfg expectCountry GB)"
CLAUDE_PROC="$(guard_cfg claudeProcs claude,claude-desktop)"
CLAUDE_CMD_PATTERNS="$(guard_cfg claudeCmdPatterns '@anthropic-ai/claude-code,claude-code/cli.js')"
EXIT_IP="$(guard_cfg exitEndpointIp "")"
EXIT_PORT="$(guard_cfg exitEndpointPort "")"
POLL_SEC="$(guard_cfg pollSec 2)"
OK_THRESHOLD="$(guard_cfg okThreshold 2)"
FAIL_THRESHOLD="$(guard_cfg failThreshold 2)"
STRICT_NETWORK="$(guard_cfg strictNetwork true)"
REQUIRE_TUN="$(guard_cfg requireTun false)"
ALLOW_ROOT="$(guard_cfg allowRoot false)"
BLOCK_MODE="$(guard_cfg blockMode dest)"
BLOCK_CIDRS="$(guard_cfg blockCidrs '160.79.104.0/21,2607:6bc0::/32')"
TRACE_TIMEOUT="$(guard_cfg traceTimeoutSec 3)"
DRY="${CLAUDE_GUARD_DRY:-0}"

LOG_DIR="$GUARD_ROOT/logs"; RUN_DIR="$GUARD_ROOT/run"
mkdir -p "$LOG_DIR" "$RUN_DIR"
export GUARD_LOG="$LOG_DIR/claude-guard.log"
LOG="$GUARD_LOG"; HB="$LOG_DIR/claude-guard.heartbeat"; STATE="$LOG_DIR/claude-guard.state"; LOCKDIR="$RUN_DIR/claude-guard.lock"

# 单实例锁
if ! mkdir "$LOCKDIR" 2>/dev/null; then
  old="$(cat "$LOCKDIR/pid" 2>/dev/null || true)"
  if [ -n "$old" ] && kill -0 "$old" 2>/dev/null; then exit 0; fi
  rm -rf "$LOCKDIR"; mkdir "$LOCKDIR" || exit 0
fi
echo $$ > "$LOCKDIR/pid"; trap 'block_off 2>/dev/null || true; rm -rf "$LOCKDIR"' EXIT INT TERM

log() { printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"; }
api() { curl_ctrl -fsS --max-time "${2:-1}" -H "Authorization: Bearer $SECRET" "$CTRL_BASE$1" 2>/dev/null; }
mode_now() { api /configs 2 | sed -n 's/.*"mode"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n1; }
fix_mode() { curl_ctrl -fsS --max-time 2 -X PATCH -H "Authorization: Bearer $SECRET" -H 'Content-Type: application/json' -d '{"mode":"rule"}' "$CTRL_BASE/configs" >/dev/null 2>&1; }
port_ok() { (exec 3<>"/dev/tcp/127.0.0.1/$PROXY_PORT") 2>/dev/null; }
claude_running() { guard_claude_running; }
tun_ok() {
  local j
  j="$(api /configs 1 || true)"
  if printf '%s' "$j" | grep -q '"tun"'; then
    printf '%s' "$j" | grep -q '"enable":true'
  else
    ip link show 2>/dev/null | grep -qE 'tun|Meta|utun'
  fi
}
trace_loc() { curl -fsS --max-time "$TRACE_TIMEOUT" -x "http://127.0.0.1:$PROXY_PORT" https://claude.ai/cdn-cgi/trace 2>/dev/null | sed -n 's/^loc=//p' | tr -d '\r'; }

nft_ruleset() {
  # dest 模式：仅阻断 Anthropic 目的地址（解析结果 + 静态 CIDR），lo/exit 端点放行；
  # full 模式：非 root 全部出站 drop（root/mihomo 仍放行以便恢复校验）。
  local ips4 ips6 host ip cidr
  ips4=""; ips6=""
  for host in claude.ai api.anthropic.com claude.com claudeusercontent.com; do
    for ip in $(getent ahosts "$host" 2>/dev/null | awk '{print $1}' | sort -u); do
      case "$ip" in
        *:*) ips6="${ips6:+$ips6, }$ip" ;;
        *) ips4="${ips4:+$ips4, }$ip" ;;
      esac
    done
  done
  for cidr in $(printf '%s' "$BLOCK_CIDRS" | tr ',' ' '); do
    case "$cidr" in
      *:*) ips6="${ips6:+$ips6, }$cidr" ;;
      *) ips4="${ips4:+$ips4, }$cidr" ;;
    esac
  done
  echo "table inet claude_guard {"
  echo "  chain output {"
  echo "    type filter hook output priority 0; policy accept;"
  echo '    oifname "lo" accept'
  if [ -n "$EXIT_IP" ] && [ -n "$EXIT_PORT" ]; then
    case "$EXIT_IP" in
      *:*) echo "    ip6 daddr $EXIT_IP tcp dport $EXIT_PORT accept"; echo "    ip6 daddr $EXIT_IP udp dport $EXIT_PORT accept" ;;
      *) echo "    ip daddr $EXIT_IP tcp dport $EXIT_PORT accept"; echo "    ip daddr $EXIT_IP udp dport $EXIT_PORT accept" ;;
    esac
  fi
  if [ "$BLOCK_MODE" = "full" ]; then
    echo "    meta skuid 0 accept"
    echo "    counter drop"
  else
    [ "$ALLOW_ROOT" = "true" ] && echo "    meta skuid 0 accept"
    [ -n "$ips4" ] && echo "    ip daddr { $ips4 } counter drop"
    [ -n "$ips6" ] && echo "    ip6 daddr { $ips6 } counter drop"
  fi
  echo "  }"
  echo "}"
}
block_on() { nft delete table inet claude_guard 2>/dev/null || true; nft_ruleset | nft -f - 2>/dev/null; }
block_off() { nft delete table inet claude_guard 2>/dev/null || true; }
block() {
  if [ "$DRY" = "1" ]; then log "DRY-RUN would block: $1"; return; fi
  killed="$(guard_kill_claude || true)"
  [ -n "$killed" ] && log "KILLED claude pids: $killed"
  block_on; printf 'blocked' > "$STATE"; log "BLOCKED: $1"
}
unblock() {
  if [ "$DRY" = "1" ]; then log "DRY-RUN would unblock"; return; fi
  block_off; printf 'open' > "$STATE"; log "UNBLOCKED"
}

fail=0; ok=0
log "guard started group=$GROUP country=$COUNTRY port=$PROXY_PORT procs=$CLAUDE_PROC clients=$(guard_cfg clientProcs 'agentero,Agentero') cmdPatterns=$CLAUDE_CMD_PATTERNS strictNetwork=$STRICT_NETWORK requireTun=$REQUIRE_TUN failThreshold=$FAIL_THRESHOLD exit=${EXIT_IP:-?}:${EXIT_PORT:-?} dry=$DRY"
while :; do
  date '+%Y-%m-%dT%H:%M:%S%z' > "$HB"
  running=0; claude_running && running=1
  state_now="$(cat "$STATE" 2>/dev/null || true)"
  # 空闲且未封禁：跳过全部检查（与 guard v5 新版“无 Claude 不空转”一致）
  if [ "$running" -eq 0 ] && [ "$state_now" != "blocked" ]; then
    sleep "$POLL_SEC"; continue
  fi
  problem=""; hard=0
  mode="$(mode_now || true)"
  if [ -z "$mode" ]; then problem="controller unreachable"
  elif [ "$mode" != "rule" ]; then fix_mode || true; problem="mode=$mode"; fi
  if [ -z "$problem" ] && ! port_ok; then problem="proxy port $PROXY_PORT closed"; fi
  if [ -z "$problem" ] && [ "$REQUIRE_TUN" = "true" ] && ! tun_ok; then problem="TUN not enabled"; fi
  # 深度校验：Claude/第三方客户端在运行时必查；封禁态下即使没运行也查（用于确认恢复后再解封）
  if [ -z "$problem" ] && { [ "$running" -eq 1 ] || [ "$state_now" = "blocked" ]; }; then
    loc="$(trace_loc || true)"
    if [ "$loc" = "$COUNTRY" ]; then
      :
    elif [ -n "$loc" ]; then
      problem="exit $loc != $COUNTRY"; hard=1
    elif [ "$STRICT_NETWORK" = "true" ]; then
      # fail-closed：断网 / 代理不可用 / 出口探测失败时同样阻断，不允许在无代理状态下继续使用
      problem="trace failed (proxy/exit unreachable)"
    fi
  fi
  if [ -n "$problem" ]; then
    fail=$((fail + 1)); ok=0
    if [ "$state_now" != "blocked" ] && { [ "$hard" -eq 1 ] || [ "$fail" -ge "$FAIL_THRESHOLD" ]; }; then
      block "$problem"; fail=0
    fi
  else
    fail=0; ok=$((ok + 1))
    if [ "$ok" -ge "$OK_THRESHOLD" ] && [ "$state_now" = "blocked" ]; then unblock; ok=0; fi
  fi
  sleep "$POLL_SEC"
done
