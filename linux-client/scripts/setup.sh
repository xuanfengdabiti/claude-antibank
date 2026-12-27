#!/usr/bin/env bash
# Linux 一键防封配置：
#   安装（如尚未安装）→ 自检 → 预检 → 对齐 Clash → 完整应用 → 安装守护 → 体检。
# 用法:
#   bash scripts/setup.sh            # 当前用户安装 + cec apply --full
#   sudo bash scripts/setup.sh --system   # 系统级安装（含守护 systemd 服务）
#   bash scripts/setup.sh --guard    # 额外安装守护（需要 root，系统级）
#   bash scripts/setup.sh --no-guard # 明确不安装守护
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

MODE="user"
GUARD="0"
for arg in "$@"; do
  case "$arg" in
    --system) MODE="system" ;;
    --guard) GUARD="1" ;;
    --no-guard) GUARD="0" ;;
    *) echo "未知参数：$arg（支持 --system / --guard / --no-guard）" >&2; exit 2 ;;
  esac
done
if [ "$MODE" = "system" ] && [ "${GUARD:-0}" = "0" ]; then GUARD="1"; fi
if [ "$MODE" = "system" ] && [ "$(id -u)" -ne 0 ]; then
  echo "--system 需要 root：sudo bash scripts/setup.sh --system" >&2
  exit 1
fi

if [ "$MODE" = "system" ]; then
  bash "$SCRIPT_DIR/install.sh"
  CEC="cec"
else
  bash "$SCRIPT_DIR/install.sh" --user
  CEC="$HOME/.local/bin/cec"
fi

"$CEC" self-test
"$CEC" preflight
run_root() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  else
    sudo "$@"
  fi
}
run_root "$CEC" apply --full || {
  echo "sudo 失败时，可改用：pkexec $CEC apply --full" >&2
  exit 1
}
if [ "$GUARD" = "1" ]; then
  if [ ! -f /opt/claude-env-client/guardian.config.json ] && [ ! -f "$HOME/.local/share/claude-env-client/guardian.config.json" ]; then
    echo "守护需要 guardian.config.json（参考 scripts/guard/guardian.config.example.json）" >&2
    exit 1
  fi
  run_root bash "$SCRIPT_DIR/guard/install-guard.sh"
fi
"$CEC" status
bash "$SCRIPT_DIR/check.sh" || true
echo "完成。建议重新登录一次以让语言/环境变量完全生效。"
