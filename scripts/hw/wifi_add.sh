#!/usr/bin/env bash
# Remember one more Wi-Fi network on this board, so it joins it by itself whenever it is in range.
# Use it to add the swarm network (e.g. swarm-net) while you set the board up at home: the board
# keeps your home Wi-Fi AND the swarm Wi-Fi, and picks whichever is there.
#
#   sudo scripts/hw/wifi_add.sh swarm-net          # asks for the password (not shown, not logged)
#   sudo scripts/hw/wifi_add.sh --list             # networks this board already remembers
#
# Raspberry Pi (Ubuntu Server): writes /etc/netplan/60-swarm-wifi-<name>.yaml, checks it with
#   'netplan generate' and only then applies it. Your current connection may drop for a few seconds.
# Jetson (Ubuntu desktop, NetworkManager): saves a connection profile with nmcli; it does not
#   disconnect you from the current network.
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

if [ "${1:-}" = "--list" ]; then
  if command -v nmcli >/dev/null && systemctl is-active -q NetworkManager; then
    nmcli -f NAME,TYPE,AUTOCONNECT connection show | grep -Ei "wifi|802-11|NAME"
  else
    netplan get wifis | grep -vi password    # the networks, without their passwords
  fi
  exit 0
fi
SSID="${1:-}"
[ -n "$SSID" ] || { sed -n '2,13p' "$0"; exit 1; }
[[ "$SSID" =~ ^[A-Za-z0-9._\ -]{1,32}$ ]] || { echo "unusual network name - add it by hand"; exit 1; }
read -r -s -p "password for '$SSID': " PW; echo
[ ${#PW} -ge 8 ] || { echo "a WPA2 password has at least 8 characters"; exit 1; }

IFACE="$(iw dev 2>/dev/null | awk '/Interface/{print $2; exit}')"
[ -n "$IFACE" ] || { echo "no Wi-Fi interface found (iw dev)"; exit 1; }

if command -v nmcli >/dev/null && systemctl is-active -q NetworkManager; then
  NAME="swarm-wifi-$SSID"
  nmcli connection delete "$NAME" >/dev/null 2>&1 || true
  nmcli connection add type wifi ifname "$IFACE" con-name "$NAME" ssid "$SSID" \
    wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$PW" connection.autoconnect yes >/dev/null
  echo "ok: '$SSID' saved as NetworkManager connection '$NAME' (autoconnect on $IFACE)"
  echo "check: nmcli connection show | grep '$NAME'"
  exit 0
fi

# netplan (Ubuntu Server on the Pi)
command -v netplan >/dev/null || { echo "neither NetworkManager nor netplan found"; exit 1; }
# cloud-init must not rewrite the network settings at the next boot
CI=/etc/cloud/cloud.cfg.d/99-swarm-disable-network-config.cfg
if [ -d /etc/cloud/cloud.cfg.d ] && [ ! -f "$CI" ]; then
  echo "network: {config: disabled}" > "$CI"
  echo "ok: cloud-init will no longer overwrite the network settings"
fi
SAFE="$(echo "$SSID" | tr -c 'A-Za-z0-9._-' '_' )"
F="/etc/netplan/60-swarm-wifi-$SAFE.yaml"
BAK=""
[ -f "$F" ] && { BAK="$(mktemp)"; cp "$F" "$BAK"; }
umask 077
PW_ESC="${PW//\\/\\\\}"; PW_ESC="${PW_ESC//\"/\\\"}"
cat > "$F" <<YAML
# written by scripts/hw/wifi_add.sh - the board joins '$SSID' whenever it is in range
network:
  version: 2
  wifis:
    $IFACE:
      optional: true
      dhcp4: true
      access-points:
        "$SSID":
          password: "$PW_ESC"
YAML
chmod 600 "$F"
if ! netplan generate 2>/tmp/netplan-err; then
  echo "netplan rejected the new file - nothing applied:"; cat /tmp/netplan-err
  if [ -n "$BAK" ]; then cp "$BAK" "$F"; else rm -f "$F"; fi
  exit 1
fi
echo "ok: $F written and checked by netplan"
echo "applying (an SSH session over Wi-Fi may freeze for a few seconds, then carry on) ..."
netplan apply
sleep 5
echo "now connected: $(iw dev "$IFACE" link | awk -F': ' '/SSID/{print $2}' || echo '?')"
echo "check: sudo scripts/hw/wifi_add.sh --list   (every network this board will join)"
