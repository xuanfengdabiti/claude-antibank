#!/usr/bin/env bash
# watchdog.sh — 看门狗（systemd timer 每分钟执行）：guard 心跳超过 45s 未更新 -> 重启 guard 服务
set -u
# shellcheck source=_common.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_common.sh"

NOW="$(date +%s)"
G_HB="$GUARD_ROOT/logs/claude-guard.heartbeat"
W_HB="$GUARD_ROOT/logs/ws-watch.heartbeat"
LIMIT_GUARD="$(guard_cfg watchdogGuardSec 45)"
LIMIT_WS="$(guard_cfg watchdogWsSec 30)"

mtime() { stat -c %Y "$1" 2>/dev/null || echo 0; }

if [ -f "$G_HB" ]; then
  AGE=$((NOW - $(mtime "$G_HB")))
  if [ "$AGE" -gt "$LIMIT_GUARD" ]; then
    guard_log "watchdog: guard heartbeat stale (${AGE}s) -> restart claude-guard"
    systemctl restart claude-guard.service 2>/dev/null || true
  fi
fi
if [ -f "$W_HB" ] && systemctl list-unit-files claude-ws-watch.service >/dev/null 2>&1; then
  AGE=$((NOW - $(mtime "$W_HB")))
  if [ "$AGE" -gt "$LIMIT_WS" ]; then
    guard_log "watchdog: ws-watch heartbeat stale (${AGE}s) -> restart claude-ws-watch"
    systemctl restart claude-ws-watch.service 2>/dev/null || true
  fi
fi
