"""Vehicle authority: the ONLY thing allowed to command the flight controller.

Pure state machine (no ROS, no MAVLink): the vehicle_manager node feeds it
observations and executes the actions it returns. Priorities, highest first:

  1. E-STOP (operator)                         -> LAND now, latched
  2. hard failsafes: critical battery, geofence -> RTL, latched
  3. operator RTL / LAND                        -> latched until RESUME
  4. brain watchdog: setpoints stale -> HOLD; dead -> RTL (latched)
  5. brain setpoints (mission)                  -> only when nothing above applies

Above all of these: the SAFETY PILOT. Once the autopilot has confirmed the mode this machine
asked for, a later switch to a pilot mode (STABILIZE, ALT_HOLD, LOITER, POSHOLD, ACRO, ...) can
only have come from the RC transmitter: the FSM enters PILOT and sends NOTHING - no mode
changes, no failsafe RTL, no operator commands - until the pilot hands back by switching to
GUIDED. Landed by the pilot, it stays on the ground until an operator RESUME. The autopilot's own
failsafes (RC/battery/fence RTL, RTL -> LAND) are followed, never fought.

"Latched" means mission setpoints are ignored until an operator RESUME (or
TAKEOFF) and the cause has cleared. This is what makes RTL actually stick:
the mission layer physically cannot override it.
"""
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# states
GROUND, TAKEOFF, GUIDED, HOLD, RTL, LAND, ESTOP, PILOT = (
    "GROUND", "TAKEOFF", "GUIDED", "HOLD", "RTL", "LAND", "ESTOP", "PILOT")

# the autopilot mode each airborne state commands (normalised names, see mavlink_backend)
EXPECT_MODE = {GUIDED: ("GUIDED",), HOLD: ("GUIDED", "HOLD"), RTL: ("RTL",), LAND: ("LAND",),
               ESTOP: ("LAND",)}
# modes only a person on the RC transmitter selects (LOITER/POSHOLD/BRAKE -> HOLD, ALT_HOLD ->
# STABILIZE, ACRO/SPORT/... -> OTHER)
PILOT_MODES = ("STABILIZE", "HOLD", "OTHER", "AUTO")

# setpoint kinds coming from the brain
SP_IDLE, SP_VEL, SP_POS, SP_HOLD, SP_RTB, SP_LAND = "IDLE", "VEL", "POS", "HOLD", "RTB", "LAND"
FLY_KINDS = {SP_VEL, SP_POS, SP_HOLD}


@dataclass
class VehicleObs:
    """What the vehicle currently reports (from the adapter)."""
    t: float
    x: float
    y: float
    alt: float
    battery: float
    armed: bool
    mode: str                 # normalised: GUIDED / RTL / LAND / LOITER / STABILIZE / ...
    connected: bool = True


@dataclass
class Setpoint:
    t: float
    kind: str = SP_IDLE
    vx: float = 0.0
    vy: float = 0.0
    vz: float = 0.0
    x: float = 0.0
    y: float = 0.0
    alt: float = 30.0
    yaw: Optional[float] = None


@dataclass
class Action:
    kind: str                 # arm / takeoff / velocity / position / hold / rtl / land
    params: dict = field(default_factory=dict)


@dataclass
class FsmCfg:
    critical_pct: float = 12.0
    fence_radius_m: float = 8000.0
    fence_max_alt_m: float = 120.0
    fence_center: Tuple[float, float] = (0.0, 0.0)
    brain_stale_s: float = 1.5
    brain_dead_s: float = 10.0
    takeoff_timeout_s: float = 30.0     # climb budget once armed (+2 s per metre)
    prearm_timeout_s: float = 180.0     # EKF/GPS/IMU warm-up can take minutes on real hardware
    resend_s: float = 3.0
    airborne_alt_m: float = 1.0


class VehicleFSM:
    def __init__(self, cfg: FsmCfg):
        self.cfg = cfg
        self.state = GROUND
        self.latch: Optional[str] = None       # reason mission control is locked out
        self.since = 0.0
        self._last_send = -1e9
        self._takeoff_alt = 30.0
        self._armed_at: Optional[float] = None
        self._sp: Optional[Setpoint] = None
        self._sp_rx = -1e9
        self._mode_ok = False                  # the autopilot has confirmed this state's mode
        self._last_mode: Optional[str] = None
        self.events: List[str] = []

    # ---------------------------------------------------------------- inputs
    def on_setpoint(self, sp: Setpoint, now: float):
        self._sp, self._sp_rx = sp, now

    def on_operator(self, cmd: str, now: float, obs: Optional[VehicleObs] = None) -> List[Action]:
        cmd = cmd.upper()
        if self.state == PILOT:
            self.events.append(f"operator {cmd} refused: the safety pilot has control "
                               "(they hand back by switching to GUIDED)")
            return []
        if cmd in ("ESTOP", "E-STOP", "KILL"):
            return self._enter(ESTOP, now, latch="operator E-STOP", act=Action("land"))
        if cmd == "RTL":
            return self._enter(RTL, now, latch="operator RTL", act=Action("rtl"))
        if cmd == "LAND":
            return self._enter(LAND, now, latch="operator LAND", act=Action("land"))
        if cmd in ("RESUME", "TAKEOFF", "ARM"):
            if obs is not None and obs.battery < self.cfg.critical_pct:
                self.events.append("RESUME refused: battery critical")
                return []
            if obs is not None and self._fence_breach(obs):
                self.events.append("RESUME refused: outside geofence")
                return []
            self.latch = None
            self.events.append(f"operator {cmd}: mission control re-enabled")
            if cmd in ("TAKEOFF", "ARM") and self.state == GROUND:
                return self._enter(TAKEOFF, now, act=None)
            if self.state in (RTL, LAND, ESTOP) and obs is not None and obs.alt > self.cfg.airborne_alt_m:
                return self._enter(HOLD, now, act=Action("hold"))
            return []
        self.events.append(f"unknown operator command {cmd}")
        return []

    # ------------------------------------------------------------------ tick
    def tick(self, obs: VehicleObs, now: float) -> List[Action]:
        c = self.cfg
        airborne = obs.alt > c.airborne_alt_m
        prev_mode, self._last_mode = self._last_mode, (obs.mode if obs.connected else self._last_mode)
        # ---- the safety pilot outranks everything this machine does
        if self.state == PILOT:
            if not airborne and not obs.armed:
                self.state, self.since = GROUND, now
                self.events.append("PILOT -> GROUND (landed by the safety pilot; RESUME to fly again)")
            elif airborne and obs.mode == "GUIDED":
                self.latch = None
                self.events.append("safety pilot handed control back (GUIDED)")
                return self._enter(HOLD, now, act=None)
            return []
        exp = EXPECT_MODE.get(self.state)
        if exp is not None and obs.connected:
            switched = prev_mode is not None and prev_mode != obs.mode
            if obs.mode in exp:
                self._mode_ok = True
            elif airborne and obs.mode in PILOT_MODES and (self._mode_ok or switched):
                # a pilot mode we never command, either replacing the confirmed mode or
                # switched to while ours was still being applied: the RC transmitter
                self.events.append(f"{self.state} -> PILOT (safety pilot took control: {obs.mode})")
                self.state, self.since, self.latch = PILOT, now, "pilot"
                return []
            elif self._mode_ok and airborne:
                if self.state in (GUIDED, HOLD) and obs.mode in ("RTL", "LAND"):
                    st = RTL if obs.mode == "RTL" else LAND           # the autopilot's own failsafe:
                    self._enter(st, now, latch=f"autopilot {obs.mode}")  # follow it, don't fight it
                    self._mode_ok = True
                    return []
                if self.state == RTL and obs.mode == "LAND":
                    self._enter(LAND, now)
                    self._mode_ok = True
                    return []
        # ---- hard failsafes (always evaluated, highest priority after ESTOP)
        if self.state != ESTOP and airborne:
            if obs.battery < c.critical_pct and self.latch != "critical battery":
                return self._enter(RTL, now, latch="critical battery", act=Action("rtl"))
            if self._fence_breach(obs) and self.latch != "geofence":
                return self._enter(RTL, now, latch="geofence", act=Action("rtl"))

        sp = self._sp
        sp_age = now - self._sp_rx
        fresh = sp is not None and sp_age <= c.brain_stale_s

        if self.state == GROUND:
            if not self.latch and fresh and sp.kind in FLY_KINDS:
                self._takeoff_alt = max(5.0, sp.alt)
                return self._enter(TAKEOFF, now, act=None)
            return []

        if self.state == TAKEOFF:
            if airborne and obs.alt >= 0.85 * self._takeoff_alt:
                return self._enter(GUIDED, now, act=None)
            # pre-arm checks (EKF, GPS, IMU consistency) can legitimately take a
            # while; the climb budget only starts once the motors are armed
            if obs.armed and self._armed_at is None:
                self._armed_at = now
            if not obs.armed:
                self._armed_at = None
                if now - self.since > c.prearm_timeout_s:
                    self.events.append("takeoff failed: autopilot never armed")
                    return self._enter(GROUND, now, act=None)
            elif now - self._armed_at > c.takeoff_timeout_s + 2.0 * self._takeoff_alt:
                if airborne:          # it is flying, just slowly: hand it to the mission
                    self.events.append("takeoff slow - continuing in GUIDED")
                    return self._enter(GUIDED, now, act=None)
                self.events.append("takeoff failed: never left the ground")
                return self._enter(GROUND, now, act=None)
            # (re)send only while the vehicle has not armed; re-sending NAV_TAKEOFF
            # to an armed, spooling vehicle is rejected by the autopilot
            if not obs.armed and now - self._last_send >= c.resend_s * 3:
                self._last_send = now
                return [Action("takeoff", {"alt": self._takeoff_alt})]
            return []

        if self.state in (RTL, LAND, ESTOP):
            if not airborne and not obs.armed:
                st = self.state
                self.state, self.since = GROUND, now
                self.events.append(f"{st} complete: on ground")
                if self.latch and self.latch.startswith("brain"):
                    self.latch = None
                return []
            want = "RTL" if self.state == RTL else "LAND"
            if obs.mode != want and now - self._last_send >= c.resend_s:
                self._last_send = now
                return [Action("rtl" if self.state == RTL else "land")]
            return []

        # airborne, mission-controllable states: GUIDED / HOLD
        if not airborne and self.state == GUIDED and now - self.since > 5.0:
            return self._enter(GROUND, now, act=None)
        if not fresh:
            if sp is not None and sp_age > c.brain_dead_s:
                return self._enter(RTL, now, latch="brain dead", act=Action("rtl"))
            if self.state != HOLD:
                return self._enter(HOLD, now, act=Action("hold"))
            return []
        if sp.kind == SP_RTB:
            return self._enter(RTL, now, latch="brain RTB", act=Action("rtl"))
        if sp.kind == SP_LAND:
            return self._enter(LAND, now, latch="brain LAND", act=Action("land"))
        if self.state == HOLD:
            self.state, self.since = GUIDED, now
        if sp.kind == SP_VEL:
            return [Action("velocity", {"vx": sp.vx, "vy": sp.vy, "vz": sp.vz,
                                        "alt": sp.alt, "yaw": sp.yaw})]
        if sp.kind == SP_POS:
            return [Action("position", {"x": sp.x, "y": sp.y, "alt": sp.alt})]
        if sp.kind in (SP_HOLD, SP_IDLE):
            return [Action("hold")] if now - self._last_send >= c.resend_s else []
        return []

    # --------------------------------------------------------------- helpers
    @property
    def mission_enabled(self) -> bool:
        return self.latch is None and self.state in (GROUND, TAKEOFF, GUIDED, HOLD)

    def _fence_breach(self, obs: VehicleObs) -> bool:
        dx, dy = obs.x - self.cfg.fence_center[0], obs.y - self.cfg.fence_center[1]
        return (dx * dx + dy * dy) ** 0.5 > self.cfg.fence_radius_m or obs.alt > self.cfg.fence_max_alt_m

    def _enter(self, state: str, now: float, latch: Optional[str] = None,
               act: Optional[Action] = None) -> List[Action]:
        if state != self.state:
            self.events.append(f"{self.state} -> {state}" + (f" ({latch})" if latch else ""))
        self.state, self.since = state, now
        self._armed_at = None
        self._mode_ok = False
        if latch:
            self.latch = latch
        self._last_send = now if act else -1e9
        return [act] if act else []
