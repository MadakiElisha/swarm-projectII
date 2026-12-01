#!/usr/bin/env python3
"""Whole-network check, run on the GCS LAPTOP while every board runs
`python3 scripts/hw/check_companion.py --beacon 90`.

    python3 scripts/hw/check_swarm_net.py              # 60 s test, plan from ~/.bashrc (gcs_setup.sh)
    python3 scripts/hw/check_swarm_net.py --seconds 120 --net 192.168.50 --count 5

It answers the questions the swarm depends on:
  * can the laptop reach every board (ping: loss, latency)?
  * does every board's ROS traffic reach the laptop, at the expected rate (DDS discovery works)?
  * does every board hear every OTHER board (the drones talk to each other, not only to the GCS)?
  * do the clocks agree (sent-time vs received-time, which includes the network delay)?
Writes ~/swarm_checks/gcs-net-<time>.json. Exit code 1 if a check fails.
"""
import argparse
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time

RATE_HZ = 2.0          # check_companion.py --beacon sends every 0.5 s


def ping(ip):
    try:
        out = subprocess.run(["ping", "-c", "10", "-i", "0.2", "-W", "1", ip], capture_output=True, text=True,
                             timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 100, None, None
    loss = re.search(r"(\d+)% packet loss", out)
    rtt = re.search(r"= [\d.]+/([\d.]+)/([\d.]+)/", out)
    return (int(loss.group(1)) if loss else 100,
            float(rtt.group(1)) if rtt else None, float(rtt.group(2)) if rtt else None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--net", default=os.environ.get("SWARM_NET", "192.168.50"))
    ap.add_argument("--count", type=int, default=int(os.environ.get("SWARM_COUNT", "5")))
    a = ap.parse_args()
    try:
        import rclpy
        from std_msgs.msg import String
    except ImportError:
        print("ROS is not sourced: source /opt/ros/jazzy/setup.bash (or open a new terminal)")
        return 1
    ids = list(range(1, a.count + 1))
    ip = {i: f"{a.net}.{10 + i}" for i in ids}

    print(f"1) ping every board ({a.net}.11 - {a.net}.{10 + a.count})")
    pings = {}
    for i in ids:
        pings[i] = ping(ip[i])
        loss, avg, mx = pings[i]
        print(f"   D{i} {ip[i]:15s} loss {loss:3d}%  " + (f"avg {avg:.1f} ms  max {mx:.1f} ms" if avg else "no reply"))

    print(f"2) ROS: listening on /swarm/hwcheck for {a.seconds:.0f} s (and announcing the GCS) ...")
    rclpy.init()
    node = rclpy.create_node("hwcheck_gcs")
    pub = node.create_publisher(String, "/swarm/hwcheck", 10)
    seen = {}

    def on(m):
        now = time.time()
        try:
            d = json.loads(m.data)
        except ValueError:
            return
        i = d.get("id")
        if not isinstance(i, int) or i == 0:
            return
        s = seen.setdefault(i, {"n": 0, "seq0": d["seq"], "seq1": d["seq"], "off": [], "heard": [], "host": d.get("host")})
        s["n"] += 1
        s["seq1"] = max(s["seq1"], d["seq"])
        s["off"].append((now - d["t"]) * 1000.0)
        s["heard"] = d.get("heard", [])
    node.create_subscription(String, "/swarm/hwcheck", on, 50)
    t_end = time.time() + a.seconds
    seq = 0
    while time.time() < t_end:
        seq += 1
        pub.publish(String(data=json.dumps({"id": 0, "host": socket.gethostname(), "t": time.time(), "seq": seq,
                                            "heard": sorted(seen), "ip": f"{a.net}.10"})))
        end = time.time() + 0.5
        while time.time() < end:
            rclpy.spin_once(node, timeout_sec=0.05)
    node.destroy_node()
    rclpy.shutdown()

    print("\n3) results")
    hdr = f"   {'board':6s} {'ping':>10s} {'ROS msgs':>9s} {'lost':>6s} {'clock+delay ms':>16s}  hears"
    print(hdr)
    fails, rows = [], {}
    for i in ids:
        loss, avg, _ = pings[i]
        s = seen.get(i)
        if not s:
            rows[i] = {"ping_loss": loss, "seen": False}
            print(f"   D{i:<5d} {str(loss) + '% loss':>10s} {'none':>9s}")
            fails.append(f"D{i}: no ROS traffic reached the laptop (board off, beacon not running, domain/peers wrong?)")
            continue
        sent = s["seq1"] - s["seq0"] + 1
        lost = max(0.0, 1.0 - s["n"] / sent) * 100 if sent > 0 else 0.0
        med = statistics.median(s["off"])
        p95 = sorted(abs(x) for x in s["off"])[int(0.95 * (len(s["off"]) - 1))]
        missing = [j for j in [0] + ids if j != i and j not in s["heard"]]
        rows[i] = {"ping_loss": loss, "ping_avg_ms": avg, "seen": True, "msgs": s["n"], "lost_pct": round(lost, 1),
                   "clock_delay_median_ms": round(med, 1), "clock_delay_p95_ms": round(p95, 1),
                   "hears": s["heard"], "missing": missing, "host": s["host"]}
        hears = "all" if not missing else "missing " + ", ".join("GCS" if j == 0 else f"D{j}" for j in missing)
        print(f"   D{i:<5d} {str(loss) + '% loss':>10s} {s['n']:>9d} {lost:5.1f}% {med:7.1f} / {p95:6.1f}  {hears}")
        if lost > 10:
            fails.append(f"D{i}: {lost:.0f}% of its ROS messages lost (Wi-Fi signal? power save?)")
        if abs(med) > 50 or p95 > 150:
            fails.append(f"D{i}: clocks disagree (median {med:.0f} ms): is chrony on the board using the laptop?")
        if missing:
            fails.append(f"D{i} does not hear " + ", ".join("the GCS" if j == 0 else f"D{j}" for j in missing)
                         + " (discovery between boards: ROS_STATIC_PEERS, firewall)")
    out_dir = os.path.expanduser("~/swarm_checks")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"gcs-net-{time.strftime('%Y%m%d-%H%M%S')}.json")
    with open(path, "w") as f:
        json.dump({"time": time.time(), "net": a.net, "count": a.count, "seconds": a.seconds, "boards": rows,
                   "fails": fails}, f, indent=1)
    print()
    if fails:
        for x in fails:
            print("   FAIL", x)
    else:
        print(f"   PASS: all {a.count} boards reachable, talking to the GCS and to each other, clocks agree")
    print(f"report: {path}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
