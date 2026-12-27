#!/usr/bin/env bash
# 安全启停守护（带回滚）：
#   guard-control.sh start   先备份网络并在锁屏/未就绪时拒绝启动；启动失败自动回滚
#   guard-control.sh stop    停止前先备份网络；停止后显式删除 claude_guard 表并置 state=open（守护退出本身 fail-closed，不清表）
#   guard-control.sh status  查看单元、状态、nft 表；不改变任何东西
# 用法: bash scripts/guard/guard-control.sh start|stop|status [--no-enable]
set -euo pipefail
REAL_USER="${SUDO_USER:-${CLAUDE_ENV_OWNER:-$(id -un)}}"
if [ "$REAL_USER" = "root" ]; then REAL_USER="$(awk -F: '$3 == 1000 {print $1; exit}' /etc/passwd)"; fi
REAL_HOME="$(getent passwd "$REAL_USER" | cut -d: -f6)"
GUARD_DIR="${CLAUDE_GUARD_ROOT:-/opt/claude-env-client}"
ACTION="${1:-status}"; ENABLE=1
[ "${2:-}" = "--no-enable" ] && ENABLE=0
if [ "$(id -u)" -ne 0 ]; then
  exec sudo bash "$0" "$@"
fi
as_root() { bash -c "$1"; }
run_backup() { as_root "bash '$GUARD_DIR/scripts/guard/backup-network.sh' guard-$ACTION"; }

status() {
  echo "== claude-guard.service =="; systemctl is-active claude-guard.service 2>&1 || true
  systemctl is-enabled claude-guard.service 2>&1 || true
  echo "== claude-guard-watchdog.timer =="; systemctl is-active claude-guard-watchdog.timer 2>&1 || true
  echo "== guard state =="; cat "$GUARD_DIR/logs/claude-guard.state" 2>/dev/null || true; echo
  echo "== nft claude_guard =="; (nft list table inet claude_guard 2>/dev/null || echo "（无 claude_guard 表）")
  echo "== nft tables =="; nft list tables 2>/dev/null || true
}

check_ready() {
  # 退出码 0 即健康检查 + WebSocket 均通过；否则拒绝启动。
  local out rc=0
  out="$(as_root "'$GUARD_DIR/cec-linux' watch --once 2>&1")" || rc=$?
  echo "$out"
  if [ "$rc" -ne 0 ]; then
    echo "守护体检未通过，拒绝启动（避免 Clash 未就绪时封锁）。" >&2
    return 1
  fi
}

case "$ACTION" in
  status) status ;;
  stop)
    run_backup
    as_root "systemctl stop claude-guard.service claude-guard-watchdog.timer"
    as_root "systemctl disable claude-guard.service claude-guard-watchdog.timer" || true
    as_root "nft delete table inet claude_guard 2>/dev/null || true; printf 'open\n' > '$GUARD_DIR/logs/claude-guard.state'"
    status
    ;;
  start)
    if ! check_ready; then exit 1; fi
    run_backup
    if ! as_root "systemctl enable --now claude-guard.service claude-guard-watchdog.timer"; then
      echo "启动失败，回滚（停用守护 + 删除封锁表）..." >&2
      as_root "systemctl disable --now claude-guard.service claude-guard-watchdog.timer 2>/dev/null || true; nft delete table inet claude_guard 2>/dev/null || true; printf 'open\n' > '$GUARD_DIR/logs/claude-guard.state'"
      exit 1
    fi
    if [ "$ENABLE" -eq 0 ]; then as_root "systemctl disable claude-guard.service claude-guard-watchdog.timer" || true; fi
    sleep 2
    status
    ;;
  *) echo "用法: $0 start|stop|status [--no-enable]" >&2; exit 2 ;;
esac
