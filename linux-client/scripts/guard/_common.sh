# shellcheck shell=bash
# 守护脚本公共部分：定位根目录与 guardian.config.json，读取配置，写日志。
GUARD_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUARD_ROOT="${CLAUDE_GUARD_ROOT:-$(cd "$GUARD_SCRIPT_DIR/../.." && pwd)}"
GUARD_CFG="${CLAUDE_GUARD_CONFIG:-$GUARD_ROOT/guardian.config.json}"
if [ ! -f "$GUARD_CFG" ] && [ -f "/etc/claude-env-client/guardian.config.json" ]; then
  GUARD_CFG="/etc/claude-env-client/guardian.config.json"
fi

guard_cfg() {
  python3 - "$GUARD_CFG" "$1" "${2:-}" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8-sig"))
except Exception:
    print(sys.argv[3] if len(sys.argv) > 3 else "")
    raise SystemExit
value = data
for key in sys.argv[2].split("."):
    value = value.get(key) if isinstance(value, dict) else None
if value in (None, "") and len(sys.argv) > 3:
    value = sys.argv[3]
print("" if value is None else value)
PY
}

guard_log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "${GUARD_LOG:-$GUARD_ROOT/logs/claude-guard.log}"
}

guard_require_cfg() {
  if [ ! -f "$GUARD_CFG" ]; then
    echo "缺少 guardian.config.json：$GUARD_CFG（可复制到 /etc/claude-env-client/guardian.config.json）" >&2
    exit 1
  fi
}
