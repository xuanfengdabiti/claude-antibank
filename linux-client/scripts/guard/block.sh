#!/usr/bin/env bash
# block.sh — 事件守护（ws-watch）或外部调用的封锁动作：先杀后封 + 写 state（Linux）
# 用法: block.sh [watcher]   环境变量同 guard.sh
set -u
# shellcheck source=_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"
guard_require_cfg

CLAUDE_PROC="$(guard_cfg claudeProcs claude,claude-desktop)"
EXIT_IP="$(guard_cfg exitEndpointIp "")"
EXIT_PORT="$(guard_cfg exitEndpointPort "")"
REASON="${1:-manual}"
LOG_DIR="$GUARD_ROOT/logs"
mkdir -p "$LOG_DIR"
export GUARD_LOG="$LOG_DIR/claude-guard.log"

KILLED="$(guard_kill_claude || true)"
[ -n "$KILLED" ] && guard_log "block.sh KILLED claude pids: $KILLED"
nft delete table inet claude_guard 2>/dev/null || true
IPS4=""; IPS6=""
for host in claude.ai anthropic.com claude.com claudeusercontent.com; do
  for ip in $(getent ahosts "$host" 2>/dev/null | awk '{print $1}' | sort -u); do
    case "$ip" in
      *:*) IPS6="${IPS6:+$IPS6, }$ip" ;;
      *) IPS4="${IPS4:+$IPS4, }$ip" ;;
    esac
  done
done
{
  echo "table inet claude_guard {"
  echo "  chain output {"
  echo "    type filter hook output priority 0; policy accept;"
  echo '    oifname "lo" accept'
  if [ -n "$EXIT_IP" ] && [ -n "$EXIT_PORT" ]; then
    echo "    ip daddr $EXIT_IP tcp dport $EXIT_PORT accept"
    echo "    ip daddr $EXIT_IP udp dport $EXIT_PORT accept"
  fi
  echo "    meta skuid 0 accept"
  [ -n "$IPS4" ] && echo "    ip daddr { $IPS4 } counter drop"
  [ -n "$IPS6" ] && echo "    ip6 daddr { $IPS6 } counter drop"
  echo "  }"
  echo "}"
} | nft -f - 2>/dev/null || true
printf 'blocked' > "$LOG_DIR/claude-guard.state"
guard_log "BLOCKED($REASON): killed [${KILLED:-none}] + nft claude_guard table"
