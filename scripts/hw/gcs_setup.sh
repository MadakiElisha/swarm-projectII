#!/usr/bin/env bash
# Prepare the GCS LAPTOP for the hardware swarm network (run once, on the laptop).
#
#   scripts/hw/gcs_setup.sh                    # network plan 192.168.50.x, 5 drones
#   scripts/hw/gcs_setup.sh --net 10.0.7 --count 5
#
#   * chrony serves time to the drones (works without internet: drones must agree on time)
#   * ~/.bashrc: same ROS domain + middleware as the drones, every drone listed as a discovery peer
#   * if the ufw firewall is on: allow the swarm subnet (DDS discovery/data and NTP)
# The laptop must have address <net>.10 on the swarm router (reserve it in the router's DHCP).
set -euo pipefail
NET="192.168.50"; COUNT=5; DOMAIN=7
while [ $# -gt 0 ]; do
  case "$1" in
    --net) NET="$2"; shift 2 ;;
    --count) COUNT="$2"; shift 2 ;;
    --domain) DOMAIN="$2"; shift 2 ;;
    *) echo "usage: $0 [--net 192.168.50] [--count 5] [--domain 7]"; exit 1 ;;
  esac
done
ok() { printf '   \033[1;32mok\033[0m  %s\n' "$*"; }

command -v chronyd >/dev/null || sudo apt-get install -y chrony
sudo tee /etc/chrony/conf.d/swarm-server.conf >/dev/null <<EOF
# written by scripts/hw/gcs_setup.sh: serve time to the swarm, even with no internet
allow $NET.0/24
local stratum 8
EOF
sudo systemctl restart chrony
ok "chrony serves time to $NET.0/24"

PEERS=""
for i in $(seq 1 "$COUNT"); do PEERS="${PEERS:+$PEERS;}$NET.$((10 + i))"; done
MARK="# >>> swarm gcs env >>>"
if grep -qF "$MARK" "$HOME/.bashrc"; then
  sed -i "/$MARK/,/# <<< swarm gcs env <<</d" "$HOME/.bashrc"
fi
cat >> "$HOME/.bashrc" <<EOF
$MARK
export SWARM_NET=$NET SWARM_COUNT=$COUNT SWARM_GCS_IP=$NET.10 SWARM_DOMAIN=$DOMAIN
export ROS_DOMAIN_ID=$DOMAIN RMW_IMPLEMENTATION=rmw_fastrtps_cpp ROS_AUTOMATIC_DISCOVERY_RANGE=SUBNET
export ROS_STATIC_PEERS="$PEERS"
# <<< swarm gcs env <<<
EOF
ok "~/.bashrc: domain $DOMAIN, Fast DDS, peers $PEERS (open a new terminal)"

if command -v ufw >/dev/null && sudo ufw status | grep -q "Status: active"; then
  sudo ufw allow from "$NET.0/24" >/dev/null
  ok "ufw: allowed $NET.0/24"
fi

if ip -o -4 addr show | grep -q " $NET.10/"; then
  ok "this laptop is $NET.10"
else
  printf '   \033[1;33m!!\033[0m  this laptop is not %s.10 on any interface: reserve that address for it in the router\n' "$NET"
fi
echo "next: python3 $(dirname "$0")/check_swarm_net.py   (with every board running check_companion.py --beacon)"
