"""The GPS engine recovering from a dropped or dead gpsd socket, and telling a live fix from a last known one.

No gpsd and no receiver are needed: a stand-in socket takes their place, and time is passed in so freshness can
be tested without waiting."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import gps  # noqa: E402

TPV3D = '{"class":"TPV","mode":3,"lat":51.5,"lon":-0.12,"alt":42}\n'
TPV2D = '{"class":"TPV","mode":2,"lat":51.5,"lon":-0.12}\n'
TPV_NOFIX = '{"class":"TPV","mode":1}\n'
SKY = '{"class":"SKY","satellites":[{"PRN":1,"used":true,"ss":40}]}\n'


class FakeSock:
    """What gps.GPS asks of a socket: send the watch command, read lines, close. recv hands back queued chunks,
    then end-of-stream (b"") when told the peer closed, otherwise BlockingIOError (nothing waiting)."""

    def __init__(self, chunks=None, closed_read=False):
        self._chunks = [c.encode() if isinstance(c, str) else c for c in (chunks or [])]
        self.closed_read = closed_read
        self.closed = False
        self.sent = []

    def sendall(self, data):
        self.sent.append(data)

    def setblocking(self, _flag):
        pass

    def recv(self, _n):
        if self._chunks:
            return self._chunks.pop(0)
        if self.closed_read:
            return b""
        raise BlockingIOError()

    def close(self):
        self.closed = True


def make_gps(chunks=None, closed_read=False):
    sock = FakeSock(chunks, closed_read)
    with mock.patch.object(gps.socket, "create_connection", return_value=sock):
        g = gps.GPS()
    return g, sock


class BackoffTests(unittest.TestCase):
    def test_the_wait_grows_and_is_capped(self):
        delays = [gps.reconnect_delay(n) for n in range(1, 8)]
        self.assertEqual(delays[0], gps.RECONNECT_BASE_SECONDS)
        self.assertTrue(all(b >= a for a, b in zip(delays, delays[1:])), "never shrinks")
        self.assertLessEqual(max(delays), gps.RECONNECT_CAP_SECONDS)
        self.assertEqual(gps.reconnect_delay(0), 0.0)
        self.assertEqual(gps.reconnect_delay(50), gps.RECONNECT_CAP_SECONDS)
        self.assertEqual(gps.reconnect_delay(10 ** 9), gps.RECONNECT_CAP_SECONDS)


class ConnectTests(unittest.TestCase):
    def test_failed_watch_or_nonblocking_setup_closes_the_new_socket(self):
        for operation in ("sendall", "setblocking"):
            with self.subTest(operation=operation):
                sock = FakeSock()
                setattr(sock, operation, mock.Mock(side_effect=OSError("setup failed")))
                with mock.patch.object(gps.socket, "create_connection", return_value=sock):
                    g = gps.GPS()
                self.assertTrue(sock.closed)
                self.assertIsNone(g.sock)
                self.assertFalse(g.connected)
                self.assertEqual(g.reconnect_attempt, 1)

    def test_the_connect_is_bounded_so_a_dead_gpsd_cannot_wedge_the_caller(self):
        with mock.patch.object(gps.socket, "create_connection") as cc:
            cc.return_value = FakeSock()
            gps.GPS()
            _, kwargs = cc.call_args
            self.assertEqual(kwargs.get("timeout"), gps.CONNECT_TIMEOUT)

    def test_a_failed_first_connection_has_a_way_back(self):
        with mock.patch.object(gps.socket, "create_connection", side_effect=OSError("refused")):
            g = gps.GPS()
        self.assertIsNone(g.sock)
        self.assertFalse(g.connected)
        self.assertGreater(g.next_connect_time, 0.0)         # a retry is scheduled, not given up on
        self.assertEqual(g.state(), gps.STATE_NO_GPSD)
        # once the backoff has elapsed, the next read reconnects and data flows
        g.next_connect_time = 0.0
        good = FakeSock([TPV3D])
        with mock.patch.object(gps.socket, "create_connection", return_value=good):
            data = g.read()
        self.assertTrue(g.connected)
        self.assertEqual(data["lat"], 51.5)

    def test_the_backoff_is_respected_before_a_retry(self):
        with mock.patch.object(gps.socket, "create_connection", side_effect=OSError("refused")):
            g = gps.GPS()
            g.next_connect_time = gps.time.time() + 999      # not due yet
            self.assertIsNone(g.read())                      # must not even try to connect
            self.assertEqual(g.reconnect_attempt, 1)         # unchanged: no new attempt was made


class DropTests(unittest.TestCase):
    def test_an_empty_read_marks_us_disconnected_and_schedules_a_retry(self):
        g, sock = make_gps(closed_read=True)
        self.assertTrue(g.connected)
        self.assertIsNone(g.read())                          # gpsd closed the socket
        self.assertIsNone(g.sock)
        self.assertFalse(g.connected)
        self.assertTrue(sock.closed)
        self.assertGreater(g.next_connect_time, 0.0)

    def test_a_receive_failure_also_disconnects(self):
        g, sock = make_gps()
        sock.recv = mock.Mock(side_effect=OSError("boom"))
        self.assertIsNone(g.read())
        self.assertIsNone(g.sock)
        self.assertFalse(g.connected)
        self.assertGreater(g.next_connect_time, 0.0)

    def test_a_reconnect_keeps_the_last_known_position(self):
        g, sock = make_gps([TPV3D])
        g.read()                                             # a fix arrives
        kept = g.last_tpv
        self.assertIsNotNone(g.last_fix_time)
        sock.closed_read = True
        self.assertIsNone(g.read())                          # the socket drops
        self.assertIsNone(g.sock)
        self.assertEqual(g.last_tpv, kept)                   # the position is kept to show as "last known"
        self.assertIsNotNone(g.last_fix_time)

    def test_closing_is_idempotent(self):
        g, sock = make_gps()
        g.close()
        self.assertTrue(sock.closed)
        self.assertIsNone(g.sock)
        g.close()                                            # twice is harmless


class StateTests(unittest.TestCase):
    def test_rejected_tpv_invalidates_even_a_fix_in_the_same_chunk(self):
        g, _ = make_gps([TPV3D + '{"class":"TPV","mode":1,"lat":NaN}\n', TPV2D])
        self.assertIsNone(g.read())
        self.assertIsNone(g.current_fix())
        self.assertEqual(g.last_valid_tpv["lat"], 51.5)
        g.read()
        self.assertEqual(g.current_fix()["mode"], 2)

    def test_position_updates_do_not_keep_satellite_data_alive(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            g, _ = make_gps([SKY + TPV3D, TPV3D, SKY])
            g.read()
            self.assertTrue(g.sky_data)
            clock.return_value += gps.STALL_AFTER + 1
            g.read()
            self.assertIsNotNone(g.current_fix())
            self.assertIn("no current sky report", g.get_status())
            self.assertFalse(g.sky_data)
            self.assertFalse(g.sky_quality)
            g.read()
            self.assertTrue(g.sky_data)
            g.close()
            self.assertFalse(g.sky_data)
            self.assertFalse(g.sky_quality)

    def test_invalid_sky_is_distinct_from_zero_visible_satellites(self):
        g, _ = make_gps([SKY, '{"class":"SKY","satellites":null}\n', '{"class":"SKY","satellites":[]}\n'])
        g.read()
        g.read()
        self.assertFalse(g.sky_quality)
        self.assertFalse(g.sky_data)
        g.read()
        self.assertEqual(g.sky_quality["visible"], 0)

    def test_no_gpsd_when_there_is_no_socket(self):
        with mock.patch.object(gps.socket, "create_connection", side_effect=OSError("refused")):
            g = gps.GPS()
        self.assertEqual(g.state(), gps.STATE_NO_GPSD)

    def test_connected_but_no_data(self):
        g, _ = make_gps()
        self.assertEqual(g.state(), gps.STATE_NO_DATA)

    def test_data_flowing_but_no_fix(self):
        g, _ = make_gps([SKY])
        g.read()
        self.assertEqual(g.state(), gps.STATE_NO_FIX)
        self.assertFalse(g.has_live_fix())

    def test_a_current_fix_is_live(self):
        g, _ = make_gps([TPV3D])
        g.read()
        self.assertEqual(g.state(), gps.STATE_LIVE)
        self.assertTrue(g.has_live_fix())

    def test_data_that_has_stalled(self):
        g, _ = make_gps([TPV3D])
        g.read()
        later = g.last_message_time + gps.STALL_AFTER + 1
        self.assertEqual(g.state(later), gps.STATE_STALE)

    def test_a_fix_goes_stale_even_while_other_traffic_keeps_flowing(self):
        # SKY messages keep gpsd traffic alive, but the fix itself is old: it must not look live.
        g, _ = make_gps([TPV3D])
        g.read()
        fix_at = g.last_fix_time
        now = fix_at + gps.FIX_TTL + 2
        g.last_message_time = now                            # traffic is current
        self.assertFalse(g.has_live_fix(now))
        self.assertEqual(g.state(now), gps.STATE_NO_FIX)


class SilentRecoveryTests(unittest.TestCase):
    def test_silent_connection_expires_then_recovers_after_backoff(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            g, sock = make_gps()
            clock.return_value = 100.0 + gps.CONNECT_DEADLINE
            g.read()
            self.assertFalse(sock.closed)
            clock.return_value += 1
            g.read()
            self.assertTrue(sock.closed)
            self.assertIsNone(g.sock)
            self.assertIn("no data", g.get_status())
            self.assertIn("retrying", g.get_status())
            good = FakeSock([TPV3D])
            with mock.patch.object(gps.socket, "create_connection", return_value=good) as connect:
                g.read()
                connect.assert_not_called()
                clock.return_value = g.next_connect_time
                self.assertEqual(g.read()["lat"], 51.5)
            self.assertEqual(g.state(), gps.STATE_LIVE)
            self.assertEqual(g.reconnect_attempt, 0)

    def test_stalled_stream_expires_but_keeps_the_last_known_position(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            g, sock = make_gps([TPV3D])
            g.read()
            kept = g.last_tpv
            clock.return_value += gps.STALL_AFTER + 1
            g.read()
            self.assertTrue(sock.closed)
            self.assertEqual(g.last_tpv, kept)
            self.assertEqual(g.last_fix_time, 100.0)
            self.assertIn("stalled", g.get_status())

    def test_queued_message_is_read_before_expiring_the_connection(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            g, sock = make_gps([TPV_NOFIX])
            clock.return_value += gps.CONNECT_DEADLINE + 1
            g.read()
            self.assertFalse(sock.closed)
            self.assertEqual(g.state(), gps.STATE_NO_FIX)

    def test_regular_no_fix_traffic_keeps_the_connection_alive(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            g, sock = make_gps()
            for _ in range(10):
                clock.return_value += gps.STALL_AFTER - 1
                sock._chunks.append(TPV_NOFIX.encode())
                g.read()
                self.assertFalse(sock.closed)
                self.assertEqual(g.state(), gps.STATE_NO_FIX)

    def test_partial_or_malformed_input_does_not_postpone_recovery(self):
        for chunk in ('{"class":', 'not JSON\n', '{}\n', '{"class":{}}\n',
                      '{"class":"TPV","mode":3,"lat":999}\n'):
            with self.subTest(chunk=chunk):
                with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
                    g, sock = make_gps([chunk])
                    clock.return_value += gps.CONNECT_DEADLINE + 1
                    g.read()
                    self.assertTrue(sock.closed)
                    self.assertEqual(g.message_count, 0)

    def test_unproductive_connections_back_off_until_a_message_arrives(self):
        with mock.patch.object(gps.time, "time", return_value=100.0) as clock:
            g, _ = make_gps(closed_read=True)
            for attempt in range(1, 7):
                if attempt > 1:
                    clock.return_value = g.next_connect_time
                    with mock.patch.object(gps.socket, "create_connection",
                                           return_value=FakeSock(closed_read=True)):
                        g.read()
                else:
                    g.read()
                self.assertEqual(g.reconnect_attempt, attempt)
                self.assertEqual(g.next_connect_time - clock.return_value,
                                 gps.reconnect_delay(attempt))
            clock.return_value = g.next_connect_time
            good = FakeSock([SKY])
            with mock.patch.object(gps.socket, "create_connection", return_value=good):
                g.read()
            self.assertEqual(g.reconnect_attempt, 0)
            good.closed_read = True
            g.read()
            self.assertEqual(g.next_connect_time - clock.return_value,
                             gps.RECONNECT_BASE_SECONDS)


class FreshnessHelperTests(unittest.TestCase):
    def test_only_a_2d_or_3d_fix_with_coordinates_is_valid(self):
        self.assertTrue(gps.fix_is_valid({"mode": 2, "lat": 1, "lon": 2}))
        self.assertTrue(gps.fix_is_valid({"mode": 3, "lat": 1, "lon": 2}))
        self.assertFalse(gps.fix_is_valid({"mode": 1, "lat": 1, "lon": 2}))
        self.assertFalse(gps.fix_is_valid({"mode": 3, "lat": None, "lon": 2}))
        self.assertFalse(gps.fix_is_valid(None))

    def test_altitude_is_real_only_with_a_3d_fix(self):
        self.assertTrue(gps.altitude_is_real({"mode": 3, "alt": 42}))
        self.assertFalse(gps.altitude_is_real({"mode": 2, "alt": 42}))
        self.assertFalse(gps.altitude_is_real({"mode": 3, "alt": None}))

    def test_a_two_dimensional_fix_is_valid_but_its_altitude_is_not(self):
        g, _ = make_gps([TPV2D])
        g.read()
        self.assertTrue(g.has_live_fix())
        self.assertFalse(gps.altitude_is_real(g.last_tpv))


if __name__ == "__main__":
    unittest.main()
