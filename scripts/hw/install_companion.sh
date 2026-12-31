#!/usr/bin/env bash
# Set up ONE onboard computer (Jetson Orin Nano or Raspberry Pi 5) to run one drone's swarm
# software. Safe to run again: every step checks before it changes anything.
#
#   scripts/hw/install_companion.sh --id 3                    # drone D3, default network plan
#   scripts/hw/install_companion.sh --id 3 --net 192.168.50   # GCS .10, drones .11 .12 ...
#
# It installs:  ROS 2 Jazzy (ros-base) + build tools, Python deps (pymavlink, pyserial, numpy,
#               yaml), chrony (time from the GCS laptop), small tools (iperf3, picocom, tmux)
# It writes:    /etc/swarm/drone.env (DRONE_ID, ROS domain, discovery peers), a chrony source,
#               a service that keeps Wi-Fi power saving off, and builds the swarm workspace.
# It does NOT:  touch the flight controller, install perception (YOLO/Hailo/TensorRT), or
#               flash anything. Run scripts/hw/check_companion.py afterwards.
#
# docs/COMPANION_SETUP.md walks through the whole procedure.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ID=""; NET="192.168.50"; COUNT=5; DOMAIN=7; SET_HOST=1; AUTO_UPD=0; ANY=0
usage() { sed -n '2,16p' "$0"; exit 1; }
while [ $# -gt 0 ]; do
  case "$1" in
    --id) ID="$2"; shift 2 ;;
    --net) NET="$2"; shift 2 ;;
    --count) COUNT="$2"; shift 2 ;;
    --domain) DOMAIN="$2"; shift 2 ;;
    --keep-hostname) SET_HOST=0; shift ;;
    --keep-auto-updates) AUTO_UPD=1; shift ;;
    --allow-any-machine) ANY=1; shift ;;        # testing only: skip the board/arch checks
    -h|--help) usage ;;
    *) echo "unknown option $1"; usage ;;
  esac
done
[[ "$ID" =~ ^[1-9][0-9]*$ ]] || { echo "give the drone number: --id N"; exit 1; }
[ "$ID" -le "$COUNT" ] || { echo "--id $ID is above --count $COUNT"; exit 1; }
[ "$(id -u)" -ne 0 ] || { echo "run as your normal user (it uses sudo where needed)"; exit 1; }

step() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
ok()   { printf '   \033[1;32mok\033[0m  %s\n' "$*"; }
warn() { printf '   \033[1;33m!!\033[0m  %s\n' "$*"; }

# ------------------------------------------------------------------ 0. what are we on
step "0. this machine"
. /etc/os-release
ARCH="$(uname -m)"
MODEL="$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo unknown)"
echo "   $PRETTY_NAME, $ARCH, $MODEL"
if [ "$ANY" -eq 0 ]; then
  [ "${VERSION_ID:-}" = "24.04" ] || { echo "needs Ubuntu 24.04 (Pi 5: Ubuntu Server 24.04; Orin: JetPack 7.2.x)"; exit 1; }
  [ "$ARCH" = "aarch64" ] || { echo "expected an arm64 board (aarch64); use --allow-any-machine only for testing"; exit 1; }
fi
ok "Ubuntu ${VERSION_ID:-?} on $ARCH"

# ------------------------------------------------------------------ 1. ROS 2 Jazzy
step "1. ROS 2 Jazzy"
if [ -f /opt/ros/jazzy/setup.bash ]; then
  ok "already installed"
else
  sudo apt-get update
  sudo apt-get install -y locales software-properties-common curl
  sudo locale-gen en_US en_US.UTF-8
  sudo update-locale LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8
  export LANG=en_US.UTF-8
  sudo add-apt-repository -y universe
  ROS_APT_SOURCE_VERSION=$(curl -s https://api.github.com/repos/ros-infrastructure/ros-apt-source/releases/latest \
                           | grep -F "tag_name" | awk -F\" '{print $4}')
  [ -n "$ROS_APT_SOURCE_VERSION" ] || { echo "could not reach GitHub to find the ROS apt source - check internet"; exit 1; }
  CODENAME=$(. /etc/os-release && echo "${UBUNTU_CODENAME:-${VERSION_CODENAME}}")
  curl -L -o /tmp/ros2-apt-source.deb \
    "https://github.com/ros-infrastructure/ros-apt-source/releases/download/${ROS_APT_SOURCE_VERSION}/ros2-apt-source_${ROS_APT_SOURCE_VERSION}.${CODENAME}_all.deb"
  sudo dpkg -i /tmp/ros2-apt-source.deb
  sudo apt-get update
  sudo apt-get upgrade -y
  sudo apt-get install -y ros-jazzy-ros-base ros-dev-tools
  ok "installed"
fi

# ------------------------------------------------------------------ 2. system packages
step "2. system packages"
sudo apt-get install -y --no-install-recommends \
  python3-yaml python3-numpy python3-serial python3-lxml python3-pip python3-dev build-essential \
  chrony git tmux htop iperf3 picocom iw iproute2 iputils-ping avahi-daemon pciutils
ok "python3-serial (pyserial) is required: pymavlink cannot open a serial port without it"

# ------------------------------------------------------------------ 3. pymavlink
step "3. pymavlink"
if python3 -c "import pymavlink.mavutil" 2>/dev/null; then
  ok "already importable ($(python3 -c 'import importlib.metadata as m; print(m.version("pymavlink"))'))"
else
  # system Python is "externally managed" on 24.04; a user install next to the apt packages
  python3 -m pip install --user --break-system-packages "pymavlink>=2.4.40,<2.5"
  ok "installed"
fi

# ------------------------------------------------------------------ 4. serial port access
step "4. serial port access (dialout group)"
if id -nG "$USER" | tr ' ' '\n' | grep -qx dialout; then
  ok "$USER is in dialout"
else
  sudo usermod -aG dialout "$USER"
  warn "added $USER to dialout - log out and back in (or reboot) before the serial checks"
fi

# ------------------------------------------------------------------ 5. identity + network plan
step "5. identity and network plan"
GCS_IP="$NET.10"
SELF_IP="$NET.$((10 + ID))"
PEERS="$GCS_IP"
for i in $(seq 1 "$COUNT"); do [ "$i" -eq "$ID" ] || PEERS="$PEERS;$NET.$((10 + i))"; done
HOST="swarm-d$ID"
if [ "$SET_HOST" -eq 1 ] && [ "$(hostname)" != "$HOST" ]; then
  sudo hostnamectl set-hostname "$HOST"
  grep -q "127.0.1.1 $HOST" /etc/hosts || echo "127.0.1.1 $HOST" | sudo tee -a /etc/hosts >/dev/null
  sudo systemctl restart avahi-daemon 2>/dev/null || true
  ok "hostname set to $HOST"
else
  ok "hostname $(hostname)"
fi
sudo mkdir -p /etc/swarm
sudo tee /etc/swarm/drone.env >/dev/null <<EOF
# written by scripts/hw/install_companion.sh - drone D$ID
export DRONE_ID=$ID
export SWARM_NET=$NET
export SWARM_GCS_IP=$GCS_IP
export SWARM_SELF_IP=$SELF_IP
export SWARM_COUNT=$COUNT
export SWARM_DOMAIN=$DOMAIN
export ROS_DOMAIN_ID=$DOMAIN
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
export ROS_AUTOMATIC_DISCOVERY_RANGE=SUBNET
# Wi-Fi multicast is unreliable: list every other machine so discovery also goes unicast
export ROS_STATIC_PEERS="$PEERS"
export SWARM_ROOT=$ROOT
EOF
ok "/etc/swarm/drone.env: D$ID at $SELF_IP, GCS $GCS_IP, peers $PEERS"
MARK="# >>> swarm drone env >>>"
if ! grep -qF "$MARK" "$HOME/.bashrc"; then
  cat >> "$HOME/.bashrc" <<EOF

$MARK
source /opt/ros/jazzy/setup.bash
[ -f /etc/swarm/drone.env ] && source /etc/swarm/drone.env
[ -f "$ROOT/ros2_ws/install/setup.bash" ] && source "$ROOT/ros2_ws/install/setup.bash"
# <<< swarm drone env <<<
EOF
  ok "~/.bashrc sources ROS, the drone env and the workspace"
else
  ok "~/.bashrc already set up"
fi

# ------------------------------------------------------------------ 6. time from the GCS laptop
step "6. time sync (chrony, from the GCS laptop)"
sudo tee /etc/chrony/conf.d/swarm.conf >/dev/null <<EOF
# written by scripts/hw/install_companion.sh: the GCS laptop is the swarm's time server
# (it serves time even without internet). Internet pools stay as a fallback.
server $GCS_IP iburst prefer minpoll 4 maxpoll 6
EOF
sudo systemctl restart chrony
ok "chrony prefers $GCS_IP (check: chronyc sources)"

# ------------------------------------------------------------------ 7. Wi-Fi power saving off
step "7. Wi-Fi power saving off (it adds 100+ ms latency spikes)"
sudo tee /usr/local/sbin/swarm-wifi-nopowersave >/dev/null <<'EOF'
#!/bin/sh
# every Wi-Fi interface: power saving off (written by scripts/hw/install_companion.sh)
for d in $(iw dev | awk '/Interface/{print $2}'); do
  iw dev "$d" set power_save off || true
done
EOF
sudo chmod 755 /usr/local/sbin/swarm-wifi-nopowersave
sudo tee /etc/systemd/system/swarm-wifi-nopowersave.service >/dev/null <<'EOF'
[Unit]
Description=Swarm: keep Wi-Fi power saving off (latency)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/swarm-wifi-nopowersave
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now swarm-wifi-nopowersave.service >/dev/null 2>&1 || warn "could not start the Wi-Fi service (no Wi-Fi yet?)"
ok "enabled"

# ------------------------------------------------------------------ 8. no surprise upgrades
step "8. automatic upgrades"
if [ "$AUTO_UPD" -eq 0 ]; then
  sudo systemctl disable --now unattended-upgrades.service apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1 || true
  ok "off (a test day must not start with packages changing under you; update deliberately)"
else
  ok "left as they were (--keep-auto-updates)"
fi

# ------------------------------------------------------------------ 9. build the swarm workspace
step "9. build the swarm software"
# shellcheck disable=SC1091
set +u; source /opt/ros/jazzy/setup.bash; set -u
cd "$ROOT/ros2_ws"
# the drone side only: no perception (YOLO/TensorRT/Hailo) yet
colcon build --packages-up-to swarm_bringup --event-handlers console_cohesion+ 2>&1 | tail -4
ok "built: $(ls install | grep -c '^swarm_') swarm packages"

step "done - D$ID"
cat <<EOF
   Next:
     1. reboot (hostname, dialout group, chrony and Wi-Fi settings all apply cleanly)
     2. python3 $ROOT/scripts/hw/check_companion.py
     3. send me the report file it writes (~/swarm_checks/...)
EOF
