#!/usr/bin/env bash
# 卸载守护（systemd）：停服务、删 unit、清 nft 表。
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then
  echo "需要 root：sudo bash scripts/guard/uninstall-guard.sh" >&2
  exit 1
fi
systemctl disable --now claude-guard.service claude-guard-watchdog.timer 2>/dev/null || true
rm -f /etc/systemd/system/claude-guard.service /etc/systemd/system/claude-guard-watchdog.service /etc/systemd/system/claude-guard-watchdog.timer
systemctl daemon-reload
nft delete table inet claude_guard 2>/dev/null || true
echo "已卸载守护服务并清除 nft 封锁表。"
