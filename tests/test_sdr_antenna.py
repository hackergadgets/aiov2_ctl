"""The SDR tab's antenna aid: calculated lengths, the measured signal over noise meter, and where it is drawn. No Qt."""
import inspect
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import numpy  # noqa: F401
    from ops_gui import sdr_panel as sp
except ImportError:                         # the panel's helpers need numpy, as the engine does
    sp = None

SIZES = ((1280, 720), (1250, 590), (900, 480), (880, 360), (480, 300))


def overlap(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def inside(inner, outer):
    return (inner[0] >= outer[0] and inner[1] >= outer[1] and inner[0] + inner[2] <= outer[0] + outer[2]
            and inner[1] + inner[3] <= outer[1] + outer[3])


def fed(readings, start=0.0, step=0.1):
    """A meter fed (seconds from start, dB) readings ten times a second."""
    m = sp.AntennaMeter()
    t = start
    for v in readings:
        t += step
        m.push(t, v)
    return m


@unittest.skipIf(sp is None, "numpy not installed")
class LengthTests(unittest.TestCase):
    def test_known_quarter_waves(self):
        self.assertEqual(sp.length_text(sp.antenna_lengths(101.7)["quarter"]), "70 cm")
        self.assertEqual(sp.length_text(sp.antenna_lengths(446.0)["quarter"]), "16 cm")
        cb = sp.antenna_lengths(27.78125)["quarter"]
        self.assertAlmostEqual(cb, 2.56, places=2)
        self.assertEqual(sp.length_text(cb), "256 cm")
        self.assertTrue(sp.too_long_for_hand(27.78125))
        self.assertFalse(sp.too_long_for_hand(101.7))

    def test_five_eighths_and_half(self):
        lengths = sp.antenna_lengths(100.0)
        self.assertAlmostEqual(lengths["five_eighths"], 1.781)
        self.assertAlmostEqual(lengths["half"], 1.425)

    def test_rounding(self):
        self.assertEqual(sp.length_text(0.065), "6.5 cm")
        self.assertEqual(sp.length_text(9.99), "999 cm")
        self.assertEqual(sp.length_text(10.04), "10.0 m")
        self.assertIsNone(sp.antenna_lengths(0))
        self.assertIsNone(sp.antenna_lengths(None))

    def test_the_hand_antenna_limit_is_a_named_constant(self):
        self.assertEqual(sp.HAND_ANTENNA_M, 1.3)
        self.assertFalse(sp.too_long_for_hand(sp.QUARTER_WAVE_K / 1.3))
        self.assertTrue(sp.too_long_for_hand(sp.QUARTER_WAVE_K / 1.31))

    def test_with_an_upconverter_the_lengths_use_the_real_frequency_not_the_offset_one(self):
        try:
            from .sdr_helpers import make_sdr
        except ImportError:
            from sdr_helpers import make_sdr
        from unittest import mock
        e = make_sdr()
        with mock.patch("ops_agent.sdr.save_upconverter_mhz"):
            e.set_upconverter(125.0)
        e.request_tune(7.1)
        self.assertAlmostEqual(e.hw_mhz(sp.aid_frequency(e)), 132.1)      # the dongle hears the offset one
        self.assertAlmostEqual(sp.aid_frequency(e), 7.1)                   # the antenna hears the real one
        lines = sp.antenna_lines(sp.aid_frequency(e), sp.AntennaMeter(), 70)
        self.assertIn("CALCULATED 1/4 wave 10.0 m", lines)
        self.assertNotIn("54 cm", " ".join(lines))                          # 71.25 / 132.1
        e.pending_freq = None
        e.freq_mhz = 7.1
        self.assertAlmostEqual(sp.aid_frequency(e), 7.1)


@unittest.skipIf(sp is None, "numpy not installed")
class MeterTests(unittest.TestCase):
    def test_a_steady_level_is_steady_with_a_wobble_of_a_dB_or_two(self):
        wobble = [20 + (1.5 if i % 3 == 0 else -1.0) for i in range(100)]
        m = fed(wobble)
        self.assertTrue(m.has_signal())
        self.assertEqual(m.trend(), "steady")

    def test_a_real_rise_is_better_and_a_fall_is_worse(self):
        m = fed([15] * 40 + [22] * 15)
        self.assertEqual(m.trend(), "better")
        m = fed([22] * 40 + [15] * 15)
        self.assertEqual(m.trend(), "worse")

    def test_hysteresis_keeps_the_word_until_the_level_really_settles(self):
        m = fed([15] * 40 + [22] * 15)
        self.assertEqual(m.trend(), "better")
        for i in range(5):                          # a small drift, between EXIT_DB and ENTER_DB
            m.push(m.now() + 0.1, 20.5)
        self.assertEqual(m.trend(), "better")
        for i in range(40):                         # now it has stopped moving
            m.push(m.now() + 0.1, 22.0)
        self.assertEqual(m.trend(), "steady")

    def test_history_keeps_only_the_last_thirty_seconds(self):
        m = fed([20] * 600)                         # a minute
        self.assertLessEqual(m.history[-1][0] - m.history[0][0], sp.AntennaMeter.WINDOW)
        self.assertGreater(len(m.history), 250)

    def test_best_is_the_best_steadied_level_so_far(self):
        m = fed([10] * 30 + [25] * 30 + [12] * 30)
        self.assertAlmostEqual(m.best, 25.0)
        self.assertLess(m.level(), 13.0)

    def test_a_retune_by_more_than_a_channel_starts_again(self):
        m = sp.AntennaMeter()
        self.assertTrue(m.follow(101.7, 200))
        for i in range(30):
            m.push(i * 0.1, 20)
        self.assertFalse(m.follow(101.75, 200))     # inside the channel
        self.assertTrue(m.history)
        self.assertTrue(m.follow(102.0, 200))
        self.assertEqual(m.history, [])
        self.assertIsNone(m.best)

    def test_no_signal_is_said_plainly_and_no_reading_is_made_up(self):
        m = fed([2.0, 3.5, 1.0] * 20)
        self.assertFalse(m.has_signal())
        self.assertIsNone(m.trend())
        self.assertIsNone(m.best)
        lines = sp.antenna_lines(101.7, m, 70)
        self.assertEqual(lines[0], "MEASURED: no steady signal at 101.700 MHz")
        self.assertIn("steady station", " ".join(lines))
        self.assertNotIn("dB over noise", " ".join(lines))
        m = sp.AntennaMeter()
        m.push(0.0, None)
        self.assertEqual(m.history, [])

    def test_the_wording_says_what_is_measured_and_what_is_calculated(self):
        m = fed([20] * 50)
        lines = sp.antenna_lines(101.7, m, 70)
        self.assertEqual(lines[0], "MEASURED +20 dB over noise, best +20, steady")
        text = " ".join(lines)
        self.assertIn("Signal over noise at 101.700 MHz. Slide the antenna and watch it.", text)
        self.assertIn("CALCULATED 1/4 wave 70 cm", lines)
        self.assertNotIn("SWR", text)
        self.assertNotIn("resonan", text.lower())

    def test_a_long_band_says_the_antenna_is_short(self):
        text = " ".join(sp.antenna_lines(27.185, fed([20] * 50), 70))
        self.assertIn("fully out is best", text)
        self.assertNotIn("fully out", " ".join(sp.antenna_lines(145.5, fed([20] * 50), 70)))

    def test_every_line_fits(self):
        for chars in (10, 30, 70):
            for line in sp.antenna_lines(27.185, fed([1] * 50), chars, 70):
                self.assertLessEqual(len(line), chars)

    def test_the_strip_draws_inside_its_rectangle(self):
        m = fed([10] * 100 + [50] * 100)
        rect = (10, 20, 300, 24)
        bars, best_y = sp.strip_bars(m.history, m.now(), rect, m.best)
        self.assertTrue(bars)
        for bar in bars:
            self.assertTrue(inside(bar, (10, 20, 300.01, 24)), bar)
        self.assertEqual(best_y, 20)                # 50 dB is past the top of the scale
        self.assertEqual(sp.strip_bars([], 0.0, rect), ([], None))


@unittest.skipIf(sp is None, "numpy not installed")
class EntryAndMarkTests(unittest.TestCase):
    def test_antenna_commands(self):
        self.assertEqual(sp.parse_antenna_command("ant 70"), ("set", 70.0))
        self.assertEqual(sp.parse_antenna_command("ANT 70 cm"), ("set", 70.0))
        self.assertEqual(sp.parse_antenna_command("ant 70cm"), ("set", 70.0))
        self.assertEqual(sp.parse_antenna_command("ant off"), ("off", None))
        self.assertEqual(sp.parse_antenna_command("ant 0"), ("bad", None))
        self.assertEqual(sp.parse_antenna_command("ant banana"), ("bad", None))
        for text in ("70cm", "98.8", "cb 19", "", None):
            self.assertIsNone(sp.parse_antenna_command(text), text)

    def test_resonances_of_a_typed_length(self):
        self.assertEqual([f for _m, f in sp.resonances(70, 100.0, 103.0)], ["1/4"])
        self.assertAlmostEqual(sp.resonances(70, 100.0, 103.0)[0][0], 101.786, places=3)
        marks = sp.resonances(70, 50.0, 600.0)
        self.assertEqual([f for _m, f in marks], ["1/4", "3/4", "5/4"])
        self.assertEqual(sp.resonances(70, 200.0, 250.0), [])
        self.assertEqual(sp.resonance_label("1/4", 70.0), "1/4 wave for 70 cm")


@unittest.skipIf(sp is None, "numpy not installed")
class AidLayoutTests(unittest.TestCase):
    def views(self):
        return [sp.layout(w, h)["view"][2:] for w, h in SIZES]

    def test_the_ant_key_fits_beside_the_others(self):
        for w, h in SIZES:
            lay = sp.layout(w, h)
            self.assertIn(lay["ant"], sp.all_rects(lay))
            if w >= 880:                            # as SCAN beside it: the 480 px minimum squeezes every key
                self.assertLessEqual(len("ANT") * 8, lay["ant"][2] - 16)
                self.assertGreaterEqual(lay["upconv"][2], len("Ham It Up") * 8)
            for x, y, rw, rh in sp.all_rects(lay):
                self.assertLessEqual(x + rw, w)
                self.assertLessEqual(y + rh, h)

    def test_the_panel_fits_and_nothing_in_it_overlaps(self):
        for w, h in self.views():
            for n in (1, 4, 8, 12):
                lay = sp.antenna_layout(w, h, n)
                panel = lay["panel"]
                self.assertTrue(inside(panel, (0, 0, w, h)), (w, h, n))
                parts = lay["lines"] + [lay["strip"]]
                self.assertEqual(len(lay["lines"]), lay["shown"])
                for i, a in enumerate(parts):
                    self.assertTrue(inside(a, panel), (w, h, n, a))
                    for b in parts[i + 1:]:
                        self.assertFalse(overlap(a, b), (w, h, n, a, b))
                self.assertLessEqual(lay["chars"] * 8, lay["lines"][0][2])

    def test_on_the_kiosk_screen_it_sits_over_the_waterfall_clear_of_the_readout_and_meter(self):
        w, h = sp.layout(1280, 720)["view"][2:]
        lines = sp.antenna_lines(27.185, fed([20] * 50), sp.antenna_chars(w), 70)
        lay = sp.antenna_layout(w, h, len(lines))
        self.assertEqual(lay["shown"], len(lines))          # every line shows
        view = sp.view_layout(w, h, 12, 80)
        self.assertTrue(inside(lay["panel"], view["waterfall"]))
        for name in ("strip", "meter"):
            self.assertFalse(overlap(lay["panel"], view[name]), name)

    def test_at_the_smallest_size_the_reading_still_shows(self):
        w, h = sp.layout(480, 300)["view"][2:]
        lay = sp.antenna_layout(w, h, 8)
        self.assertGreaterEqual(lay["shown"], 1)
        self.assertGreater(lay["strip"][3], 0)

    def test_the_aid_is_painted_in_theme_colours_that_read_on_both_themes(self):
        for mode in ("dark", "light"):
            col = sp.colours(mode)
            self.assertGreaterEqual(sp.contrast(col["text"], col["strip"]), 7.0, mode)
            self.assertGreater(sp.contrast(col["meter_on"], col["meter_off"]), 2.0, mode)
        body = inspect.getsource(sp.build_panel)
        aid = body.split("def paint_aid")[1].split("\n        def ")[0]
        self.assertIn("antenna_lines(", aid)
        self.assertIn("antenna_layout(", aid)
        self.assertNotIn("#", aid)

    def test_the_aid_is_receive_only_and_never_touches_bias(self):
        body = inspect.getsource(sp.build_panel)
        for part in ("def toggle_ant", "def feed_aid", "def paint_aid"):
            text = body.split(part)[1].split("\n        def ")[0]
            self.assertNotIn("bias", text.lower(), part)
            self.assertNotIn("request_tune", text, part)


if __name__ == "__main__":
    unittest.main()

