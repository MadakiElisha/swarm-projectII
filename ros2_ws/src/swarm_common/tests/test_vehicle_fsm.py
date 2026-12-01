from swarm_common.vehicle_fsm import (ESTOP, GROUND, GUIDED, HOLD, RTL, TAKEOFF, FsmCfg,
                                      SP_RTB, SP_VEL, Setpoint, VehicleFSM, VehicleObs)


def _obs(t, alt=30.0, batt=80.0, mode="GUIDED", armed=True, x=0.0, y=0.0):
    return VehicleObs(t, x, y, alt, batt, armed, mode)


def _airborne_guided():
    f = VehicleFSM(FsmCfg())
    f.on_setpoint(Setpoint(0.0, SP_VEL, 1, 0, alt=30), 0.0)
    f.tick(_obs(0.0, alt=0, armed=False, mode="STABILIZE"), 0.0)
    assert f.state == TAKEOFF
    acts = f.tick(_obs(0.1, alt=0, armed=False, mode="STABILIZE"), 0.1)
    assert [a.kind for a in acts] == ["takeoff"]
    f.on_setpoint(Setpoint(10.0, SP_VEL, 1, 0, alt=30), 10.0)
    f.tick(_obs(10.0, alt=29.0), 10.0)
    assert f.state == GUIDED
    return f


def test_takeoff_then_forward_setpoints():
    f = _airborne_guided()
    f.on_setpoint(Setpoint(11.0, SP_VEL, 2, 3, alt=30), 11.0)
    acts = f.tick(_obs(11.0), 11.0)
    assert acts[0].kind == "velocity" and acts[0].params["vx"] == 2


def test_operator_rtl_sticks_against_mission_setpoints():
    f = _airborne_guided()
    acts = f.on_operator("RTL", 12.0)
    assert acts[0].kind == "rtl" and f.state == RTL
    for k in range(50):                       # the brain keeps asking to fly
        t = 12.1 + k * 0.1
        f.on_setpoint(Setpoint(t, SP_VEL, 5, 5, alt=30), t)
        acts = f.tick(_obs(t, mode="RTL"), t)
        assert all(a.kind != "velocity" for a in acts)
    assert f.state == RTL and f.latch == "operator RTL"


def test_rtl_is_resent_if_mode_did_not_change():
    f = _airborne_guided()
    f.on_operator("RTL", 12.0)
    acts = f.tick(_obs(16.0, mode="GUIDED"), 16.0)
    assert [a.kind for a in acts] == ["rtl"]


def test_critical_battery_latches_rtl():
    f = _airborne_guided()
    f.on_setpoint(Setpoint(11.0, SP_VEL, 1, 0), 11.0)
    acts = f.tick(_obs(11.0, batt=5.0), 11.0)
    assert acts[0].kind == "rtl" and f.latch == "critical battery"
    assert f.on_operator("RESUME", 12.0, _obs(12.0, batt=5.0)) == []
    assert f.latch == "critical battery"


def test_geofence_breach_latches_rtl():
    f = _airborne_guided()
    f.on_setpoint(Setpoint(11.0, SP_VEL, 1, 0), 11.0)
    f.tick(_obs(11.0, x=9000.0), 11.0)
    assert f.state == RTL and f.latch == "geofence"


def test_brain_watchdog_hold_then_rtl():
    f = _airborne_guided()
    acts = f.tick(_obs(12.0), 12.0)            # last setpoint at t=10 -> stale
    assert f.state == HOLD and acts[0].kind == "hold"
    f.tick(_obs(25.0), 25.0)                   # > brain_dead_s
    assert f.state == RTL and f.latch == "brain dead"


def test_estop_lands_and_needs_resume():
    f = _airborne_guided()
    acts = f.on_operator("ESTOP", 12.0)
    assert f.state == ESTOP and acts[0].kind == "land"
    f.tick(_obs(30.0, alt=0.0, armed=False, mode="LAND"), 30.0)
    assert f.state == GROUND and f.latch == "operator E-STOP"
    f.on_setpoint(Setpoint(31.0, SP_VEL, 1, 0), 31.0)
    f.tick(_obs(31.0, alt=0.0, armed=False, mode="STABILIZE"), 31.0)
    assert f.state == GROUND                    # no takeoff while latched
    f.on_operator("RESUME", 32.0, _obs(32.0, alt=0.0, armed=False))
    f.on_setpoint(Setpoint(32.0, SP_VEL, 1, 0), 32.0)
    f.tick(_obs(32.0, alt=0.0, armed=False, mode="STABILIZE"), 32.0)
    assert f.state == TAKEOFF


def test_brain_rtb_latch_clears_on_landing():
    f = _airborne_guided()
    f.on_setpoint(Setpoint(11.0, SP_RTB), 11.0)
    f.tick(_obs(11.0), 11.0)
    assert f.state == RTL and f.latch == "brain RTB"
    f.tick(_obs(60.0, alt=0.0, armed=False, mode="RTL"), 60.0)
    assert f.state == GROUND and f.latch is None


def test_slow_real_physics_takeoff_continues_instead_of_landing():
    f = VehicleFSM(FsmCfg())
    f.on_setpoint(Setpoint(0.0, SP_VEL, 1, 0, alt=42), 0.0)
    f.tick(_obs(0.0, alt=0, armed=False, mode="STABILIZE"), 0.0)
    acts = f.tick(_obs(0.1, alt=0, armed=False, mode="STABILIZE"), 0.1)
    assert [a.kind for a in acts] == ["takeoff"]
    # armed and spooling: no duplicate NAV_TAKEOFF
    for k in range(1, 40):
        f.on_setpoint(Setpoint(k, SP_VEL, 1, 0, alt=42), float(k))
        assert not f.tick(_obs(float(k), alt=min(20.0, k * 0.4), armed=True), float(k))
    # past the limit while still climbing: continue in GUIDED
    f.on_setpoint(Setpoint(200.0, SP_VEL, 1, 0, alt=42), 200.0)
    f.tick(_obs(200.0, alt=25.0, armed=True), 200.0)
    assert f.state == GUIDED and f.latch is None


def test_slow_prearm_keeps_retrying_and_climb_budget_starts_at_arming():
    f = VehicleFSM(FsmCfg())
    f.on_setpoint(Setpoint(0.0, SP_VEL, 1, 0, alt=30), 0.0)
    f.tick(_obs(0.0, alt=0, armed=False, mode="STABILIZE"), 0.0)
    sent = 0
    for k in range(1, 121):                    # 2 min of "Gyros inconsistent"
        f.on_setpoint(Setpoint(k, SP_VEL, 1, 0, alt=30), float(k))
        sent += len(f.tick(_obs(float(k), alt=0, armed=False, mode="STABILIZE"), float(k)))
    assert f.state == TAKEOFF and sent >= 10   # still trying, retried arming
    for k in range(121, 200):                  # armed at 121, climbing slowly
        f.on_setpoint(Setpoint(k, SP_VEL, 1, 0, alt=30), float(k))
        f.tick(_obs(float(k), alt=(k - 121) * 0.3, armed=True), float(k))
    assert f.state == TAKEOFF                  # 79 s after arming < 30 + 60 s budget
    f.on_setpoint(Setpoint(205, SP_VEL, 1, 0, alt=30), 205.0)
    f.tick(_obs(205.0, alt=26.0, armed=True), 205.0)
    assert f.state == GUIDED


def test_never_arms_gives_up_after_prearm_timeout():
    f = VehicleFSM(FsmCfg())
    for k in range(0, 200):
        f.on_setpoint(Setpoint(k, SP_VEL, 1, 0, alt=30), float(k))
        f.tick(_obs(float(k), alt=0, armed=False, mode="STABILIZE"), float(k))
        if k > 0 and f.state == GROUND:
            break
    assert f.state == GROUND and any("never armed" in e for e in f.events)


# ---------------------------------------------------------------- the safety pilot outranks the swarm
def test_pilot_takeover_in_guided_silences_the_companion():
    from swarm_common.vehicle_fsm import PILOT
    f = _airborne_guided()
    f.tick(_obs(10.5, mode="GUIDED"), 10.5)                   # autopilot confirmed GUIDED
    acts = f.tick(_obs(11.0, mode="HOLD"), 11.0)              # pilot flicks to LOITER
    assert f.state == PILOT and f.latch == "pilot" and acts == []
    for k in range(40):                                       # brain keeps asking; battery critical; fence
        t = 11.1 + k * 0.5
        f.on_setpoint(Setpoint(t, SP_VEL, 5, 5, alt=30), t)
        acts = f.tick(_obs(t, mode="STABILIZE", batt=5.0, x=99999.0), t)
        assert acts == [], acts
    assert f.state == PILOT
    assert f.on_operator("RTL", 40.0) == [] and f.state == PILOT   # GCS commands refused too


def test_pilot_takeover_during_rtl_is_not_fought():
    from swarm_common.vehicle_fsm import PILOT
    f = _airborne_guided()
    f.on_operator("RTL", 12.0)
    f.tick(_obs(12.5, mode="RTL"), 12.5)                      # RTL confirmed
    acts = f.tick(_obs(13.0, mode="STABILIZE"), 13.0)         # pilot takes it back
    assert f.state == PILOT and acts == []
    acts = f.tick(_obs(20.0, mode="STABILIZE"), 20.0)         # well past resend_s: still nothing
    assert acts == []


def test_pilot_hands_back_with_guided_and_the_swarm_resumes():
    f = _airborne_guided()
    f.tick(_obs(10.5, mode="GUIDED"), 10.5)
    f.tick(_obs(11.0, mode="HOLD"), 11.0)
    f.tick(_obs(15.0, mode="GUIDED"), 15.0)                   # pilot switches to GUIDED
    assert f.state == HOLD and f.latch is None
    f.on_setpoint(Setpoint(15.1, SP_VEL, 2, 0, alt=30), 15.1)
    acts = f.tick(_obs(15.1, mode="GUIDED"), 15.1)
    assert f.state == GUIDED and acts[0].kind == "velocity"


def test_pilot_landing_stays_grounded_until_resume():
    f = _airborne_guided()
    f.tick(_obs(10.5, mode="GUIDED"), 10.5)
    f.tick(_obs(11.0, mode="STABILIZE"), 11.0)
    f.tick(_obs(30.0, alt=0.0, armed=False, mode="STABILIZE"), 30.0)
    assert f.state == GROUND and f.latch == "pilot"
    f.on_setpoint(Setpoint(31.0, SP_VEL, 1, 0, alt=30), 31.0)
    f.tick(_obs(31.0, alt=0.0, armed=False, mode="STABILIZE"), 31.0)
    assert f.state == GROUND                                  # no automatic take-off
    f.on_operator("RESUME", 32.0, _obs(32.0, alt=0.0, armed=False))
    f.on_setpoint(Setpoint(32.1, SP_VEL, 1, 0, alt=30), 32.1)
    f.tick(_obs(32.1, alt=0.0, armed=False, mode="STABILIZE"), 32.1)
    assert f.state == TAKEOFF


def test_autopilot_failsafe_rtl_is_followed_not_fought():
    f = _airborne_guided()
    f.tick(_obs(10.5, mode="GUIDED"), 10.5)
    acts = f.tick(_obs(11.0, mode="RTL"), 11.0)               # RC/battery failsafe on the FC
    assert f.state == RTL and f.latch == "autopilot RTL" and acts == []
    acts = f.tick(_obs(20.0, mode="LAND"), 20.0)              # FC escalates RTL -> LAND
    from swarm_common.vehicle_fsm import LAND
    assert f.state == LAND and acts == []
    acts = f.tick(_obs(30.0, mode="LAND"), 30.0)
    assert acts == []


def test_pilot_switch_while_our_rtl_is_still_pending_wins():
    from swarm_common.vehicle_fsm import PILOT
    f = _airborne_guided()
    f.tick(_obs(10.5, mode="GUIDED"), 10.5)
    f.on_operator("RTL", 12.0)
    f.tick(_obs(12.1, mode="GUIDED"), 12.1)                   # RTL not applied yet ...
    acts = f.tick(_obs(12.2, mode="STABILIZE"), 12.2)         # ... and the pilot flips the switch
    assert f.state == PILOT and acts == []
    assert f.tick(_obs(20.0, mode="STABILIZE"), 20.0) == []   # no RTL re-sent over the pilot


def test_rtl_still_resent_while_the_mode_simply_has_not_changed():
    f = _airborne_guided()
    f.tick(_obs(10.5, mode="GUIDED"), 10.5)
    f.on_operator("RTL", 12.0)
    for t in (13.0, 14.0, 16.0):
        acts = f.tick(_obs(t, mode="GUIDED"), t)              # FC slow to switch: not a pilot
    assert f.state == RTL and [a.kind for a in acts] == ["rtl"]
