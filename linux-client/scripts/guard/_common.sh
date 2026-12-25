# shellcheck shell=bash
# 守护脚本公共部分：定位根目录与 guardian.config.json，读取配置，写日志。
GUARD_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUARD_ROOT="${CLAUDE_GUARD_ROOT:-$(cd "$GUARD_SCRIPT_DIR/../.." && pwd)}"
GUARD_CFG="${CLAUDE_GUARD_CONFIG:-$GUARD_ROOT/guardian.config.json}"
if [ ! -f "$GUARD_CFG" ] && [ -f "/etc/claude-env-client/guardian.config.json" ]; then
  GUARD_CFG="/etc/claude-env-client/guardian.config.json"
fi

guard_cfg() {
  python3 - "$GUARD_CFG" "$1" "${2:-}" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8-sig"))
except Exception:
    print(sys.argv[3] if len(sys.argv) > 3 else "")
    raise SystemExit
value = data
for key in sys.argv[2].split("."):
    value = value.get(key) if isinstance(value, dict) else None
if isinstance(value, list):
    value = ",".join(str(item) for item in value)
if value in (None, "") and len(sys.argv) > 3:
    value = sys.argv[3]
print("" if value is None else value)
PY
}

guard_log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "${GUARD_LOG:-$GUARD_ROOT/logs/claude-guard.log}"
}

guard_require_cfg() {
  if [ ! -f "$GUARD_CFG" ]; then
    echo "缺少 guardian.config.json：$GUARD_CFG（可复制到 /etc/claude-env-client/guardian.config.json）" >&2
    exit 1
  fi
}

# 展开进程树：参数为空格分隔的根 PID，输出根 + 所有后代 PID
guard_descendants() {
  local roots="$1"
  ps -eo pid=,ppid= 2>/dev/null | awk -v roots="$roots" '
    BEGIN { n = split(roots, arr, " "); for (i = 1; i <= n; i++) if (arr[i] != "") keep[arr[i]] = 1 }
    { parent[$1] = $2; pids[++m] = $1 }
    END {
      changed = 1
      while (changed) {
        changed = 0
        for (i = 1; i <= m; i++) {
          p = pids[i]
          if (!(p in keep) && (parent[p] in keep)) { keep[p] = 1; changed = 1 }
        }
      }
      for (p in keep) print p
    }'
}

# 匹配被守护的进程 PID（Claude 桌面端 / Claude Code CLI / 第三方客户端及其进程树）：
#   1) claudeProcs：精确进程名（默认 claude；原生二进制 CLI 与桌面端都叫 claude）
#   2) claudeCmdPatterns：命令行片段，仅对 node/nodejs/claude/bun 进程生效
#      （npm 版 Claude Code 是 `node .../@anthropic-ai/claude-code/cli.js`，进程名是 node）
#   3) clientProcs：第三方客户端根进程名（默认 agentero），连同其全部后代进程一起匹配
#      （Agentero 是 Tauri 应用：WebKit 子进程与 ACP 派生的 claude/codex/opencode 都挂在它下面）
guard_claude_pids() {
  local procs patterns clients name pat pid comm cmd pids="" roots="" claude_procs client_procs
  claude_procs="$(guard_cfg claudeProcs claude,claude-desktop)"
  client_procs="$(guard_cfg clientProcs 'agentero,Agentero')"
  patterns="$(guard_cfg claudeCmdPatterns '@anthropic-ai/claude-code,claude-code/cli.js')"
  local IFS=','
  for name in $claude_procs $client_procs; do
    name="$(printf '%s' "$name" | tr -d '[:space:]')"
    [ -z "$name" ] && continue
    for pid in $(pgrep -x "$name" 2>/dev/null); do pids="$pids $pid"; done
  done
  for pat in $patterns; do
    pat="$(printf '%s' "$pat" | tr -d '[:space:]')"
    [ -z "$pat" ] && continue
    for pid in $(pgrep -f -- "$pat" 2>/dev/null); do
      comm="$(cat "/proc/$pid/comm" 2>/dev/null || true)"
      case "$comm" in
        node|nodejs|claude|claude-code|bun) pids="$pids $pid" ;;
      esac
    done
  done
  for name in $client_procs; do
    name="$(printf '%s' "$name" | tr -d '[:space:]')"
    [ -z "$name" ] && continue
    for pid in $(pgrep -x "$name" 2>/dev/null); do roots="$roots $pid"; done
  done
  unset IFS
  if [ -n "$roots" ]; then
    for pid in $(guard_descendants "$roots"); do pids="$pids $pid"; done
  fi
  for pid in $(printf '%s\n' $pids | sort -un); do
    [ -z "$pid" ] && continue
    [ "$pid" = "$$" ] && continue
    cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
    case "$cmd" in
      *guard.sh*|*watchdog.sh*|*block.sh*|*claude-ws-watch*|*cec_linux*|*"cec diagnose"*) continue ;;
    esac
    printf '%s\n' "$pid"
  done
}

guard_claude_running() {
  [ -n "$(guard_claude_pids)" ]
}

# 杀掉匹配到的 Claude 进程（按 PID，不误杀其他 node 进程）；输出被杀的 PID 列表
guard_kill_claude() {
  local pids
  pids="$(guard_claude_pids | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
  [ -z "$pids" ] && return 0
  # shellcheck disable=SC2086
  kill -9 $pids 2>/dev/null || true
  printf '%s\n' "$pids"
}
