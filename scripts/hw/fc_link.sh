#!/usr/bin/env bash
# Give this board's USB-to-serial adapter (the link to the flight controller) a fixed name:
# /dev/swarm-fc. Then the drone software always finds it, whatever order USB devices appear in.
#
#   scripts/hw/fc_link.sh            # list adapters; if exactly one, set it up
#   scripts/hw/fc_link.sh /dev/ttyUSB0
#
# Why an adapter and not the 40-pin UART: on JetPack 7 (L4T r39.2) the Orin Nano's 40-pin UART1
# transmit pin is reported not to drive, and the Pi 5's GPIO14/15 UART under Ubuntu 24.04 is
# reported unreliable. A 3.3 V USB-to-serial adapter (CP2102 / FT232 / CH340) works the same on
# both boards. docs/COMPANION_SETUP.md, step 7.
set -euo pipefail

mapfile -t PORTS < <(ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null || true)
if [ $# -ge 1 ]; then
  DEV="$1"
elif [ ${#PORTS[@]} -eq 1 ]; then
  DEV="${PORTS[0]}"
else
  echo "USB serial devices found: ${PORTS[*]:-none}"
  echo "plug in ONLY the flight-controller adapter and run again, or name it: $0 /dev/ttyUSB0"
  exit 1
fi
[ -e "$DEV" ] || { echo "$DEV does not exist"; exit 1; }

PROPS="$(udevadm info -q property -n "$DEV")"
get() { echo "$PROPS" | awk -F= -v k="$1" '$1==k{print $2}'; }
VID="$(get ID_VENDOR_ID)"; PID="$(get ID_MODEL_ID)"; SER="$(get ID_SERIAL_SHORT)"; NAME="$(get ID_SERIAL)"
[ -n "$VID" ] && [ -n "$PID" ] || { echo "could not read the USB ids of $DEV"; exit 1; }
echo "adapter: $NAME  (vendor $VID, product $PID, serial ${SER:-none})"

MATCH="SUBSYSTEM==\"tty\", ATTRS{idVendor}==\"$VID\", ATTRS{idProduct}==\"$PID\""
[ -n "$SER" ] && MATCH="$MATCH, ATTRS{serial}==\"$SER\""
RULE="$MATCH, SYMLINK+=\"swarm-fc\", GROUP=\"dialout\", MODE=\"0660\""
echo "# written by scripts/hw/fc_link.sh: the flight-controller link of this drone" | sudo tee /etc/udev/rules.d/99-swarm-fc.rules >/dev/null
echo "$RULE" | sudo tee -a /etc/udev/rules.d/99-swarm-fc.rules >/dev/null
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=tty
sleep 1
if [ -e /dev/swarm-fc ]; then
  echo "ok: /dev/swarm-fc -> $(readlink -f /dev/swarm-fc)"
  echo "next: python3 $(dirname "$0")/check_companion.py --loopback   (with a jumper between the adapter's TX and RX)"
else
  echo "rule written but /dev/swarm-fc did not appear - unplug and replug the adapter, then: ls -l /dev/swarm-fc"
  exit 1
fi
