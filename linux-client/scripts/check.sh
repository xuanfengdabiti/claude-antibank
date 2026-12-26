#!/usr/bin/env bash
# 一键体检（对应指导文档 §7 验收清单的 Linux 列），只读，不修改系统。
# 用法: bash scripts/check.sh [--timezone Europe/London] [--locale en_GB.UTF-8] [--country GB]
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PY="${CLAUDE_ENV_PYTHON:-python3}"

EXPECT_TZ=""
EXPECT_LOCALE=""
EXPECT_COUNTRY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --timezone) EXPECT_TZ="${2:-}"; shift 2 ;;
    --locale) EXPECT_LOCALE="${2:-}"; shift 2 ;;
    --country) EXPECT_COUNTRY="${2:-}"; shift 2 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
PASS=0; WARN=0; FAIL=0
ok()   { printf '  [PASS] %s\n' "$*"; PASS=$((PASS + 1)); }
warn() { printf '  [WARN] %s\n' "$*"; WARN=$((WARN + 1)); }
bad()  { printf '  [FAIL] %s\n' "$*"; FAIL=$((FAIL + 1)); }

get() {
  "$PY" - "$1" "$2" <<'PY' 2>/dev/null
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    print("")
    raise SystemExit
cur = data
for key in sys.argv[2].split("."):
    if key == "":
        continue
    if isinstance(cur, list):
        try:
            cur = cur[int(key)]
        except Exception:
            cur = None
    elif isinstance(cur, dict):
        cur = cur.get(key)
    else:
        cur = None
    if cur is None:
        break
print("" if cur is None else cur)
PY
}

echo "== Claude 环境体检（Linux）=="

# 1) 依赖与配置
"$PY" "$DIR/main.py" self-test --json > "$TMP/selftest.json" 2>/dev/null || true
if [ "$(get "$TMP/selftest.json" ok)" = "True" ]; then
  ok "自检通过（python / 配置 / 公钥 / 状态目录）"
else
  warn "自检存在警告，运行 'cec self-test' 查看详情"
fi

# 2) Clash 预检
"$PY" "$DIR/main.py" preflight --json > "$TMP/preflight.json" 2>/dev/null || true
if [ "$(get "$TMP/preflight.json" ok)" = "True" ]; then
  ok "Clash 预检通过"
else
  bad "Clash 预检失败：$(get "$TMP/preflight.json" error)"
fi
mode="$(get "$TMP/preflight.json" clash.mode)"
if [ "$mode" = "rule" ]; then ok "控制器模式 mode=rule"; elif [ -n "$mode" ]; then bad "控制器模式为 $mode（应为 rule）"; else warn "未能读取控制器模式"; fi
country="$(get "$TMP/preflight.json" clash.country)"
node="$(get "$TMP/preflight.json" clash.currentNode)"
exit_ip="$(get "$TMP/preflight.json" clash.exitIp)"
if [ -n "$country" ]; then ok "出口国家 $country（IP $exit_ip，节点 $node）"; else warn "未获取到出口国家"; fi
if [ "$(get "$TMP/preflight.json" clash.chainVerified)" = "True" ]; then
  ok "Claude 连接链路经过出口组"
else
  warn "连接快照未捕获 Claude 链路（打开 Claude 网页/客户端后重试）"
fi
if [ "$(get "$TMP/preflight.json" clash.tun.enable)" = "True" ]; then ok "TUN 已启用"; else warn "TUN 未启用或未读取到 tun.enable"; fi
if [ "$(get "$TMP/preflight.json" clash.tun.strict-route)" = "True" ]; then ok "TUN strict-route 已启用"; else warn "TUN strict-route 未启用（期望 true）"; fi

# 3) 当前环境状态
"$PY" "$DIR/main.py" status --json > "$TMP/status.json" 2>/dev/null || true
tz="$(get "$TMP/status.json" timezone)"
locale_now="$(get "$TMP/status.json" locale)"
if [ -z "$EXPECT_COUNTRY" ] && [ -n "$country" ]; then
  case "$country" in
    GB) EXPECT_COUNTRY="GB" ;;
  esac
fi
if [ -z "$EXPECT_TZ" ] && [ "$EXPECT_COUNTRY" = "GB" ]; then EXPECT_TZ="Europe/London"; fi
if [ -z "$EXPECT_LOCALE" ] && [ "$EXPECT_COUNTRY" = "GB" ]; then EXPECT_LOCALE="en_GB.UTF-8"; fi
if [ -n "$EXPECT_TZ" ]; then
  if [ "$tz" = "$EXPECT_TZ" ]; then ok "时区 $tz"; else bad "时区为 ${tz:-未知}（期望 $EXPECT_TZ）"; fi
else
  warn "时区：${tz:-未知}（未指定期望值，可加 --timezone 校验）"
fi
if [ -n "$EXPECT_LOCALE" ]; then
  if [ "$locale_now" = "$EXPECT_LOCALE" ]; then ok "系统语言 $locale_now"; else bad "系统语言为 ${locale_now:-未知}（期望 $EXPECT_LOCALE）"; fi
else
  warn "系统语言：${locale_now:-未知}（未指定期望值，可加 --locale 校验）"
fi
if [ "$(get "$TMP/status.json" ipv6Disabled)" = "True" ]; then ok "IPv6 已在系统层禁用"; else warn "IPv6 未在系统层禁用（可选，加 --ipv6 应用）"; fi
fonts_state="$(get "$TMP/status.json" fontsInstalled)"
if [ "$fonts_state" = "True" ]; then ok "字体克隆已安装"; elif [ "$fonts_state" = "False" ]; then warn "字体克隆未安装或与源字体不一致"; else warn "未发现可克隆的中文字体"; fi
if [ "$(get "$TMP/status.json" fontconfigHidden)" = "True" ]; then ok "fontconfig 已隐藏中文字体原名"; else warn "fontconfig 未隐藏原名（可选，加 --hide-fonts 应用）"; fi
browsers="$(get "$TMP/status.json" browsers)"
if [ -n "$browsers" ]; then ok "浏览器策略目录：$browsers"; else warn "未检测到 Chrome/Chromium/Edge 策略目录"; fi

# 4) IPv6 实测（必须不可达）
if command -v curl >/dev/null 2>&1; then
  if curl -6 -sS --max-time 5 https://ipv6.icanhazip.com >/dev/null 2>&1; then
    bad "IPv6 仍可直连（curl -6 成功，应失败）"
  else
    ok "IPv6 实测不可达（curl -6 失败）"
  fi
  if curl -sS --max-time 6 -x "http://127.0.0.1:$(get "$TMP/status.json" config.proxyPort)" https://claude.ai/cdn-cgi/trace > "$TMP/trace.txt" 2>/dev/null; then
    trace_loc="$(sed -n 's/^loc=//p' "$TMP/trace.txt" | tr -d '\r')"
    ok "经代理访问 claude.ai/cdn-cgi/trace：loc=${trace_loc:-?}"
  else
    warn "经代理访问 trace 失败（检查 Clash 混合端口）"
  fi
else
  warn "缺少 curl，跳过 IPv6 / trace 实测"
fi

# 5) 授权状态
"$PY" "$DIR/main.py" license-status --offline --json > "$TMP/license.json" 2>/dev/null || true
lic_state="$(get "$TMP/license.json" state)"
case "$lic_state" in
  active|offline_grace) ok "授权状态：$lic_state" ;;
  unactivated) warn "授权状态：未激活（可选：cec activate <授权码>）" ;;
  "") warn "无法读取授权状态" ;;
  *) bad "授权状态：$lic_state" ;;
esac

# 6) 守护服务（如果安装了）
if command -v systemctl >/dev/null 2>&1; then
  for unit in claude-guard claude-guard-watchdog.timer; do
    case "$unit" in
      *.timer) unit_name="$unit" ;;
      *) unit_name="$unit.service" ;;
    esac
    if systemctl list-unit-files "$unit_name" >/dev/null 2>&1 && systemctl list-unit-files "$unit_name" | grep -q "$unit_name"; then
      if systemctl is-active --quiet "$unit_name"; then ok "systemd 单元 $unit_name 运行中"; else bad "systemd 单元 $unit_name 未运行"; fi
    else
      warn "未安装 systemd 单元 $unit_name（可选，见 scripts/guard/）"
    fi
  done
fi

echo
echo "== 汇总：PASS=$PASS WARN=$WARN FAIL=$FAIL =="
if [ "$FAIL" -gt 0 ]; then
  echo "存在 FAIL：运行 'cec diagnose' 生成完整诊断文件（txt+json），把 txt 发给开发者排查。"
fi
[ "$FAIL" -eq 0 ]
