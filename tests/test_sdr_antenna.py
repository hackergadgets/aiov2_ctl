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
        ruler = sp.ruler_ticks(sp.aid_frequency(e), (0, 0, 300, 6))
        self.assertEqual(ruler["off_end"], "Fully out: 1/4 wave is 10.0 m")
        self.assertEqual(ruler["ticks"], [])                                # 71.25 / 132.1 = 54 cm would fit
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
        self.assertEqual(sp.reading_text(m), ("--", True))
        self.assertEqual(sp.best_text(m), "")
        self.assertEqual(sp.trend_glyph(m.trend()), (None, "No steady signal here", "muted"))
        self.assertEqual(sp.AID_NO_SIGNAL_NOTE, "Tune to a steady station to measure")
        m = sp.AntennaMeter()
        m.push(0.0, None)
        self.assertEqual(m.history, [])

    def test_the_reading_and_best(self):
        m = fed([10] * 30 + [43] * 30)
        self.assertEqual(sp.reading_text(m), ("+43", False))
        self.assertEqual(sp.best_text(m), "best +43")

    def test_trend_glyphs(self):
        self.assertEqual(sp.trend_glyph("better"), ("up", "BETTER", "good"))
        self.assertEqual(sp.trend_glyph("worse"), ("down", "WORSE", "warn"))
        self.assertEqual(sp.trend_glyph("steady"), ("flat", "STEADY", "muted"))

    def test_the_words_claim_no_more_than_is_measured(self):
        words = " ".join([sp.AID_CAPTION, sp.AID_NO_SIGNAL_NOTE, *sp.AID_UNIT]).lower()
        for bad in ("swr", "resonan", "type", "typed"):
            self.assertNotIn(bad, words)
        self.assertEqual(sp.AID_CAPTION, "Lengths are calculated. The meter is measured.")


@unittest.skipIf(sp is None, "numpy not installed")
class GraphTests(unittest.TestCase):
    PLOT = (100, 50, 300, 60)

    def test_points_land_in_the_plot_with_the_newest_at_the_right_edge(self):
        m = fed([0, 25, 50, 80, -5] * 100)
        lines = sp.graph_points(m.history, m.now(), self.PLOT)
        self.assertEqual(len(lines), 1)
        for x, y in lines[0]:
            self.assertTrue(100 <= x <= 400 and 50 <= y <= 110, (x, y))
        self.assertAlmostEqual(lines[0][-1][0], 400)
        self.assertGreaterEqual(lines[0][0][0], 100)

    def test_the_scale_is_fixed_zero_to_fifty(self):
        lines = sp.graph_points([(9.0, 0.0), (9.5, 25.0), (10.0, 50.0)], 10.0, self.PLOT)
        self.assertEqual([y for _x, y in lines[0]], [110, 80, 50])
        self.assertEqual(sp.graph_y(20, self.PLOT), 86)

    def test_gaps_split_the_line_and_are_not_drawn_as_zero(self):
        history = [(t / 10, 20.0) for t in range(0, 50)] + [(t / 10, 20.0) for t in range(80, 120)]
        lines = sp.graph_points(history, 12.0, self.PLOT)
        self.assertEqual(len(lines), 2)
        for line in lines:
            for _x, y in line:
                self.assertAlmostEqual(y, sp.graph_y(20, self.PLOT))

    def test_readings_older_than_the_span_are_left_out(self):
        history = [(0.0, 20.0), (40.0, 20.0)]
        self.assertEqual(len(sp.graph_points(history, 40.0, self.PLOT)[0]), 1)
        self.assertEqual(sp.graph_points([], 0.0, self.PLOT), [])


@unittest.skipIf(sp is None, "numpy not installed")
class RulerTests(unittest.TestCase):
    BAR = (500, 40, 260, 6)

    def test_fm_has_a_highlighted_quarter_wave_tick(self):
        r = sp.ruler_ticks(101.7, self.BAR)
        self.assertIsNone(r["off_end"])
        self.assertEqual([t["name"] for t in r["ticks"]], ["quarter"])
        q = r["ticks"][0]
        self.assertTrue(q["hi"])
        self.assertEqual(q["label"], "1/4  70 cm")
        self.assertAlmostEqual(q["x"], 500 + 0.7006 / 1.3 * 260, places=0)

    def test_pmr_shows_all_three_in_order_inside_the_bar(self):
        r = sp.ruler_ticks(446.0, self.BAR)
        self.assertEqual([t["label"] for t in r["ticks"]], ["1/4  16 cm", "1/2 32 cm", "5/8 40 cm"])
        xs = [t["x"] for t in r["ticks"]]
        self.assertEqual(xs, sorted(xs))
        for x in xs:
            self.assertTrue(500 <= x <= 760)

    def test_cb_runs_off_the_end(self):
        r = sp.ruler_ticks(27.78125, self.BAR)
        self.assertEqual(r["ticks"], [])
        self.assertEqual(r["off_end"], "Fully out: 1/4 wave is 256 cm")

    def test_a_typed_length_is_marked_on_the_ruler(self):
        r = sp.ruler_ticks(101.7, self.BAR, 70)
        self.assertEqual(r["typed"]["label"], "yours 70 cm")
        self.assertAlmostEqual(r["typed"]["x"], 500 + 0.7 / 1.3 * 260)
        self.assertEqual(sp.ruler_ticks(101.7, self.BAR, 300)["typed"]["x"], 760)
        self.assertIsNone(sp.ruler_ticks(101.7, self.BAR)["typed"])

    def test_labels_never_overlap_and_the_quarter_wave_always_gets_one(self):
        r = sp.ruler_ticks(446.0, self.BAR)
        placed = sp.place_labels(r["ticks"], (490, 20, 280, 16))
        rects = [rect for _t, rect in placed if rect]
        self.assertTrue(dict((t["name"], rect) for t, rect in placed)["quarter"])
        for i, a in enumerate(rects):
            self.assertTrue(490 <= a[0] and a[0] + a[2] <= 770)
            for b in rects[i + 1:]:
                self.assertFalse(overlap(a, b))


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

    def test_zones_fill_the_strip_without_overlapping_and_everything_stays_inside(self):
        for w, h in self.views():
            lay = sp.antenna_strip_layout(w, h)
            strip = lay["strip"]
            self.assertTrue(inside(strip, (0, 0, w, h)), (w, h))
            zones = [lay[z] for z in ("zone_a", "zone_b", "zone_c") if lay[z]]
            self.assertEqual(sum(z[2] for z in zones), w)
            for i, a in enumerate(zones):
                self.assertTrue(inside(a, strip))
                for b in zones[i + 1:]:
                    self.assertFalse(overlap(a, b), (w, h))
            for name, zone in (("number", "zone_a"), ("unit", "zone_a"), ("trend", "zone_a"), ("best", "zone_a"),
                               ("graph", "zone_b"), ("x_labels", "zone_b"), ("y_labels", "zone_b"),
                               ("title", "zone_c"), ("labels_row", "zone_c"), ("bar", "zone_c"),
                               ("under_bar", "zone_c"), ("caption", "zone_c")):
                if lay[zone]:
                    self.assertTrue(inside(lay[name], lay[zone]), (w, h, name))
            rects = [lay[n] for n in ("number", "trend", "best")]
            rects += [lay[n] for n in ("title", "labels_row", "under_bar", "caption") if lay["zone_c"]]
            for i, a in enumerate(rects):
                for b in rects[i + 1:]:
                    self.assertFalse(overlap(a, b), (w, h, a, b))
            if lay["bar"]:
                for n in ("labels_row", "under_bar", "caption", "title"):
                    self.assertFalse(overlap(lay["bar"], lay[n]), n)

    def test_on_the_kiosk_screen_all_three_zones_show_over_the_bottom_of_the_waterfall(self):
        w, h = sp.layout(1280, 720)["view"][2:]
        lay = sp.antenna_strip_layout(w, h)
        view = sp.view_layout(w, h, 12, 80)
        wf = view["waterfall"]
        self.assertTrue(lay["zone_c"] and lay["zone_b"])
        self.assertTrue(inside(lay["strip"], wf))
        self.assertGreaterEqual(lay["strip"][3], 92)
        self.assertLess(lay["strip"][3], wf[3])            # the waterfall still runs above it
        self.assertEqual(lay["strip"][2], w)
        self.assertAlmostEqual(lay["zone_a"][2] / w, 0.24, places=2)
        self.assertAlmostEqual(lay["zone_b"][2] / w, 0.44, places=2)
        self.assertGreaterEqual(lay["caption"][2], len(sp.AID_CAPTION) * 8)
        self.assertGreaterEqual(lay["labels_row"][2], len("Fully out: 1/4 wave is 256 cm") * 8)
        self.assertGreaterEqual(lay["unit"][2], len("dB over noise") * 8 + 4 * lay["big"] // 2)

    def test_at_the_smallest_size_the_ruler_goes_first(self):
        w, h = sp.layout(480, 300)["view"][2:]
        lay = sp.antenna_strip_layout(w, h)
        self.assertIsNone(lay["zone_c"])
        self.assertIsNone(lay["bar"])
        self.assertTrue(lay["zone_b"])
        lay = sp.antenna_strip_layout(300, 200)
        self.assertIsNone(lay["zone_b"])
        self.assertEqual(lay["zone_a"][2], 300)

    def test_the_aid_is_painted_in_theme_colours_that_read_on_both_themes(self):
        from ops_gui import style
        for contrast in (False, True):
            style.set_contrast(contrast)
            try:
                for mode in ("dark", "light"):
                    col = sp.colours(mode)
                    self.assertGreaterEqual(sp.contrast(col["text"], col["strip"]), 7.0, mode)
                    for name in ("good", "warn", "accent", "trace"):
                        self.assertGreaterEqual(sp.contrast(col[name], col["strip"]), 3.0, (mode, name, contrast))
            finally:
                style.set_contrast(False)
        body = inspect.getsource(sp.build_panel)
        aid = body.split("def paint_aid")[1].split("\n        def ")[0]
        for helper in ("antenna_strip_layout(", "graph_points(", "ruler_ticks(", "trend_glyph(", "place_labels("):
            self.assertIn(helper, aid)
        import re
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,6}\b", aid), [])
        for gone in ("antenna_lines", "strip_bars", "antenna_layout", "antenna_chars", "wrap"):
            self.assertFalse(hasattr(sp, gone), gone)              # the old text box is gone, not kept beside

    def test_the_aid_is_receive_only_and_never_touches_bias(self):
        body = inspect.getsource(sp.build_panel)
        for part in ("def toggle_ant", "def feed_aid", "def paint_aid"):
            text = body.split(part)[1].split("\n        def ")[0]
            self.assertNotIn("bias", text.lower(), part)
            self.assertNotIn("request_tune", text, part)


if __name__ == "__main__":
    unittest.main()

