# From simulation to the first real flight: the whole picture

This is the map for the hardware phase: what the system is today, what it becomes on your
hardware, what the first MVP flight test looks like, every step of that day, and exactly how
people interact with the drones. Where we are right now and what comes next: [STATUS.md](STATUS.md).

> **`[PLACEHOLDER]`** marks values that need your answer (test field, number of safety pilots,
> QGroundControl or Mission Planner). The proposed values are sensible starting points, not decisions.

Contents
1. [The system today](#1-the-system-today)
2. [Inside one drone](#2-inside-one-drone)
3. [How a command becomes motion](#3-how-a-command-becomes-motion)
4. [Who is in charge: the authority ladder](#4-who-is-in-charge-the-authority-ladder)
5. [On your hardware: one drone](#5-on-your-hardware-one-drone)
6. [On your hardware: the whole test site](#6-on-your-hardware-the-whole-test-site)
7. [The full deployment (later)](#7-the-full-deployment-later)
8. [The road to the first flight](#8-the-road-to-the-first-flight)
9. [The first MVP flight test](#9-the-first-mvp-flight-test)
10. [The test day, step by step](#10-the-test-day-step-by-step)
11. [How you interact with the drones](#11-how-you-interact-with-the-drones)
12. [Emergencies](#12-emergencies)
13. [Roles](#13-roles)
14. [Open decisions](#14-open-decisions)

---

## 1. The system today

Today everything runs on one PC. Each drone is two ROS 2 programs, a **brain** and a
**vehicle manager**, and the flight controller is simulated (ArduPilot SITL, or a light
built-in simulator). The GCS is a web page. Nothing is in charge of the swarm: the GCS only
*asks*, and the drones decide among themselves who does what.

```mermaid
flowchart LR
  subgraph PC["One PC (today)"]
    direction LR
    subgraph OPS["Operator side (optional)"]
      GCS["Web GCS<br/>gcs/index.html"]
      MIS["scripts/mission.py"]
      STAT["scripts/swarm_status.py"]
      RB["rosbridge"]
    end
    subgraph D1["Drone D1"]
      B1["drone_brain"] --> V1["vehicle_manager"] --> F1["ArduPilot SITL<br/>(or sim backend)"]
    end
    subgraph D2["Drone D2 … D5"]
      B2["drone_brain"] --> V2["vehicle_manager"] --> F2["ArduPilot SITL"]
    end
  end
  GCS <--> RB
  RB -- "/swarm/task_requests<br/>/swarm/commands" --> B1 & V1
  MIS -- same messages --> B1 & V1
  B1 <-- "/swarm/radio (gossip)" --> B2
  V1 -- "/swarm/telemetry" --> RB
```

What is real logic and what is simulated today:

| Part | Today | On hardware |
|---|---|---|
| Swarm logic (task registry, CBBA auction, gossip, collision avoidance, altitude layers, planner, energy) | real code | **the same code, unchanged** |
| Safety controller (vehicle FSM: failsafes, operator overrides, PILOT) | real code | the same code |
| MAVLink link to the flight controller | real code against SITL over UDP | the same code over a serial cable (`/dev/swarm-fc:921600`) |
| Flight controller, physics, GPS, battery | ArduPilot SITL (real autopilot code, simulated sensors) | DAKEFPV F405 + real sensors |
| Radio between drones | ROS 2 on one machine (+ optional loss emulation) | ROS 2 over Wi-Fi (router first, ESP32 mesh later) |
| Camera / detection | simulated or off | **off for the MVP** |

That table is the whole point of the MVP: the left-hand logic moves to the boards untouched,
and only the bottom rows change.

## 2. Inside one drone

Two programs, with a hard boundary between them. The **brain** thinks; the **vehicle
manager** is the only thing that talks to the flight controller, and it can refuse the brain.

```mermaid
flowchart TB
  subgraph Brain["drone_brain (thinks)"]
    REG["Task registry (CRDT)<br/>every drone holds a copy"]
    CBBA["CBBA auction<br/>who takes which task"]
    PLAN["Planner: path, ORCA avoidance,<br/>altitude layer, energy budget"]
    REG --> CBBA --> PLAN
  end
  subgraph VM["vehicle_manager (acts, keeps it safe)"]
    FSM["Vehicle FSM<br/>GROUND / GUIDED / HOLD / RTL / LAND / ESTOP / PILOT"]
    BK["MAVLink backend"]
    FSM --> BK
  end
  RADIO(["/swarm/radio<br/>other drones"]) <--> REG
  OPR(["/swarm/task_requests<br/>operator asks"]) --> REG
  CMD(["/swarm/commands<br/>RTL / LAND / E-STOP / RESUME"]) --> FSM
  PLAN -- "setpoint 10 Hz" --> FSM
  FSM -- "vehicle_state 10 Hz" --> Brain
  BK <-- "serial MAVLink" --> FC["Flight controller<br/>(ArduPilot)"]
  FSM -- "/swarm/telemetry 5 Hz" --> TEL(["GCS"])
```

- If the brain crashes or stalls, the vehicle manager's watchdog stops following it (HOLD, then RTL).
- Operator commands (RTL, LAND, E-STOP) go straight to the vehicle manager. The brain cannot block them.
- If the vehicle manager dies, the flight controller's own failsafes take over (see §14 `FS_GCS`).

## 3. How a command becomes motion

The operator never assigns a drone. They post a *task*, and the drones settle who does it.

```mermaid
sequenceDiagram
  actor Op as Operator (GCS / mission.py)
  participant D1 as D1 brain
  participant D2 as D2 brain
  participant D3 as D3 brain
  participant V2 as D2 vehicle_manager
  participant FC as D2 flight controller
  Op->>D1: TaskRequest "perimeter at x,y" (/swarm/task_requests)
  Note over D1,D3: whoever hears it adds it to its registry...
  D1-->>D2: gossip (/swarm/radio)
  D2-->>D3: gossip (registries merge, nothing is lost)
  par CBBA auction
    D1->>D2: bids
    D2->>D3: bids
    D3->>D1: bids
  end
  Note over D1,D3: same winners everywhere, no leader
  D2->>V2: setpoints (10 Hz)
  V2->>FC: GUIDED, arm, takeoff, position targets
  FC-->>V2: position, mode, battery
  V2-->>Op: telemetry (/swarm/telemetry)
  Op->>V2: DroneCommand RTL D2 (/swarm/commands, bypasses brains)
  V2->>FC: RTL
```

If the GCS is switched off mid-mission, the drones carry on: the task already lives in
every registry. If a drone drops out, its tasks are re-auctioned among the others.

## 4. Who is in charge: the authority ladder

From the top (always wins) to the bottom:

```mermaid
flowchart TB
  P["1. Safety pilot on the RC transmitter<br/>flips to LOITER / ALT_HOLD / STABILIZE<br/>companion goes silent (PILOT state)"]
  A["2. ArduPilot's own failsafes<br/>RC loss, battery, geofence: followed, never fought"]
  E["3. Operator E-STOP<br/>(lands now)"]
  H["4. Companion hard failsafes<br/>battery, geofence, link"]
  O["5. Operator RTL / LAND / RESUME"]
  W["6. Brain watchdog<br/>(brain silent: HOLD, then RTL)"]
  S["7. Brain setpoints<br/>(normal swarm flying)"]
  P --> A --> E --> H --> O --> W --> S
```

The pilot hands the drone back by switching the transmitter to **GUIDED**: the drone holds
position and rejoins the swarm. A drone the pilot *lands* stays down until an operator RESUME.

## 5. On your hardware: one drone

Proposed assignment: D1–D3 = Raspberry Pi 5 on 10-inch frames, D4 = Orin Nano on a 10-inch
frame, D5 = Orin Nano on the 13-inch frame.

```mermaid
flowchart LR
  BAT["Flight battery"] --> ESC["60 A 4-in-1 ESC"] --> MOT["4 motors"]
  BAT --> REG["Companion regulator<br/>Pi 5: 5.1 V / 5 A<br/>Orin: per its carrier's input"]
  ESC -- "current / voltage sense" --> FC
  FC["DAKEFPV F405<br/>ArduPilot 4.6"] -- "DShot" --> ESC
  GPS["GPS + compass module"] -- "SERIAL1 + I2C" --> FC
  RX["RC receiver<br/>(safety pilot)"] -- "CRSF / SBUS" --> FC
  ADP["USB-to-serial adapter<br/>3.3 V"] -- "TX→RX, RX→TX, GND<br/>UART5 or UART6, 921600" --> FC
  REG --> CC["Companion<br/>Pi 5 or Orin Nano<br/>Ubuntu 24.04 + ROS 2 Jazzy"]
  CC -- "USB → /dev/swarm-fc" --> ADP
  CC -. "Wi-Fi" .-> AP(["Field router"])
```

Why a USB adapter instead of the board's own UART pins: on JetPack 7 the Orin's 40-pin UART
does not transmit (open NVIDIA issue), and the Pi 5's GPIO UART is unreliable on Ubuntu 24.04.
A 3.3 V adapter works the same on both boards, and a udev rule always names it `/dev/swarm-fc`.
Details: [COMPANION_SETUP.md](COMPANION_SETUP.md) step 7 and [HARDWARE.md](HARDWARE.md).

The F405 has no compass of its own, so the GPS module must include one (on I2C).

## 6. On your hardware: the whole test site

For the MVP the "radio" is one ordinary Wi-Fi router at the field. The ESP32 mesh comes later
(§7). Every machine has a fixed address.

```mermaid
flowchart TB
  subgraph Field["Test field"]
    R(["Wi-Fi router 192.168.50.1<br/>(battery or generator powered)"])
    L["GCS laptop .10<br/>web GCS, rosbridge, mission.py<br/>time server (chrony)"]
    Q["QGroundControl<br/>[PLACEHOLDER: or Mission Planner]<br/>setup and monitoring"]
    D1["D1 Pi 5 .11"]
    D2["D2 Pi 5 .12"]
    D3["D3 Pi 5 .13"]
    D4["D4 Orin .14"]
    D5["D5 Orin .15"]
    TX["RC transmitters<br/>(safety pilots)"]
  end
  L --- R
  D1 & D2 & D3 & D4 & D5 -.- R
  TX -. "2.4 GHz / 900 MHz RC link" .-> D1 & D2 & D3 & D4 & D5
  Q --- L
```

- ROS domain 7, Fast DDS, discovery on the subnet plus the explicit peer list (Wi-Fi multicast is unreliable).
- The laptop serves time to the boards (no internet needed at the field).
- The RC link is completely separate from Wi-Fi: if Wi-Fi dies, the pilots still have every drone.

## 7. The full deployment (later)

Not part of the MVP, listed so you can see where each piece slots in. Each one is added
only after the MVP passes, one at a time.

| Addition | What changes | Code touched |
|---|---|---|
| ESP32 mesh instead of the router | `/swarm/radio` travels drone-to-drone; a drone out of the GCS's range still gossips | a small bridge node; brain unchanged |
| Cameras + detection (Hailo-8 on the Pis, TensorRT on the Orins) | `swarm_perception` publishes detections → rescue/flood suggestions | perception package already exists in sim |
| MAVLink signing, encrypted Wi-Fi/mesh | nobody else can command the drones | backend + router config |
| A second GCS / several operators | both can post tasks; the drones merge them | none (the registry already merges) |
| Long-range missions (SAR area, flood, perimeter) at full scale | larger geofence, higher speeds, real airframe models | field profile only |

## 8. The road to the first flight

Every rung must pass before the next. Nothing goes on a propeller until H1.

```mermaid
flowchart LR
  L0["L0 Simulation<br/>CI ✅"] --> S0["Step 0<br/>SITL qualification<br/>field profile, wind,<br/>fault matrix, 10× repeats"]
  S0 --> C["Companion setup<br/>(now) ◀"]
  C --> L1["L1 Bench<br/>each board runs its drone<br/>against SITL over real Wi-Fi"]
  L1 --> H1["H1 Real F405<br/>props off, on the bench"]
  H1 --> H3["H3 Mixed<br/>real FCs + SITL, props off"]
  H3 --> L3["L3 Each airframe alone<br/>hover, tune, failsafes<br/>(no swarm software)"]
  L3 --> L4["L4 1 real + 4 virtual<br/>first swarm flight"]
  L4 --> L5["L5 3 real → 5 real"]
```

(H2, "simulation on hardware" inside the F405 itself, is optional: it may not fit in the
F405's 1 MB flash; see STATUS.md.)

## 9. The first MVP flight test

**What the MVP proves:** the decentralized logic, running on the real companion boards over
real Wi-Fi, flies real airframes safely: it shares tasks without a leader, re-assigns work
when a drone drops out, keeps separation, and always yields to the safety pilots and the
operator. **Not tested:** detection, cameras, the ESP32 mesh, speed or range.

We recommend two flight days, not one:

| | Day A: L4 | Day B: L5 |
|---|---|---|
| Real drones in the air | 1 (D1) | 3, then 5 |
| Virtual drones | 4, each on its own companion board running SITL | none |
| Why | the swarm logic gets real wind, GPS and latency, but only one thing can crash | the full swarm, once Day A passed |

### Proposed field profile `[PLACEHOLDER]`

| Value | Proposal | Why |
|---|---|---|
| Field | ≥ 150 × 150 m open ground, no people, no power lines `[PLACEHOLDER]` | room for a 40 m ring plus margins |
| Geofence | cylinder, radius 60 m, ceiling 45 m (ArduPilot fence **and** swarm fence) | the FC enforces it even if the companion is wrong |
| Altitude layers | 15 / 23 / 31 / 39 m (8 m apart) | each drone has its own height; no crossing at one height |
| Horizontal speed | 3 m/s cruise, 1.5 m/s near others | slow enough for a pilot to react |
| Minimum separation | 8 m | |
| RTL | own layer, then land at home | set by the vehicle manager per drone |
| Battery | swarm RTL at 40 %, ArduPilot failsafe RTL at 30 %, land at 20 % | |
| Wind | fly only below 6 m/s steady | |

This profile still has to be written as a fleet file and qualified in SITL (Step 0).

### Pass criteria

1. Every drone takes off, flies its task and lands without a pilot touching the sticks (except planned takeovers).
2. The perimeter forms within 60 s of being requested, holds ±3 m, releases on CANCEL.
3. Drone loss: when a pilot takes a drone over, its slot is re-taken by another drone within 10 s.
4. Every operator command (RTL, LAND, E-STOP, RESUME) acts within 1 s.
5. Pilot takeover and handback work on every drone, with nothing fighting the pilot.
6. Separation never below 8 m; no fence breach.
7. All logs recovered: ROS bags on each board, the FC's dataflash logs, the GCS log.

## 10. The test day, step by step

```mermaid
gantt
  title Flight day (example, Day A)
  dateFormat HH:mm
  axisFormat %H:%M
  section Before
  Site walk, weather, brief        :a1, 08:00, 30m
  Set up router, laptop, GCS       :a2, after a1, 30m
  section Checks
  Power on boards, network check   :b1, after a2, 20m
  Per-drone preflight              :b2, after b1, 40m
  section Flying
  Flight 1 hover + takeover        :c1, after b2, 20m
  Flight 2 perimeter               :c2, after c1, 30m
  Flight 3 drone loss + commands   :c3, after c2, 30m
  section After
  Logs, packing                    :d1, after c3, 30m
  Debrief                          :d2, after d1, 30m
```

### The day before
1. `git pull` on the laptop and every board; all on the **same commit** (`check_companion.py` reports it).
2. Run the per-board check and the network check at home ([COMPANION_SETUP.md](COMPANION_SETUP.md) steps 6 and 8). All PASS.
3. Charge every flight battery, transmitter, the laptop and the router's power bank.
4. Check the weather forecast (wind < 6 m/s, no rain).
5. Print this checklist and the emergency card (§12).

### At the field: setup
1. Site walk: people, roads, trees, power lines. Mark the take-off line and the crowd/safety line (≥ 30 m from the fence).
2. Router up at the GCS table. Laptop on the router at .10. Start: `ros2 launch swarm_bringup gcs.launch.py` and `cd gcs && python3 -m http.server 8080`, then open the GCS page.
3. Brief everyone: roles (§13), the emergency words (§12), the order of flights.

### Power-on and network
1. Drones on the take-off line, **props on but the motor-stop switch engaged** (§12), transmitters on first.
2. Power each drone. From the laptop: `python3 scripts/hw/check_swarm_net.py --seconds 30` while the boards beacon. PASS, or no flying.
3. On each board (SSH, in tmux): `python3 scripts/hw/check_companion.py --fc`: heartbeat, SYSID = drone number, GPS fix.

### Per-drone preflight (each drone, in QGC)
1. GPS ≥ 10 satellites, HDOP < 1.2. EKF happy, no pre-arm errors.
2. Compass heading matches reality (point the nose north).
3. Battery voltage full. Geofence loaded and enabled.
4. Mode switch test: the safety pilot cycles LOITER → GUIDED and the GCS shows it.
5. Start the drone's software (in tmux on the board):
   `ros2 launch swarm_bringup drone.launch.py drone_id:=$DRONE_ID backend:=mavlink mavlink_url:=/dev/swarm-fc:921600`
6. The GCS shows the drone on the map, at the right place, state GROUND.

### Flight 1: hover and takeover (one drone)
1. Pilot disengages the motor stop. Operator: `scripts/mission.py goto --at 0,0`.
2. The swarm picks a drone; it arms, climbs to its layer, flies to the point and holds.
3. Pilot switches to LOITER → the GCS shows **PILOT**, the companion goes silent. The pilot flies a little.
4. Pilot switches back to GUIDED → the drone holds, then rejoins.
5. Operator: `scripts/mission.py rtl ALL`. The drone returns and lands.

### Flight 2: perimeter
1. `scripts/mission.py perimeter --at 0,0 --radius 40`
2. Watch: ring forms, each drone on its own layer, spacing even. Hold 3 minutes.
3. `scripts/mission.py cancel <task id from the GCS>` → drones return to holding.
4. `scripts/mission.py rtl ALL`.

### Flight 3: drone loss and commands
1. Form the perimeter again.
2. A safety pilot takes one drone over (LOITER) and lands it → the others close the gap (pass criterion 3).
3. Operator: `land D2`, `resume D2`, `rtl ALL`; finally one `estop` on a drone hovering low over a clear spot.
4. Optional: switch the GCS laptop off for 60 s mid-mission: the swarm carries on.

### After
1. Disarm, batteries out, motor stop engaged.
2. Copy logs: ROS bags and `~/swarm_checks/` from each board (scp loop in COMPANION_SETUP.md step 9), dataflash logs from each F405.
3. Debrief: what passed, what surprised us, what to change. Send me the logs and notes.

## 11. How you interact with the drones

| Channel | Who | Used for | Notes |
|---|---|---|---|
| **Web GCS** (browser on the laptop) | GCS operator | the map, every drone's state (GROUND / GUIDED / HOLD / RTL / LAND / PILOT), posting tasks, RTL / LAND / E-STOP buttons | asks the swarm; the drones decide |
| **`scripts/mission.py`** (laptop terminal) | GCS operator | the same commands, typed, scriptable; the backup if the web page misbehaves | e.g. `perimeter --at 0,0 --radius 40`, `rtl ALL`, `estop D3` |
| **`scripts/swarm_status.py`** | logger | a text status board | |
| **RC transmitter**, one per drone (or per two) | safety pilots | LOITER / ALT_HOLD = take over, GUIDED = hand back, motor stop, arm/disarm | **outranks everything**, works without Wi-Fi |
| **QGroundControl** `[PLACEHOLDER: or Mission Planner]` | GCS operator / technician | setup: parameters, calibration, fence, firmware; preflight checks; dataflash logs | at the field it must share the drone's link with the vehicle manager (open item §14) |
| **SSH + tmux** to each board | technician | start/stop the drone software, run the checks, read logs | `ssh swarm-d3.local` or by IP |
| **`scripts/hw/*`** | technician | `check_companion.py`, `check_swarm_net.py`, `fc_link.sh` | before every session |

What the operator does **not** do: choose which drone flies where, or fly a drone through the GCS.
Pilots fly by hand only through the transmitter.

## 12. Emergencies

Use the quickest working step; say the word out loud.

| Word | Who acts | Action | What happens |
|---|---|---|---|
| **"TAKING D3"** | that drone's pilot | transmitter to LOITER | the pilot flies it; companion silent |
| **"RTL ALL"** | GCS operator | GCS button or `mission.py rtl ALL` | every drone flies home on its own layer and lands |
| **"LAND ALL"** | GCS operator | `mission.py land ALL` | every drone lands where it is |
| **"E-STOP D3"** | GCS operator | `mission.py estop D3` | that drone lands now |
| **"KILL D3"** | that drone's pilot | motor-stop switch | motors stop: **the drone falls**. Only when a fall is safer than flight |

If Wi-Fi or the laptop fails, the drones keep their tasks and their own failsafes; the pilots
take each one over, or the operator waits for the link and sends RTL.

Motor stop: we propose giving every transmitter a switch set to ArduPilot's *Motor Emergency
Stop* aux function (`RCx_OPTION = 31`; check the ArduPilot parameter docs for your version).
While engaged it also blocks arming, which matters because **the swarm software arms a drone by
itself when it wins a task** (see §14).

## 13. Roles

| Role | Count | Job |
|---|---|---|
| Flight director | 1 | runs the checklist, calls go / no-go, has final say |
| GCS operator | 1 | posts tasks, sends RTL/LAND/E-STOP, watches the GCS |
| Safety pilots | `[PLACEHOLDER]` ideally one per airborne drone; at least one per two drones on Day B | a transmitter each; take over when unsure |
| Observer | 1 | eyes on the sky, calls traffic, people, birds |
| Logger / technician | 1 (may be the director on Day A) | SSH, checks, logs, notes the times of every event |

Day A (one real drone) needs at least 3 people: director + operator, one pilot, one observer.

## 14. Open decisions

| Item | Proposal | Needed before |
|---|---|---|
| **Arm permission** | the swarm arms a drone by itself when it wins a task. Add an operator "release D3" gate in software, and use the transmitter motor-stop switch as the hardware interlock | L4 (Day A) |
| `FS_GCS_ENABLE` (FC failsafe if the vehicle manager dies) | 1 = RTL, fed by the vehicle manager's heartbeats | H1 bench test |
| QGC at the field | `mavlink-router` on each board: one serial link, shared by the vehicle manager and QGC over Wi-Fi | H1 |
| Field profile (§9) | as proposed; write it as a fleet file and qualify it in SITL | Step 0 |
| Test field, number of pilots, QGC vs Mission Planner | your answers (we recommend QGC on Ubuntu) | Day A planning |
| Flight recording on each board | a `ros2 bag record` of the swarm topics started with the drone software | L1 |
| Telemetry radio | none needed for the MVP; Wi-Fi + RC are enough | — |
