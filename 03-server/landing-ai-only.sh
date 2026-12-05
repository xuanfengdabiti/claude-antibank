#!/usr/bin/env bash
# landing-ai-only.sh —— 让「落地机」只放行 AI 相关流量，其余一律拒绝
#
#   客户端 → 线路机(2087) → 落地机(60127) → 互联网
#   在落地机上加一层白名单：即使节点 UUID 泄漏、或客户端误配，非 AI 流量也出不去
#
# 用法：
#   ./landing-ai-only.sh --status      # 看当前路由
#   ./landing-ai-only.sh --analyze     # 从访问日志里统计真实目标域名（观察用）
#   ./landing-ai-only.sh --apply       # 应用白名单（默认拒绝）
#   ./landing-ai-only.sh --revert      # 回滚到最近一次备份
#
# 建议：先 --analyze 跑 1~2 天，确认 Claude 用到的域名都被覆盖，再 --apply

set -euo pipefail

MARK_ALLOW='ai-allow'
MARK_DENY='ai-deny'
BACKUP_DIR=/root/xray-backup
LOG_CANDIDATES=(
  /var/log/xray/access.log
  /usr/local/x-ui/access.log
  /root/.acme.sh/../access.log
)

# ---------- 允许的 AI 目标 ----------
ALLOW_DOMAIN=(
  "domain:anthropic.com"
  "domain:claude.ai"
  "domain:claude.com"
  "domain:clau.de"
  "domain:claudemcpclient.com"
  "domain:claudemcpcontent.com"
  "domain:claudeusercontent.com"
  "domain:anthropic.auth0.com"
  "domain:anthropic-com.ghost.io"
  "domain:b-cdn.net"
  "domain:sentry.io"
  "domain:statsigapi.net"
  "domain:browser-intake-us5-datadoghq.com"
  "keyword:datadog"
  "keyword:sentry"
  "keyword:sift"
  "domain:intercom.io"
  "domain:intercomcdn.com"
  "domain:cdn.usefathom.com"
  "domain:withpersona.com"
  "domain:frompersona.com"
  "domain:maps.googleapis.com"
  "domain:openai.com"
  "domain:chatgpt.com"
  "domain:oaistatic.com"
  "domain:oaiusercontent.com"
)
ALLOW_IP=(
  "160.79.104.0/21"     # Anthropic 自有段
)

# ---------- 找配置 ----------
find_config() {
  for p in /usr/local/etc/xray/config.json /etc/xray/config.json \
           /usr/local/x-ui/bin/config.json /etc/x-ui/bin/config.json; do
    [ -f "$p" ] && { echo "$p"; return 0; }
  done
  return 1
}

find_xray() {
  for p in /usr/local/bin/xray /usr/bin/xray /usr/local/x-ui/bin/xray-linux-amd64; do
    [ -x "$p" ] && { echo "$p"; return 0; }
  done
  command -v xray 2>/dev/null || return 1
}

restart_service() {
  if systemctl list-unit-files 2>/dev/null | grep -q '^x-ui.service'; then
    systemctl restart x-ui
  elif systemctl list-unit-files 2>/dev/null | grep -q '^xray.service'; then
    systemctl restart xray
  else
    echo "!! 没找到 x-ui/xray 服务，请手动重启" >&2
    return 1
  fi
}

CONFIG=$(find_config) || { echo "找不到 xray 配置" >&2; exit 1; }
XRAY=$(find_xray) || { echo "找不到 xray 可执行文件" >&2; exit 1; }
PY=python3

cmd_status() {
  echo "配置: $CONFIG"
  $PY - "$CONFIG" <<'PY'
import json,sys
c=json.load(open(sys.argv[1]))
rt=c.get("routing") or {}
print("domainStrategy:", rt.get("domainStrategy"))
print("outbounds:", [o.get("tag") for o in c.get("outbounds",[])])
for r in rt.get("rules",[]):
    tag=r.get("ruleTag","")
    print(f"  [{tag or '-'}] {json.dumps(r, ensure_ascii=False)[:160]}")
PY
}

cmd_analyze() {
  local log=""
  for p in "${LOG_CANDIDATES[@]}"; do [ -f "$p" ] && { log="$p"; break; }; done
  if [ -z "$log" ]; then
    echo "没找到 access.log。先开启访问日志（log.access）并重启，跑一段时间再来。"
    exit 0
  fi
  echo "分析 $log ..."
  grep -oE 'tcp:[^ ]+:[0-9]+|udp:[^ ]+:[0-9]+' "$log" \
    | sed -E 's/^(tcp|udp)://; s/:[0-9]+$//' \
    | sort | uniq -c | sort -rn | head -60
  echo
  echo "提示：把上面不属于 AI 的域名确认后可删除；漏掉的 AI 域名请补进 ALLOW_DOMAIN"
}

cmd_apply() {
  mkdir -p "$BACKUP_DIR"
  local ts; ts=$(date +%Y%m%d-%H%M%S)
  cp "$CONFIG" "$BACKUP_DIR/config.json.$ts"
  echo "已备份 -> $BACKUP_DIR/config.json.$ts"

  $PY - "$CONFIG" "$MARK_ALLOW" "$MARK_DENY" "${ALLOW_DOMAIN[@]}" "--" "${ALLOW_IP[@]}" <<'PY'
import json, sys
path, mark_allow, mark_deny = sys.argv[1], sys.argv[2], sys.argv[3]
rest = sys.argv[4:]
sep = rest.index("--")
domains, ips = rest[:sep], rest[sep+1:]

c = json.load(open(path, encoding="utf-8"))
c.setdefault("routing", {})
rt = c["routing"]
rt["domainStrategy"] = "AsIs"           # 按域名匹配，不做 DNS 解析
rules = [r for r in rt.get("rules", []) if r.get("ruleTag") not in (mark_allow, mark_deny)]

out_tags = [o.get("tag") for o in c.get("outbounds", [])]
direct = "direct" if "direct" in out_tags else ("freedom" if "freedom" in out_tags else out_tags[0])
if "blocked" not in out_tags:
    c.setdefault("outbounds", []).append({"protocol": "blackhole", "tag": "blocked"})

allow_rule = {"type": "field", "ruleTag": mark_allow, "domain": domains, "outboundTag": direct}
ip_rule    = {"type": "field", "ruleTag": mark_allow, "ip": ips, "outboundTag": direct}
deny_rule  = {"type": "field", "ruleTag": mark_deny, "network": "tcp,udp", "outboundTag": "blocked"}

rt["rules"] = [allow_rule, ip_rule] + rules + [deny_rule]
json.dump(c, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("规则已写入：allow=%d 域名 + %d IP 段；默认拒绝" % (len(domains), len(ips)))
PY

  if ! "$XRAY" run -test -config "$CONFIG" >/dev/null 2>&1; then
    echo "!! 配置校验失败，自动回滚" >&2
    cp "$BACKUP_DIR/config.json.$ts" "$CONFIG"
    exit 1
  fi
  echo "配置校验通过，重启服务..."
  restart_service
  sleep 2
  cmd_status
}

cmd_revert() {
  local last
  last=$(ls -1t "$BACKUP_DIR"/config.json.* 2>/dev/null | head -1 || true)
  [ -z "$last" ] && { echo "没有备份可回滚" >&2; exit 1; }
  cp "$last" "$CONFIG"
  echo "已回滚到 $last"
  restart_service
}

case "${1:---status}" in
  --status)  cmd_status ;;
  --analyze) cmd_analyze ;;
  --apply)   cmd_apply ;;
  --revert)  cmd_revert ;;
  *) echo "用法: $0 [--status|--analyze|--apply|--revert]"; exit 1 ;;
esac
