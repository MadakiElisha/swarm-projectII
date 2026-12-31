# Where we are, and what comes next

Updated 2026-12-31. The running log of the hardware phase: read this first when picking the work
back up. The big picture is in [HARDWARE_WALKTHROUGH.md](HARDWARE_WALKTHROUGH.md).

## Current step: companion setup (the boards)

Setting up 3× Raspberry Pi 5 and 2× Jetson Orin Nano as the drones' onboard computers, following
[COMPANION_SETUP.md](COMPANION_SETUP.md). **Done when:** every board's `check_companion.py`
passes, the USB-to-serial adapter loopback passes on every board, and `check_swarm_net.py`
on the laptop passes twice (boards on the desk, then spread around the house or yard).

**Hardware Test 1** is this step, defined with its pass criteria in the team setup guide
(https://claude.ai/artifact/RXDwdryxgyPB6PajnujKQq): every board set up identically, swarm logic on
each CPU, 10-minute heat test, AI HAT+ detected on the Pis, clocks within 50 ms, every board hears
every other board and the laptop (twice: desk, spread out), adapter loopback.

Two Pis (D1, D2) go to teammates, who set them up at home (`--home` checks); the team lead does
D3-D5 and the laptop, then runs Part S (all boards on the swarm router).

**Waiting on you:** the report files from `~/swarm_checks/` (each board + the laptop).

New and not yet run on real boards: `wifi_add.sh` (netplan on the Pi, nmcli on the Orin) and the
`--home`, `--soak`, AI HAT+ checks (tested here with simulated commands only).

## The ladder

| Rung | Status |
|---|---|
| L0 simulation, CI (119 unit tests, 18 scenarios) | ✅ passing |
| Step 0 SITL qualification (field profile, airframe models, wind/GPS noise, fault matrix, 10× repeats) | ⬜ defined, not started |
| Companion setup | 🔶 **now**: guide + scripts ready, not yet run on real boards |
| L1 bench (each board runs its drone against SITL over real Wi-Fi) | ⬜ bench mode not built yet |
| H1 real F405, props off | ⬜ needs the F405 guide + parameter file |
| H2 simulation on the F405 itself | ⬜ optional; may not fit in 1 MB flash |
| H3 mixed real FCs + SITL, props off | ⬜ |
| L3 each airframe alone (hover, tune, failsafes) | ⬜ |
| L4 1 real + 4 virtual (Day A) | ⬜ |
| L5 3 real, then 5 real (Day B) | ⬜ |

Honest summary: the swarm **logic** is validated in simulation. It is **not yet qualified** for
the hardware profile (slow speeds, small field, real wind/GPS noise): that is Step 0.

## Next, in order

1. You: run the companion setup; send the check reports. Me: fix whatever they show.
2. L1 bench mode: each board runs its own drone against SITL (on the laptop or on the board), over the real Wi-Fi.
3. Step 0: the field fleet profile (walkthrough §9) and the SITL qualification runs.
4. F405 guide and parameter file (ports, compass, failsafes, fence, `FS_GCS_ENABLE`, motor-stop switch), then H1.
5. Try a simulation-on-hardware build for the F405 (H2); if it does not fit, the DAKEFPV H743 board is the fallback bench board.

## Decisions pending

| Decision | Proposal | Before |
|---|---|---|
| Arm permission: the swarm arms a drone itself when it wins a task | operator "release" gate in software + transmitter motor-stop switch (`RCx_OPTION = 31`) | L4 |
| `FS_GCS_ENABLE` | 1 (RTL) using the vehicle manager's heartbeats | H1 |
| QGC at the field | `mavlink-router` on each board | H1 |
| Flight recording on the boards | `ros2 bag record` with the drone software | L1 |
| Field profile values | walkthrough §9 | Step 0 |
| **Your answers:** test field (size, place), number of safety pilots, QGC or Mission Planner | QGC on Ubuntu | Day A planning |

## Fixed in this phase (found while preparing the hardware)

- **The flight-controller serial link could never have connected.** pymavlink read our documented
  `serial:///dev/…:921600` address as UDP. Fixed, with a test over a virtual serial cable; pyserial
  added everywhere (pymavlink does not pull it in).
- **The safety controller could fight a safety pilot.** It re-sent RTL/LAND every 3 s and its own
  failsafes could yank a pilot-flown drone. New PILOT state: the companion goes silent while the
  pilot flies; the pilot hands back with GUIDED; the autopilot's own failsafes are followed.
- Board UARTs avoided: Orin 40-pin UART does not transmit on JetPack 7; Pi 5 GPIO UART unreliable on
  Ubuntu 24.04. Using a 3.3 V USB-to-serial adapter, named `/dev/swarm-fc`.

## Not verified yet (say so plainly)

`install_companion.sh` has not been run end to end on a real Pi 5 or Orin: the build environment
here cannot reach the ROS package servers. Its checks were tested with simulated parts (fake
drone config, virtual serial ports, a fake flight controller, a fake ROS). The first real run is
yours; send the output if any step fails.

## Standing rules

- No strike or ramming capability. The inspection mission keeps a standoff distance.
- Never commit the Cesium ion token.
- Work branch: `decentralized-swarm`.
