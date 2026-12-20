from unittest.mock import patch

from ops_agent import gps
from tests.test_gps_reconnect import FakeSock, make_gps, TPV3D, TPV_NOFIX


def reading(stamp):
    return TPV3D.replace('"mode":3', f'"mode":3,"time":"{stamp}"')


FIRST = reading("2026-01-01T00:00:00Z")
SAME = reading("2026-01-01T00:00:00.000+00:00")
NEXT = reading("2026-01-01T00:00:01Z")


def test_repeated_reports_keep_socket_alive_but_not_the_fix():
    with patch.object(gps.time, "time", return_value=100) as clock:
        engine, sock = make_gps([FIRST, SAME, FIRST, NEXT])
        assert engine.read()["lat"] == 51.5
        clock.return_value += 3
        assert engine.read() is None
        assert engine.has_live_fix() and engine.fix_age() == 3
        clock.return_value += 3
        assert engine.read() is None and not sock.closed
        assert engine.state() == gps.STATE_NO_FIX
        assert engine.current_fix() is None
        assert engine.last_valid_tpv["lat"] == 51.5
        assert engine.read()["time"].endswith("01Z")
        assert engine.has_live_fix()


def test_repeat_after_no_fix_or_reconnect_cannot_restore_position():
    engine, _ = make_gps([FIRST, TPV_NOFIX + SAME])
    engine.read()
    assert engine.read()["mode"] == 1
    assert not engine.has_live_fix()
    engine._on_disconnect()
    with patch.object(gps.socket, "create_connection", return_value=FakeSock([SAME, NEXT])):
        engine._connect()
        assert engine.read() is None and not engine.has_live_fix()
        assert engine.read()["lat"] == 51.5 and engine.has_live_fix()


def test_clock_reset_cannot_make_old_position_live():
    with patch.object(gps.time, "time", return_value=100), patch.object(gps.time, "monotonic", return_value=50) as elapsed:
        engine, _ = make_gps([FIRST, SAME, NEXT])
        engine.read()
        elapsed.return_value += gps.FIX_TTL + 1
        assert not engine.has_live_fix()
        assert engine.read() is None
        assert not engine.has_live_fix()
        engine.read()
        assert engine.has_live_fix()


def test_a_same_cycle_height_upgrade_does_not_extend_expiry():
    with patch.object(gps.time, "time", return_value=100) as clock:
        engine, _ = make_gps([FIRST.replace('"mode":3', '"mode":2'), SAME])
        engine.read()
        assert engine.current_fix()["alt"] is None
        clock.return_value += 4
        engine.read()
        assert engine.current_fix()["alt"] == 42
        assert engine.fix_age() == 4
