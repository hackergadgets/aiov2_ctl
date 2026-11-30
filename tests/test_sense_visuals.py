"""
How Wi-Fi Sense draws what it measures: the colour ramp, the variation trace, the waterfall rows, the level bar
and the sliding between readings. All of it is worked out in plain functions, so nothing here needs a screen or a
radio. The thread through every test: a mark on the page is a reading that arrived, and nothing else.
"""
import inspect
import unittest

import numpy as np

from ops_gui import screensaver, sense as s, sense_dsp as d, style

RNG = np.random.default_rng(23)
RECT = (26, 6, 300, 100)
ODD_TOKENS = [
    {"card": "#1f2329", "accent": "#ffe066", "accent2": "#2b5f8a"},       # the lighter feature colour first
    {"card": "#1f2329", "accent": "#3fe0d0", "accent2": "#3fe0d0"},       # the same colour twice
    {"card": "#ffffff", "accent": "#0b7f76", "accent2": "#b8400f"},
    {"card": "#000000", "accent": "#62e06b", "accent2": "#ff3b3b"},
]


def lights(colours):
    return [s.lightness(c) for c in colours]


def inside(rect, pts):
    x0, y0, w, h = rect
    return all(x0 <= x <= x0 + w - 1 and y0 <= y <= y0 + h - 1 for x, y in pts)


def feed(engine, seconds, links, t0=0.0, rate=10.0):
    """Feed {name: function(time) -> dBm or None} at `rate` a second, stepping once a second."""
    for sec in range(int(seconds)):
        for i in range(int(rate)):
            t = t0 + sec + i / rate
            for name, fn in links.items():
                engine.add(name, t, fn(t), native=rate)
        engine.step(t0 + sec + 0.95)
    return t0 + seconds


def noisy(base, sigma=0.4):
    return lambda t: base + RNG.normal(0, sigma)


class RampTests(unittest.TestCase):
    def test_the_fixed_rainbow_is_gone(self):
        self.assertFalse(hasattr(s, "HEAT_STOPS"))
        self.assertNotIn("#2b5f8a", inspect.getsource(s))                # the old blue stop

    def test_lightness_only_goes_one_way_in_all_three_themes(self):
        dark, light = lights(s.heat_ramp("dark", False)), lights(s.heat_ramp("light", False))
        self.assertEqual(dark, sorted(dark))
        self.assertEqual(light, sorted(light, reverse=True))
        self.assertGreater(dark[-1] - dark[0], 0.4)
        self.assertGreater(light[0] - light[-1], 0.4)
        for mode in ("dark", "light"):
            contrast = lights(s.heat_ramp(mode, True))
            self.assertEqual(len(contrast), 4)
            self.assertEqual(contrast, sorted(contrast, reverse=mode == "light"))
            self.assertEqual(len(set(s.heat_ramp(mode, True))), 4)

    def test_it_starts_at_the_card_and_ends_pale_on_dark_and_deep_on_light(self):
        for mode in ("dark", "light"):
            self.assertEqual(s.heat_ramp(mode, False)[0], style.TOKENS[mode]["card"])
        self.assertGreater(s.lightness(s.heat_ramp("dark", False)[-1]), 0.5)
        self.assertLess(s.lightness(s.heat_ramp("light", False)[-1]), 0.1)
        self.assertEqual(s.heat_ramp("dark", True)[-1], "#ffffff")
        self.assertEqual(s.heat_ramp("light", True)[-1], "#000000")

    def test_it_is_the_screensavers_ramp_cut_where_that_one_turns_back(self):
        tok = style.TOKENS["dark"]
        near, far = sorted((tok["accent"], tok["accent2"]), key=s.lightness)
        theirs = screensaver.ramp(tok["card"], near, far, 48)
        ours = s.heat_ramp("dark", False)
        self.assertEqual(ours[:10], theirs[:10])
        self.assertIn(near, ours)
        self.assertIn(far, ours)
        self.assertIn("screensaver.ramp(", inspect.getsource(s.heat_ramp))

    def test_it_follows_the_theme_and_never_goes_out_of_order_whatever_the_feature_colour(self):
        for tok in ODD_TOKENS:
            for mode in ("dark", "light"):
                for contrast in (False, True):
                    ramp = s.heat_ramp(mode, contrast, tokens=tok)
                    ls = lights(ramp)
                    self.assertEqual(ls, sorted(ls, reverse=mode == "light"), (tok, mode, contrast))
        self.assertNotEqual(s.heat_ramp("dark", False, tokens=ODD_TOKENS[0]), s.heat_ramp("dark", False))

    def test_high_contrast_is_picked_up_from_the_setting(self):
        self.assertFalse(style.HIGH_CONTRAST)
        try:
            style.set_contrast(True)
            self.assertEqual(len(s.heat_ramp("dark")), 4)
            self.assertEqual(s.heat_ramp("dark")[0], "#000000")
        finally:
            style.set_contrast(False)
        self.assertGreater(len(s.heat_ramp("dark")), 16)

    def test_a_stronger_mark_means_exactly_more_variation(self):
        for mode in ("dark", "light"):
            for contrast in (False, True):
                ramp = s.heat_ramp(mode, contrast)
                at = [ramp.index(s.heat_at(ramp, db / 4.0)) for db in range(-20, 140)]
                self.assertEqual(at, sorted(at), (mode, contrast))
                self.assertEqual(at[0], 0)
                self.assertEqual(at[-1], len(ramp) - 1)
        self.assertEqual(s.heat(-5), style.TOKENS["dark"]["card"])
        self.assertEqual(s.heat(None), s.heat(0))
        self.assertEqual(s.heat(99, "light"), s.heat_ramp("light")[-1])

    def test_high_contrast_steps_sit_on_the_lines_that_mean_something(self):
        ramp = s.heat_ramp("dark", True)
        self.assertEqual(s.heat_at(ramp, d.QUIET_DB - 0.1), ramp[0])
        self.assertEqual(s.heat_at(ramp, d.QUIET_DB), ramp[1])
        self.assertEqual(s.heat_at(ramp, d.MOTION_ON_DB), ramp[2])
        self.assertEqual(s.heat_at(ramp, 12.0), ramp[3])

    def test_the_caption_says_which_way_the_ramp_runs(self):
        self.assertIn("brighter = more variation", s.ramp_caption("dark"))
        self.assertIn("darker = more variation", s.ramp_caption("light"))
        for mode in ("dark", "light"):
            self.assertIn("hatched = too few readings", s.ramp_caption(mode))
            self.assertIn("none heard", s.ramp_caption(mode))


class TraceGeometryTests(unittest.TestCase):
    def samples(self, n=30, t0=100.0):
        return [(t0 + i, float(i % 7), True) for i in range(n)]

    def test_points_land_in_the_plot_and_the_newest_is_on_the_far_edge(self):
        smp = self.samples()
        pieces = s.trace_segments(smp, RECT, smp[-1][0], 60, 0.0, 24.0)
        self.assertEqual(len(pieces), 1)
        sure, pts = pieces[0]
        self.assertTrue(sure)
        self.assertEqual(len(pts), 30)
        self.assertTrue(inside(RECT, pts))
        self.assertEqual(pts[-1][0], RECT[0] + RECT[2] - 1)
        xs = [x for x, _y in pts]
        self.assertEqual(xs, sorted(xs))

    def test_values_off_the_fixed_axis_are_pinned_to_its_ends(self):
        smp = [(0.0, -9.0, True), (1.0, 500.0, True)]
        (_sure, pts), = s.trace_segments(smp, RECT, 1.0, 60, 0.0, 24.0)
        self.assertEqual(pts[0][1], RECT[1] + RECT[3] - 1)
        self.assertEqual(pts[1][1], RECT[1])
        self.assertEqual(s.db_y(0, RECT), RECT[1] + RECT[3] - 1)
        self.assertEqual(s.db_y(s.ENVELOPE_TOP_DB, RECT), RECT[1])
        self.assertEqual(s.db_y(99, RECT), RECT[1])
        self.assertEqual(s.db_y(None, RECT), s.db_y(-3, RECT))
        self.assertEqual(s.ENVELOPE_TOP_DB, 24.0)

    def test_a_missing_reading_splits_the_line(self):
        smp = [(0.0, 1.0, True), (1.0, 2.0, True), (2.0, None, True), (3.0, 3.0, True), (4.0, 4.0, True)]
        pieces = s.trace_segments(smp, RECT, 4.0, 60, 0.0, 24.0)
        self.assertEqual([len(p) for _s, p in pieces], [2, 2])
        self.assertNotEqual(pieces[0][1][-1], pieces[1][1][0])

    def test_readings_too_far_apart_are_not_joined(self):
        smp = [(0.0, 1.0, True), (1.0, 2.0, True), (9.0, 3.0, True), (10.0, 4.0, True)]
        self.assertEqual([len(p) for _s, p in s.trace_segments(smp, RECT, 10.0, 60, 0.0, 24.0)], [2, 2])

    def test_a_lone_reading_is_a_dot_not_a_line(self):
        smp = [(0.0, 1.0, True), (1.0, None, True), (2.0, 5.0, True), (3.0, None, True)]
        self.assertEqual([len(p) for _s, p in s.trace_segments(smp, RECT, 3.0, 60, 0.0, 24.0)], [1, 1])

    def test_unsure_stretches_are_their_own_dashed_pieces_and_own_the_joins(self):
        smp = [(0.0, 1.0, True), (1.0, 2.0, True), (2.0, 3.0, False), (3.0, 4.0, False), (4.0, 5.0, True),
               (5.0, 6.0, True)]
        pieces = s.trace_segments(smp, RECT, 5.0, 60, 0.0, 24.0)
        self.assertEqual([sure for sure, _p in pieces], [True, False, True])
        self.assertEqual([len(p) for _s, p in pieces], [2, 4, 2])
        self.assertEqual(pieces[0][1][-1], pieces[1][1][0])              # the line stays joined up
        self.assertEqual(pieces[1][1][-1], pieces[2][1][0])

    def test_readings_older_than_the_window_are_dropped(self):
        smp = self.samples(100, 0.0)
        (_sure, pts), = s.trace_segments(smp, RECT, 99.0, 60, 0.0, 24.0)
        self.assertEqual(len(pts), 61)
        self.assertTrue(inside(RECT, pts))

    def test_sliding_moves_the_marks_and_makes_no_new_ones(self):
        smp = self.samples()
        last = smp[-1][0]
        (_s0, still), = s.trace_segments(smp, RECT, last, 60, 0.0, 24.0)
        (_s1, slid), = s.trace_segments(smp, RECT, s.display_now(last, 0.5), 60, 0.0, 24.0)
        self.assertEqual(len(still), len(slid))
        self.assertEqual([y for _x, y in still], [y for _x, y in slid])  # every value is what was read
        self.assertTrue(all(b <= a for (a, _), (b, _) in zip(still, slid)))
        self.assertLess(slid[-1][0], still[-1][0])                       # the edge is left empty until one arrives

    def test_the_quiet_band_and_the_peak_mark(self):
        top, tall = s.band_rows((0.0, 2.0), RECT)
        self.assertEqual(top, s.db_y(2.0, RECT))
        self.assertEqual(top + tall - 1, RECT[1] + RECT[3] - 1)
        self.assertIsNone(s.band_rows(None, RECT))
        self.assertEqual(s.band_rows((1.0, 1.0), RECT)[1], 1)
        smp = [(0.0, 20.0, True), (50.0, 7.0, True), (55.0, None, True), (58.0, 3.0, False)]
        self.assertEqual(s.recent_peak(smp, 59.0), 7.0)
        self.assertEqual(s.recent_peak(smp, 5.0), 20.0)
        self.assertIsNone(s.recent_peak([(0.0, None, True)], 1.0))

    def test_the_chart_layout_fits_and_gives_up_the_small_strip_before_the_plot(self):
        for w, h in ((430, 220), (300, 150), (200, 120), (120, 60)):
            lay = s.envelope_layout(w, h)
            x, y, pw, ph = lay["plot"]
            self.assertGreaterEqual(x, 0)
            self.assertLessEqual(x + pw, w)
            self.assertLessEqual(y + ph, h)
            if lay["raw"]:
                rx, ry, rw, rh = lay["raw"]
                self.assertGreaterEqual(ry, y + ph)
                self.assertLessEqual(ry + rh, min(lay["lines"]) - 8)
                self.assertGreater(ph, 2 * rh)                            # the variation plot is the hero
            self.assertTrue(all(line <= h for line in lay["lines"]))
        self.assertIsNotNone(s.envelope_layout(430, 220)["raw"])
        self.assertIsNone(s.envelope_layout(200, 120)["raw"])
        self.assertEqual(len(s.envelope_layout(430, 220)["lines"]), 2)


class WaterfallTests(unittest.TestCase):
    def test_parts_fit_side_by_side_and_extras_drop_when_narrow(self):
        for w in (460, 430, 380, 320, 240, 150):
            lay = s.waterfall_layout(w, 120, 3)
            parts = [lay[k] for k in ("label", "cells", "spark", "rate") if lay[k]]
            end = 0
            for x, width in parts:
                self.assertGreaterEqual(x, end)
                end = x + width
            self.assertLessEqual(end, w)
            self.assertEqual(len(lay["rows"]), 3)
            self.assertGreaterEqual(lay["row_h"], 6)
            self.assertGreater(lay["words"][0], lay["rows"][-1] + lay["row_h"])
        wide, narrow = s.waterfall_layout(430, 120, 3), s.waterfall_layout(150, 120, 3)
        self.assertTrue(wide["label"] and wide["spark"] and wide["rate"])
        self.assertIsNone(narrow["label"])
        self.assertIsNone(narrow["spark"])
        self.assertIsNone(narrow["rate"])
        self.assertIsNone(s.waterfall_layout(320, 120, 3)["spark"])
        self.assertEqual(s.waterfall_layout(430, 120, 0)["rows"], [])

    def test_cells_tile_stay_inside_and_end_on_the_far_edge(self):
        smp = [(float(t), float(t % 9), True) for t in range(200)]
        cells = s.waterfall_cells(smp, 100, 240, 199.0)
        self.assertEqual(len(cells), 120)
        self.assertEqual(cells[-1][0] + cells[-1][1], 340)
        self.assertEqual(cells[0][0], 100)
        for (x, w, _db, _s), (nx, _nw, _ndb, _ns) in zip(cells, cells[1:]):
            self.assertEqual(x + w, nx)                                  # no overlap, no hole
        self.assertEqual([db for _x, _w, db, _s in cells], [float(t % 9) for t in range(80, 200)])

    def test_a_second_with_no_reading_leaves_a_hole_not_a_held_colour(self):
        smp = [(0.0, 5.0, True), (1.0, None, True), (2.0, None, True), (3.0, 6.0, False)]
        cells = s.waterfall_cells(smp, 0, 240, 3.0)
        self.assertEqual(len(cells), 2)
        self.assertEqual(cells[1][0] - (cells[0][0] + cells[0][1]), 4)   # two seconds wide, two pixels a second
        self.assertEqual([sure for _x, _w, _db, sure in cells], [True, False])

    def test_cells_slide_between_readings_without_changing(self):
        smp = [(float(t), float(t % 9), t % 4 != 0) for t in range(60)]
        a = s.waterfall_cells(smp, 0, 480, 59.0)
        b = s.waterfall_cells(smp, 0, 480, s.display_now(59.0, 0.5))
        self.assertEqual([c[2:] for c in a], [c[2:] for c in b])
        self.assertEqual({c[0] - e[0] for c, e in zip(a, b)}, {2})
        self.assertEqual(b[-1][0] + b[-1][1], 478)                       # the empty edge waits for the next one

    def test_rows_are_sorted_by_steadiness_in_coarse_steps(self):
        self.assertEqual(s.steady_order({"c": 1.0, "a": 0.2, "b": 1.0}), ["b", "c", "a"])
        self.assertEqual(s.steady_order({"b": 0.93, "a": 0.88}), ["a", "b"])       # as steady as each other: by name
        self.assertEqual(s.steady_order({"x": None, "y": 0.6}), ["y", "x"])
        self.assertEqual(s.steady_order({}), [])

    def test_the_readings_tick(self):
        self.assertEqual(s.rate_tick(5, 10.0), (0.5, "5/s"))
        self.assertEqual(s.rate_tick(40, 10.0), (1.0, "40/s"))
        self.assertEqual(s.rate_tick(None, 10.0), (0.0, "0/s"))
        self.assertEqual(s.rate_tick(3, 0), (0.0, "3/s"))

    def test_the_air_source_reports_frames_for_each_followed_sender(self):
        air = s.AirLinks(only="aa:bb:cc:dd:ee:ff")
        rec = {"t": 10.0, "rssi": -60.0, "links": {"aa:bb:cc:dd:ee:ff": [14, -61.0]}}
        air.feed(rec)
        air.readings(rec)
        self.assertEqual(list(air.frames.values()), [14])
        gone = {"t": 11.0, "rssi": -60.0, "links": {}}
        air.feed(gone)
        air.readings(gone)
        self.assertEqual(air.frames, {})                                 # not heard this second: no held count


class HonestSecondTests(unittest.TestCase):
    def test_a_link_with_no_new_reading_has_no_value_this_second(self):
        hero, links = s.second_summary({"a": 9.0, "b": 4.0}, {"a": 1.0, "b": 1.0}, {"a": 0, "b": 5})
        self.assertEqual(links["a"], (None, True))                       # its last score is not drawn as data
        self.assertEqual(links["b"], (4.0, True))
        self.assertEqual(hero, (4.0, True))

    def test_nothing_heard_at_all_is_a_gap(self):
        hero, links = s.second_summary({"a": 9.0}, {"a": 1.0}, {})
        self.assertEqual(hero, (None, False))
        self.assertEqual(links, {"a": (None, True)})
        self.assertEqual(s.second_summary({}, {}, {}), ((None, False), {}))

    def test_trust_follows_the_strongest_link_heard_and_nothing_is_sure_while_learning(self):
        scores, got = {"a": 9.0, "b": 4.0}, {"a": 3, "b": 3}
        self.assertEqual(s.second_summary(scores, {"a": 0.2, "b": 1.0}, got)[0], (9.0, False))
        self.assertEqual(s.second_summary(scores, {"a": s.RELIABLE, "b": 0.0}, got)[0], (9.0, True))
        hero, links = s.second_summary(scores, {"a": 1.0, "b": 1.0}, got, calibrating=True)
        self.assertEqual(hero, (9.0, False))
        self.assertFalse(any(sure for _db, sure in links.values()))

    def test_a_link_without_a_score_yet_is_not_drawn_as_zero(self):
        hero, links = s.second_summary({"a": None, "b": 1.0}, {"a": 1.0, "b": 1.0}, {"a": 5, "b": 5})
        self.assertIsNone(links["a"][0])
        self.assertEqual(hero[0], 1.0)

    def test_the_trace_only_stores(self):
        tr = s.Trace(keep=10)
        for t in range(30):
            tr.push(float(t), (None if t == 25 else float(t), t % 2 == 0), -60.0, None if t < 22 else 1.5,
                    {"a": (float(t), True, -61.0, 5)} if t != 27 else {}, learned=t >= 24)
        self.assertEqual(len(tr.rows), 10)
        self.assertEqual(tr.hero()[0], (20.0, 20.0, True))
        self.assertIn((25.0, None, False), tr.hero())
        self.assertEqual(tr.shared()[:3], [(20.0, None, False), (21.0, None, False), (22.0, 1.5, False)])
        self.assertEqual(tr.shared()[-1], (29.0, 1.5, True))
        self.assertEqual(tr.names(), ["a"])
        self.assertIn((27.0, None, False), tr.link("a"))                  # absent that second: no value
        self.assertIn((27.0, None, True), tr.link_dbm("a"))
        self.assertEqual(tr.link("zz")[0], (20.0, None, False))
        self.assertEqual(tr.rate("a"), 5)
        self.assertEqual(s.Trace().rate("a"), 0)
        self.assertEqual(s.keep_recent([(0.0, 1), (5.0, 2), (9.0, 3)], 10.0, 5.0), [(9.0, 3)])


class FluidTests(unittest.TestCase):
    def test_the_level_rises_fast_and_settles_over_about_a_second_and_a_half(self):
        up = s.ease(0.0, 1.0, 0.25)
        self.assertGreater(up, 0.85)
        down = s.ease(1.0, 0.0, 0.25)
        self.assertGreater(down, 0.8)
        self.assertAlmostEqual(s.ease(1.0, 0.0, s.DECAY_S), np.exp(-1), places=3)
        self.assertEqual(s.DECAY_S, 1.5)
        self.assertLess(s.ATTACK_S, s.DECAY_S / 5)

    def test_easing_never_passes_the_reading_and_lands_on_it(self):
        shown = 0.9
        for _ in range(400):
            nxt = s.ease(shown, 0.3, 0.08)
            self.assertGreaterEqual(nxt, 0.3)
            self.assertLessEqual(nxt, shown)
            shown = nxt
        self.assertEqual(shown, 0.3)
        shown = 0.0
        for _ in range(100):
            shown = s.ease(shown, 0.7, 0.08)
            self.assertLessEqual(shown, 0.7)
        self.assertEqual(shown, 0.7)
        self.assertEqual(s.ease(0.4, 0.4, 1.0), 0.4)
        self.assertEqual(s.ease(0.4, 0.9, 0.0), 0.4)
        self.assertAlmostEqual(s.ease(0.0, 1.0, 1e6), 1.0)                # a long pause while hidden cannot overshoot

    def test_the_peak_line_only_ever_sits_where_a_reading_was(self):
        peak, age = 0.0, 0.0
        readings = [0.2, 0.9, 0.4, 0.4, 0.4, 0.1]
        seen = []
        for value in readings:
            for _ in range(12):
                peak, age = s.peak_hold(peak, age, value, 0.08)
                self.assertIn(peak, readings + [0.0])
            seen.append(peak)
        self.assertEqual(seen[:3], [0.2, 0.9, 0.9])
        peak, age = s.peak_hold(0.9, s.PEAK_HOLD_S - 0.01, 0.1, 0.08)
        self.assertEqual((peak, age), (0.1, 0.0))                        # held for a while, then down to the reading

    def test_the_now_mark_lights_on_arrival_and_fades(self):
        self.assertEqual(s.now_tick(0.0), 1.0)
        self.assertEqual(s.now_tick(s.NOW_TICK_S), 0.0)
        self.assertEqual(s.now_tick(30.0), 0.0)
        self.assertEqual(s.now_tick(None), 0.0)
        self.assertGreater(s.now_tick(0.1), s.now_tick(0.3))

    def test_the_clock_at_the_edge_and_when_to_repaint(self):
        self.assertEqual(s.display_now(100.0, 0.25), 100.25)
        self.assertEqual(s.display_now(100.0, -3), 100.0)
        self.assertEqual(s.display_now(100.0, None), 100.0)
        self.assertEqual(s.scroll_px(0.0, 60, 300), 0)
        self.assertEqual(s.scroll_px(0.19, 60, 300), 0)                   # under a pixel: no repaint
        self.assertEqual(s.scroll_px(0.2, 60, 300), 1)
        self.assertEqual(s.scroll_px(1.0, 60, 300), 5)
        self.assertEqual(s.scroll_px(None, 60, 300), 0)

    def test_about_twelve_frames_a_second_and_none_while_hidden_or_stopped(self):
        self.assertTrue(10 <= 1000 / s.FRAME_MS <= 15)
        self.assertTrue(s.should_animate(True, True))
        self.assertFalse(s.should_animate(True, False))
        self.assertFalse(s.should_animate(False, True))
        src = inspect.getsource(s)
        page = src[src.index("    class Page(QWidget):"):]
        hide = page[page.index("        def hideEvent"):page.index("        def frame(self):")]
        self.assertIn("self.sync_animation()", hide)
        self.assertIn("should_animate(self.timer.isActive(), self.isVisible() and not self.presentation_suspended)", page)

    def test_the_animation_step_makes_up_no_values(self):
        src = inspect.getsource(s)
        page = src[src.index("    class Page(QWidget):"):]
        frame = page[page.index("        def frame(self):"):page.index("        def snapshot(self):")]
        for word in ("random", "interp", "self.trace.push", "engine.add", "engine.step", ".append("):
            self.assertNotIn(word, frame)
        for widget in ("Chart", "Waterfall", "LevelBar"):
            body = src[src.index(f"    class {widget}(QWidget):"):]
            advance = body[body.index("        def advance("):body.index("        def paintEvent")]
            self.assertNotIn("self.trace =", advance)
            self.assertNotIn("push", advance)

    def test_the_pulse_grows_smoothly_and_beats_only_on_a_reading(self):
        self.assertEqual(s.pulse_eased(0.0), [])
        self.assertEqual(s.pulse_eased(None), [])
        self.assertEqual([len(s.pulse_eased(v)) for v in (0.2, 0.5, 1.0, 7.0)], [1, 2, 3, 3])
        outer = [max(s.pulse_eased(v / 50.0) or [0.0]) for v in range(51)]
        self.assertEqual(outer, sorted(outer))
        self.assertTrue(all(b - a < 0.08 for a, b in zip(outer, outer[1:])))     # no jumps
        for v in (0.3, 0.6, 1.0):
            rings = s.pulse_eased(v, 1.0)
            self.assertEqual(rings, sorted(rings))
            self.assertTrue(all(0 < f <= 1.0 for f in rings))
            self.assertGreater(rings[-1], s.pulse_eased(v, 0.0)[-1])


class PaintCacheTests(unittest.TestCase):
    """The new-reading gate: a view does its laying-out once a reading, then only slides it between them,
    and lays it out again on a size or theme change."""

    def test_the_first_paint_builds_and_a_repeat_of_the_same_key_reuses(self):
        cache = s.PaintCache()
        self.assertTrue(cache.rebuild_for((1, 300, 150, "dark"), 100.0))   # nothing cached yet: build
        self.assertFalse(cache.rebuild_for((1, 300, 150, "dark"), 100.3))  # same reading, same size: reuse
        self.assertFalse(cache.rebuild_for((1, 300, 150, "dark"), 100.6))

    def test_a_new_reading_rebuilds(self):
        cache = s.PaintCache()
        cache.rebuild_for((1, 300, 150, "dark"), 100.0)
        self.assertTrue(cache.rebuild_for((2, 300, 150, "dark"), 101.0))    # the reading moved on: build again

    def test_a_size_or_a_theme_change_rebuilds(self):
        cache = s.PaintCache()
        cache.rebuild_for((1, 300, 150, "dark"), 100.0)
        self.assertTrue(cache.rebuild_for((1, 420, 150, "dark"), 100.4))    # wider
        self.assertTrue(cache.rebuild_for((1, 420, 150, "light"), 100.4))   # and a theme change

    def test_the_shift_is_measured_from_the_reading_the_cache_was_built_on(self):
        cache = s.PaintCache()
        cache.rebuild_for((1, 300, 150, "dark"), 100.0)                     # anchored here
        self.assertEqual(cache.shift(100.0, s.CHART_SECONDS, 300), 0)       # the reading itself: no slide
        self.assertEqual(cache.shift(100.5, s.CHART_SECONDS, 300),
                         s.scroll_px(0.5, s.CHART_SECONDS, 300))            # half a second on
        self.assertEqual(cache.shift(101.0, s.CHART_SECONDS, 300),
                         s.scroll_px(1.0, s.CHART_SECONDS, 300))

    def test_a_rebuild_re_anchors_the_shift(self):
        cache = s.PaintCache()
        cache.rebuild_for((1, 300, 150, "dark"), 100.0)
        cache.shift(100.8, s.CHART_SECONDS, 300)
        cache.rebuild_for((2, 300, 150, "dark"), 101.0)                     # a fresh reading re-anchors
        self.assertEqual(cache.shift(101.0, s.CHART_SECONDS, 300), 0)

    def test_the_slide_matches_laying_the_readings_out_afresh(self):
        # drawing the cached plot shifted must land where rebuilding at the later clock would have put it
        smp = [(float(t), 12.0, True) for t in range(60)]
        rect, seconds = (26, 6, 300, 100), s.CHART_SECONDS
        built = s.trace_segments(smp, rect, 59.0, seconds, 0.0, 24.0)
        for dt in (0.2, 0.5, 1.0):
            shift = s.scroll_px(dt, seconds, rect[2])
            afresh = s.trace_segments(smp, rect, 59.0 + dt, seconds, 0.0, 24.0)
            slid = [[(x - shift, y) for x, y in pts] for _s, pts in built]
            fresh_pts = [pts for _s, pts in afresh]
            for a, b in zip(slid, fresh_pts):
                for (ax, _ay), (bx, _by) in zip(a, b):
                    self.assertLessEqual(abs(ax - bx), 1)                   # within a pixel of the fresh layout


class LevelBarTests(unittest.TestCase):
    def test_it_fills_toward_the_gate_line_with_a_notch_below_it(self):
        bar = s.level_bar(3.0, 6.0, 3.5)
        self.assertAlmostEqual(bar["on"], 1 / s.LEVEL_SPAN)
        self.assertLess(bar["off"], bar["on"])
        self.assertAlmostEqual(bar["fill"], bar["on"] / 2)
        self.assertFalse(bar["active"])
        self.assertTrue(s.level_bar(6.0, 6.0, 3.5)["active"])
        self.assertAlmostEqual(s.level_bar(6.0, 6.0, 3.5)["fill"], bar["on"])

    def test_it_stays_inside_itself(self):
        self.assertEqual(s.level_bar(-4.0, 6.0, 3.5)["fill"], 0.0)
        self.assertEqual(s.level_bar(99.0, 6.0, 3.5)["fill"], 1.0)
        self.assertEqual(s.level_bar(None, 6.0, 3.5)["fill"], 0.0)
        fills = [s.level_bar(db / 2.0, 6.0, 3.5)["fill"] for db in range(40)]
        self.assertEqual(fills, sorted(fills))

    def test_it_follows_the_sensitivity_and_matches_the_engines_own_level(self):
        for name, offset in s.SENSITIVITY.items():
            e = s.Engine(name)
            self.assertEqual(e.gate_lines(), (d.MOTION_ON_DB + offset, d.MOTION_OFF_DB + offset))
            e.state, e.db = "quiet", 5.0
            self.assertAlmostEqual(s.level_bar(e.db, *e.gate_lines())["fill"], e.level())


class EngineViewTests(unittest.TestCase):
    def test_it_counts_what_arrived_each_step(self):
        e = s.Engine()
        for i in range(5):
            e.add("a", i * 0.2, -60.0)
        e.add("b", 0.5, -70.0)
        e.step(1.0)
        self.assertEqual(e.arrived, {"a": 5, "b": 1})
        e.add("a", 1.2, -60.0)
        e.add("a", 1.4, None)                                            # a failed read is not a reading
        e.step(2.0)
        self.assertEqual(e.arrived, {"a": 1, "b": 0})

    def test_no_score_before_there_are_enough_readings(self):
        e = s.Engine()
        feed(e, 2, {"a": noisy(-60)})
        self.assertEqual(e.link_scores(), {"a": None})
        self.assertEqual(e.link_dbs(), {"a": 0.0})                       # the state machine's own view is unchanged
        feed(e, 8, {"a": noisy(-60)}, t0=2.0)
        self.assertIsNotNone(e.link_scores()["a"])

    def test_the_quiet_band_comes_from_the_floor_history_and_sits_under_the_gates(self):
        e = s.Engine()
        self.assertIsNone(e.quiet_band())
        feed(e, 45, {"a": noisy(-60)})
        self.assertEqual(e.state, "quiet")
        lo, hi = e.quiet_band()
        self.assertGreaterEqual(lo, 0.0)
        self.assertGreater(hi, lo)
        self.assertLess(hi, e.gate_lines()[1])
        link = e.links["a"]
        raw_lo, raw_hi = link.quiet_range()
        self.assertLess(raw_lo, 0.0)                                     # the floor is the middle of the quiet range
        self.assertGreater(raw_hi, 0.0)
        self.assertIsNone(d.LinkSense("x").quiet_range())

    def test_one_link_has_nothing_to_agree_with(self):
        e = s.Engine()
        feed(e, 45, {"a": noisy(-60)})
        self.assertIsNone(e.fusion)
        self.assertEqual(e.shared.links, 0)
        self.assertEqual(s.shared_text(e.fusion, e.shared.links), "")

    def test_links_wobbling_together_raise_the_shared_trace_and_one_loud_link_does_not(self):
        def run(disturb):
            e = s.Engine()
            names = ("a", "b", "c")
            t = feed(e, 45, {n: noisy(-60 - 5 * i) for i, n in enumerate(names)})
            calm = e.fusion
            feed(e, 12, {n: disturb(i) for i, n in enumerate(names)}, t0=t)
            return calm, e.fusion, e.shared.links

        def together(i):
            return lambda t: -60 - 5 * i + 4 * np.sin(2 * np.pi * 1.0 * t) + RNG.normal(0, 0.4)

        def alone(i):
            return (lambda t: -60 + RNG.normal(0, 4.0)) if i == 0 else noisy(-60 - 5 * i)
        calm, shared, links = run(together)
        self.assertEqual(links, 3)
        self.assertLess(abs(calm), 4.0)
        self.assertGreater(shared, 6.0)
        _calm, lone, _links = run(alone)
        self.assertLess(lone, 3.0)                                       # loud is not the same as agreeing
        self.assertIn("Shared across 3 links", s.shared_text(shared, links))

    def test_a_link_that_has_gone_silent_is_left_out_not_held(self):
        e = s.Engine()
        t = feed(e, 45, {"a": noisy(-60), "b": noisy(-65), "c": noisy(-70)})
        self.assertEqual(e.shared.links, 3)
        feed(e, 8, {"a": noisy(-60), "b": noisy(-65), "c": lambda t: None}, t0=t)
        self.assertEqual(e.shared.links, 2)
        feed(e, 8, {"a": noisy(-60), "b": lambda t: None, "c": lambda t: None}, t0=t + 8)
        self.assertIsNone(e.fusion)


class SharedDspTests(unittest.TestCase):
    def cols(self, k, n=120, sigma=0.3):
        return [RNG.normal(0, sigma, n) for _ in range(k)]

    def test_agreement_is_about_moving_together_not_about_being_loud(self):
        wave = 3 * np.sin(2 * np.pi * np.arange(120) / 20)
        apart, _ = d.agreement_ratio(np.stack(self.cols(4), axis=1))
        together, k = d.agreement_ratio(np.stack([wave + c for c in self.cols(4)], axis=1))
        loud = self.cols(4)
        loud[0] = loud[0] * 40
        one_loud, _ = d.agreement_ratio(np.stack(loud, axis=1))
        self.assertEqual(k, 4)
        self.assertGreater(together, 10 * apart)
        self.assertLess(one_loud, 3 * apart)

    def test_links_that_did_not_vary_have_nothing_to_share(self):
        flat = np.full(120, -60.0)
        self.assertEqual(d.agreement_ratio(np.stack([flat, flat, self.cols(1)[0]], axis=1)), (None, 1))
        self.assertEqual(d.agreement_ratio(np.zeros((4, 3))), (None, 0))
        self.assertEqual(d.agreement_ratio(np.zeros(30)), (None, 0))

    def test_the_window_needs_two_live_links_with_enough_history(self):
        def link(name, until, rate=10.0):
            out = d.LinkSense(name, rate)
            for i in range(int(until * rate)):
                out.add(i / rate, -60 + RNG.normal(0, 0.3))
            return out
        a, b, stale, short = link("a", 20), link("b", 20), link("c", 15), link("d", 20)
        short.times, short.values = short.times[-20:], short.values[-20:]
        self.assertEqual(d.shared_window([a, b, stale, short], 20.0).shape[1], 2)
        self.assertIsNone(d.shared_window([a, stale], 20.0))
        self.assertIsNone(d.shared_window([a], 20.0))
        self.assertIsNone(d.shared_window([], 20.0))

    def test_the_baseline_is_learned_then_only_quiet_readings_move_it(self):
        sh = d.SharedSense()
        links = [d.LinkSense(n, 10.0) for n in "ab"]
        t = 0.0
        for sec in range(40):
            for i in range(10):
                t = sec + i / 10.0
                for link in links:
                    link.add(t, -60 + RNG.normal(0, 0.3))
            sh.update(links, t)
        self.assertIsNone(sh.floor)
        sh.freeze()
        floor = sh.floor
        self.assertIsNotNone(floor)
        self.assertEqual(sh.links, 2)
        for sec in range(40, 60):
            for i in range(10):
                t = sec + i / 10.0
                for link in links:
                    link.add(t, -60 + 3 * np.sin(2 * np.pi * t) + RNG.normal(0, 0.3))
            sh.update(links, t, quiet=False)
        self.assertEqual(sh.floor, floor)
        self.assertGreater(sh.db, 6.0)


class WordsAndSnapshotTests(unittest.TestCase):
    def test_every_view_is_captioned_as_what_it_is(self):
        self.assertEqual(s.ENVELOPE_CAPTION, "signal variation over its quiet baseline, not who or what is there")
        shared = s.SHARED_CAPTION.format(n=3)
        self.assertIn("variation shared across 3 links", shared)
        self.assertIn("Agreement between links, not a location", shared)
        self.assertIn("how much the signal varies, nothing else", s.LEVEL_TIP)
        self.assertEqual(s.RAW_CAPTION.format(lo=-70.2, hi=-51.6), "signal -70 to -52 dBm")
        for text in (s.ENVELOPE_CAPTION, shared, s.LEVEL_TIP, s.ramp_caption("dark"), s.ramp_caption("light"),
                     s.shared_text(4.0, 3)):
            self.assertNotRegex(text.lower(), r"\b(detect|how many|locat(e|ed|es)\b|sees?\b|through walls?|occup)", text)

    def test_the_captions_are_drawn_by_the_widgets(self):
        src = inspect.getsource(s)
        chart = src[src.index("    class Chart(QWidget):"):src.index("    class Waterfall(QWidget):")]
        self.assertIn("ENVELOPE_CAPTION", chart)
        self.assertIn("SHARED_CAPTION.format(n=self.shared_n)", chart)
        self.assertIn("Qt.PenStyle.DashLine", src[src.index("    def draw_pieces("):src.index("    class Chart(QWidget):")])
        fall = src[src.index("    class Waterfall(QWidget):"):src.index("    class LevelBar(QWidget):")]
        self.assertIn("ramp_caption(mode)", fall)
        self.assertIn("heat_ramp(mode)", fall)
        self.assertIn("BDiagPattern", fall)

    def test_the_shared_words(self):
        self.assertEqual(s.shared_text(None, 3), "")
        self.assertEqual(s.shared_text(5.0, 1), "")
        self.assertEqual(s.shared_text(5.04, 3), "Shared across 3 links +5.0 dB")
        self.assertEqual(s.shared_text(-2.0, 2), "Shared across 2 links +0.0 dB")

    def test_what_a_driving_script_reads(self):
        tr = s.Trace()
        self.assertIsNone(s.visual_snapshot(tr)["newest"])
        tr.push(1.0, (2.0, True), -60.0, None, {"a": (2.0, True, -60.0, 5)})
        tr.push(2.0, (None, False), None, None, {"a": (None, True, None, 0)})
        tr.push(3.0, (7.0, False), -61.0, 4.0, {"a": (7.0, False, -61.0, 1)})
        snap = s.visual_snapshot(tr, "light", False, (6.0, 3.5), (0.0, 1.8), 2, 0.4, 0.7, True, 0.25, ["a"])
        self.assertEqual((snap["samples"], snap["gaps"], snap["unsure"]), (3, 1, 1))
        self.assertEqual(snap["newest"], {"t": 3.0, "db": 7.0, "sure": False, "dbm": -61.0, "shared": 4.0})
        self.assertEqual(snap["ramp"], s.heat_ramp("light", False))
        self.assertEqual(snap["gates"], (6.0, 3.5))
        self.assertEqual(snap["quiet_band"], (0.0, 1.8))
        self.assertTrue(snap["level"]["active"])
        self.assertEqual((snap["shown_level"], snap["peak_level"], snap["animating"], snap["data_age"]), (0.4, 0.7, True, 0.25))
        self.assertEqual((snap["rows"], snap["shared_links"], snap["frame_ms"], snap["theme"]), (["a"], 2, s.FRAME_MS, "light"))
        self.assertEqual(snap["caption"], [s.ENVELOPE_CAPTION, s.ramp_caption("light")])


if __name__ == "__main__":
    unittest.main()

