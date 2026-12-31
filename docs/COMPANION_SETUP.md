# Setting up the onboard computers (2× Jetson Orin Nano, 3× Raspberry Pi 5)

This is step **L1-setup** of the validation ladder (see `docs/STATUS.md`): get the five drone
computers and the GCS laptop onto one network, running the same swarm software, with the time
in sync, and **prove it with checks** before any flight controller is connected.

No flight controller, no props, no flying. Detection (YOLO, Hailo, TensorRT) is not installed yet.

Every step ends with a **Check**. Don't move on until it passes. At the end you send me the
report files and we review them together.

> **Team versions of this guide** walk through the same procedure step by step for teammates
> setting up a board at home:
> * Raspberry Pi 5 + AI HAT+ (swarm-d1, d2, d3): https://claude.ai/artifact/TrSijcf8269byhmUfyuKjn
> * Jetson Orin Nano (swarm-d4, d5): https://claude.ai/artifact/LpU9HmFNgr5J8PiyTjpgaF
> * all boards together on the swarm router (team lead, Part S): https://claude.ai/artifact/RXDwdryxgyPB6PajnujKQq
>
> They add:
> * `check_companion.py --home`: the swarm-network checks are skipped (not failed) away from the swarm router;
> * `scripts/hw/wifi_add.sh swarm-net`: the board remembers the swarm Wi-Fi alongside the home Wi-Fi;
> * the AI HAT+ check (Hailo-8 visible on PCIe; no Hailo software needed yet) and `--no-hat`;
> * `check_companion.py --soak 10`: a 10-minute heat test under full load.
>
> Every board uses the username `swarm`.

---

## 0. What you need

| item | how many | notes |
|---|---|---|
| Wi-Fi router, dedicated to the swarm | 1 | any decent dual-band router; it will also go to the field |
| Jetson Orin Nano developer kit + its 19 V supply | 2 | |
| NVMe SSD for each Orin (or a 64 GB+ UHS-1 microSD) | 2 | NVMe is NVIDIA's recommendation (faster, bigger) |
| USB flash drive, 16 GB+ | 1 | for the Jetson installer (Jetson ISO) |
| DisplayPort monitor (or DP→HDMI adapter) + USB keyboard, or a USB-to-TTL serial cable | 1 | the Orin's first-boot wizard needs one of them |
| Raspberry Pi 5 + official 27 W (5 V / 5 A) USB-C supply | 3 | a weaker supply causes under-voltage throttling |
| microSD card, 32 GB+ (A2 class), or NVMe via a HAT, for each Pi | 3 | |
| **3.3 V USB-to-serial adapter** (CP2102, FT232 or CH340) + 1 jumper wire | 5 | the link to each flight controller later (step 7) - see why below |
| GCS laptop: Ubuntu 24.04 with this repo already working | 1 | the one you run the simulations on |
| internet on the router | for setup | the boards download ROS and the code |

**Why a USB-to-serial adapter instead of the board's own UART pins:** on JetPack 7 (L4T r39.2), the
Orin Nano's 40-pin UART (pins 8/10) is reported not to transmit, with no fix from NVIDIA yet. On
the Pi 5, the GPIO14/15 UART under Ubuntu 24.04 is also reported unreliable. A 3.3 V adapter works
the same on both boards and avoids both problems.

### The plan: fill this in as you go

Suggested assignment: the Orins go on the 13-inch (more payload, and the camera/YOLO drone later)
and one 10-inch; the Pis go on the other three 10-inch drones.

| drone | airframe | computer | IP address | Wi-Fi MAC | check passed |
|---|---|---|---|---|---|
| GCS laptop | - | your laptop | 192.168.50.10 | | |
| D1 | 10-inch | Pi 5 #1 | 192.168.50.11 | | |
| D2 | 10-inch | Pi 5 #2 | 192.168.50.12 | | |
| D3 | 10-inch | Pi 5 #3 | 192.168.50.13 | | |
| D4 | 10-inch | Orin Nano #1 | 192.168.50.14 | | |
| D5 | 13-inch | Orin Nano #2 | 192.168.50.15 | | |

Label each computer with its drone number (tape on the case). The number becomes its swarm identity.

---

## 1. The router

1. Set the router's LAN to **192.168.50.1 / 255.255.255.0**. If you must use another network,
   e.g. 192.168.1.x, pass `--net 192.168.1` to every script below.
2. Name the Wi-Fi network (e.g. `swarm-net`), WPA2, a strong password.
3. Use a **fixed channel**, not auto: 2.4 GHz has the better range for the field; 5 GHz is fine on the bench.
4. **DHCP reservations:** you will add one per machine once you know its MAC (steps 3-5). The
   address of each board is how the others find it.

**Check:** the laptop joins `swarm-net` and gets online.

---

## 2. The GCS laptop

```bash
cd ~/swarm-projectII && git checkout decentralized-swarm && git pull
scripts/hw/gcs_setup.sh                 # (--net ... if you changed it)
```
This makes the laptop the swarm's **time server** (chrony; works with no internet) and sets its
ROS settings to match the drones (domain 7, Fast DDS, every drone listed as a discovery peer).
Reserve **192.168.50.10** for the laptop's Wi-Fi MAC (`ip link`) in the router, then reconnect.

**Check:**
```bash
ip -4 addr | grep 192.168.50.10                   # the laptop has its address
chronyc sources                                    # chrony running
grep -A4 "swarm gcs env" ~/.bashrc                 # ROS settings written
```

---

## 3. Raspberry Pi 5 × 3 (D1, D2, D3)

For each Pi:

1. **Flash Ubuntu Server 24.04 LTS (64-bit)** with Raspberry Pi Imager
   (*Choose OS → Other general-purpose OS → Ubuntu → Ubuntu Server 24.04 LTS (64-bit)*).
   In Imager's settings (gear icon / "Edit settings"): hostname `swarm-d1` (d2, d3), your
   username and password, the `swarm-net` Wi-Fi and its password, **enable SSH**.
   If your Imager doesn't apply the settings, edit `user-data` and `network-config` on the
   card's boot partition before the first boot (Ubuntu uses cloud-init).
2. Insert the card, connect the **27 W supply**, power on, wait ~3 minutes (first boot is slow).
3. Find it in the router's client list, then **reserve 192.168.50.1N** for its MAC and reboot it.
4. From the laptop: `ssh <user>@192.168.50.11`
5. Update everything, including the bootloader:
   ```bash
   sudo apt update && sudo apt full-upgrade -y
   sudo rpi-eeprom-update            # shows the bootloader date; if it offers an update:
   sudo rpi-eeprom-update -a && sudo reboot
   ```

**Check:**
```bash
lsb_release -d                     # Ubuntu 24.04.x LTS
uname -m                           # aarch64
cat /proc/device-tree/model; echo  # Raspberry Pi 5 ...
hostname -I                        # 192.168.50.1N
```

---

## 4. Jetson Orin Nano × 2 (D4, D5)

NVIDIA's current method (JetPack 7.2.x) is the **Jetson ISO** written to a USB drive. SD card
images are no longer provided. The ISO installs onto the NVMe (recommended) or a microSD.

1. **Firmware first.** JetPack 7.2.x needs the board's firmware to be at least **36.0** (the
   JetPack 6 generation). Connect the monitor and keyboard, power on, press **Esc** at the NVIDIA
   logo: the version is at the top of the setup menu.
   * **≥ 36.0:** continue.
   * **Older (a board that shipped with JetPack 5):** first follow NVIDIA's *JetPack 6.x Update Path*
     for the Orin Nano dev kit, then come back.
   * No monitor? A USB-to-TTL cable on the button header (RXD pin 3, TXD pin 4, GND pin 7) gives
     the same menu in a serial terminal.
2. On the laptop, download the **Jetson ISO r39.2.1** (JetPack 7.2.1) from NVIDIA's JetPack page and
   write it to the USB drive with **balenaEtcher**. Copying the file onto the drive won't work.
3. Fit the NVMe, insert the USB drive, power on, press Esc → **Boot Manager** → the USB drive.
4. When it asks to **update firmware, press Y** within 30 seconds (if it times out, the install
   fails later). Let both update passes finish; it may reboot.
5. In the menu choose **Install Jetson ISO r39.2.1**, pick the NVMe, confirm (it erases the disk).
6. Remove the USB drive when told and reboot. **First-boot wizard** (monitor or serial): accept
   the licence, language, time zone, join `swarm-net`, username, password, and computer name
   `swarm-d4` (or `swarm-d5`). It can default to `localhost`; don't leave it like that.
7. Reserve **192.168.50.14 / .15** for its MAC in the router, reboot, then `ssh` in from the laptop.
8. `sudo apt update && sudo apt full-upgrade -y`

**Check:**
```bash
lsb_release -d                     # Ubuntu 24.04.x LTS
cat /etc/nv_tegra_release          # starts with "# R39 (release), REVISION: 2.x"
sudo nvpmodel -q                   # current power mode (we choose the drone's mode later)
hostname -I                        # 192.168.50.14 or .15
```

---

## 5. The swarm software (every board; the same commands)

```bash
git clone https://github.com/MadakiElisha/swarm-projectII.git ~/swarm-projectII
cd ~/swarm-projectII && git checkout decentralized-swarm
scripts/hw/install_companion.sh --id 1          # this board's drone number: 1..5
sudo reboot
```
(Private repository? Log in first with `gh auth login`, or clone with a personal access token.)

The script takes 20-40 minutes and can be re-run safely. It installs:
* ROS 2 Jazzy (base) and the build tools;
* pyserial, pymavlink, numpy, yaml;
* chrony, to take its time from the laptop.

It writes the drone's settings to `/etc/swarm/drone.env`: number, addresses, ROS domain, and the
discovery peer list. It also turns off Wi-Fi power saving (which causes latency spikes) and
automatic upgrades (no surprises on a test day). Finally it builds the drone-side packages.

**Check:** after the reboot, step 6.

---

## 6. Check each board

On each board (SSH from the laptop is fine):
```bash
cd ~/swarm-projectII && python3 scripts/hw/check_companion.py
```
It checks, with a fix hint on anything that isn't right:

| group | what must pass |
|---|---|
| system | Ubuntu 24.04, arm64, the right board and OS release; disk space; temperature; Pi: no under-voltage |
| identity | DRONE_ID set, hostname `swarm-dN` |
| time | chrony synchronised **to the laptop**, offset under 50 ms |
| ROS 2 | Jazzy installed and sourced, Fast DDS, domain 7, the 5 discovery peers |
| python | yaml, numpy, **pyserial**, pymavlink |
| swarm software | workspace built, packages import, **same commit on every board** |
| swarm logic | 3 swarm scenarios (perimeter, drone loss, partition and re-merge) pass on this CPU, with timing |
| network | its planned address, Wi-Fi power save off, reaches the laptop and the other boards |
| flight-controller link | WARN "adapter missing" is expected until step 7 |

**Pass:** no FAIL lines. Any WARN about other boards being unreachable just means they aren't set up yet.
It writes `~/swarm_checks/swarm-dN-<time>.json`.

---

## 7. The flight-controller link adapter (no flight controller yet)

1. Set the adapter's voltage jumper to **3.3 V** (the F405 is a 3.3 V board).
2. Plug it into the board, then: `scripts/hw/fc_link.sh`
   It gives the adapter the fixed name **/dev/swarm-fc**, so the drone software always finds it.
3. Put a jumper wire between the adapter's **TX and RX** pins, then:
   ```bash
   python3 scripts/hw/check_companion.py --loopback
   ```
   **Pass:** `loopback 115200` and `loopback 921600` both "512/512 bytes back intact".
4. Remove the jumper. (Wiring the adapter to the flight controller is the next stage, with the
   F405 set-up guide: TX→RX, RX→TX, GND→GND, **never** the adapter's power pin.)

---

## 8. The whole network: every board, the laptop, each other

The swarm doesn't need the laptop, but it does need **every drone to hear every other drone**.
This test proves that, and that the clocks agree:

1. On **every board** (one SSH window each, or one after another within a minute):
   ```bash
   cd ~/swarm-projectII && python3 scripts/hw/check_companion.py --beacon 120
   ```
2. On the **laptop**, while they run:
   ```bash
   cd ~/swarm-projectII && python3 scripts/hw/check_swarm_net.py --seconds 90
   ```

**Pass:** "PASS: all 5 boards reachable, talking to the GCS and to each other, clocks agree", i.e.:
* every board's messages reach the laptop with under 10% lost;
* every board hears the laptop and all four other boards;
* clock plus network delay under 50 ms median (150 ms at the 95th percentile).

The report says exactly which board fails what and the likely cause.

Do it **twice**: once with the boards on the desk, and once with them spread around the house or
yard at different distances from the router. That gives a first feel for Wi-Fi range.

---

## 9. Send me the evidence

From the laptop, collect every report:
```bash
mkdir -p ~/swarm_reports && for i in 1 2 3 4 5; do scp "<user>@192.168.50.1$i:swarm_checks/*.json" ~/swarm_reports/; done
cp ~/swarm_checks/gcs-net-*.json ~/swarm_reports/
```
Attach them here, together with the filled-in plan table from step 0. We review them together
and decide go/no-go for the next stage (see "What comes next").

---

## Troubleshooting

| symptom | likely cause | fix |
|---|---|---|
| Orin installer fails late | the firmware prompt timed out | rerun and press **Y** within 30 s |
| Orin firmware older than 36.0 | board shipped with JetPack 5 | NVIDIA's JetPack 6.x Update Path first |
| Orin shows `localhost` on the network | hostname not set in the wizard | `sudo hostnamectl set-hostname swarm-d4`, reboot |
| Pi: power supply WARN/FAIL | weak supply or cable | official 27 W supply; on the drone a 5 A BEC |
| time: "not synchronised" | laptop chrony not serving, or firewall | `scripts/hw/gcs_setup.sh`; `chronyc sources -v` on the board |
| time source is not the GCS | internet servers preferred | fine on the bench; in the field the laptop is the only source |
| board can't reach the laptop | different Wi-Fi, or no reservation | same SSID; check the router's client list |
| board doesn't hear another board | discovery: peers or domain differ | `cat /etc/swarm/drone.env` on both; same `ROS_DOMAIN_ID`; rerun the install with the right `--id`/`--net` |
| `loopback` FAIL | jumper missing, adapter at 5 V, wrong device | jumper TX↔RX, 3.3 V, `ls -l /dev/swarm-fc` |
| `permission` FAIL on the port | not in dialout yet | log out and back in (or reboot) |
| code version WARN | boards on different commits | `git pull` on every board, re-run step 5 |

---

## What comes next

* **L1, the bench swarm:** each board runs its own simulated ArduPilot plus the real swarm
  software over this Wi-Fi: the full decentralized logic on the real computers and network,
  with fault injection (pull a board's power, Wi-Fi off, laptop off). I'll prepare that mode.
* **F405 set-up guide:** flash ArduCopter, wiring, parameters, then `check_companion.py --fc`
  talks to the real flight controller (hardware in the loop, props off).
