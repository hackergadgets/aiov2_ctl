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
    def test_a_main_tile_has_a_head_a_well_a_big_readout_and_the_caption(self):
        lay = gd.main_layout(0, 0, 750, 440, readout_chars=6)
        wx, wy, ww, wh = lay["well"]
        rx, ry, rw, big = lay["readout"]
        cx, cy, cw, lines = lay["caption"]
        self.assertEqual((big, lines), (64, 4))
        self.assertGreaterEqual(wh, 200, "room for a proper instrument")
        self.assertLess(lay["head"][1] + 24, wy)
        self.assertLessEqual(wy + wh, ry)
        self.assertLessEqual(ry + big, cy)
        self.assertLessEqual(cy + lines * 18, 440)
        self.assertEqual(gd.main_layout(0, 0, 750, 440, readout_chars=40)["readout"][3], 32, "a long readout is smaller")
        self.assertEqual(gd.main_layout(0, 0, 750, 300, 6)["readout"][3], 32)
        marked = gd.main_layout(0, 0, 750, 440, 6, marked=True)
        self.assertEqual(marked["well"][1], wy + 20, "a replay's mark has its own line")
        self.assertEqual(marked["well"][1] + marked["well"][3], wy + wh)

    def test_a_small_tile_has_a_square_face_a_name_a_number_and_a_caption(self):
        for h, lines in ((99, 2), (140, 5), (216, 9)):
            lay = gd.mini_layout(760, 0, 504, h)
            fx, fy, fw, fh = lay["face"]
            self.assertEqual(fw, fh)
            self.assertLessEqual(fy + fh, h)
            self.assertGreaterEqual(fw, 80)
            self.assertGreater(lay["name"][0], fx + fw)
            self.assertGreaterEqual(lay["name"][2], 330, "the name and the 32 pixel number fit side by side")
            self.assertEqual(lay["caption"][3], lines)
            self.assertLessEqual(lay["caption"][1] + lay["caption"][3] * 18, h)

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


if __name__ == "__main__":
    unittest.main()

