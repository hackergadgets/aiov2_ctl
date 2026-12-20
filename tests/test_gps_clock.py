"""The receiver can correct system time while its gpsd socket is open."""
from unittest.mock import patch

from ops_agent import gps
from tests.test_gps_reconnect import FakeSock, make_gps, SKY, TPV3D, TPV_NOFIX


def test_silent_first_connection_expires_during_clock_correction():
    with patch.object(gps.time, "time", return_value=10000) as wall, \
            patch.object(gps.time, "monotonic", return_value=30) as tick:
        engine, sock = make_gps()
        wall.return_value -= 3600
        tick.return_value += gps.CONNECT_DEADLINE
        engine.read()
        assert not sock.closed
        tick.return_value += 1
        assert f"no data for {int(gps.CONNECT_DEADLINE + 1)}s" in engine.get_status()
        engine.read()
        assert sock.closed
        assert "retrying" in engine.get_status()


def test_stalled_receiver_and_fix_age_follow_elapsed_time():
    with patch.object(gps.time, "time", return_value=10000) as wall, \
            patch.object(gps.time, "monotonic", return_value=30) as tick:
        engine, sock = make_gps([SKY + TPV3D])
        engine.read()
        wall.return_value -= 60
        tick.return_value += gps.STALL_AFTER + 1
        assert engine.state() == gps.STATE_STALE
        assert f"{int(gps.STALL_AFTER + 1)}s ago" in engine.get_status()
        assert engine.fix_age() == gps.STALL_AFTER + 1
        engine.read()
        assert sock.closed and not engine.sky_quality
        assert engine.last_valid_tpv and not engine.has_live_fix()


def test_queued_data_keeps_stream_alive_but_never_renews_old_sky():
    with patch.object(gps.time, "time", return_value=10000), \
            patch.object(gps.time, "monotonic", return_value=30) as tick:
        engine, sock = make_gps([SKY, TPV_NOFIX])
        engine.read()
        assert engine.sky_quality
        tick.return_value += gps.STALL_AFTER + 1
        engine.read()
        assert not sock.closed and engine.state() == gps.STATE_NO_FIX
        assert not engine.sky_quality


def test_clock_jump_back_never_extends_retry_or_spins():
    with patch.object(gps.time, "time", return_value=10000) as wall, \
            patch.object(gps.time, "monotonic", return_value=30) as tick:
        with patch.object(gps.socket, "create_connection", side_effect=OSError("offline")):
            engine = gps.GPS()
        wall.return_value -= 3600
        tick.return_value += gps.RECONNECT_BASE_SECONDS - 1
        assert "retrying in 1s" in engine.get_status()
        with patch.object(gps.socket, "create_connection", return_value=FakeSock([TPV3D])) as connect:
            engine.read()
            connect.assert_not_called()
            tick.return_value += 1
            assert "retrying" not in engine.get_status()
            assert engine.read()["lat"] == 51.5
            connect.assert_called_once()
            assert engine.has_live_fix() and engine.reconnect_attempt == 0
