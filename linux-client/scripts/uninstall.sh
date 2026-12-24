#!/usr/bin/env bash
# 卸载 Claude Environment Client (Linux CLI)。
# 用法:
#   sudo bash scripts/uninstall.sh           # 移除程序与命令，保留状态目录（许可证/事务快照）
#   sudo bash scripts/uninstall.sh --purge   # 同时删除状态目录
set -euo pipefail

PURGE=0
if [ "${1:-}" = "--purge" ]; then
  PURGE=1
fi

for DIR in /opt/claude-env-client "$HOME/.local/share/claude-env-client"; do
  if [ -d "$DIR" ]; then
    rm -rf "$DIR"
    echo "已删除 $DIR"
  fi
done
for BIN in /usr/local/bin/cec "$HOME/.local/bin/cec"; do
  if [ -L "$BIN" ] || [ -f "$BIN" ]; then
    rm -f "$BIN"
    echo "已删除 $BIN"
  fi
done
if [ "$PURGE" -eq 1 ]; then
  rm -rf "${XDG_STATE_HOME:-$HOME/.local/state}/claude-env-client" "${XDG_CONFIG_HOME:-$HOME/.config}/claude-env-client"
  echo "已删除状态与配置目录（许可证、事务快照）"
fi
echo "完成。系统层面的时区/语言/IPv6/字体/浏览器策略请用 'sudo cec rollback' 回滚，或手动恢复。"
