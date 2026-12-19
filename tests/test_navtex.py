"""Tests for the NAVTEX decoder, using synthetic SITOR-B audio built here (the module only receives)."""
import io
import os
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import navtex as nx  # noqa: E402

CODE_OF = {ch: code for code, ch in nx.LETTERS.items()}
FIG_CODE = {ch: code for code, ch in nx.FIGURES.items() if ch != "'"}


def encode(text):
    """Text to CCIR 476 codes with LTRS / FIGS shifts."""
    codes, figs = [nx.LTRS], False
    for ch in text:
        if ch == " ":
            codes.append(nx.SPACE)
        elif ch == "\n":
            codes += [nx.CR, nx.LF]
        elif ch in CODE_OF:
            if figs:
                codes.append(nx.LTRS)
                figs = False
            codes.append(CODE_OF[ch])
        else:
            if not figs:
                codes.append(nx.FIGS)
                figs = True
            codes.append(FIG_CODE[ch])
    return codes


def fec_slots(codes, phasing=16):
    """Interleave DX and RX copies: DX character k in slot 2k, its repeat in slot 2k + 5."""
    dx = [nx.ALPHA] * phasing + codes + [nx.ALPHA] * 4
    slots = []
    for m in range(len(dx)):
        slots.append(dx[m])
        slots.append(nx.REP if m - 2 < phasing else dx[m - 2])
    return slots


def bits_of(slots):
    return [(c >> i) & 1 for c in slots for i in range(7)]


def fsk(bits, rate=12000, centre=1000.0, shift=170.0, baud=100.0, noise=0.0, invert=False, lead=0.3,
        seed=1, clock_ppm=0.0):
    sps = rate / baud * (1 + clock_ppm * 1e-6)
    n = int(len(bits) * sps)
    idx = np.minimum((np.arange(n) / sps).astype(int), len(bits) - 1)
    b = np.asarray(bits)[idx] ^ int(invert)
    f = np.where(b == 1, centre - shift / 2, centre + shift / 2)
    sig = np.sin(np.cumsum(2 * np.pi * f / rate))
    sig = np.concatenate((np.zeros(int(lead * rate)), sig, np.zeros(int(0.2 * rate))))
    rng = np.random.default_rng(seed)
    return 0.5 * sig + noise * rng.standard_normal(len(sig))


MESSAGE = "ZCZC GE12\nNITON WEATHER 0800 UTC 18 DEC.\nWIGHT: SW 5 TO 7.\nNNNN\n"


def decode(audio, chunk=1000):
    dec = nx.NavtexDecoder(clock=lambda: 100.0)
    out = []
    for i in range(0, len(audio), chunk):
        out += dec.feed(audio[i:i + chunk])
    return dec, out


class CodeTests(unittest.TestCase):
    def test_every_valid_code_has_four_ones(self):
        self.assertEqual(len(nx.VALID), 35)
        for code in nx.VALID:
            self.assertEqual(bin(code).count("1"), 4, hex(code))

    def test_three_ones_is_rejected(self):
        self.assertFalse(nx.is_valid(0x07))


class FecTests(unittest.TestCase):
    def test_bits_round_trip(self):
        fec = nx.FecDecoder()
        text = fec.feed_bits([0, 1, 1] + bits_of(fec_slots(encode("HELLO 123 WORLD"))))
        self.assertIn("HELLO 123 WORLD", text)

    def test_rx_copy_repairs_broken_dx(self):
        slots = fec_slots(encode("GALE WARNING"))
        start = 16 * 2 + 2                          # first letter slots after phasing and LTRS
        for k in range(start, start + 12, 4):      # break several DX slots
            slots[k] = 0x07
        self.assertIn("GALE WARNING", nx.FecDecoder().feed_bits(bits_of(slots)))

    def test_both_copies_broken_gives_error_char(self):
        slots = fec_slots(encode("ABCDEF"))
        k = 16 * 2 + 2 + 2 * 2                      # DX slot of C
        slots[k] = slots[k + 5] = 0x07
        self.assertIn("AB*DEF", nx.FecDecoder().feed_bits(bits_of(slots)))

    def test_noise_does_not_sync(self):
        rng = np.random.default_rng(3)
        fec = nx.FecDecoder()
        self.assertEqual(fec.feed_bits(rng.integers(0, 2, 5000)), "")


class AudioTests(unittest.TestCase):
    def test_clean_message(self):
        dec, msgs = decode(fsk(bits_of(fec_slots(encode(MESSAGE)))))
        self.assertEqual(len(msgs), 1)
        m = msgs[0]
        self.assertEqual((m.station, m.subject, m.serial), ("G", "E", "12"))
        self.assertEqual(m.station_name, "Cullercoats")
        self.assertEqual(m.subject_name, "Weather forecast")
        self.assertTrue(m.complete)
        self.assertIn("WIGHT: SW 5 TO 7.", m.text)
        self.assertEqual(m.errors, 0)

    def test_noisy_inverted_and_clock_offset(self):
        audio = fsk(bits_of(fec_slots(encode(MESSAGE))), noise=0.5, invert=True, clock_ppm=300)
        _, msgs = decode(audio, chunk=777)
        self.assertEqual(len(msgs), 1)
        self.assertIn("WIGHT", msgs[0].text)

    def test_other_rate(self):
        dec = nx.NavtexDecoder(rate=8000)
        msgs = dec.feed(fsk(bits_of(fec_slots(encode(MESSAGE))), rate=8000))
        self.assertEqual(len(msgs), 1)


class FramingTests(unittest.TestCase):
    def test_new_header_closes_incomplete(self):
        fr = nx.MessageFramer(490.0, clock=lambda: 1.0)
        out = fr.feed("ZCZC IA01\nFIRST\nZCZC CB00\nSECOND\nNNNN")
        self.assertEqual([(m.ident, m.complete) for m in out], [("IA01", False), ("CB00", True)])
        self.assertEqual(out[0].text, "FIRST")
        self.assertEqual(out[0].station_name, "Niton")
        self.assertEqual(out[1].station_name, "Portpatrick")

    def test_log_keeps_best_repeat_and_groups(self):
        log = nx.NavtexLog()
        a = nx.NavtexMessage("E", "A", "05", text="W*RNING", complete=True, received=1)
        b = nx.NavtexMessage("E", "A", "05", text="WARNING", complete=True, received=2)
        log.add(a)
        self.assertTrue(log.add(b))
        self.assertFalse(log.add(a))
        log.add(nx.NavtexMessage("E", "A", "00", received=3))
        log.add(nx.NavtexMessage("E", "A", "00", received=4))
        self.assertEqual(len(log.messages), 3)
        self.assertEqual(list(log.grouped()), ["Niton"])
        self.assertEqual(len(log.grouped()["Niton"]["Navigational warning"]), 3)

    def test_unknown_letters(self):
        self.assertEqual(nx.station_name("Z", 518), "Station Z")
        self.assertEqual(nx.subject_name("Q"), "Subject Q")


class TuningTests(unittest.TestCase):
    def test_needs_upconverter(self):
        hz, note = nx.tuning_for(518, 0.0)
        self.assertIsNone(hz)
        self.assertIn("Ham It Up", note)

    def test_ham_it_up(self):
        self.assertEqual(nx.tuning_for(518, 125.0)[0], 125517000)
        self.assertEqual(nx.tuning_for(490, 125.0)[0], 125489000)

    def test_command(self):
        self.assertEqual(nx.rtl_fm_command(125517000, ppm=2, gain_db=40),
                         ["rtl_fm", "-M", "usb", "-f", "125517000", "-s", "12000", "-p", "2", "-g", "40", "-"])


class RunnerTests(unittest.TestCase):
    def _run(self, ps_out=""):
        return mock.Mock(return_value=mock.Mock(stdout=ps_out))

    def setUp(self):
        import tempfile
        self._lockdir = tempfile.mkdtemp()
        self._lockpath = os.path.join(self._lockdir, "lora.lock")

    def test_decodes_from_mocked_rtl_fm(self):
        audio = (fsk(bits_of(fec_slots(encode(MESSAGE)))) * 20000).astype("<i2").tobytes()
        proc = mock.Mock()
        proc.stdout = io.BytesIO(audio)
        proc.poll.return_value = 0
        popen = mock.Mock(return_value=proc)
        log = nx.NavtexLog()
        runner = nx.NavtexRunner(log, popen=popen, run=self._run())
        with mock.patch("ops_agent.sensors433._lock_path", return_value=self._lockpath), \
                mock.patch("ops_agent.sdr.load_ppm", return_value=0):
            ok, status = runner.start(518, upconverter_mhz=125.0)
            self.assertTrue(ok, status)
            self.assertIsNotNone(runner.lock_fd)
            runner.thread.join(10)
            self.assertIsNone(runner.lock_fd)   # the reader frees the dongle when rtl_fm exits
        self.assertEqual(popen.call_args[0][0][4], "125517000")
        self.assertEqual([m.ident for m in log.messages], ["GE12"])
        runner.stop()

    def test_spawn_oserror_releases_lock(self):
        popen = mock.Mock(side_effect=PermissionError("denied"))
        runner = nx.NavtexRunner(nx.NavtexLog(), popen=popen, run=self._run())
        with mock.patch("ops_agent.sensors433._lock_path", return_value=self._lockpath), \
                mock.patch("ops_agent.sdr.load_ppm", return_value=0):
            ok, status = runner.start(518, upconverter_mhz=125.0)
        self.assertFalse(ok)
        self.assertIn("Could not start rtl_fm", status)
        self.assertIsNone(runner.lock_fd)       # a spawn error other than FileNotFound frees the dongle

    def test_busy_and_no_upconverter(self):
        runner = nx.NavtexRunner(nx.NavtexLog(), popen=mock.Mock(), run=self._run("readsb\n"))
        self.assertFalse(runner.start(518, upconverter_mhz=0)[0])
        ok, status = runner.start(518, upconverter_mhz=125.0)
        self.assertFalse(ok)
        self.assertIn("readsb", status)


if __name__ == "__main__":
    unittest.main()
