#!/usr/bin/env bash
# Linux 一键配置：安装（如尚未安装）→ 自检 → 预检 → 完整应用 → 复查。
# 用法:
#   bash scripts/setup.sh            # 当前用户安装 + cec apply --full
#   bash scripts/setup.sh --system   # 系统级安装
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "${1:-}" = "--system" ]; then
  bash "$SCRIPT_DIR/install.sh"
  CEC="cec"
else
  bash "$SCRIPT_DIR/install.sh" --user
  CEC="$HOME/.local/bin/cec"
fi

"$CEC" self-test
"$CEC" preflight
if [ "$(id -u)" -eq 0 ]; then
  "$CEC" apply --full
else
  sudo "$CEC" apply --full || { echo "sudo 失败时，可改用：pkexec $CEC apply --full" >&2; exit 1; }
fi
"$CEC" status
echo "完成。建议重新登录一次以让语言/环境变量完全生效。"
