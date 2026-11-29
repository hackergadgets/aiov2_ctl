"""
Where the Ghost hunt dashboard's shapes go and in which colours. Plain numbers: no display, no QApplication.

    python3 -m unittest discover -s tests
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_gui import ghost_draw as gd, pixel, screensaver  # noqa: E402


def luminance(colour):
    r, g, b = (int(colour[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


class ColourTests(unittest.TestCase):
    def palettes(self):
        for contrast, table in ((False, pixel.PALETTES), (True, pixel.CONTRAST_PALETTES)):
            for mode in ("dark", "light"):
                yield mode, contrast, table[mode]

    def test_the_ramp_is_built_from_the_well_and_the_feature_colour(self):
        for mode, _contrast, pal in self.palettes():
            ramp = gd.heat_ramp(pal)
            whole = screensaver.ramp(pal["screen"], pal["accent"], pal["accent2"], 30)
            self.assertEqual(ramp[:11], whole[1:12], "the rising part is the screensaver's own ramp")
            self.assertIn(pal["accent"], ramp)
            self.assertIn(pal["accent2"], ramp)
            self.assertEqual(len(ramp), 16)

    def test_another_feature_colour_gives_another_ramp(self):
        pal = dict(pixel.PALETTES["dark"], accent="#3366ff", accent2="#33ddaa")
        ramp = gd.heat_ramp(pal)
        self.assertIn("#3366ff", ramp)
        self.assertNotIn(pixel.PALETTES["dark"]["accent"], ramp)
        self.assertEqual(gd.flux_colour(0, "#3366ff", "#33ddaa"), "#33ddaa")
        self.assertEqual(gd.flux_colour(4, "#3366ff", "#33ddaa"), "#3366ff")

    def test_every_theme_has_a_dark_well_so_lamps_read_the_same_on_light(self):
        for mode, contrast, pal in self.palettes():
            c = gd.colours(pal, contrast)
            self.assertLess(luminance(c["well"]), 0.2, (mode, contrast))
            self.assertGreater(luminance(c["ink"]) - luminance(c["well"]), 0.7)
            self.assertGreater(luminance(c["ramp"][-1]) - luminance(c["well"]), 0.5)
            self.assertGreater(luminance(c["faint"]) - luminance(c["well"]), 0.25, "the notes in the glass are readable")
            for i in range(gd.FLUX):
                lamp = gd.flux_colour(i, c["accent"], c["accent2"])
                self.assertGreater(luminance(lamp) - luminance(c["well"]), 0.1, (mode, i))
                self.assertGreater(luminance(lamp) - luminance(c["unlit"]), 0.08, (mode, i))
            self.assertEqual(c["solid"], contrast)
            self.assertEqual((c["bg"], c["text"]), (pal["bg"], pal["text"]), "the tile itself follows the theme")

    def test_high_contrast_is_stronger_and_has_pure_white_ink(self):
        soft = gd.colours(pixel.PALETTES["dark"], False)
        hard = gd.colours(pixel.CONTRAST_PALETTES["dark"], True)
        self.assertEqual(hard["ink"], "#ffffff")
        self.assertGreater(luminance(hard["grid"]), luminance(soft["grid"]))

    def test_the_warning_colours_are_only_handed_out_for_rec(self):
        c = gd.colours(pixel.PALETTES["dark"])
        self.assertEqual(c["hot"], pixel.PALETTES["dark"]["hot"])
        for key in ("good", "warn"):
            self.assertNotIn(key, c)
        self.assertNotIn(c["hot"], c["ramp"])

    def test_heat_picks_along_the_ramp(self):
        ramp = ["#000000", "#555555", "#aaaaaa", "#ffffff"]
        self.assertEqual([gd.heat(k, ramp) for k in (-1, 0, 0.3, 0.6, 1, 9, float("nan"))],
                         ["#000000", "#000000", "#555555", "#aaaaaa", "#ffffff", "#ffffff", "#000000"])
        self.assertEqual(gd.heat(0.5, []), "#808080")


class LayoutTests(unittest.TestCase):
    def test_a_main_tile_grows_the_well_and_splits_it_into_a_face_and_a_reading_column(self):
        lay = gd.main_layout(0, 0, 750, 440, readout_chars=6)
        wx, wy, ww, wh = lay["well"]
        cx, cy, cw, lines = lay["caption"]
        self.assertEqual(lines, 4)
        self.assertFalse(lay["full_face"])
        self.assertGreaterEqual(wh, 260, "the well is grown now the readout row is gone")
        self.assertLess(lay["head"][1] + 24, wy)
        self.assertLessEqual(wy + wh, cy)
        self.assertLessEqual(cy + lines * 18, 440)
        fx, fy, fw, fh = lay["face"]
        self.assertEqual(fw, fh, "a square face")
        self.assertGreaterEqual(fw, 120, "bigger round faces")
        rx, ry, rw, big = lay["column"]["readout"]
        self.assertEqual(big, 64)
        self.assertGreaterEqual(rx, fx + fw, "the reading column is to the right of the face")
        self.assertEqual(gd.main_layout(0, 0, 750, 440, readout_chars=40)["column"]["readout"][3], 32,
                         "a readout too wide for 64 drops to 32")
        self.assertLess(lay["column"]["says"][1], lay["column"]["chart"][1], "the says phrase sits above the chart")
        full = gd.main_layout(0, 0, 750, 440, 6, full_face=True)
        self.assertTrue(full["full_face"])
        self.assertNotIn("face", full, "a full-face tile keeps the whole well")
        self.assertNotIn("column", full)
        marked = gd.main_layout(0, 0, 750, 440, 6, marked=True)
        self.assertEqual(marked["well"][1], wy + 20, "a replay's mark has its own line")
        self.assertEqual(marked["well"][1] + marked["well"][3], wy + wh)

    def test_a_small_tile_has_a_chip_a_name_a_number_a_three_line_caption_and_a_heat_strip(self):
        h = gd.tiles(4, 1264, 440)["minis"][0][3]           # the real height of a mini when four are stacked
        for height in (h, 140, 216):
            lay = gd.mini_layout(760, 0, 504, height)
            self.assertEqual(lay["chip"][2], gd.CHIP, "a 24-pixel number chip at the top-left")
            self.assertGreater(lay["name"][0], lay["chip"][0] + gd.CHIP, "the name clears the chip")
            self.assertEqual(lay["caption"][3], gd.caption_lines(height), "the caption height grows with the tile")
            self.assertGreaterEqual(lay["caption"][3], 3, "never fewer than three lines")
            sx, sy, sw, sh = lay["strip"]
            self.assertEqual(sh, gd.HEAT_STRIP)
            self.assertLessEqual(sy + sh, height)
            self.assertLessEqual(lay["caption"][1] + lay["caption"][3] * 18, sy + 1, "the caption clears the strip")

    def test_scanlines_are_evenly_spaced_inside_the_well(self):
        rows = gd.scanlines(10, 12)
        self.assertEqual(rows, [12, 15, 18, 21])
        self.assertEqual(gd.scanlines(0, 10, 0), [])


class FirstScreenTests(unittest.TestCase):
    def test_the_three_sentences_arrive_one_beat_at_a_time_then_the_cards(self):
        self.assertEqual(gd.intro_stage(0.0), {"hero": [0.0, 0.0, 0.0], "cards": 0.0, "done": False})
        early = gd.intro_stage(0.25)
        self.assertGreater(early["hero"][0], 0)
        self.assertEqual(early["hero"][1:], [0.0, 0.0])
        mid = gd.intro_stage(1.2)
        self.assertEqual(mid["hero"][0], 1.0)
        self.assertGreater(mid["hero"][1], 0)
        self.assertEqual((mid["hero"][2], mid["cards"]), (0.0, 0.0))
        self.assertEqual(gd.intro_stage(2.3)["hero"], [1.0, 1.0, 1.0])
        self.assertEqual(gd.intro_stage(2.3)["cards"], 0.0)
        self.assertGreater(gd.intro_stage(2.5)["cards"], 0)
        self.assertEqual(gd.intro_stage(3.0), {"hero": [1.0, 1.0, 1.0], "cards": 1.0, "done": True})
        self.assertTrue(gd.intro_stage(99.0)["done"])

    def test_the_last_sentence_catches_like_a_lamp_but_only_briefly_and_never_fast(self):
        seen = [gd.intro_stage(1.6 + i * 0.12 + 0.01)["hero"][2] for i in range(5)]
        self.assertEqual(seen, list(gd.INTRO_FLICKER))
        dips = sum(1 for a, b in zip(seen, seen[1:]) if b < a)
        self.assertLessEqual(dips, 2, "two dips at about four a second: not a strobe")
        self.assertGreater(min(seen), 0.2, "it never goes fully dark")
        self.assertEqual(gd.intro_stage(1.6 + 0.61)["hero"][2], 1.0)

    def test_high_contrast_shows_everything_at_once(self):
        self.assertEqual(gd.intro_stage(0.0, plain=True), {"hero": [1.0, 1.0, 1.0], "cards": 1.0, "done": True})

    def test_the_first_screen_fits_nine_cards_on_the_real_screen(self):
        for w, h in ((1264, 394), (1264, 440), (1264, 520)):
            lay = gd.intro_layout(w, h, 9)
            self.assertEqual(len(lay["cards"]), 9)
            self.assertEqual(len({(x, y) for x, y, _w, _h in lay["cards"]}), 9)
            top = lay["well"][3]
            for x, y, cw, ch in lay["cards"]:
                self.assertGreater(y, top)
                self.assertLessEqual(y + ch, lay["foot"][1])
                self.assertLessEqual(x + cw, w)
                self.assertGreaterEqual(cw, 400)
                self.assertGreaterEqual(ch, 56, "a name and a line of what it reads")
            for x, y, lw, px in lay["hero"]:
                self.assertEqual(px, 32)
                self.assertLessEqual(y + px, top)
        self.assertEqual(len({y for _x, y, _w, _p in gd.intro_layout(1264, 440, 9)["hero"]}), 1, "one line when short")
        self.assertEqual(len({y for _x, y, _w, _p in gd.intro_layout(1264, 520, 9)["hero"]}), 3, "stacked when tall")


class MotionTests(unittest.TestCase):
    def test_a_peak_mark_jumps_up_holds_then_falls_back_to_the_reading(self):
        peak = gd.peak_step(None, 0.2, 10.0)
        self.assertEqual(peak, (0.2, 10.0))
        peak = gd.peak_step(peak, 0.8, 11.0)
        self.assertEqual(peak, (0.8, 11.0))
        self.assertEqual(gd.peak_step(peak, 0.1, 12.5), (0.8, 11.0), "held for two seconds")
        peak = gd.peak_step(peak, 0.1, 14.0)
        self.assertAlmostEqual(peak[0], 0.8 - gd.PEAK_FALL * 1.0)
        peak = gd.peak_step(peak, 0.1, 15.0)
        self.assertAlmostEqual(peak[0], 0.8 - gd.PEAK_FALL * 2.0, msg="it falls steadily, not twice as fast")
        for t in range(16, 40):
            peak = gd.peak_step(peak, 0.1, float(t))
        self.assertEqual(peak[0], 0.1, "and never below the reading")

    def test_the_needle_only_trembles_when_the_real_readings_were_spread(self):
        self.assertEqual(gd.jitter([0.4] * 6, 1), 0.0, "steady readings: a still needle")
        self.assertEqual(gd.jitter([], 1), 0.0)
        self.assertEqual(gd.jitter([0.4], 1), 0.0)
        small = gd.jitter([0.40, 0.41, 0.40, 0.41, 0.40, 0.41], 1)
        self.assertTrue(0 < small < 1.0)
        self.assertEqual(gd.jitter([0.40, 0.41, 0.40, 0.41, 0.40, 0.41], 2), -small, "the other way on the next beat")
        self.assertEqual(gd.jitter([0.0, 1.0, 0.0, 1.0], 1), gd.JITTER_MOST, "never more than a degree")
        self.assertEqual(gd.jitter([0.9, 0.1] + [0.5] * 6, 1), 0.0, "only the last few readings count")
        self.assertEqual(gd.jitter([0.4, 0.4], 3), gd.jitter([0.4, 0.4], 3), "nothing random in it")

    def test_the_needle_can_be_nudged_a_degree(self):
        self.assertEqual(gd.on_arc(100, 100, 50, 0.5, 0.0), (100, 50))
        self.assertGreater(gd.on_arc(100, 100, 500, 0.5, 1.0)[0], 100)
        self.assertLess(gd.on_arc(100, 100, 500, 0.5, -1.0)[0], 100)


class FluxLampTests(unittest.TestCase):
    def test_none_at_rest_and_all_five_only_at_full_scale(self):
        self.assertEqual([gd.flux_lit(v) for v in (0, 0.05, 0.1, 0.3, 0.5, 0.89, 0.9, 1, 7, float("nan"))],
                         [0, 0, 1, 2, 3, 4, 5, 5, 5, 0])
        self.assertEqual(gd.flux_lamps(0.0), ["off"] * 5, "a silent room: every lamp dark")
        self.assertEqual(gd.flux_text(0.5), "3/5")
        self.assertEqual(gd.flux_text(0), "0/5")

    def test_the_top_lamp_is_white_when_pegged(self):
        self.assertEqual(gd.flux_lamps(1.0), ["on", "on", "on", "on", "white"])
        self.assertEqual(gd.flux_lamps(0.5), ["on", "on", "on", "off", "off"])

    def test_the_newest_lamp_snaps_to_white_when_the_reading_jumps(self):
        self.assertEqual(gd.flux_lamps(0.5, flared=True), ["on", "on", "white", "off", "off"])
        self.assertEqual(gd.flux_lamps(0.0, flared=True), ["off"] * 5)

    def test_lamps_it_has_just_fallen_back_from_leave_a_trail_up_to_the_peak(self):
        self.assertEqual(gd.flux_lamps(0.3, peak=0.9), ["on", "on", "trail", "trail", "trail"])
        self.assertEqual(gd.flux_lamps(0.3, peak=0.1), ["on", "on", "off", "off", "off"])


class FaceTests(unittest.TestCase):
    def test_the_sweep_leaves_a_short_fading_wedge_behind_it(self):
        trail = gd.sweep_trail(90.0)
        self.assertEqual(len(trail), 4)
        self.assertEqual([round(start, 1) for start, _span, _k in trail], [79.0, 68.0, 57.0, 46.0])
        self.assertEqual([k for _s, _span, k in trail], [1.0, 0.75, 0.5, 0.25])
        self.assertEqual(gd.sweep_trail(5.0)[0][0], 354.0, "it wraps past the top")
        self.assertEqual(gd.pie(0.0, 90.0), (0, 1440), "the top right quarter")
        self.assertEqual(gd.pie(90.0, 90.0), (-1440, 1440), "the bottom right quarter")
        self.assertEqual(gd.glow(10, None), 1.0, "with the sweep at rest every blip is steady")

    def test_the_timeline_ticks_up_for_newly_heard_and_down_for_no_longer_heard(self):
        ticks = gd.timeline([(0, 0), (2, 0), (0, 5), (1, 1)], 0, 0, 240, 40, 10)
        self.assertEqual([t[4] for t in ticks], ["in", "out", "in", "out"])
        for x, y, w, h, way in ticks:
            self.assertTrue(0 <= x and x + w <= 240)
            self.assertTrue(y + h <= 20 if way == "in" else y > 20, (y, h, way))
        self.assertEqual(ticks[-1][0], 240 - 4, "the newest second is at the right")
        self.assertEqual(gd.timeline([(0, 0)] * 30, 0, 0, 240, 40, 10), [], "a quiet minute has no ticks at all")
        self.assertEqual(len(gd.timeline([(1, 0)] * 500, 0, 0, 240, 40, 10)), gd.SLOTS)
        self.assertLess(gd.timeline([(99, 0)], 0, 0, 240, 40, 10)[0][3], 20)

    def test_a_trace_is_flat_along_the_bottom_when_the_room_is_calm(self):
        points = gd.trace_points([0.0, 0.0, 0.0], 0, 0, 118, 40)
        self.assertEqual([y for _x, y in points], [39, 39, 39])
        self.assertEqual(points[-1][0], 118)
        self.assertEqual(gd.trace_points([1.0, 7.0], 0, 0, 118, 40)[0][1], 1)
        self.assertEqual(gd.trace_points([], 0, 0, 118, 40), [])
        self.assertEqual(len(gd.trace_points([0.5] * 500, 0, 0, 118, 40)), gd.SLOTS)

    def test_the_log_names_no_device_and_is_calm_when_there_is_nothing(self):
        self.assertEqual(gd.log_rows([], 5), [("NOTHING NEW IN THE LAST MINUTE", 0.0)])
        rows = gd.log_rows([30.0, 0.0, 59.0], 5)
        self.assertEqual([t for t, _k in rows], ["FIRST HEARD  0 S AGO", "FIRST HEARD 30 S AGO", "FIRST HEARD 59 S AGO"])
        self.assertEqual(rows[0][1], 1.0)
        self.assertEqual(rows[1][1], 0.5)
        many = gd.log_rows(list(range(10)), 4)
        self.assertEqual(len(many), 4)
        self.assertEqual(many[-1][0], "AND 7 MORE")

    def test_the_dial_has_a_tick_for_each_word_and_marks_only_the_one_picked(self):
        ticks = gd.dial(5, 32, 0, 640)
        self.assertEqual(len(ticks), 32)
        self.assertEqual([i for i, (_x, picked) in enumerate(ticks) if picked], [5])
        self.assertEqual(ticks[0][0], 10)
        self.assertTrue(all(b[0] > a[0] for a, b in zip(ticks, ticks[1:])))
        self.assertFalse(any(picked for _x, picked in gd.dial(None, 32, 0, 640)))

    def test_the_stillness_ring_has_four_marks_starting_at_the_top(self):
        marks = gd.ring_marks(100, 100, 50, 4, 8)
        self.assertEqual(marks[0], (100, 50, 100, 42))
        self.assertEqual(marks[1], (150, 100, 158, 100))
        self.assertEqual(len(marks), 4)


class TileTests(unittest.TestCase):
    def test_one_main_tile_and_the_others_stacked_beside_it(self):
        for minis in range(1, 5):
            lay = gd.tiles(minis, 1264, 440)
            self.assertEqual(len(lay["minis"]), minis)
            mx, my, mw, mh = lay["main"]
            self.assertEqual((mx, my, mh), (0, 0, 440))
            last_bottom = -gd.GAP
            for x, y, w, h in lay["minis"]:
                self.assertGreaterEqual(x, mx + mw + gd.GAP)
                self.assertEqual(x + w, 1264)
                self.assertEqual(y, last_bottom + gd.GAP)
                last_bottom = y + h
            self.assertLessEqual(last_bottom, 440)

    def test_four_small_tiles_still_have_room_for_a_name_a_bar_and_two_caption_lines(self):
        x, y, w, h = gd.tiles(4, 1264, 440)["minis"][0]
        self.assertGreaterEqual(h, 86)
        self.assertGreaterEqual(w, 480, "sixty characters of the 8 pixel font")

    def test_alone_or_expanded_the_main_tile_takes_everything(self):
        self.assertEqual(gd.tiles(0, 800, 400), {"main": (0, 0, 800, 400), "minis": []})
        self.assertEqual(gd.tiles(3, 800, 400, expanded=True), {"main": (0, 0, 800, 400), "minis": []})

    def test_a_tap_finds_its_tile(self):
        lay = gd.tiles(3, 1000, 400)
        self.assertEqual(gd.tile_at(lay, 10, 10), "main")
        self.assertEqual([gd.tile_at(lay, 900, y) for y in (10, 200, 390)], [0, 1, 2])
        self.assertIsNone(gd.tile_at(lay, 603, 10), "the gap between tiles")
        self.assertIsNone(gd.tile_at(lay, 5000, 10))

    def test_a_flare_is_a_thicker_border_not_a_colour(self):
        self.assertGreaterEqual(gd.border(True), 3 * gd.border(False))
        self.assertEqual(gd.border(False), 1)

    def test_hatching_stays_inside_its_box(self):
        lines = gd.hatch(10, 20, 100, 40)
        self.assertGreater(len(lines), 5)
        for x1, y1, x2, y2 in lines:
            for x, y in ((x1, y1), (x2, y2)):
                self.assertTrue(10 <= x <= 110 and 20 <= y <= 60, (x, y))
            self.assertEqual((x1 - x2), (y2 - y1), "each line is a diagonal")
        self.assertEqual(gd.hatch(0, 0, 0, 10), [])
        self.assertEqual(gd.hatch(0, 0, 10, 10, 0), [])


class PanelLayoutTests(unittest.TestCase):
    """The three tap-through layouts: EQUAL (a grid), FOCUS (one big + minis) and SOLO (one big)."""
    IDS = ("energy", "presences", "arrivals", "stillness", "static")        # up to MOST_ACTIVE = 5

    def _overlap(self, a, b):
        ax, ay, aw, ah = a
        bx, by, bw, bh = b
        return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)

    def _assert_sound(self, placed, active, w, h, big_first=True):
        rects = [r for _id, r, _big in placed]
        for x, y, rw, rh in rects:                                           # inside the board, positive size
            self.assertGreater(rw, 0)
            self.assertGreater(rh, 0)
            self.assertTrue(0 <= x and 0 <= y and x + rw <= w and y + rh <= h, (x, y, rw, rh))
        for i in range(len(rects)):                                          # no two panels overlap
            for j in range(i + 1, len(rects)):
                self.assertFalse(self._overlap(rects[i], rects[j]), (rects[i], rects[j]))

    def test_grid_shape_is_near_square_and_holds_every_cell(self):
        self.assertEqual([gd.grid_shape(n) for n in range(1, 7)],
                         [(1, 1), (2, 1), (2, 2), (2, 2), (3, 2), (3, 2)])
        for n in range(1, 10):
            cols, rows = gd.grid_shape(n)
            self.assertGreaterEqual(cols * rows, n)

    def test_equal_fills_the_area_without_overlap_for_one_to_five_panels(self):
        w, h = 1264, 672
        for n in range(1, 6):
            rects = gd.equal_rects(n, w, h)
            self.assertEqual(len(rects), n)
            for x, y, rw, rh in rects:
                self.assertTrue(0 <= x and 0 <= y and x + rw <= w and y + rh <= h, (n, x, y, rw, rh))
            for i in range(n):
                for j in range(i + 1, n):
                    self.assertFalse(self._overlap(rects[i], rects[j]), (n, rects[i], rects[j]))
            self.assertEqual(rects[0][0], 0, "a full top row starts at the left edge")
            self.assertEqual(max(x + rw for x, _y, rw, _rh in rects), w, (n, "reaches the right edge"))
            self.assertEqual(max(y + rh for _x, y, _rw, rh in rects), h, (n, "reaches the bottom edge"))
        self.assertEqual(gd.equal_rects(0, w, h), [])
        self.assertEqual(gd.equal_rects(4, 0, 10), [])

    def test_four_equal_panels_are_a_two_by_two_grid_of_the_same_size(self):
        rects = gd.equal_rects(4, 1264, 672)
        widths = {rw for _x, _y, rw, _rh in rects}
        heights = {rh for _x, _y, _rw, rh in rects}
        self.assertLessEqual(max(widths) - min(widths), 1, "the four are the same width")
        self.assertLessEqual(max(heights) - min(heights), 1, "the four are the same height")
        self.assertEqual(len({(x, y) for x, y, _rw, _rh in rects}), 4, "four distinct corners")

    def test_panel_layout_modes_place_the_panels_as_their_idiom_says(self):
        w, h = 1264, 672
        for n in range(1, 6):
            active = list(self.IDS[:n])
            for main in active:
                equal = gd.panel_layout("equal", active, w, h, main)
                self.assertEqual([i for i, _r, _b in equal["placed"]], active, "equal keeps active order")
                self.assertEqual(len(equal["placed"]), n)
                self.assertTrue(all(big for _i, _r, big in equal["placed"]), "every equal panel is drawn large")
                self._assert_sound(equal["placed"], active, w, h)

                focus = gd.panel_layout("focus", active, w, h, main)
                self.assertEqual(focus["placed"][0][0], main, "focus draws the main panel first")
                self.assertTrue(focus["placed"][0][2], "the main panel is large")
                self.assertEqual(len(focus["placed"]), n)
                self.assertEqual([i for i, _r, _b in focus["placed"][1:]],
                                 [i for i in active if i != main], "the rest are minis in active order")
                self.assertTrue(all(not big for _i, _r, big in focus["placed"][1:]), "minis are small")
                self._assert_sound(focus["placed"], active, w, h)

                solo = gd.panel_layout("solo", active, w, h, main)
                self.assertEqual(solo["placed"], [(main, (0, 0, w, h), True)], "solo is one big panel")

    def test_panel_layout_handles_an_odd_main_and_an_empty_set(self):
        self.assertEqual(gd.panel_layout("solo", [], 100, 100, None)["placed"], [])
        got = gd.panel_layout("solo", ["a", "b"], 100, 100, "missing")      # an unknown main falls to the first
        self.assertEqual(got["placed"][0][0], "a")
        self.assertEqual(gd.panel_layout("nonsense", ["a"], 100, 100, "a")["mode"], "focus")

    def test_a_tap_finds_the_panel_under_it(self):
        placed = gd.panel_layout("equal", list(self.IDS[:4]), 1000, 400, "energy")["placed"]
        hit = gd.placed_at(placed, placed[2][1][0] + 2, placed[2][1][1] + 2)
        self.assertEqual(hit, placed[2][0])
        self.assertIsNone(gd.placed_at(placed, 5000, 5000))
        self.assertIsNone(gd.placed_at([], 1, 1))


class WordTests(unittest.TestCase):
    def test_a_caption_is_wrapped_and_what_does_not_fit_ends_in_dots(self):
        text = "Really: how much the signal strengths it can already hear changed, on average."
        rows = gd.wrap(text, 30, 5)
        self.assertEqual(" ".join(rows), text)
        self.assertTrue(all(len(r) <= 30 for r in rows))
        cut = gd.wrap(text, 30, 2)
        self.assertEqual(len(cut), 2)
        self.assertTrue(cut[-1].endswith("...") and len(cut[-1]) <= 30)
        self.assertEqual(gd.wrap("", 30, 2), [])
        self.assertEqual(gd.wrap("abcdefghijkl", 5, 3), ["abcde", "fghij", "kl"])

    def test_flow_wraps_into_rows_and_never_ellipsises(self):
        text = "Really: how much the signal strengths it can already hear changed, on average."
        stripped = text[len("Really:"):].strip()
        rows = gd.flow(stripped, 30, 40)
        self.assertEqual(" ".join(rows), stripped, "every word is kept")
        self.assertLessEqual(len(rows[0]), 30, "row one keeps clear of the REALLY chip")
        self.assertTrue(all(len(r) <= 40 for r in rows[1:]))
        self.assertFalse(any(r.endswith("...") for r in rows), "flow never ellipsises")
        self.assertEqual(gd.flow("", 30, 40), [])
        self.assertEqual(gd.flow("abcdefghij k", 4, 5), ["abcd", "efghi", "j k"], "an overlong word is split")

    def test_caption_lines_grow_with_the_tile_but_never_below_three(self):
        self.assertEqual(gd.caption_lines(90), 3)
        self.assertEqual(gd.caption_lines(200), max(3, (200 - 54) // 18))
        self.assertGreaterEqual(gd.caption_lines(1000), 3)

    def test_clock_text(self):
        self.assertEqual([gd.clock_text(s) for s in (-4, 0, 102, 3723)], ["00:00", "00:00", "01:42", "1:02:03"])


class PictureTests(unittest.TestCase):
    def test_lamps_light_with_the_reading(self):
        self.assertEqual([gd.lamps(v) for v in (0, 0.04, 0.5, 1, 7)], [0, 0, 5, 10, 10])
        boxes = gd.lamp_boxes(10, 5, 400, 12)
        self.assertEqual(len(boxes), gd.LAMPS)
        self.assertEqual(boxes[0][:2], (10, 5))
        self.assertLessEqual(boxes[-1][0] + boxes[-1][2], 410)
        self.assertTrue(all(b[0] > a[0] + a[2] for a, b in zip(boxes, boxes[1:])))

    def test_the_needle_swings_from_far_left_to_far_right_over_the_top(self):
        self.assertEqual([gd.needle_angle(v) for v in (0, 0.5, 1, -3, 3)], [210.0, 90.0, -30.0, 210.0, -30.0])
        left, top, right = (gd.on_arc(100, 100, 50, v) for v in (0, 0.5, 1))
        self.assertEqual(top, (100, 50))
        self.assertLess(left[0], 100)
        self.assertGreater(right[0], 100)
        self.assertEqual(left[1], right[1])
        self.assertGreater(left[1], 100, "both ends dip a little below the hub")
        ticks = gd.arc_ticks(100, 100, 50, 10, 8)
        self.assertEqual([round(t[4], 1) for t in ticks], [i / 10 for i in range(11)])

    def test_radar_blips_keep_to_their_quarter_and_inside_the_ring(self):
        blips = gd.blips({"wifi": [0.9, 0.5, 0.1], "bt": [0.4], "mesh": [], "gps": [1.0, True, "x"]}, 200, 200, 100)
        self.assertEqual([b[4] for b in blips], ["wifi", "wifi", "wifi", "bt", "gps"])
        for x, y, k, angle, key in blips:
            self.assertLessEqual((x - 200) ** 2 + (y - 200) ** 2, 100 ** 2)
            q = gd.SECTORS.index(key)
            self.assertTrue(q * 90 <= angle < (q + 1) * 90)
        near = [((x - 200) ** 2 + (y - 200) ** 2) for x, y, k, a, key in blips if key == "wifi"]
        self.assertEqual(near, sorted(near), "a stronger blip is nearer the middle")
        self.assertEqual(gd.blips(None, 0, 0, 10), [])
        self.assertEqual(len(gd.blips({"wifi": [0.5] * 40}, 0, 0, 10)), gd.RADAR_MOST)

    def test_the_sweep_turns_once_every_few_seconds_and_blips_fade_behind_it(self):
        self.assertEqual([gd.sweep_angle(t) for t in (0, 1, 2, 4, 5)], [0.0, 90.0, 180.0, 0.0, 90.0])
        self.assertEqual(gd.sweep_end(100, 100, 50, 0), (100, 50))
        self.assertEqual(gd.sweep_end(100, 100, 50, 90), (150, 100))
        self.assertEqual(gd.glow(90, 90), 1.0)
        self.assertGreater(gd.glow(90, 100), gd.glow(90, 300))
        self.assertGreaterEqual(gd.glow(91, 90), 0.35)

    def test_the_sky_has_up_in_the_middle_and_north_at_the_top(self):
        self.assertEqual(gd.sky_xy(0, 90, 100), (0.0, -0.0))
        x, y = gd.sky_xy(0, 0, 100)
        self.assertEqual((round(x), round(y)), (0, -100))
        x, y = gd.sky_xy(90, 0, 100)
        self.assertEqual((round(x), round(y)), (100, 0))

    def test_a_satellite_with_no_recorded_place_goes_on_a_ring_and_says_so(self):
        points = gd.sky_points([[0, 90, 50.0], [None, None, 25.0], [90, 0, "x"], "junk"], 100, 100, 80)
        self.assertEqual(points[0], (100, 100, 1.0, True))
        self.assertEqual((points[1][2], points[1][3]), (0.5, False))
        self.assertEqual(len(points), 2)
        ringed = gd.sky_points([[None, None, 30.0]] * 4, 0, 0, 90)
        self.assertEqual(len({(x, y) for x, y, _k, _p in ringed}), 4, "each has its own place on the ring")
        self.assertEqual(gd.sky_points(None, 0, 0, 90), [])

    def test_the_stillness_dial_fills_once_round(self):
        self.assertEqual([gd.dial_span(v) for v in (0, 0.25, 1, 5)], [0.0, 90.0, 360.0, 360.0])


class DesignTests(unittest.TestCase):
    def test_the_well_splits_into_a_square_face_and_a_reading_column_on_its_right(self):
        face, reading = gd.well_split(10, 20, 600, 300)
        fx, fy, fw, fh = face
        self.assertEqual(fw, fh, "the face is square")
        self.assertGreaterEqual(fx, 10)
        self.assertLessEqual(fy + fh, 320)
        rx, ry, rw, rh = reading
        self.assertGreaterEqual(rx, fx + fw, "the reading column is clear to the right of the face")
        self.assertLessEqual(rx + rw, 610)

    def test_the_reading_column_drops_the_readout_to_32_when_64_will_not_fit(self):
        col = gd.reading_column(0, 0, 400, 300, readout_chars=4)
        self.assertEqual(col["readout"][3], 64)
        self.assertLess(col["readout"][1] + 64, col["says"][1], "the says phrase is below the readout")
        self.assertLess(col["says"][1], col["chart"][1], "the chart is below the says phrase")
        self.assertEqual(gd.reading_column(0, 0, 100, 300, readout_chars=8)["readout"][3], 32, "too wide for 64")
        self.assertEqual(gd.reading_column(0, 0, 400, 80, readout_chars=4)["readout"][3], 32, "too short for 64")

    def test_value_y_puts_zero_at_the_bottom_and_one_at_the_top(self):
        self.assertEqual(gd.value_y(0.0, 0, 40), 39)
        self.assertEqual(gd.value_y(1.0, 0, 40), 1)
        self.assertEqual(gd.strip_chart([0.0, 0.0], 0, 0, 118, 40)[-1], (118, 39))

    def test_a_heat_strip_is_one_cell_a_second_newest_at_the_right_and_unlit_when_empty(self):
        ramp = ["#000000", "#555555", "#ffffff"]
        cells = gd.heat_cells([0.0, 1.0], 0, 0, 600, 6, ramp, "#111111", slots=60)
        self.assertEqual(len(cells), 60)
        self.assertEqual(cells[0][4], "#111111", "no reading yet: unlit, at the left")
        self.assertEqual(cells[-2][4], gd.heat(0.0, ramp), "the newest two are the two readings")
        self.assertEqual(cells[-1][4], gd.heat(1.0, ramp))
        self.assertEqual([c[3] for c in cells][:3], [6, 6, 6], "every cell is the strip's height")
        self.assertEqual(cells[-1][0] + cells[-1][2], 600, "the strip fills its width")
        self.assertEqual(gd.heat_cells(None, 0, 0, 60, 6, ramp, "#111111", slots=3),
                         [(0, 0, 20, 6, "#111111"), (20, 0, 20, 6, "#111111"), (40, 0, 20, 6, "#111111")])

    def test_the_number_chip_digit_counts_from_one(self):
        self.assertEqual([gd.chip_digit(s) for s in range(5)], ["1", "2", "3", "4", "5"])

    def test_the_corner_cursor_is_four_inset_brackets_not_a_border(self):
        legs = gd.cursor_brackets(0, 0, 100, 80, inset=3, arm=14, width=3)
        self.assertEqual(len(legs), 8, "two legs at each of four corners")
        for x1, y1, x2, y2, bw in legs:
            self.assertEqual(bw, 3)
            self.assertTrue(x1 == x2 or y1 == y2, "each leg is straight")
            for x, y in ((x1, y1), (x2, y2)):
                self.assertTrue(3 <= x <= 97 and 3 <= y <= 77, "inset from the edge, never the border")
        self.assertIn((3, 3, 17, 3, 3), legs, "a top-left horizontal leg, 14 long")

    def test_the_tools_board_is_a_three_by_three_grid_under_a_header(self):
        lay = gd.tools_grid(1264, 660, 9)
        self.assertEqual(len(lay["cards"]), 9)
        self.assertEqual(len({(x, y) for x, y, _w, _h in lay["cards"]}), 9)
        header = lay["header"]
        for x, y, w, h in lay["cards"]:
            self.assertGreater(y, header[1])
            self.assertLessEqual(x + w, 1264)
            self.assertLessEqual(y + h, 660)
            self.assertGreaterEqual(w, 390, "about 416 wide")
            self.assertGreaterEqual(h, 120)
        self.assertEqual(len({y for _x, y, _w, _h in lay["cards"]}), 3, "three rows")

    def test_a_tools_card_has_a_chip_a_name_a_face_a_reads_line_a_needs_chip_and_a_switch(self):
        card = gd.tool_card(0, 0, 416, 150)
        self.assertEqual(card["chip"][2], gd.CHIP)
        self.assertGreater(card["name"][0], card["chip"][0] + gd.CHIP)
        fx, fy, fw, fh = card["face"]
        self.assertEqual(fw, fh)
        self.assertLessEqual(fw, 96)
        self.assertGreater(card["reads"][0], fx + fw, "the reads line is beside the face")
        self.assertLess(card["reads"][1], card["needs"][1], "the needs chip is under the reads line")
        sw = card["switch"]
        self.assertEqual((sw[2], sw[3]), (56, 28))
        self.assertLessEqual(sw[0] + sw[2], 416)

    def test_the_switch_knob_slides_and_the_pips_count_what_is_on(self):
        off = gd.switch_knob(0, 0, 56, 28, False)
        on = gd.switch_knob(0, 0, 56, 28, True)
        self.assertEqual(off[0], 0)
        self.assertEqual(on[0], 56 - 28, "the knob is at the right when on")
        self.assertEqual((off[2], off[3]), (28, 28))
        pips = gd.pips(3, 5, 100, 10)
        self.assertEqual(len(pips), 5)
        self.assertEqual([filled for _x, _y, _s, filled in pips], [True, True, True, False, False])
        self.assertTrue(all(b[0] > a[0] for a, b in zip(pips, pips[1:])))


class RoundTwoFaceTests(unittest.TestCase):
    def test_the_stillness_scale_completes_within_the_remembered_history(self):
        self.assertLess(gd.STILL_FULL_SECONDS, 70.0, "full must sit inside the 70 s history, unlike the old 120")
        self.assertEqual(gd.still_value(0, 60), 0.0)
        self.assertEqual(gd.still_value(30, 60), 0.5)
        self.assertEqual(gd.still_value(60, 60), 1.0)
        self.assertEqual(gd.still_value(999, 60), 1.0, "it never passes full")
        self.assertEqual(gd.still_value(float("nan"), 60), 0.0)
        self.assertEqual(gd.still_value(30, 0), 0.0)

    def test_the_stillness_ring_is_twelve_gapped_segments(self):
        segs = gd.ring_segments(1.0)
        self.assertEqual(len(segs), gd.STILL_SEGMENTS)
        self.assertTrue(all(lit for _s, _span, lit in segs), "a full ring lights every segment")
        self.assertEqual(sum(lit for _s, _span, lit in gd.ring_segments(0.5)), 6)
        self.assertEqual(sum(lit for _s, _span, lit in gd.ring_segments(0.0)), 0)
        each16 = round(360.0 / gd.STILL_SEGMENTS * 16)
        gap16 = round(gd.STILL_GAP_DEG * 16)
        self.assertEqual(segs[0][1], each16 - gap16, "each segment is narrower than its slice by the gap")

    def test_the_frontier_segment_is_the_one_outlined_when_unsure(self):
        self.assertIsNone(gd.still_newest(0.0))
        self.assertEqual(gd.still_newest(0.5), 5, "the sixth (last lit) segment")
        self.assertEqual(gd.still_newest(1.0), gd.STILL_SEGMENTS - 1)
        self.assertEqual([gd.still_lit(v) for v in (0, 0.5, 1, 9)], [0, 6, 12, 12])

    def test_each_radar_source_has_its_own_blip_shape(self):
        self.assertEqual([gd.blip_shape(s) for s in ("wifi", "bt", "mesh", "gps")],
                         ["square", "diamond", "triangle", "plus"])
        self.assertEqual(gd.blip_shape("nope"), "square")
        self.assertEqual({gd.blip_shape(s) for s in gd.SECTORS}, {"square", "diamond", "triangle", "plus"},
                         "a distinct shape for each of the four sources")

    def test_the_radar_sweep_steps_rather_than_glides(self):
        self.assertEqual([gd.step_angle(a, 18.0) for a in (0, 17, 18, 35, 36, 90)], [0.0, 0.0, 18.0, 18.0, 36.0, 90.0])
        self.assertEqual(gd.step_angle(360, 18.0), 0.0, "it wraps")
        self.assertEqual(gd.step_angle(50, 0), 50.0, "no step given: the angle itself")
        self.assertEqual(round(360.0 / gd.SWEEP_QUANTUM), 20, "about twenty steps a turn")

    def test_flux_lamps_carry_real_db_thresholds(self):
        self.assertEqual(gd.flux_thresholds(6.0), [1.2, 2.4, 3.6, 4.8, 6.0])
        label = gd.flux_db_label(2.3, 6.0)
        self.assertIn("NOW 2.3 dB", label)
        self.assertIn("1.2 2.4 3.6 4.8 6 dB", label)
        self.assertIn("--", gd.flux_db_label(float("nan"), 6.0))

    def test_a_trace_fills_down_to_its_baseline(self):
        self.assertEqual(gd.fill_to_baseline([(10, 5), (20, 8)], 40),
                         [(10, 5), (20, 8), (20, 40), (10, 40)])
        self.assertEqual(gd.fill_to_baseline([], 40), [])

    def test_the_arrivals_readout_is_split_flap_cards_one_per_digit(self):
        cards = gd.flap_cards("12", 0, 0, 100, 40)
        self.assertEqual([ch for *_r, ch in cards], ["1", "2"])
        self.assertEqual(len(cards), 2)
        for cx, cy, cw, ch, _char in cards:
            self.assertEqual((cy, ch), (0, 40))
            self.assertLessEqual(cx + cw, 100)
        self.assertEqual(len(gd.flap_cards("--", 0, 0, 100, 40)), 2)

    def test_visitors_are_plotted_on_an_age_axis_now_at_the_right(self):
        marks = gd.age_axis([0.0, 60.0, 30.0], 0, 0, 100, 40, window=60.0)
        self.assertEqual([round(f, 1) for _x, _y, f in marks], [1.0, 0.0, 0.5])
        self.assertEqual(marks[0][0], 99, "just-heard is at the right edge")
        self.assertEqual(marks[1][0], 0, "a full window ago is at the left edge")
        self.assertEqual(gd.age_axis([None, "x"], 0, 0, 100, 40, 60.0), [], "no device is invented")

    def test_the_needle_afterimage_is_the_previous_real_readings_newest_first(self):
        self.assertEqual(gd.afterimage([0.5]), [], "one reading leaves no ghost")
        self.assertEqual(gd.afterimage([0.1, 0.4, 0.7, 0.9]), [0.7, 0.4, 0.1])
        self.assertEqual(gd.afterimage([0.1, 0.4, 0.7, 0.9], most=2), [0.7, 0.4])
        self.assertEqual(gd.afterimage([0.3, 0.3, 0.3, 0.9]), [0.3], "a steady run leaves one ghost, not three")
        self.assertEqual(gd.afterimage([None, 0.4, 0.9]), [0.4], "non-numbers are skipped")

    def test_cold_spots_falls_back_to_strength_bars_when_the_sky_is_not_known(self):
        self.assertTrue(gd.sky_positions_known([[1, 2, 30.0]]))
        self.assertFalse(gd.sky_positions_known([[None, None, 30.0]]), "a replay keeps no positions")
        self.assertFalse(gd.sky_positions_known([]))
        bars = gd.strength_bars([[None, None, 25.0], [None, None, 50.0]], 0, 0, 100, 40, full=50.0)
        self.assertEqual([round(k, 2) for *_r, k in bars], [0.5, 1.0])
        self.assertEqual(len(bars), 2)
        for bx, by, bw, bh, _k in bars:
            self.assertLessEqual(by + bh, 40)
            self.assertLessEqual(bx + bw, 100)
        self.assertEqual(gd.strength_bars([], 0, 0, 100, 40), [])



class AtmosphereAndOnboardingLayoutTests(unittest.TestCase):
    def test_the_step_pips_show_which_step_you_are_on(self):
        pips = gd.step_pips(1, 3, 100, 6)
        self.assertEqual(len(pips), 3)
        self.assertEqual([on for _x, _y, _s, on in pips], [False, True, False])
        self.assertTrue(all(b[0] > a[0] for a, b in zip(pips, pips[1:])))
        self.assertEqual([on for _x, _y, _s, on in gd.step_pips(0, 3, 0, 0)], [True, False, False])

    def test_step_two_columns_hold_each_group_within_the_area(self):
        w, h = 1264, 560
        cols = gd.group_layout(w, h, [4, 2, 3])
        self.assertEqual([len(cards) for _head, cards in cols], [4, 2, 3])
        last_right = -1
        for head, cards in cols:
            hx, hy, hw, hh = head
            self.assertGreaterEqual(hx, last_right)                                  # columns do not overlap
            last_right = hx + hw
            self.assertLessEqual(hx + hw, w)
            for cx, cy, cw, ch in cards:
                self.assertGreaterEqual(cy, hh)                                      # cards sit under the header
                self.assertLessEqual(cy + ch, h)
                self.assertLessEqual(cx + cw, w)
                self.assertGreaterEqual(ch, 44)

    def test_the_vignette_darkens_the_four_corners_and_stacks_toward_them(self):
        w, h = 1264, 700
        steps = 5
        rects = gd.vignette_steps(w, h, steps=steps)
        self.assertEqual(len(rects), 4 * steps)
        for x, y, rw, rh, a in rects:
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + rw, w)
            self.assertLessEqual(y + rh, h)
            self.assertEqual(rw, rh)                                                 # square
            self.assertGreater(a, 0)
        corners = {(0, 0), (w, 0), (0, h), (w, h)}                                   # every layer touches a corner
        for x, y, rw, rh, _a in rects:
            touched = {(x, y), (x + rw, y), (x, y + rh), (x + rw, y + rh)}
            self.assertTrue(touched & corners)
        self.assertEqual(gd.vignette_steps(0, 0), [])

    def test_the_bevel_is_dark_top_left_and_light_bottom_right_inside_the_bezel(self):
        dark, light = gd.bevel_edges(10, 20, 200, 100)
        self.assertEqual(len(dark), 2)
        self.assertEqual(len(light), 2)
        (dt, dl) = dark
        self.assertEqual(dt[1], dl[1])                                               # top line and left line share a corner
        self.assertEqual(dt[0], dl[0])
        self.assertGreater(dt[0], 10)                                                # inset inside the bezel
        bottom, right = light
        self.assertGreater(bottom[1], dt[1])
        self.assertEqual(gd.bevel_edges(0, 0, 3, 3), ([], []))                       # too small for a bevel

    def test_four_screws_sit_in_the_tile_corners(self):
        screws = gd.screws(0, 0, 200, 120)
        self.assertEqual(len(screws), 4)
        xs = sorted({cx for cx, _cy, _r in screws})
        ys = sorted({cy for _cx, cy, _r in screws})
        self.assertEqual(len(xs), 2)
        self.assertEqual(len(ys), 2)
        for cx, cy, rad in screws:
            self.assertGreater(cx - rad, -1)
            self.assertLess(cx + rad, 201)
            self.assertGreater(rad, 0)

if __name__ == "__main__":
    unittest.main()



