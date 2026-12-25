#!/usr/bin/env bash
# 备份当前网络/守护状态到 ~/.local/share/claude-net-backup/<时间戳>/（latest 指向最近一份）。
# 只读采集，不改动网络。用法: bash scripts/guard/backup-network.sh [标签]
set -euo pipefail

REAL_USER="${SUDO_USER:-${CLAUDE_ENV_OWNER:-$(id -un)}}"
if [ "$REAL_USER" = "root" ]; then
  REAL_USER="$(awk -F: '$3 == 1000 {print $1; exit}' /etc/passwd)"
fi
REAL_HOME="$(getent passwd "$REAL_USER" | cut -d: -f6)"
ROOT="$REAL_HOME/.local/share/claude-net-backup"

if [ "$(id -u)" -ne 0 ]; then
  if [ "$(id -un)" = "$REAL_USER" ] && [ -w "$REAL_HOME" ]; then
    # 用户自己跑也能备份：nft/iptables 需要 root，取不到就跳过并标注。
    :
  else
    exec sudo bash "$0" "$@"
  fi
fi

mkdir -p "$ROOT"
TS="$(date +%Y%m%d-%H%M%S)"
LABEL="${1:-}"
DIR="$ROOT/${TS}${LABEL:+-$LABEL}"
mkdir -p "$DIR"

{
  echo "== ip addr =="; ip addr show 2>&1 || true
  echo "== ip route =="; ip route show 2>&1 || true
  echo "== ip rule =="; ip rule show 2>&1 || true
  echo "== resolvectl =="; resolvectl status 2>&1 || true
  echo "== nmcli =="; nmcli con show 2>&1 || true
  echo "== nft =="; nft list ruleset 2>&1 || true
  echo "== iptables =="; iptables-save 2>&1 || true
  echo "== sysctl ipv6 =="; sysctl net.ipv6.conf.all.disable_ipv6 net.ipv6.conf.default.disable_ipv6 2>&1 || true
  echo "== guard state =="; cat /opt/claude-env-client/logs/claude-guard.state 2>&1 || true
} > "$DIR/system.txt"

nft list ruleset > "$DIR/nft.rules" 2>/dev/null || true
iptables-save > "$DIR/iptables.rules" 2>/dev/null || true
ip addr show > "$DIR/ip-addr.txt" 2>/dev/null || true
ip route show > "$DIR/ip-route.txt" 2>/dev/null || true
ip rule show > "$DIR/ip-rule.txt" 2>/dev/null || true
cp -a /etc/netplan "$DIR/netplan" 2>/dev/null || true
cp -a /etc/NetworkManager "$DIR/NetworkManager" 2>/dev/null || true
cp -a /etc/systemd/resolved.conf "$DIR/resolved.conf" 2>/dev/null || true
cp -a /etc/systemd/resolved.conf.d "$DIR/resolved.conf.d" 2>/dev/null || true
cp -a /etc/hosts "$DIR/hosts" 2>/dev/null || true
cp -a /etc/nsswitch.conf "$DIR/nsswitch.conf" 2>/dev/null || true
cp -a /etc/sysctl.d/99-claude-ipv6.conf "$DIR/99-claude-ipv6.conf" 2>/dev/null || true
cp -a /etc/resolv.conf "$DIR/resolv.conf" 2>/dev/null || cp -a "$(readlink -f /etc/resolv.conf)" "$DIR/resolv.conf" 2>/dev/null || true
readlink /etc/resolv.conf > "$DIR/resolv.link" 2>/dev/null || true
[ -f "$REAL_HOME/.config/environment.d/95-claude-env-proxy.conf" ] && \
  cp -a "$REAL_HOME/.config/environment.d/95-claude-env-proxy.conf" "$DIR/95-proxy.conf" 2>/dev/null || true
for f in /opt/claude-env-client/guardian.config.json /opt/claude-env-client/logs/claude-guard.state; do
  [ -f "$f" ] && cp -a "$f" "$DIR/$(basename "$f")" 2>/dev/null || true
done
[ -f /var/lib/clash-verge-service/users/1000/runtime/config.yaml ] && \
  cp -a /var/lib/clash-verge-service/users/1000/runtime/config.yaml "$DIR/clash-config.yaml" 2>/dev/null || true

ln -sfn "$DIR" "$ROOT/latest"
chown -R "$REAL_USER":"$REAL_USER" "$ROOT" 2>/dev/null || true
chmod -R go-rwx "$ROOT" 2>/dev/null || true
chmod 700 "$ROOT" "$DIR" 2>/dev/null || true
echo "已备份到 $DIR"
