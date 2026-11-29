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
        for table in (pixel.PALETTES, pixel.CONTRAST_PALETTES):
            for mode in ("dark", "light"):
                yield mode, table[mode]

    def test_the_ramp_is_built_from_the_theme_and_the_feature_colour(self):
        for mode, pal in self.palettes():
            ramp = gd.heat_ramp(pal, mode == "light")
            whole = screensaver.ramp(pal["bg"], pal["accent"], pal["accent2"], 30)
            self.assertEqual(ramp[:11], whole[1:12], "the rising part is the screensaver's own ramp")
            self.assertIn(pal["accent"], ramp)
            self.assertIn(pal["accent2"], ramp)
            self.assertEqual(len(ramp), 16)

    def test_another_feature_colour_gives_another_ramp(self):
        pal = dict(pixel.PALETTES["dark"], accent="#3366ff", accent2="#33ddaa")
        ramp = gd.heat_ramp(pal)
        self.assertIn("#3366ff", ramp)
        self.assertNotIn(pixel.PALETTES["dark"]["accent"], ramp)

    def test_the_top_of_the_scale_stands_out_from_the_page_in_every_theme(self):
        for mode, pal in self.palettes():
            ramp = gd.heat_ramp(pal, mode == "light")
            self.assertGreater(abs(luminance(ramp[-1]) - luminance(pal["bg"])), 0.5, (mode, ramp[-1]))
            self.assertEqual(gd.colours(pal, mode == "light")["bg"], pal["bg"])

    def test_heat_picks_along_the_ramp(self):
        ramp = ["#000000", "#555555", "#aaaaaa", "#ffffff"]
        self.assertEqual([gd.heat(k, ramp) for k in (-1, 0, 0.3, 0.6, 1, 9, float("nan"))],
                         ["#000000", "#000000", "#555555", "#aaaaaa", "#ffffff", "#ffffff", "#000000"])
        self.assertEqual(gd.heat(0.5, []), "#808080")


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

