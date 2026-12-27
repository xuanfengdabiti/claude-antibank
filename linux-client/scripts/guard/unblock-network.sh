#!/usr/bin/env bash
# 一键恢复网络：停/禁用守护与 watchdog → 删除 claude_guard nft 表 → state=open。
# 默认不改任何系统网络文件（只解封，最安全）；需要按快照恢复网络配置时显式加 --restore
# （--full 额外恢复 DNS/sysctl/resolv.conf）。恢复前先存一份 pre-restore 快照（可回滚）。
# 用法: bash scripts/guard/unblock-network.sh [--restore | --full] [--restore-snapshot DIR]
set -euo pipefail

REAL_USER="${SUDO_USER:-${CLAUDE_ENV_OWNER:-$(id -un)}}"
if [ "$REAL_USER" = "root" ]; then
  REAL_USER="$(awk -F: '$3 == 1000 {print $1; exit}' /etc/passwd)"
fi
REAL_HOME="$(getent passwd "$REAL_USER" | cut -d: -f6)"
ROOT="$REAL_HOME/.local/share/claude-net-backup"
GUARD_DIR="${CLAUDE_GUARD_ROOT:-/opt/claude-env-client}"
FULL=0; RESTORE=0; SNAP=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --full) FULL=1; RESTORE=1 ;;
    --restore) RESTORE=1 ;;
    --restore-snapshot) SNAP="${2:-}"; RESTORE=1; shift ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$(id -u)" -ne 0 ]; then
  exec sudo bash "$0" "$@"
fi

SRC="${SNAP:-$ROOT/latest}"
if [ -n "$SNAP" ] && [ ! -d "$SNAP" ]; then echo "快照不存在：$SNAP" >&2; exit 1; fi

# 1) 先存恢复前快照（回滚用）
TS="$(date +%Y%m%d-%H%M%S)"
PRE="$ROOT/pre-restore-$TS"
mkdir -p "$PRE"
nft list ruleset > "$PRE/nft.rules" 2>/dev/null || true
ip addr show > "$PRE/ip-addr.txt" 2>/dev/null || true
ip route show > "$PRE/ip-route.txt" 2>/dev/null || true
cp -a /etc/netplan "$PRE/netplan" 2>/dev/null || true
cp -a /etc/NetworkManager "$PRE/NetworkManager" 2>/dev/null || true
cp -a /etc/hosts "$PRE/hosts" 2>/dev/null || true
cp -a /etc/resolv.conf "$PRE/resolv.conf" 2>/dev/null || true
cp -a /etc/sysctl.d/99-claude-ipv6.conf "$PRE/99-claude-ipv6.conf" 2>/dev/null || true
[ -f "$REAL_HOME/.config/environment.d/95-claude-env-proxy.conf" ] && \
  cp -a "$REAL_HOME/.config/environment.d/95-claude-env-proxy.conf" "$PRE/95-proxy.conf" 2>/dev/null || true
chown -R "$REAL_USER":"$REAL_USER" "$PRE" 2>/dev/null || true
chmod -R go-rwx "$PRE" 2>/dev/null || true
echo "恢复前快照：$PRE"

# 2) 停守护 + 清理封锁
systemctl stop claude-guard.service 2>/dev/null || true
systemctl stop claude-guard-watchdog.timer 2>/dev/null || true
systemctl disable claude-guard.service claude-guard-watchdog.timer >/dev/null 2>&1 || true
nft delete table inet claude_guard 2>/dev/null || true
mkdir -p "$GUARD_DIR/logs"
printf 'open\n' > "$GUARD_DIR/logs/claude-guard.state" 2>/dev/null || true
chown "$REAL_USER":"$REAL_USER" "$GUARD_DIR/logs/claude-guard.state" 2>/dev/null || true

# 3) 按快照恢复网络文件（仅 --restore / --full 时执行；默认只解封、不动系统文件）
if [ "$RESTORE" -eq 1 ] && [ -d "$SRC" ]; then
  [ -d "$SRC/netplan" ] && cp -a "$SRC/netplan/." /etc/netplan/ 2>/dev/null || true
  [ -d "$SRC/NetworkManager" ] && cp -a "$SRC/NetworkManager/." /etc/NetworkManager/ 2>/dev/null || true
  [ -f "$SRC/hosts" ] && cp -a "$SRC/hosts" /etc/hosts 2>/dev/null || true
  if [ "$FULL" -eq 1 ]; then
    [ -f "$SRC/resolved.conf" ] && cp -a "$SRC/resolved.conf" /etc/systemd/resolved.conf 2>/dev/null || true
    [ -d "$SRC/resolved.conf.d" ] && cp -a "$SRC/resolved.conf.d/." /etc/systemd/resolved.conf.d/ 2>/dev/null || true
    [ -f "$SRC/99-claude-ipv6.conf" ] && cp -a "$SRC/99-claude-ipv6.conf" /etc/sysctl.d/99-claude-ipv6.conf 2>/dev/null || true
    target="$(cat "$SRC/resolv.link" 2>/dev/null || true)"
    [ -n "$target" ] && ln -sf "$target" /etc/resolv.conf 2>/dev/null || true
    sysctl --system >/dev/null 2>&1 || true
    systemctl restart systemd-resolved 2>/dev/null || true
    resolvectl flush-caches 2>/dev/null || true
  fi
fi

# 4) 重新加载网络：默认只 reload 配置，不重启 NetworkManager / 不断 WiFi。
#    只有确实没有默认路由时才重连当前 WiFi。
nmcli con reload >/dev/null 2>&1 || true
sleep 1
if ! ip route show default 2>/dev/null | grep -q .; then
  echo "未检测到默认路由，尝试重连 WiFi..."
  nmcli radio wifi on >/dev/null 2>&1 || true
  nmcli -t -f NAME,TYPE con show 2>/dev/null | awk -F: '$2=="802-11-wireless"{print $1}' | while read -r name; do
    [ -n "$name" ] && nmcli con up "$name" >/dev/null 2>&1 || true
  done
  sleep 2
fi
ip route flush cache 2>/dev/null || true

if [ "$RESTORE" -eq 0 ]; then
  echo "（未改动系统网络文件；如需按快照恢复网络配置请加 --restore）"
fi
echo "已恢复网络并停用 claude-guard。当前："
systemctl is-active claude-guard.service 2>&1 || true
ip route show 2>/dev/null | head -5 || true
if command -v curl >/dev/null 2>&1; then
  code="$(curl -s --max-time 5 --noproxy '*' -o /dev/null -w '%{http_code}' http://www.baidu.com 2>/dev/null || true)"
  echo "直连探测 baidu.com HTTP ${code:-失败}"
fi
