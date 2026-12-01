"""The flight controller link on real hardware is a SERIAL line (a USB-to-serial adapter or a
UART). Run the real backend against the fake ArduCopter over two pseudo-terminals joined like
a crossed serial cable, through the same pymavlink serial path a real port uses."""
import os
import select
import threading
import time
import tty

import pytest

pytest.importorskip("pymavlink")
pytest.importorskip("serial", reason="pyserial is needed for serial MAVLink (apt: python3-serial)")

from fake_ardupilot import FakeArduCopter, MODES  # noqa: E402
from swarm_backends.mavlink_backend import MavlinkBackend, parse_mavlink_url  # noqa: E402


def test_parse_serial_urls():
    assert parse_mavlink_url("serial:///dev/ttyTHS1:921600") == ("/dev/ttyTHS1", 921600)
    assert parse_mavlink_url("serial:/dev/ttyUSB0:57600") == ("/dev/ttyUSB0", 57600)
    assert parse_mavlink_url("/dev/swarm-fc") == ("/dev/swarm-fc", 921600)
    assert parse_mavlink_url("/dev/swarm-fc,115200") == ("/dev/swarm-fc", 115200)
    assert parse_mavlink_url("tcp:127.0.0.1:5770") == ("tcp:127.0.0.1:5770", None)
    assert parse_mavlink_url("udpin:0.0.0.0:14550") == ("udpin:0.0.0.0:14550", None)


@pytest.fixture
def cable():
    """Two pseudo-terminals whose masters are pumped into each other: a null-modem cable."""
    m1, s1 = os.openpty()
    m2, s2 = os.openpty()
    for fd in (s1, s2):
        tty.setraw(fd)
    stop = threading.Event()

    def pump(src, dst):
        while not stop.is_set():
            r, _, _ = select.select([src], [], [], 0.05)
            if r:
                try:
                    data = os.read(src, 4096)
                except OSError:
                    return
                if data:
                    os.write(dst, data)
    for a, b in ((m1, m2), (m2, m1)):
        threading.Thread(target=pump, args=(a, b), daemon=True).start()
    yield os.ttyname(s1), os.ttyname(s2)
    stop.set()
    time.sleep(0.1)
    for fd in (m1, m2, s1, s2):
        try:
            os.close(fd)
        except OSError:
            pass


def test_backend_over_serial_line(cable):
    fc_end, companion_end = cable
    fc = FakeArduCopter(serial_path=fc_end, baud=921600)
    be = MavlinkBackend(f"serial://{companion_end}:921600", connect_timeout_s=5)
    try:
        t0 = time.time()
        while not be.snapshot().connected and time.time() - t0 < 8:
            time.sleep(0.05)
        assert be.snapshot().connected, "no heartbeat over the serial line"
        time.sleep(0.3)
        s = be.snapshot()
        assert abs(s.lat - 6.5244) < 1e-6 and s.battery_pct == 87
        st = be.takeoff(10.0)                       # commands + ACKs both ways over serial
        assert st.accepted, st.reason
        assert fc.mode == MODES["GUIDED"] and fc.armed
    finally:
        be.close()
        fc.close()
