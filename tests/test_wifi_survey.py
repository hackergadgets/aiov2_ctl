"""
Tests for the passive survey: frame parsing, the tables, the capture file and the command. No radio needed.

    python3 -m unittest discover -s tests
"""
import inspect
import io
import os
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402

AP = bytes.fromhex("aabbcc001122")
STA = bytes.fromhex("021122334455")
BROADCAST = b"\xff" * 6


def radiotap(signal=-55, freq=2437, flags=0x10):
    present = 1 << 1 | 1 << 2 | 1 << 3 | 1 << 5
    body = bytes([flags, 12]) + struct.pack("<HH", freq, 0x0480) + struct.pack("<b", signal)
    return struct.pack("<BBHI", 0, 0, 8 + len(body), present) + body


def ie(eid, body):
    return bytes([eid, len(body)]) + body


def mgmt(sub, a1, a2, a3, body=b""):
    return bytes([sub << 4, 0]) + b"\x00\x00" + a1 + a2 + a3 + b"\x00\x00" + body


def beacon(ssid=b"HomeNet", channel=6, rsn=None, cap=0x0431, wpa=False):
    body = b"\x00" * 8 + b"\x64\x00" + struct.pack("<H", cap) + ie(0, ssid) + ie(3, bytes([channel]))
    if rsn is not None:
        body += ie(48, rsn)
    if wpa:
        body += ie(221, b"\x00\x50\xf2\x01\x01\x00")
    return mgmt(8, BROADCAST, AP, AP, body)


def rsn(*akms):
    suite = b"\x00\x0f\xac\x04"
    akm = b"".join(b"\x00\x0f\xac" + bytes([x]) for x in akms)
    return b"\x01\x00" + suite + b"\x01\x00" + suite + struct.pack("<H", len(akms)) + akm + b"\x00\x00"


def data(to_ds=True, payload=b"secret payload" * 8):
    fc1 = 1 if to_ds else 2
    a1, a2 = (AP, STA) if to_ds else (STA, AP)
    return bytes([0x08, fc1]) + b"\x00\x00" + a1 + a2 + AP + b"\x00\x00" + payload


def frame(dot11, **kw):
    return radiotap(**kw) + dot11


class SecurityTests(unittest.TestCase):
    def sec(self, **kw):
        s = a.Survey()
        s.see(frame(beacon(**kw)), 1.0)
        return s.aps["aa:bb:cc:00:11:22"]["security"]

    def test_kinds(self):
        self.assertEqual(self.sec(rsn=rsn(2)), "WPA2")
        self.assertEqual(self.sec(rsn=rsn(8)), "WPA3")
        self.assertEqual(self.sec(rsn=rsn(2, 8)), "WPA2/WPA3")
        self.assertEqual(self.sec(rsn=rsn(1)), "WPA2-Enterprise")
        self.assertEqual(self.sec(rsn=rsn(18)), "OWE")
        self.assertEqual(self.sec(wpa=True), "WPA")
        self.assertEqual(self.sec(cap=0x0411), "WEP")
        self.assertEqual(self.sec(cap=0x0401), "Open")

    def test_garbage_security_does_not_crash(self):
        self.assertEqual(a.security_of(0x10, {48: b"\x01"}), "WPA2")


class FrameTests(unittest.TestCase):
    def test_beacon(self):
        s = a.Survey()
        s.see(frame(beacon(), signal=-48, freq=2437), 5.0)
        ap = s.aps["aa:bb:cc:00:11:22"]
        self.assertEqual((ap["ssid"], ap["channel"], ap["beacons"]), ("HomeNet", 6, 1))
        self.assertEqual(s.channels[6]["frames"], 1)

    def test_hidden_ssid_keeps_a_known_name(self):
        s = a.Survey()
        s.see(frame(beacon(ssid=b"")), 1.0)
        self.assertEqual(s.aps["aa:bb:cc:00:11:22"]["ssid"], "")
        s.see(frame(beacon(ssid=b"Shown")), 2.0)
        s.see(frame(beacon(ssid=b"\x00\x00\x00")), 3.0)
        self.assertEqual(s.aps["aa:bb:cc:00:11:22"]["ssid"], "Shown")

    def test_data_both_directions_find_the_station(self):
        for to_ds in (True, False):
            s = a.Survey()
            s.see(frame(data(to_ds)), 1.0)
            self.assertEqual(list(s.stations), ["02:11:22:33:44:55"])
            self.assertEqual(s.stations["02:11:22:33:44:55"]["bssid"], "aa:bb:cc:00:11:22")


    def test_devices_from_control_frames_need_a_known_access_point(self):
        rts = bytes([0xB4, 0, 0, 0]) + AP + STA                       # request to send, access point to device
        back = bytes([0xB4, 0, 0, 0]) + STA + AP                      # and device to access point
        s = a.Survey()
        s.see(frame(rts), 1.0)
        self.assertEqual(s.stations, {})                              # access point not heard yet
        s.see(frame(beacon()), 2.0)
        s.see(frame(rts), 3.0)
        s.see(frame(back), 4.0)
        self.assertEqual(list(s.stations), ["02:11:22:33:44:55"])
        self.assertEqual(s.stations["02:11:22:33:44:55"]["frames"], 2)
        s.see(frame(bytes([0xB4, 0, 0, 0]) + BROADCAST + STA), 5.0)
        self.assertEqual(len(s.stations), 1)

    def test_devices_from_association_and_action_frames(self):
        for sub, src, dst in ((0, STA, AP), (11, AP, STA), (13, STA, AP)):
            s = a.Survey()
            s.see(frame(mgmt(sub, dst, src, AP, b"\x00" * 6)), 1.0)
            self.assertEqual(list(s.stations), ["02:11:22:33:44:55"], sub)
            self.assertEqual(s.stations["02:11:22:33:44:55"]["bssid"], "aa:bb:cc:00:11:22")

    def test_management_frames_credit_the_signal_to_their_sender(self):
        s = a.Survey()
        s.see(frame(beacon(), signal=-40), 1.0)
        s.see(frame(mgmt(11, STA, AP, AP, b"\x00" * 6), signal=-80), 2.0)    # access point to device
        self.assertIsNone(s.stations["02:11:22:33:44:55"]["rssi"])
        s.see(frame(mgmt(0, AP, STA, AP, b"\x00" * 6), signal=-75), 3.0)     # device to access point
        self.assertEqual(s.stations["02:11:22:33:44:55"]["rssi"], -75.0)

    def test_management_frames_between_two_strangers_name_nobody(self):
        other = bytes.fromhex("0a0b0c0d0e0f")
        s = a.Survey()
        s.see(frame(mgmt(13, STA, other, AP, b"\x00" * 6)), 1.0)
        self.assertEqual(s.stations, {})

    def test_probe_requests(self):
        s = a.Survey()
        req = mgmt(4, BROADCAST, STA, BROADCAST, ie(0, b"MyPhoneHotspot"))
        wild = mgmt(4, BROADCAST, STA, BROADCAST, ie(0, b""))
        s.see(frame(req), 1.0)
        s.see(frame(wild), 2.0)
        p = s.probes["02:11:22:33:44:55"]
        self.assertEqual((p["ssids"], p["count"]), (["MyPhoneHotspot"], 2))
        self.assertEqual(s.snapshot(3.0)["probes"][0]["last"], 2.0)

    def test_deauth_flood_needs_a_burst(self):
        s = a.Survey()
        de = mgmt(12, STA, AP, AP, b"\x07\x00")
        for i in range(4):
            s.see(frame(de), 10.0 + i * 0.1)
        self.assertEqual(s.snapshot(11.0)["deauth"], [])
        for i in range(8):
            s.see(frame(de), 11.0 + i * 0.1)
        flood = s.snapshot(12.0)["deauth"]
        self.assertEqual(flood[0]["bssid"], "aa:bb:cc:00:11:22")
        self.assertGreaterEqual(flood[0]["frames"], a.DEAUTH_ALERT)
        self.assertEqual(s.snapshot(30.0)["deauth"], [])          # it ages out

    def test_bad_checksum_and_rubbish_are_ignored(self):
        s = a.Survey()
        s.see(frame(beacon(), flags=0x50), 1.0)
        s.see(b"", 1.0)
        s.see(radiotap() + b"\x80\x00", 1.0)
        s.see(frame(beacon(), signal=0), 1.0)
        self.assertEqual(s.aps, {})

    def test_group_addresses_are_never_stations(self):
        s = a.Survey()
        s.see(frame(mgmt(4, BROADCAST, BROADCAST, BROADCAST, ie(0, b"x"))), 1.0)
        self.assertEqual(s.probes, {})

    def test_snapshot_is_json_and_sorted(self):
        import json
        s = a.Survey()
        s.see(frame(beacon(), signal=-70), 1.0)
        snap = s.snapshot(2.0, channel=6)
        json.dumps(snap)
        self.assertEqual(snap["channel"], 6)
        self.assertEqual(snap["aps"][0]["bssid"], "aa:bb:cc:00:11:22")

    def test_frequency_to_channel(self):
        self.assertEqual([a.freq_to_channel(f) for f in (2412, 2437, 2484, 5180, 5745, 0, None, 9999)],
                         [1, 6, 14, 36, 149, None, None, None])


class ChannelActivityTests(unittest.TestCase):
    def test_unequal_listening_is_made_comparable(self):
        out = a.channel_activity({1: {"frames": 100, "bytes": 5}, 6: {"frames": 20, "bytes": 2}}, {1: 10.0, 6: 1.0})
        self.assertEqual(out[1], {"frames": 100, "bytes": 5, "seconds": 10.0, "per_second": 10.0})
        self.assertEqual(out[6]["per_second"], 20.0)               # fewer frames, but busier per second

    def test_a_channel_never_listened_to_is_not_zero(self):
        out = a.channel_activity({3: {"frames": 2, "bytes": 1}}, {1: 0.5})
        self.assertEqual(out[1], {"frames": 0, "bytes": 0, "seconds": 0.5, "per_second": 0.0})
        self.assertIsNone(out[3]["per_second"])
        self.assertEqual(out[3]["note"], "not listened to")
        self.assertEqual(out[3]["frames"], 2)                       # the raw count is kept

    def test_survey_records_listening_time(self):
        s = a.Survey()
        s.listened(6, 0.5)
        s.listened(6, 0.25)
        s.listened(1, 0)                                            # no time: nothing recorded
        s.listened(None, 3)
        for _ in range(3):
            s.see(frame(beacon(), freq=2437), 1.0)
        ch = s.snapshot(2.0)["channels"]
        self.assertEqual(set(ch), {"6"})
        self.assertEqual((ch["6"]["frames"], ch["6"]["seconds"], ch["6"]["per_second"]), (3, 0.75, 4.0))
        s2 = a.Survey()
        s2.see(frame(beacon(), freq=2437), 1.0)
        self.assertEqual(s2.snapshot(2.0)["channels"]["6"]["note"], "not listened to")


class SurveyRunTimingTests(unittest.TestCase):
    """survey_run with a fake radio and clock: time goes to the channel the radio was really on."""

    def run_survey(self, fail_channels=(), band=(1, 6, 11), tried=None):
        import subprocess
        clock = [100.0]

        def monotonic():
            clock[0] += 0.05
            return clock[0]

        class Sock:
            def recv(self, _n):
                raise a.socket.timeout

            def close(self):
                pass

        def cmd(*args, check=True):
            if tried is not None:
                tried.append(args[-1])
            if args[-1] in {str(c) for c in fail_channels}:
                raise subprocess.CalledProcessError(1, args)
            return mock.Mock(stdout="")
        snaps = []
        with mock.patch.object(a.os, "geteuid", return_value=0), mock.patch.object(a, "monitor_check"), \
                mock.patch.object(a, "monitor_setup", return_value=Sock()), \
                mock.patch.object(a, "monitor_restore"), mock.patch.object(a, "_tool", return_value="/x"), \
                mock.patch.object(a, "_monitor_cmd", side_effect=cmd), \
                mock.patch.dict(a.SURVEY_BANDS, {"t": band}), \
                mock.patch.object(a.time, "monotonic", side_effect=monotonic):
            a.survey_run("wlan1", "t", 12.0, snaps.append)
        return snaps

    def test_time_is_shared_out_by_actual_listening(self):
        ch = self.run_survey()[-1]["channels"]
        self.assertEqual(set(ch), {"1", "6", "11"})
        total = sum(v["seconds"] for v in ch.values())
        self.assertGreater(total, 8.0)
        self.assertLessEqual(total, 12.5)
        for v in ch.values():
            self.assertGreater(v["seconds"], 1.0)

    def test_a_channel_that_cannot_be_tuned_gets_no_time(self):
        ch = self.run_survey(fail_channels=(6,))[-1]["channels"]
        self.assertNotIn("6", ch)
        self.assertGreater(ch["1"]["seconds"], 1.0)
        self.assertGreater(ch["11"]["seconds"], 1.0)

    def test_a_failed_change_moves_on_to_the_next_channel_without_skipping_one(self):
        tried = []
        ch = self.run_survey(fail_channels=(6,), band=(1, 6, 11, 13), tried=tried)[-1]["channels"]
        first = tried.index("6")
        self.assertEqual(tried[first + 1], "11", tried)
        self.assertEqual(tried[first:first + 4], ["6", "11", "13", "1"], tried)
        self.assertNotIn("6", ch)
        for c in ("1", "11", "13"):
            self.assertGreater(ch[c]["seconds"], 1.0, c)

    def test_a_failed_last_channel_wraps_round_to_the_first(self):
        tried = []
        self.run_survey(fail_channels=(11,), tried=tried)
        first = tried.index("11")
        self.assertEqual(tried[first + 1], "1", tried)


class SignalOwnerTests(unittest.TestCase):
    """A frame's signal belongs to its transmitter (address 2), never to the other end."""

    OTHER = bytes.fromhex("0a0b0c0d0e0f")

    def data_frame(self, to_ds, from_ds, a1, a2, a3, a4=b""):
        fc1 = (1 if to_ds else 0) | (2 if from_ds else 0)
        return bytes([0x08, fc1]) + b"\x00\x00" + a1 + a2 + a3 + b"\x00\x00" + a4 + b"payload"

    def survey_with_ap(self, ap_signal=-40):
        s = a.Survey()
        s.see(frame(beacon(), signal=ap_signal), 1.0)
        return s

    def test_to_ds_credits_the_station(self):
        s = self.survey_with_ap()
        s.see(frame(self.data_frame(True, False, AP, STA, BROADCAST), signal=-70), 2.0)
        self.assertEqual(s.stations["02:11:22:33:44:55"]["rssi"], -70.0)
        self.assertEqual(s.aps["aa:bb:cc:00:11:22"]["rssi"], -40.0)

    def test_from_ds_credits_the_access_point_not_the_station(self):
        s = self.survey_with_ap()
        s.see(frame(self.data_frame(False, True, STA, AP, self.OTHER), signal=-60), 2.0)
        sta = s.stations["02:11:22:33:44:55"]
        self.assertEqual((sta["frames"], sta["rssi"]), (1, None))     # counted, but its strength is not known
        self.assertAlmostEqual(s.aps["aa:bb:cc:00:11:22"]["rssi"], 0.7 * -40 + 0.3 * -60)
        snap = s.snapshot(3.0)
        self.assertIsNone(snap["stations"][0]["rssi"])

    def test_opposite_directions_keep_their_own_strengths(self):
        s = self.survey_with_ap(-40)
        for i in range(20):
            s.see(frame(self.data_frame(True, False, AP, STA, BROADCAST), signal=-80), 2.0 + i)
            s.see(frame(self.data_frame(False, True, STA, AP, self.OTHER), signal=-40), 2.5 + i)
        self.assertAlmostEqual(s.stations["02:11:22:33:44:55"]["rssi"], -80.0)
        self.assertAlmostEqual(s.aps["aa:bb:cc:00:11:22"]["rssi"], -40.0)

    def test_neither_and_both_ds_bits_credit_nobody(self):
        s = self.survey_with_ap()
        s.see(frame(self.data_frame(False, False, STA, self.OTHER, AP), signal=-90), 2.0)
        s.see(frame(self.data_frame(True, True, STA, AP, self.OTHER, STA), signal=-90), 3.0)
        self.assertEqual(s.stations, {})
        self.assertEqual(s.aps["aa:bb:cc:00:11:22"]["rssi"], -40.0)

    def test_the_transmitter_is_address_two(self):
        self.assertEqual(a.parse_dot11(self.data_frame(True, False, AP, STA, BROADCAST), 0)["tx"], "02:11:22:33:44:55")
        self.assertEqual(a.parse_dot11(self.data_frame(False, True, STA, AP, BROADCAST), 0)["tx"], "aa:bb:cc:00:11:22")

    def test_control_frames_credit_their_transmitter_only(self):
        s = self.survey_with_ap()
        s.see(frame(bytes([0xB4, 0, 0, 0]) + AP + STA, signal=-77), 2.0)        # request to send from the device
        s.see(frame(bytes([0xB4, 0, 0, 0]) + STA + AP, signal=-30), 3.0)        # and from the access point
        self.assertEqual(s.stations["02:11:22:33:44:55"]["rssi"], -77.0)
        self.assertAlmostEqual(s.aps["aa:bb:cc:00:11:22"]["rssi"], 0.7 * -40 + 0.3 * -30)

    def test_frames_without_a_transmitter_credit_nobody(self):
        s = self.survey_with_ap()
        ack = bytes([0xD4, 0, 0, 0]) + STA                 # acknowledgement: receiver only
        cts = bytes([0xC4, 0, 0, 0]) + AP                  # clear to send: receiver only
        for f in (ack, cts, ack + b"\x00" * 6, cts + b"\x00" * 6):
            s.see(frame(f, signal=-20), 2.0)
        self.assertEqual(s.stations, {})
        self.assertEqual(s.aps["aa:bb:cc:00:11:22"]["rssi"], -40.0)

    def test_a_beacon_sent_by_someone_else_does_not_move_the_access_point(self):
        s = self.survey_with_ap()
        s.see(frame(mgmt(8, BROADCAST, STA, AP, beacon()[24:]), signal=-20), 2.0)
        self.assertEqual(s.aps["aa:bb:cc:00:11:22"]["rssi"], -40.0)
        fresh = a.Survey()
        fresh.see(frame(mgmt(8, BROADCAST, STA, AP, beacon()[24:]), signal=-20), 2.0)
        self.assertEqual(fresh.aps, {})


class CaptureKeepTests(unittest.TestCase):
    """What capture_keep lets into a capture file, from hand-built frames."""

    def eapol_qos(self):
        # QoS data, to the access point, unprotected, LLC/SNAP with ethertype 0x888E, then an EAPOL-Key body
        snap = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e"
        return bytes([0x88, 0x01]) + b"\x00\x00" + AP + STA + AP + b"\x00\x00" + b"\x00\x00" + snap + b"\x02\x03" + b"\x11" * 95

    def test_a_beacon_is_kept_whole(self):
        b = beacon()
        self.assertEqual(a.capture_keep(b), b)

    def test_probes_are_kept_whole(self):
        req = mgmt(4, BROADCAST, STA, BROADCAST, ie(0, b"HomeNet"))
        resp = mgmt(5, STA, AP, AP, b"\x00" * 12 + ie(0, b"HomeNet"))
        self.assertEqual(a.capture_keep(req), req)
        self.assertEqual(a.capture_keep(resp), resp)

    def test_a_data_frame_comes_back_header_only(self):
        d = data()
        self.assertEqual(a.capture_keep(d), d[:24])
        self.assertNotIn(b"secret", a.capture_keep(d))

    def test_a_four_address_qos_data_frame_keeps_its_longer_header_only(self):
        d = bytes([0x88, 0x03]) + b"\x00\x00" + AP + STA + AP + b"\x00\x00" + STA + b"\x00\x00" + b"secret" * 10
        self.assertEqual(a.capture_keep(d), d[:32])

    def test_a_qos_data_frame_carrying_eapol_is_dropped(self):
        self.assertIsNone(a.capture_keep(self.eapol_qos()))

    def test_a_plain_data_frame_carrying_eapol_is_dropped(self):
        d = data(payload=b"\xaa\xaa\x03\x00\x00\x00\x88\x8e" + b"\x01\x03" + b"\x22" * 95)
        self.assertIsNone(a.capture_keep(d))

    SNAP = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e"
    IPV4 = b"\xaa\xaa\x03\x00\x00\x00\x08\x00"

    def amsdu(self, body, protected=False):
        # QoS data to the access point, with the A-MSDU bit (bit 7 of the first QoS control byte) set
        return bytes([0x88, 0x41 if protected else 0x01]) + b"\x00\x00" + AP + STA + AP + b"\x00\x00" \
            + b"\x80\x00" + body

    def subframe(self, snap, rest=b"\x02\x03" + b"\x11" * 40):
        payload = snap + rest
        return AP + STA + struct.pack(">H", len(payload)) + payload

    def mesh(self, ext, snap, protected=False, rest=b"\x02\x03" + b"\x11" * 40):
        # four-address QoS data with "mesh control present" (0x01 in the second QoS control byte), then a mesh
        # control field of 6 bytes plus 6 for each extra address
        control = bytes([ext]) + b"\x05" + b"\x00" * 4 + b"\x00" * (6 * ext)
        return bytes([0x88, 0x43 if protected else 0x03]) + b"\x00\x00" + AP + STA + AP + b"\x00\x00" + STA \
            + b"\x00\x01" + control + snap + rest

    def test_an_a_msdu_carrying_eapol_is_dropped(self):
        self.assertIsNone(a.capture_keep(self.amsdu(self.subframe(self.SNAP))))

    def test_an_a_msdu_without_eapol_comes_back_header_only(self):
        d = self.amsdu(self.subframe(self.IPV4))
        self.assertEqual(a.capture_keep(d), d[:26])

    def test_an_a_msdu_too_short_to_tell_is_dropped(self):
        self.assertIsNone(a.capture_keep(self.amsdu(b"")))
        self.assertIsNone(a.capture_keep(self.amsdu(self.subframe(self.SNAP)[:18])))

    def test_a_mesh_data_frame_carrying_eapol_is_dropped(self):
        for ext in (0, 1, 2):
            self.assertIsNone(a.capture_keep(self.mesh(ext, self.SNAP)), ext)

    def test_a_mesh_data_frame_without_eapol_comes_back_header_only(self):
        for ext in (0, 1, 2):
            d = self.mesh(ext, self.IPV4)
            self.assertEqual(a.capture_keep(d), d[:32], ext)

    def test_a_mesh_data_frame_too_short_or_odd_is_dropped(self):
        self.assertIsNone(a.capture_keep(self.mesh(0, b"", rest=b"")[:32]))
        self.assertIsNone(a.capture_keep(self.mesh(2, b"", rest=b"")[:40]))
        self.assertIsNone(a.capture_keep(self.mesh(3, self.IPV4)))      # the reserved address-extension value

    def test_protected_a_msdu_and_mesh_frames_come_back_header_only(self):
        d = self.amsdu(self.subframe(self.SNAP), protected=True)
        self.assertEqual(a.capture_keep(d), d[:26])
        d = self.mesh(0, self.SNAP, protected=True)
        self.assertEqual(a.capture_keep(d), d[:32])

    def test_an_authentication_frame_comes_back_header_only(self):
        auth = mgmt(11, AP, STA, AP, b"\x03\x00\x01\x00\x00\x00" + b"\x33" * 100)
        self.assertEqual(a.capture_keep(auth), auth[:24])

    def test_association_and_action_frames_come_back_header_only(self):
        for sub in (0, 1, 2, 3, 13):
            f = mgmt(sub, AP, STA, AP, b"\x31\x04\x0a\x00" + ie(0, b"HomeNet") + ie(48, rsn(2)))
            self.assertEqual(a.capture_keep(f), f[:24], sub)

    def test_deauthentication_keeps_only_its_reason_code(self):
        f = mgmt(12, STA, AP, AP, b"\x07\x00" + b"\x44" * 20)
        self.assertEqual(a.capture_keep(f), f[:26])

    def test_truncated_and_malformed_frames_do_not_raise(self):
        e = self.eapol_qos()
        for f in (b"", b"\x08", data()[:20], beacon()[:23], e[:26], e[:28], e[:33], b"\x0c\x00" + b"\x00" * 30,
                  b"\x81\x00" + b"\x00" * 30):
            out = a.capture_keep(f)
            self.assertTrue(out is None or isinstance(out, bytes))
        self.assertIsNone(a.capture_keep(e[:28]))          # the start of an EAPOL header is not kept either
        self.assertIsNone(a.capture_keep(b"\x0c\x00" + b"\x00" * 30))   # extension type
        self.assertIsNone(a.capture_keep(b"\x81\x00" + b"\x00" * 30))   # protocol version not 0

    def test_control_frames_are_kept(self):
        rts = bytes([0xb4, 0]) + b"\x00\x00" + AP + STA
        self.assertEqual(a.capture_keep(rts), rts)


class PcapTests(unittest.TestCase):
    def test_eapol_authentication_and_unreadable_frames_never_reach_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.pcap")
            w = a.PcapWriter(path)
            self.assertFalse(w.write(frame(CaptureKeepTests().eapol_qos()), 1.0))
            self.assertTrue(w.write(frame(mgmt(11, AP, STA, AP, b"SAEsecret" * 5)), 2.0))
            self.assertFalse(w.write(b"\x05" + data(), 3.0))          # no readable radiotap header
            w.close()
            blob = open(path, "rb").read()
            self.assertNotIn(b"\x88\x8e", blob)
            self.assertNotIn(b"SAEsecret", blob)
            self.assertNotIn(b"secret payload", blob)
            self.assertEqual(len(blob), 24 + 16 + len(radiotap()) + 24)

    def test_data_payload_is_cut_and_the_file_is_private(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.pcap")
            w = a.PcapWriter(path)
            raw = frame(data())
            w.write(raw, 100.5)
            w.write(frame(beacon()), 101.0)
            w.close()
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            blob = open(path, "rb").read()
            self.assertEqual(struct.unpack_from("<IHHiIII", blob), (0xA1B2C3D4, 2, 4, 0, 0, 4096, 127))
            self.assertNotIn(b"secret payload", blob)
            caplen, origlen = struct.unpack_from("<II", blob, 24 + 8)
            self.assertEqual(origlen, len(raw))
            self.assertLess(caplen, origlen)
            with self.assertRaises(FileExistsError):
                a.PcapWriter(path)


class CommandTests(unittest.TestCase):
    def run_cmd(self, args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = a.survey_command(args)
        return code, out.getvalue() + err.getvalue()

    def test_bad_arguments(self):
        for args in (["--band", "6g"], ["--seconds", "0"], ["--seconds", "x"], ["--iface", "../x"], ["--bogus"], ["--band"]):
            self.assertEqual(self.run_cmd(args)[0], 1, args)

    def test_needs_root(self):
        with mock.patch.object(a.os, "geteuid", return_value=1000):
            code, text = self.run_cmd([])
        self.assertEqual(code, 1)
        self.assertIn("root", text)

    def test_never_transmits(self):
        src = inspect.getsource(a.survey_run) + inspect.getsource(a.Survey) + inspect.getsource(a.parse_dot11)
        for word in (".send(", "sendto", "sendall", "inject", "evil"):
            self.assertNotIn(word, src)

    def test_sudoers_rules_are_exact(self):
        text = a.build_sudoers("shane")
        for band in a.SURVEY_BANDS:
            self.assertIn(f"--wifi-survey --iface wlan1 --band {band} --seconds {a.MONITOR_SECONDS} --json", text)
            self.assertIn(f"--wifi-survey --iface wlan1 --band {band} --seconds {a.MONITOR_SECONDS} --pcap --json", text)
        self.assertNotIn("--wifi-survey *", text)

    def test_the_listener_still_checks_before_touching_the_radio(self):
        done = mock.Mock(stdout="Connected to aa:bb:cc:dd:ee:ff")
        with mock.patch.object(a.os, "geteuid", return_value=0), mock.patch.object(a, "_tool", return_value="/x"), \
                mock.patch.object(a.os.path, "isdir", return_value=True), \
                mock.patch.object(a, "_monitor_cmd", return_value=done) as run:
            code, text = self.run_cmd([])
        self.assertEqual(code, 1)
        self.assertIn("connected", text)
        self.assertFalse([c for c in run.call_args_list if "monitor" in c.args])


def nan_frame(pack, counter=5, service="8869199d9209", control=0x10, a1="516f9a010000", length=None):
    """The NAN action frame of opendroneid-core-c's odid_wifi_build_message_pack_nan_action_frame."""
    info = bytes([counter]) + pack
    body = bytes.fromhex(service) + bytes([1, 0, control, len(info) if length is None else length]) + info
    attrs = b"\x03" + struct.pack("<H", len(body)) + body + bytes.fromhex("0e0400010002") + bytes([counter])
    return mgmt(13, bytes.fromhex(a1), AP, bytes.fromhex("506f9a0100ff"), bytes.fromhex("0409506f9a13") + attrs)


class RoamingConsortiumTests(unittest.TestCase):
    def test_identifiers_are_read_as_heard(self):
        element = ie(111, bytes([0, 0x35]) + bytes.fromhex("5a03ba0000" "001bc5" "f4f5e8"))     # 5, then 3, the rest
        s = a.Survey()
        s.see(radiotap() + beacon() + element, 1.0)
        s.see(radiotap() + beacon(), 2.0)                                                       # it stays known
        self.assertEqual(s.snapshot(2.0)["aps"][0]["rcoi"], ["5A03BA0000", "001BC5", "F4F5E8"])

    def test_none_or_damaged_adds_nothing(self):
        for body in (b"", b"\x00", b"\x00\x55\x01\x02", b"\x00\x04\x01\x02\x03\x04", b"\x00\x00"):
            s = a.Survey()
            s.see(radiotap() + beacon() + ie(111, body), 1.0)
            self.assertNotIn("rcoi", s.snapshot(1.0)["aps"][0])


class RemoteIdTests(unittest.TestCase):
    """Drone Remote ID heard by the survey reaches the parser in ops_agent.remoteid."""

    def heard(self, *frames):
        s = a.Survey()
        for f in frames:
            s.see(radiotap() + f, 100.0)
        return s.snapshot(101.0)["remote_id"]

    def packed(self):
        from tests.test_remoteid import basic_id, location, operator_id, pack, system
        return pack(basic_id(), location(), system(), operator_id())

    def test_a_beacon_and_a_nan_frame_both_name_the_drone(self):
        from ops_agent import remoteid
        element = ie(221, b"\xfa\x0b\xbc\x0d\x07" + self.packed())
        for frame in (beacon() + ie(221, b"\x00\x50\xf2\x01\x01\x00") + element, nan_frame(self.packed()),
                      nan_frame(self.packed()) + b"\x01\x02\x03\x04"):               # a trailing checksum
            [got] = self.heard(frame)
            self.assertEqual((got["addr"], got["rssi"], got["last"]), ("aa:bb:cc:00:11:22", -55, 100.0))
            self.assertTrue(got["elements"].startswith("dd"))
            tracker = remoteid.DroneTracker()
            self.assertEqual(remoteid.feed_wifi_survey(tracker, [got]), 1)
            [rec] = tracker.records()
            self.assertEqual((rec["serial"], rec["transport"], rec["rssi"]), ("1596F12345678901", "wifi", -55))

    def test_only_remote_id_is_passed_on(self):
        good = nan_frame(self.packed())
        for frame in (beacon(), beacon() + ie(221, b"\xfa\x0b\xbc\x0c\x07abc"), nan_frame(self.packed(), service="0" * 12),
                      nan_frame(self.packed(), control=0x11), nan_frame(self.packed(), a1="ffffffffffff"),
                      nan_frame(self.packed(), length=250), nan_frame(b"", length=0), good[:60], data()):
            self.assertEqual(self.heard(frame), [])

    def test_a_cut_frame_never_raises(self):
        for whole in (nan_frame(self.packed()), beacon() + ie(221, b"\xfa\x0b\xbc\x0d\x07" + self.packed())):
            for n in range(len(whole)):
                self.heard(whole[:n])

    def test_bad_checksums_old_senders_and_a_crowd(self):
        s = a.Survey()
        s.see(radiotap(flags=0x50) + nan_frame(self.packed()), 100.0)
        self.assertEqual(s.snapshot(100.0)["remote_id"], [])
        frame = nan_frame(self.packed())
        for i in range(a.REMOTE_ID_ROWS + 5):
            s.see(radiotap() + frame[:14] + bytes([i]) + frame[15:], 100.0 + i)
        self.assertEqual(len(s.remote_id), a.REMOTE_ID_ROWS)
        self.assertNotIn("aa:bb:cc:00:00:22", s.remote_id)
        self.assertEqual(s.snapshot(100.0 + 1000)["remote_id"], [])


if __name__ == "__main__":
    unittest.main()
