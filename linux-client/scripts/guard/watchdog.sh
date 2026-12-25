#!/usr/bin/env bash
# watchdog.sh — 看门狗（systemd timer 每分钟执行）：guard 心跳超过 45s 未更新 -> 重启 guard 服务
set -u
# shellcheck source=_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

NOW="$(date +%s)"
G_HB="$GUARD_ROOT/logs/claude-guard.heartbeat"
LIMIT_GUARD="$(guard_cfg watchdogGuardSec 45)"

mtime() { stat -c %Y "$1" 2>/dev/null || echo 0; }

if [ -f "$G_HB" ]; then
  AGE=$((NOW - $(mtime "$G_HB")))
  if [ "$AGE" -gt "$LIMIT_GUARD" ]; then
    guard_log "watchdog: guard heartbeat stale (${AGE}s) -> restart claude-guard"
    systemctl restart claude-guard.service 2>/dev/null || true
  fi
fi
