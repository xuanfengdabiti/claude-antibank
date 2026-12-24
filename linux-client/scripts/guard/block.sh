#!/usr/bin/env bash
# block.sh — 事件守护（ws-watch）或外部调用的封锁动作：先杀后封 + 写 state（Linux）
# 用法: block.sh [watcher]   环境变量同 guard.sh
set -u
# shellcheck source=_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"
guard_require_cfg

CLAUDE_PROC="$(guard_cfg claudeProcs claude)"
EXIT_IP="$(guard_cfg exitEndpointIp "")"
EXIT_PORT="$(guard_cfg exitEndpointPort "")"
REASON="${1:-manual}"
LOG_DIR="$GUARD_ROOT/logs"
mkdir -p "$LOG_DIR"
export GUARD_LOG="$LOG_DIR/claude-guard.log"

KILLED="$(guard_kill_claude || true)"
[ -n "$KILLED" ] && guard_log "block.sh KILLED claude pids: $KILLED"
nft delete table inet claude_guard 2>/dev/null || true
{
  echo "table inet claude_guard {"
  echo "  chain output {"
  echo "    type filter hook output priority 0; policy accept;"
  echo '    oifname "lo" accept'
  if [ -n "$EXIT_IP" ] && [ -n "$EXIT_PORT" ]; then
    echo "    ip daddr $EXIT_IP tcp dport $EXIT_PORT accept"
    echo "    ip daddr $EXIT_IP udp dport $EXIT_PORT accept"
  fi
  echo "    counter drop"
  echo "  }"
  echo "}"
} | nft -f - 2>/dev/null || true
printf 'blocked' > "$LOG_DIR/claude-guard.state"
guard_log "BLOCKED($REASON): killed [${KILLED:-none}] + nft claude_guard table"
