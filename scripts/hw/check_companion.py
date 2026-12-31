#!/usr/bin/env python3
"""Check that THIS onboard computer is set up correctly to run one drone's swarm software.

    python3 scripts/hw/check_companion.py               # everything that needs no extra wiring
    python3 scripts/hw/check_companion.py --home        # set up away from the swarm Wi-Fi (at home):
                                                        # swarm-network checks are skipped, not failed
    python3 scripts/hw/check_companion.py --soak 10     # + 10-minute heat test under load
    python3 scripts/hw/check_companion.py --loopback    # + serial loopback (jumper TX<->RX on the adapter)
    python3 scripts/hw/check_companion.py --fc          # + talk to the flight controller (adapter wired to it)
    python3 scripts/hw/check_companion.py --beacon 60   # network test: announce this board on ROS for 60 s
                                                        # (run on all boards; check_swarm_net.py on the GCS)

Every check prints PASS / WARN / FAIL / SKIP with a hint for fixing it. A JSON report is written
to ~/swarm_checks/; send it over so we review the same evidence. Exit code 1 if anything FAILs.
docs/COMPANION_SETUP.md explains each check.
"""
import argparse
import glob
import json
import os
import platform
import random
import re
import shutil
import socket
import subprocess
import sys
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
RESULTS = []
HOME = False        # --home: not on the swarm network yet
NO_HAT = False      # --no-hat
COL = {"PASS": "\033[1;32m", "WARN": "\033[1;33m", "FAIL": "\033[1;31m", "SKIP": "\033[2m", "INFO": "\033[1;36m"}


def rec(group, name, status, detail="", hint=""):
    RESULTS.append({"group": group, "check": name, "status": status, "detail": detail, "hint": hint})
    c = COL.get(status, "") if sys.stdout.isatty() else ""
    e = "\033[0m" if c else ""
    print(f"  {c}{status:4s}{e}  {name:30s} {detail}")
    if hint and status in ("WARN", "FAIL"):
        print(f"        -> {hint}")


def sh(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)


def drone_env():
    """The drone's settings: the environment, or /etc/swarm/drone.env if this shell lacks them."""
    env = {}
    try:
        for line in open("/etc/swarm/drone.env"):
            m = re.match(r'\s*export\s+(\w+)=(.*)', line)
            if m:
                env[m.group(1)] = m.group(2).strip().strip('"')
    except OSError:
        pass
    for k in list(env) + ["DRONE_ID", "ROS_DISTRO", "RMW_IMPLEMENTATION", "ROS_DOMAIN_ID", "ROS_STATIC_PEERS"]:
        if os.environ.get(k):
            env[k] = os.environ[k]
    return env


# ------------------------------------------------------------------------------- the checks
def c_system():
    print("\n[system]")
    osr = {}
    try:
        for line in open("/etc/os-release"):
            k, _, v = line.strip().partition("=")
            osr[k] = v.strip('"')
    except OSError:
        pass
    ver = osr.get("VERSION_ID", "?")
    rec("system", "Ubuntu 24.04", "PASS" if ver == "24.04" else "FAIL", osr.get("PRETTY_NAME", "?"),
        "Pi 5: Ubuntu Server 24.04 LTS; Orin Nano: JetPack 7.2.x (Ubuntu 24.04)")
    arch = platform.machine()
    rec("system", "arm64 board", "PASS" if arch == "aarch64" else "WARN", arch,
        "not an arm64 board - fine for testing this script, not a drone computer")
    model = ""
    try:
        model = open("/proc/device-tree/model").read().strip("\0 \n")
    except OSError:
        pass
    if os.path.exists("/etc/nv_tegra_release") or "NVIDIA" in model:
        rel = open("/etc/nv_tegra_release").readline().strip() if os.path.exists("/etc/nv_tegra_release") else ""
        m = re.search(r"R(\d+).*REVISION:\s*([\d.]+)", rel)
        major, rev = (int(m.group(1)), m.group(2)) if m else (0, "?")
        ok = major >= 39
        rec("system", "Jetson Linux (L4T) r39.2+", "PASS" if ok else "FAIL", f"{model}; {rel or 'no nv_tegra_release'}",
            "install JetPack 7.2.x with the Jetson ISO (docs/COMPANION_SETUP.md step 4)")
        rc, out = sh(["nvpmodel", "-q"])
        rec("system", "power mode", "INFO", out.splitlines()[0] if rc == 0 and out else "nvpmodel not readable")
    elif "Raspberry Pi 5" in model:
        rec("system", "Raspberry Pi 5", "PASS", model)
        rc, out = sh(["vcgencmd", "get_throttled"])
        if rc == 0 and "throttled=" in out:
            v = int(out.split("=")[1], 16)
            if v == 0:
                rec("system", "power supply", "PASS", "no under-voltage or throttling since boot")
            elif v & 0x1 or v & 0x4:
                rec("system", "power supply", "FAIL", f"throttled={out.split('=')[1]} (under-voltage/throttling NOW)",
                    "use a 5 V / 5 A supply (official 27 W USB-C on the bench; a 5 A BEC on the drone)")
            else:
                rec("system", "power supply", "WARN", f"throttled={out.split('=')[1]} (happened since boot)",
                    "under-voltage or overheating happened earlier: check the supply and cooling")
        else:
            rec("system", "power supply", "SKIP", "vcgencmd not available",
                "optional: install the Raspberry Pi userland tools to read under-voltage flags")
        rc, out = sh(["sudo", "-n", "rpi-eeprom-update"])
        rec("system", "bootloader EEPROM", "INFO",
            out.splitlines()[0] if rc in (0, 1) and out else "not readable (needs sudo)")
        c_ai_hat()
    else:
        rec("system", "board", "WARN", model or "unknown", "expected a Jetson Orin Nano or a Raspberry Pi 5")
    st = shutil.disk_usage("/")
    free = st.free / 1e9
    rec("system", "disk space", "PASS" if free >= 10 else ("WARN" if free >= 5 else "FAIL"), f"{free:.1f} GB free",
        "free some space: logs and ROS bags need room")
    try:
        mem = int(re.search(r"MemTotal:\s+(\d+)", open("/proc/meminfo").read()).group(1)) / 1e6
        rec("system", "memory", "INFO", f"{mem:.1f} GB")
    except (OSError, AttributeError):
        pass
    temps = []
    for z in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            temps.append(int(open(z).read()) / 1000.0)
        except (OSError, ValueError):
            pass
    if temps:
        t = max(temps)
        rec("system", "temperature", "PASS" if t < 70 else ("WARN" if t < 80 else "FAIL"), f"{t:.0f} C hottest zone",
            "add cooling (fan/heatsink): it will throttle in the sun")


def c_ai_hat():
    """Raspberry Pi AI HAT+ (Hailo-8): is the chip visible on PCIe? Needs no Hailo software."""
    if NO_HAT:
        rec("system", "AI HAT+ (Hailo-8)", "SKIP", "--no-hat")
        return
    if not shutil.which("lspci"):
        rec("system", "AI HAT+ (Hailo-8)", "FAIL", "'lspci' missing", "sudo apt install pciutils")
        return
    rc, out = sh(["lspci"])
    line = next((x for x in out.splitlines() if "hailo" in x.lower()), "")
    rec("system", "AI HAT+ (Hailo-8)", "PASS" if line else "FAIL",
        line.split(": ", 1)[-1] if line else "no Hailo device on PCIe",
        "power off; re-seat the ribbon cable at both ends (contacts the right way, clips closed); "
        "if still missing add 'dtparam=pciex1' to /boot/firmware/config.txt and reboot (Pi setup guide, step 5)")


def c_identity(env):
    print("\n[identity]")
    did = env.get("DRONE_ID", "")
    rec("identity", "drone number", "PASS" if did.isdigit() else "FAIL", f"DRONE_ID={did or '(unset)'}",
        "run scripts/hw/install_companion.sh --id N")
    host = socket.gethostname()
    want = f"swarm-d{did}" if did else "swarm-dN"
    rec("identity", "hostname", "PASS" if host == want else "WARN", host,
        f"expected {want}: sudo hostnamectl set-hostname {want}")
    return did


def c_time(env):
    print("\n[time]")
    rc, out = sh(["chronyc", "-n", "tracking"])
    if rc != 0:
        rec("time", "chrony running", "FAIL", out[:80], "sudo apt install chrony && sudo systemctl enable --now chrony")
        return
    ref = re.search(r"Reference ID\s*:\s*\S+\s*\(([^)]*)\)", out)
    off = re.search(r"System time\s*:\s*([\d.]+) seconds (fast|slow)", out)
    leap = re.search(r"Leap status\s*:\s*(.+)", out)
    gcs = env.get("SWARM_GCS_IP", "")
    synced = leap and leap.group(1).strip() == "Normal"
    rec("time", "clock synchronised", "PASS" if synced else "FAIL", leap.group(1).strip() if leap else "?",
        "at home: does this board have internet? On the swarm network: is the GCS laptop's chrony "
        "server running? (scripts/hw/gcs_setup.sh) - chronyc sources -v")
    r = ref.group(1) if ref else "?"
    if HOME:
        rec("time", "time source is the GCS", "SKIP", f"--home (source now: {r})")
    else:
        rec("time", "time source is the GCS", "PASS" if gcs and r == gcs else "WARN", f"source {r} (GCS {gcs or '?'})",
            "fine with internet on the bench; in the field the GCS laptop must be the source")
    if off:
        o = float(off.group(1)) * 1000
        rec("time", "clock offset", "PASS" if o < 50 else ("WARN" if o < 200 else "FAIL"), f"{o:.1f} ms",
            "the brains compare timestamps: keep every clock within 50 ms")


def c_ros(env):
    print("\n[ROS 2]")
    rec("ros", "ROS 2 Jazzy installed", "PASS" if os.path.exists("/opt/ros/jazzy/setup.bash") else "FAIL",
        "/opt/ros/jazzy", "run scripts/hw/install_companion.sh")
    d = os.environ.get("ROS_DISTRO", "")
    rec("ros", "ROS sourced in this shell", "PASS" if d == "jazzy" else "FAIL", f"ROS_DISTRO={d or '(unset)'}",
        "open a new terminal (or: source ~/.bashrc)")
    rmw = env.get("RMW_IMPLEMENTATION", "")
    rec("ros", "middleware", "PASS" if rmw == "rmw_fastrtps_cpp" else "FAIL", rmw or "(unset)",
        "every machine must use the same: rmw_fastrtps_cpp (see /etc/swarm/drone.env)")
    dom = env.get("ROS_DOMAIN_ID", "")
    rec("ros", "domain id", "PASS" if dom and dom == env.get("SWARM_DOMAIN", dom) else "FAIL", dom or "(unset)",
        "same ROS_DOMAIN_ID on every drone and the GCS")
    peers = [p for p in env.get("ROS_STATIC_PEERS", "").split(";") if p]
    want = int(env.get("SWARM_COUNT", "5"))
    rec("ros", "discovery peers", "PASS" if len(peers) == want else "WARN", f"{len(peers)} listed: {';'.join(peers)}",
        f"expected the GCS + {want - 1} other drones")


def c_python():
    print("\n[python]")
    for mod, why, fix in (("yaml", "fleet files", "sudo apt install python3-yaml"),
                          ("numpy", "maths", "sudo apt install python3-numpy"),
                          ("serial", "the serial port to the flight controller", "sudo apt install python3-serial"),
                          ("pymavlink.mavutil", "MAVLink",
                           'python3 -m pip install --user --break-system-packages "pymavlink>=2.4.40,<2.5"')):
        rc, out = sh([sys.executable, "-c", f"import {mod}"])
        rec("python", f"import {mod.split('.')[0]}", "PASS" if rc == 0 else "FAIL", why, fix)


def c_workspace():
    print("\n[swarm software]")
    inst = os.path.join(ROOT, "ros2_ws", "install", "setup.bash")
    rec("swarm", "workspace built", "PASS" if os.path.exists(inst) else "FAIL", inst,
        "cd ros2_ws && colcon build --packages-up-to swarm_bringup")
    if os.path.exists(inst):
        rc, out = sh(["bash", "-c", f"source /opt/ros/jazzy/setup.bash && source {inst} && python3 -c "
                      "'import swarm_common, swarm_backends, swarm_vehicle, swarm_agents; "
                      "from swarm_interfaces.msg import SwarmPacket, VehicleState; print(\"ok\")'"], timeout=60)
        rec("swarm", "packages import", "PASS" if rc == 0 and out.endswith("ok") else "FAIL",
            "brain, safety controller, backends, messages" if rc == 0 else out.splitlines()[-1][:100] if out else "?",
            "rebuild: cd ros2_ws && colcon build --packages-up-to swarm_bringup")
    rc, br = sh(["git", "-C", ROOT, "rev-parse", "--abbrev-ref", "HEAD"])
    _, sha = sh(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"])
    _, dirty = sh(["git", "-C", ROOT, "status", "--porcelain", "--untracked-files=no"])
    rec("swarm", "code version", "PASS" if br == "decentralized-swarm" and not dirty else "WARN",
        f"{br} @ {sha}{' (local changes)' if dirty else ''}",
        "all five boards must run the same commit: git checkout decentralized-swarm && git pull")


def c_logic(skip):
    print("\n[swarm logic on this CPU]")
    if skip:
        rec("logic", "scenarios", "SKIP", "--no-sim")
        return
    code = ("import time,json\nfrom swarm_common.sim.scenarios import ALL\nout={}\n"
            "for n in ('perimeter','drone_loss','partition_heal'):\n"
            "    t=time.time(); r=ALL[n](); out[n]=(all(r.checks.values()), round(time.time()-t,1))\n"
            "print(json.dumps(out))")
    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "ros2_ws", "src", "swarm_common")
               + os.pathsep + os.environ.get("PYTHONPATH", ""))
    try:
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=600, env=env)
        out = (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        out = "timed out after 600 s"
    try:
        res = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        rec("logic", "scenarios", "FAIL", out[-160:], "the decision logic did not run here - send me this report")
        return
    total = sum(v[1] for v in res.values())
    for n, (ok, secs) in res.items():
        rec("logic", n, "PASS" if ok else "FAIL", f"{secs:.1f} s",
            "a scenario failed on this board - send me the report")
    rec("logic", "speed", "PASS" if total < 60 else "WARN", f"{total:.1f} s for all three (a PC takes ~5 s)",
        "slow board: check the power mode (Jetson: nvpmodel) and throttling")


def _temps():
    t = []
    for z in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            t.append(int(open(z).read()) / 1000.0)
        except (OSError, ValueError):
            pass
    return max(t) if t else None


def c_soak(minutes):
    """Heat test: keep every CPU core busy (swarm scenarios + spin) and watch temperature/throttling."""
    print(f"\n[heat test: {minutes:g} min under full load]")
    env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "ros2_ws", "src", "swarm_common")
               + os.pathsep + os.environ.get("PYTHONPATH", ""))
    loop = ("from swarm_common.sim.scenarios import ALL\n"
            "while True:\n    ALL['perimeter']()\n")
    spin = "while True:\n    sum(i * i for i in range(100000))\n"
    n = os.cpu_count() or 4
    procs = [subprocess.Popen([sys.executable, "-c", loop if i == 0 else spin], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for i in range(n)]
    t0, peak, start, samples = time.time(), 0.0, _temps(), 0
    try:
        while time.time() - t0 < minutes * 60:
            time.sleep(5)
            t = _temps()
            if t is not None:
                peak, samples = max(peak, t), samples + 1
            el = time.time() - t0
            now = t if t is not None else 0.0
            print(f"\r  {el / 60:4.1f} / {minutes:g} min   now {now:5.1f} C   peak {peak:5.1f} C", end="", flush=True)
            if procs[0].poll() is not None:
                break
    finally:
        crashed = procs[0].poll()
        for p in procs:
            p.kill()
        print()
    if crashed is not None:
        rec("soak", "swarm logic under load", "FAIL", f"stopped by itself (code {crashed})", "send me this report")
    else:
        rec("soak", "swarm logic under load", "PASS", "ran the whole time")
    if not samples:
        rec("soak", "temperature", "SKIP", "no temperature sensor readable")
    else:
        rec("soak", "peak temperature", "PASS" if peak < 80 else ("WARN" if peak < 85 else "FAIL"),
            f"{start or 0:.0f} C -> peak {peak:.0f} C over {minutes:g} min, all {n} cores busy",
            "improve cooling: Pi 5 needs the Active Cooler; Orin: fan connected and spinning")
    rc, out = sh(["vcgencmd", "get_throttled"])
    if rc == 0 and "throttled=" in out:
        v = int(out.split("=")[1], 16)
        rec("soak", "no throttling (Pi)", "PASS" if v == 0 else "FAIL", out.split("=")[1],
            "0x...1/0x...10000: under-voltage (supply); 0x...4/0x...40000: throttled (heat or supply)")


def _iface_ips():
    rc, out = sh(["ip", "-o", "-4", "addr", "show"])
    res = []
    for line in out.splitlines():
        m = re.search(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)/", line)
        if m and m.group(1) != "lo":
            res.append((m.group(1), m.group(2)))
    return res


def c_network(env):
    print("\n[network]")
    for tool, pkg in (("ip", "iproute2"), ("ping", "iputils-ping")):
        if not shutil.which(tool):
            rec("network", f"'{tool}' command", "FAIL", "missing", f"sudo apt install {pkg}")
            return
    ips = _iface_ips()
    want = env.get("SWARM_SELF_IP", "")
    have = [ip for _, ip in ips]
    if HOME:
        rec("network", "connected", "PASS" if ips else "FAIL",
            ", ".join(f"{i}={a}" for i, a in ips) or "no address",
            "join a Wi-Fi network (Pi guide step 3, Jetson guide step 5)")
        rc, out = sh(["ping", "-c", "3", "-W", "2", "1.1.1.1"], timeout=10)
        rec("network", "internet", "PASS" if rc == 0 else "WARN", "reachable" if rc == 0 else "not reachable",
            "the install needs internet; the checks after it do not")
    rec("network", "this board's address", "PASS" if want and want in have else "FAIL",
        f"have {', '.join(f'{i}={a}' for i, a in ips) or 'none'}; plan {want or '?'}",
        "reserve the planned address for this board's MAC in the router's DHCP settings") if not HOME else \
        rec("network", "this board's address", "SKIP", f"--home (swarm plan: {want or '?'})")
    rc, out = sh(["iw", "dev"])
    wl = re.findall(r"Interface\s+(\S+)", out) if rc == 0 else []
    for w in wl:
        _, ps = sh(["iw", "dev", w, "get", "power_save"])
        off = "off" in ps.lower()
        rec("network", f"Wi-Fi power save ({w})", "PASS" if off else "WARN", ps.strip() or "?",
            "sudo systemctl restart swarm-wifi-nopowersave (power save adds latency spikes)")
    gcs = env.get("SWARM_GCS_IP", "")
    peers = [p for p in env.get("ROS_STATIC_PEERS", "").split(";") if p]
    for p in ([] if HOME else peers):
        rc, out = sh(["ping", "-c", "5", "-i", "0.2", "-W", "1", p], timeout=10)
        loss = re.search(r"(\d+)% packet loss", out)
        rtt = re.search(r"= [\d.]+/([\d.]+)/([\d.]+)/", out)
        lp = int(loss.group(1)) if loss else 100
        d = f"{lp}% loss" + (f", avg {float(rtt.group(1)):.1f} ms, max {float(rtt.group(2)):.1f} ms" if rtt else "")
        is_gcs = p == gcs
        if lp == 0:
            st = "PASS" if not rtt or float(rtt.group(2)) < 50 else "WARN"
        else:
            st = "FAIL" if is_gcs else "WARN"
        rec("network", f"reach {'GCS ' if is_gcs else ''}{p}", st, d,
            "GCS laptop unreachable: same Wi-Fi? address reserved?" if is_gcs
            else "that board is off, or not on the network yet")


def c_fc_link(args, env):
    print("\n[flight-controller link]")
    dev = args.device
    if not os.path.exists(dev):
        rec("fc", "adapter present", "WARN", f"{dev} missing",
            "plug in the USB-to-serial adapter and run scripts/hw/fc_link.sh (step 7)")
        return
    rec("fc", "adapter present", "PASS", f"{dev} -> {os.path.realpath(dev)}")
    rw = os.access(dev, os.R_OK | os.W_OK)
    rec("fc", "permission", "PASS" if rw else "FAIL", "read/write" if rw else "no access",
        "your user must be in the dialout group: log out and back in after install")
    if not rw:
        return
    try:
        import serial
    except ImportError:
        rec("fc", "pyserial", "FAIL", "missing", "sudo apt install python3-serial")
        return
    if args.loopback:
        for baud in (115200, 921600):
            try:
                s = serial.Serial(dev, baud, timeout=0.5)
                s.reset_input_buffer()
                data = bytes(random.getrandbits(8) for _ in range(512))
                got = b""
                for i in range(0, len(data), 64):
                    s.write(data[i:i + 64])
                    s.flush()
                    got += s.read(64)
                s.close()
                ok = got == data
                rec("fc", f"loopback {baud}", "PASS" if ok else "FAIL", f"{len(got)}/{len(data)} bytes back intact",
                    "is the jumper between the adapter's TX and RX in place? Is the adapter set to 3.3 V?")
            except (OSError, serial.SerialException) as e:
                rec("fc", f"loopback {baud}", "FAIL", str(e)[:100],
                    f"is another program using the port? (sudo fuser -v {dev})")
    if args.fc:
        try:
            from pymavlink import mavutil
        except ImportError:
            rec("fc", "pymavlink", "FAIL", "missing")
            return
        M = mavutil.mavlink
        try:
            c = mavutil.mavlink_connection(dev, baud=args.baud, source_system=250, source_component=191)
            hb = c.wait_heartbeat(timeout=8)
        except Exception as e:      # noqa: BLE001 - report anything
            rec("fc", "MAVLink heartbeat", "FAIL", str(e)[:100])
            return
        if hb is None:
            rec("fc", "MAVLink heartbeat", "FAIL", f"nothing at {args.baud} baud in 8 s",
                "check TX->RX, RX->TX, GND; flight controller SERIALx_PROTOCOL=2 and SERIALx_BAUD=921")
            return
        ap = hb.autopilot
        rec("fc", "MAVLink heartbeat", "PASS", f"sysid {hb.get_srcSystem()}, autopilot "
            f"{'ArduPilot' if ap == M.MAV_AUTOPILOT_ARDUPILOTMEGA else ap}, type {hb.type}")
        rec("fc", "autopilot is ArduPilot", "PASS" if ap == M.MAV_AUTOPILOT_ARDUPILOTMEGA else "FAIL", "",
            "flash ArduCopter for DAKEFPVF405 (Betaflight/INAV cannot fly GUIDED)")
        did = env.get("DRONE_ID", "")
        rec("fc", "SYSID_THISMAV = drone number", "PASS" if did and str(hb.get_srcSystem()) == did else "WARN",
            f"FC says {hb.get_srcSystem()}, this board is D{did or '?'}",
            f"set SYSID_THISMAV={did} on the flight controller")
        c.mav.command_long_send(c.target_system, c.target_component, M.MAV_CMD_REQUEST_MESSAGE, 0,
                                M.MAVLINK_MSG_ID_AUTOPILOT_VERSION, 0, 0, 0, 0, 0, 0)
        v = c.recv_match(type="AUTOPILOT_VERSION", blocking=True, timeout=4)
        if v:
            fw = v.flight_sw_version
            ver = f"{(fw >> 24) & 0xff}.{(fw >> 16) & 0xff}.{(fw >> 8) & 0xff}"
            rec("fc", "firmware version", "PASS" if ver.startswith("4.6") else "WARN", ver,
                "use the same ArduCopter as the simulation (4.6.x)")
        g = c.recv_match(type="GPS_RAW_INT", blocking=True, timeout=4)
        rec("fc", "GPS", "INFO", f"fix type {g.fix_type}, {g.satellites_visible} satellites" if g else "no GPS message")
        c.close()


def beacon(seconds):
    """Announce this board on /swarm/hwcheck and listen for the others (check_swarm_net.py)."""
    try:
        import rclpy
        from std_msgs.msg import String
    except ImportError:
        print("ROS is not sourced: open a new terminal (or source ~/.bashrc)")
        return 1
    env = drone_env()
    did = int(env.get("DRONE_ID", "0") or 0)
    rclpy.init()
    node = rclpy.create_node(f"hwcheck_d{did}")
    pub = node.create_publisher(String, "/swarm/hwcheck", 10)
    heard = {}
    counts = {}

    def on(m):
        try:
            d = json.loads(m.data)
        except ValueError:
            return
        if d.get("id") != did:
            heard[d.get("id")] = time.time()
            counts[d.get("id")] = counts.get(d.get("id"), 0) + 1
    node.create_subscription(String, "/swarm/hwcheck", on, 10)
    seq = 0
    t_end = time.time() + seconds
    print(f"D{did}: announcing on /swarm/hwcheck for {seconds:.0f} s ...")
    while time.time() < t_end:
        seq += 1
        now = time.time()
        live = sorted(k for k, t in heard.items() if now - t < 3.0)
        pub.publish(String(data=json.dumps({"id": did, "host": socket.gethostname(), "t": now, "seq": seq,
                                            "heard": live, "ip": env.get("SWARM_SELF_IP", "")})))
        end = time.time() + 0.5
        while time.time() < end:
            rclpy.spin_once(node, timeout_sec=0.05)
    node.destroy_node()
    rclpy.shutdown()
    names = {0: "GCS"}
    got = ", ".join(f"{names.get(k, f'D{k}')} ({n} msgs)" for k, n in sorted(counts.items()))
    print("heard over the test:", got or "nobody")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--loopback", action="store_true", help="serial loopback test (jumper TX<->RX)")
    ap.add_argument("--fc", action="store_true", help="talk to the flight controller over the adapter")
    ap.add_argument("--device", default="/dev/swarm-fc")
    ap.add_argument("--baud", type=int, default=921600)
    ap.add_argument("--no-sim", action="store_true", help="skip the swarm-logic scenarios")
    ap.add_argument("--beacon", type=float, metavar="SECONDS", help="network test mode (see check_swarm_net.py)")
    ap.add_argument("--home", action="store_true",
                    help="set up away from the swarm network: skip the swarm address/GCS/peer checks")
    ap.add_argument("--no-hat", action="store_true", help="Pi without the AI HAT+: skip the Hailo check")
    ap.add_argument("--soak", type=float, metavar="MINUTES", help="heat test under full load (e.g. 10)")
    a = ap.parse_args()
    global HOME, NO_HAT
    HOME, NO_HAT = a.home, a.no_hat
    if a.beacon:
        return beacon(a.beacon)
    env = drone_env()
    print(f"swarm board check - {socket.gethostname()} - {time.strftime('%Y-%m-%d %H:%M:%S')}")
    c_system()
    did = c_identity(env)
    c_time(env)
    c_ros(env)
    c_python()
    c_workspace()
    c_logic(a.no_sim)
    c_network(env)
    c_fc_link(a, env)
    if a.soak:
        c_soak(a.soak)
    n = {s: sum(1 for r in RESULTS if r["status"] == s) for s in ("PASS", "WARN", "FAIL", "SKIP")}
    print(f"\nsummary: {n['PASS']} pass, {n['WARN']} warn, {n['FAIL']} fail, {n['SKIP']} skipped")
    out_dir = os.path.expanduser("~/swarm_checks")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{socket.gethostname()}-{time.strftime('%Y%m%d-%H%M%S')}.json")
    with open(path, "w") as f:
        json.dump({"host": socket.gethostname(), "drone_id": did, "time": time.time(), "args": vars(a),
                   "stage": "home" if a.home else "swarm",
                   "summary": n, "results": RESULTS}, f, indent=1)
    print(f"report: {path}")
    if n["FAIL"]:
        print("fix the FAIL lines first (each has a hint), then run again")
    return 1 if n["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
