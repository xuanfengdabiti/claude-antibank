#!/usr/bin/env bash
# 安装 Claude Environment Client (Linux CLI)。
# 用法:
#   sudo bash scripts/install.sh              # 安装到 /opt/claude-env-client，命令 /usr/local/bin/cec
#   bash scripts/install.sh --user            # 安装到 ~/.local/share/claude-env-client，命令 ~/.local/bin/cec
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
MODE="system"
if [ "${1:-}" = "--user" ]; then
  MODE="user"
fi

if [ "$MODE" = "user" ]; then
  INSTALL_DIR="${CLAUDE_ENV_INSTALL_DIR:-$HOME/.local/share/claude-env-client}"
  BIN_DIR="${HOME}/.local/bin"
else
  INSTALL_DIR="${CLAUDE_ENV_INSTALL_DIR:-/opt/claude-env-client}"
  BIN_DIR="/usr/local/bin"
fi

if [ "$MODE" != "user" ] && [ "$(id -u)" -ne 0 ]; then
  echo "系统级安装需要 root：请用 sudo bash scripts/install.sh，或改用 bash scripts/install.sh --user" >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "缺少 python3，请先安装：sudo apt install python3 python3-venv" >&2
  exit 1
fi

PY_VER="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || {
  echo "需要 Python >= 3.9，当前 $PY_VER" >&2
  exit 1
}

echo "==> 安装到 $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
rm -rf "$INSTALL_DIR/cec_linux" "$INSTALL_DIR/main.py" "$INSTALL_DIR/cec-linux" "$INSTALL_DIR/client_config.json" \
       "$INSTALL_DIR/license_public_key.pem" "$INSTALL_DIR/scripts" "$INSTALL_DIR/README.md"
cp -R "$SRC_DIR/cec_linux" "$SRC_DIR/main.py" "$SRC_DIR/cec-linux" "$SRC_DIR/client_config.json" \
      "$SRC_DIR/license_public_key.pem" "$SRC_DIR/scripts" "$SRC_DIR/README.md" "$INSTALL_DIR/"
chmod +x "$INSTALL_DIR/cec-linux" "$INSTALL_DIR/main.py" "$INSTALL_DIR/scripts/"*.sh 2>/dev/null || true
find "$INSTALL_DIR" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true

mkdir -p "$BIN_DIR"
ln -sf "$INSTALL_DIR/cec-linux" "$BIN_DIR/cec"
echo "==> 已创建命令：$BIN_DIR/cec"

echo
echo "可选依赖（缺了对应功能会提示）："
echo "  sudo apt install python3-fonttools python3-cryptography"
echo "  或: pip3 install fonttools cryptography --break-system-packages"
echo
echo "下一步："
echo "  cec self-test"
echo "  cec preflight          # 只读预检"
echo "  cec plan               # 生成变更预览"
echo "  sudo cec apply         # 应用（自动 sudo，也可直接 sudo cec apply）"
echo "  sudo cec rollback      # 回滚最近一次"
