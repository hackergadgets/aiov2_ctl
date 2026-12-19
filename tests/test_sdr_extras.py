"""The SDR tab wiring for #451 (recording), #453 (RDS and Morse), #463 (band plan strip) and #457 (rigctl)."""
import os
import tempfile
import unittest

from ops_gui import bandplan, sdr_extras as sx

try:
    from .sdr_helpers import make_sdr, numpy
except ImportError:
    from sdr_helpers import make_sdr, numpy


class ReadoutTests(unittest.TestCase):
    def test_sizes_and_clock(self):
        self.assertEqual(sx.human_size(0), "0 B")
        self.assertEqual(sx.human_size(2_500_000), "2.5 MB")
        self.assertEqual(sx.clock(75), "1:15")
        self.assertEqual(sx.clock(3725), "1:02:05")

    def test_readout_names_drops(self):
        class Rec:
            seconds = 12
            meta = {"bytes": 57_600_000, "dropped_bytes": 0}
        self.assertEqual(sx.record_readout(), "")
        self.assertEqual(sx.record_readout(iq=Rec()), "REC I/Q 0:12 57.6 MB")
        Rec.meta = {"bytes": 1000, "dropped_bytes": 2_000_000}
        self.assertIn("dropped", sx.record_readout(iq=Rec()))

        class Wav:
            seconds = 3
            frames = 144000
        self.assertEqual(sx.record_readout(audio=Wav()), "REC Audio 0:03 288.0 KB")

    def test_button_labels(self):
        self.assertEqual(sx.record_button_label("iq", False), "REC IQ")
        self.assertEqual(sx.record_button_label("audio", True), "STOP AUD")


class DecodeLineTests(unittest.TestCase):
    def test_rds_only_in_wfm(self):
        rds = {"synced": True, "ps": "RADIO 4", "pty_name": "News", "radiotext": "The news at six"}
        self.assertEqual(sx.decode_line("WFM", rds=rds), "RDS: RADIO 4 [News] The news at six")
        self.assertEqual(sx.decode_line("NFM", rds=rds), "")
        self.assertEqual(sx.decode_line("WFM", rds={"synced": False}), "RDS: listening")
        self.assertEqual(sx.decode_line("WFM"), "")

    def test_morse_in_usb_lsb_cw(self):
        m = {"text": "CQ CQ DE G0ABC", "wpm": 18.4}
        for mode in ("USB", "LSB", "CW"):
            self.assertEqual(sx.decode_line(mode, morse=m), "CW 18 wpm: CQ CQ DE G0ABC")
        self.assertEqual(sx.decode_line("AM", morse=m), "")
        self.assertEqual(sx.decode_line("CW", morse={"text": "", "wpm": None}), "")


class PlanStripTests(unittest.TestCase):
    def test_the_shipped_plan_is_beside_the_module(self):
        self.assertTrue(bandplan.DEFAULT_PATH.is_file())
        self.assertTrue(bandplan.load()["bands"])

    def test_entries_are_clipped_to_the_span_bands_first(self):
        plan = bandplan.load()
        entries = sx.strip_entries(plan, 145.0, 2_400_000, 1200)
        self.assertTrue(entries)
        self.assertEqual(entries[0][2]["level"], "band")
        for x0, x1, _e in entries:
            self.assertTrue(0 <= x0 < x1 <= 1200)
        self.assertEqual(sx.strip_entries(plan, 145.0, 0, 1200), [])

    def test_tooltip(self):
        plan = bandplan.load()
        self.assertIn("2 m", sx.strip_tooltip(plan, 145.0))
        self.assertIn("outside", sx.strip_tooltip(plan, 1500.0))


class RigBridgeTests(unittest.TestCase):
    def test_port_falls_back_to_the_default(self):
        self.assertEqual(sx.rigctl_port(None), 4532)
        self.assertEqual(sx.rigctl_port("80"), 4532)
        self.assertEqual(sx.rigctl_port(7356), 7356)

    def test_tunes_queue_for_the_qt_thread(self):
        b = sx.RigBridge()
        b.update(98_800_000, "NFM", 12500, {"STRENGTH": -40})
        self.assertEqual(b.get_frequency(), 98_800_000)
        self.assertEqual(b.get_mode(), ("FM", 12500))
        self.assertEqual(b.get_level("STRENGTH"), -40)
        self.assertTrue(b.set_frequency(145_500_000))
        self.assertTrue(b.set_mode("CWR", 0))
        self.assertFalse(b.set_mode("RTTY", 0))
        self.assertEqual(b.take(), [("freq", 145_500_000), ("mode", "CW")])
        self.assertEqual(b.take(), [])

    def test_the_server_speaks_to_the_bridge(self):
        import socket
        from ops_agent import rigctld
        b = sx.RigBridge()
        b.update(100_000_000, "WFM")
        server = rigctld.RigctlServer(b, port=0)
        host, port = server.start()
        try:
            with socket.create_connection((host, port), timeout=2) as s:
                s.sendall(b"F 145500000\nf\n")
                got = b""
                while got.count(b"\n") < 2:
                    got += s.recv(256)
            self.assertIn(b"RPRT 0", got)
            self.assertIn(b"145500000", got)
            self.assertEqual(b.take(), [("freq", 145_500_000)])
        finally:
            server.stop()


class TrimAndListTests(unittest.TestCase):
    def test_parse_trim(self):
        self.assertEqual(sx.parse_trim("5 30"), (5.0, 30.0))
        self.assertEqual(sx.parse_trim("5-30"), (5.0, 30.0))
        self.assertEqual(sx.parse_trim("5"), (5.0, None))
        self.assertIsNone(sx.parse_trim("30 5"))
        self.assertIsNone(sx.parse_trim("soon"))

    def test_parse_trim_rejects_negative_and_non_finite(self):
        # A lone negative must not be silently flipped to positive (#19).
        self.assertIsNone(sx.parse_trim("-5"))
        self.assertIsNone(sx.parse_trim("-5 30"))
        self.assertIsNone(sx.parse_trim("5 -30"))
        self.assertIsNone(sx.parse_trim("inf"))
        self.assertIsNone(sx.parse_trim("nan 5"))
        # The 'to' and hyphen range separators still work.
        self.assertEqual(sx.parse_trim("5 to 30"), (5.0, 30.0))
        self.assertEqual(sx.parse_trim("5-30"), (5.0, 30.0))

    def test_label(self):
        e = {"kind": "iq", "frequency_hz": 7.1e6, "seconds": 61, "size": 2_000_000, "complete": False}
        self.assertEqual(sx.recording_label(e), "[I/Q] 7.1000 MHz 1:01 2.0 MB, unfinished")


@unittest.skipIf(numpy is None, "numpy not installed")
class EngineTests(unittest.TestCase):
    def engine(self):
        s = make_sdr()
        s.active = True
        s.freq_mhz = 98.0
        return s

    def test_iq_and_audio_recordings_start_stop_and_end_on_retune(self):
        s = self.engine()
        with tempfile.TemporaryDirectory() as d:
            iq = s.start_iq_recording(folder=d)
            wav = s.start_audio_recording(folder=d)
            self.assertTrue(os.path.exists(iq) and os.path.exists(wav))
            s.iq_recorder.write(b"\x80" * 4096)
            s.stop_recordings_on_retune(98.0)              # same frequency: carries on
            self.assertIsNotNone(s.iq_recorder)
            s.stop_recordings_on_retune(99.5)
            self.assertIsNone(s.iq_recorder)
            self.assertIsNone(s.audio_recorder)
            self.assertEqual(sorted(s.recording_stopped), sorted([iq, wav]))
            self.assertEqual(os.path.getsize(iq), 4096)
            self.assertIsNone(s.stop_iq_recording())

    def test_decoders_are_off_unless_their_mode_and_setting(self):
        s = self.engine()
        s.set_modulation("WFM")
        self.assertIsNone(s.rds_state())
        s.rds_enabled = True
        s._feed_rds(numpy.zeros(24000, dtype=numpy.float32), 240000.0)
        self.assertIsNotNone(s.rds_state())
        s.set_modulation("USB")                            # a mode change resets the decoders
        self.assertIsNone(s.rds_state())
        s._feed_morse(numpy.zeros(48000, dtype=numpy.float32))
        self.assertIn("wpm", s.morse_state())

    def test_the_demod_feeds_rds_only_when_enabled(self):
        s = self.engine()
        s.set_modulation("WFM")
        iq = (numpy.random.default_rng(1).standard_normal(240000) * 20).astype(numpy.complex64)
        s._demod_block(iq)
        self.assertIsNone(s._rds)
        s.rds_enabled = True
        s._demod_block(iq)
        self.assertIsNotNone(s._rds)


if __name__ == "__main__":
    unittest.main()
