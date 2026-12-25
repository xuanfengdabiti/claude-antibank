#!/usr/bin/env bash
# 安装守护（systemd）：claude-guard.service + claude-guard-watchdog.timer
# 需要 root；需要 guardian.config.json（放安装目录或 /etc/claude-env-client/）。
# 用法: sudo bash scripts/guard/install-guard.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
if [ "$(id -u)" -ne 0 ]; then
  echo "需要 root：sudo bash scripts/guard/install-guard.sh" >&2
  exit 1
fi
command -v systemctl >/dev/null 2>&1 || { echo "缺少 systemd（systemctl）" >&2; exit 1; }
command -v nft >/dev/null 2>&1 || echo "[WARN] 未找到 nft，封锁动作会失败（请安装 nftables）" >&2

CONFIG_PATH="$INSTALL_DIR/guardian.config.json"
if [ ! -f "$CONFIG_PATH" ] && [ ! -f "/etc/claude-env-client/guardian.config.json" ]; then
  echo "未找到 guardian.config.json，自动写入默认配置（controller=auto）：$CONFIG_PATH"
  cp "$SCRIPT_DIR/guardian.config.example.json" "$CONFIG_PATH"
  echo "请按需检查 $CONFIG_PATH 中的 expectCountry / group / proxyPort。"
fi

chmod +x "$SCRIPT_DIR"/*.sh
[ -f "$INSTALL_DIR/cec-linux" ] && chmod +x "$INSTALL_DIR/cec-linux"
mkdir -p "$INSTALL_DIR/logs" "$INSTALL_DIR/run"

for unit in claude-guard.service claude-guard-watchdog.service claude-guard-watchdog.timer; do
  sed "s#@INSTALL_DIR@#$INSTALL_DIR#g" "$SCRIPT_DIR/systemd/$unit" > "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now claude-guard.service
systemctl enable --now claude-guard-watchdog.timer
echo "==> 已安装并启动（事件驱动实时守护 claude-guard.service）："
systemctl --no-pager --full status claude-guard.service | head -n 12 || true
systemctl --no-pager --full status claude-guard-watchdog.timer | head -n 8 || true
echo
echo "日志：$INSTALL_DIR/logs/claude-guard.log"
echo "状态：$INSTALL_DIR/logs/claude-guard.state"
echo "只读体检（进程 / 健康 / WebSocket）：$INSTALL_DIR/cec-linux watch --once"
echo "手动试运行（只记录不动作）：sudo $INSTALL_DIR/cec-linux watch --dry"
echo "旧轮询兜底脚本（一般不用）：CLAUDE_GUARD_DRY=1 bash $SCRIPT_DIR/guard.sh"
