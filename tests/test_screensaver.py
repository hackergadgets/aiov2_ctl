"""The screensavers' plain parts (ops_gui/screensaver.py). No screen is needed."""
import colorsys
import random
import unittest

from ops_gui import screensaver as ss


class WhenTests(unittest.TestCase):
    def test_it_is_off_unless_switched_on(self):
        self.assertFalse(ss.due(10_000, False, 1))
        self.assertFalse(ss.due(10_000, None, 1))

    def test_it_comes_on_after_the_chosen_wait_and_not_before(self):
        self.assertFalse(ss.due(299, True, 5))
        self.assertTrue(ss.due(300, True, 5))
        self.assertTrue(ss.due(60, True, 1))

    def test_a_wait_that_is_not_one_of_the_choices_falls_back_to_the_usual(self):
        for odd in (None, "soon", 0, 7, -1):
            self.assertEqual(ss.minutes_of(odd), ss.DEFAULT_MINUTES, odd)
        self.assertEqual(ss.minutes_of("10"), 10)
        self.assertFalse(ss.due(60, True, 0), "a wait of nothing would cover the app for ever")

    def test_an_unknown_screensaver_falls_back_to_the_usual(self):
        self.assertEqual(ss.kind_of("fireworks"), ss.DEFAULT_KIND)
        self.assertEqual(ss.kind_of(None), ss.DEFAULT_KIND)
        for key, _name in ss.KINDS:
            self.assertEqual(ss.kind_of(key), key)

    def test_there_is_a_mandelbrot_and_a_system_one(self):
        keys = [k for k, _ in ss.KINDS]
        self.assertIn("mandelbrot", keys)
        self.assertIn("system", keys)
        self.assertEqual(len(keys), len(set(keys)))

    def test_pointer_movement_counts_only_after_a_moment_and_only_if_it_is_real(self):
        self.assertFalse(ss.moved_enough((100, 100), (300, 300), 0.2), "showing it can itself move the pointer")
        self.assertFalse(ss.moved_enough((100, 100), (102, 101), 5.0), "a twitch")
        self.assertTrue(ss.moved_enough((100, 100), (120, 100), 5.0))
        self.assertFalse(ss.moved_enough(None, (120, 100), 5.0))


class SignalsTests(unittest.TestCase):
    KEYS = ["wifi", "bt", "mesh", "gps"]

    def test_it_is_one_of_the_kinds(self):
        self.assertEqual(dict(ss.KINDS)["signals"], "Signals")
        self.assertEqual(ss.kind_of("signals"), "signals")

    def test_all_four_bands_are_always_there_in_a_fixed_order(self):
        for sources in (None, {}, "junk", {"gps": [{"ss": 30}]}, {"gps": [{"ss": 30}], "wifi": [{"rssi": -60}], "bt": []}):
            self.assertEqual([b["key"] for b in ss.signal_bands(sources)], self.KEYS, sources)

    def test_a_source_that_is_not_there_is_off_and_one_with_nothing_usable_has_heard_nothing(self):
        bands = {b["key"]: b for b in ss.signal_bands(
            {"wifi": [], "bt": [{"rssi": None}, {"rssi": "strong"}, "junk"], "mesh": None, "gps": [{"ss": 20}]})}
        self.assertEqual({k: b["state"] for k, b in bands.items()},
                         {"wifi": "nothing", "bt": "nothing", "mesh": "off", "gps": "heard"})
        self.assertEqual(bands["bt"]["bars"], [])
        self.assertEqual(bands["mesh"]["caption"], "MESH")

    def test_nothing_heard_is_told_apart_from_something(self):
        for empty in (None, {}, {"wifi": [], "bt": None}, {"wifi": [{"rssi": None}, {"rssi": "strong"}, "junk"]}):
            self.assertTrue(ss.nothing_heard(ss.signal_bands(empty)), empty)
        self.assertFalse(ss.nothing_heard(ss.signal_bands({"mesh": [{"snr": 0}]})))
        self.assertEqual(ss.signal_layout([], 1280, 720, 0.0), {})

    def test_the_sdr_is_never_drawn(self):
        self.assertTrue(ss.nothing_heard(ss.signal_bands({"sdr": [{"rssi": -40, "ss": 40, "snr": 5}]})))

    def test_strengths_are_clamped_to_nought_and_one(self):
        bars = ss.signal_bands({"wifi": [{"rssi": -120}, {"rssi": -100}, {"rssi": -65}, {"rssi": -30}, {"rssi": -10}]})[0]["bars"]
        self.assertEqual(bars, [1.0, 1.0, 0.5, 0.0, 0.0])
        self.assertEqual(ss.strength(25, 0, 50), 0.5)
        self.assertIsNone(ss.strength(True, 0, 50))
        self.assertIsNone(ss.strength(float("nan"), 0, 50))
        self.assertEqual(ss.signal_bands({"mesh": [{"snr": 99}]})[2]["bars"], [1.0])

    def test_captions_give_an_honest_count_and_nothing_but_strength(self):
        bands = ss.signal_bands({"wifi": [{"rssi": -50}] * 12, "bt": [{"rssi": -50}], "gps": [{"ss": 20}, {"ss": None}]})
        self.assertEqual([b["caption"] for b in bands], ["WI-FI  12 NETWORKS", "BLUETOOTH  1 DEVICE", "MESH", "GPS  1 SATELLITE"])
        layout = ss.signal_layout(bands, 1280, 696, 0.0)
        words = [b["caption"][2] for b in layout["bands"]] + [b["note"][2] for b in layout["bands"] if b["note"]]
        for text in words:
            for word in ("METRE", "AWAY", "PERSON", "NEAR", "FAR", "NORTH", "MOVING"):
                self.assertNotIn(word, text)

    def test_the_bars_are_strongest_first_and_the_order_is_stable(self):
        items = [{"id": "b", "rssi": -60}, {"id": "a", "rssi": -60}, {"id": "c", "rssi": -40}]
        one = ss.signal_bands({"bt": items})
        two = ss.signal_bands({"bt": list(reversed(items))})
        self.assertEqual(one, two)
        self.assertEqual(one[1]["bars"][0], ss.strength(-40, -100, -30))

    def test_the_table_text_gives_its_number(self):
        self.assertEqual(ss.dbm_of("-50 dBm"), -50.0)
        self.assertIsNone(ss.dbm_of("-"))
        self.assertIsNone(ss.dbm_of(None))

    def test_bars_are_as_wide_as_fit_between_the_least_and_the_most(self):
        self.assertEqual(ss.fit_bars(17, 1080), (17, ss.SIGNAL_MAX_BAR), "few things: wide bars")
        shown, w = ss.fit_bars(60, 1080)
        self.assertEqual(shown, 60)
        self.assertTrue(ss.SIGNAL_MIN_BAR <= w < ss.SIGNAL_MAX_BAR)
        self.assertLessEqual(60 * (w + ss.SIGNAL_GAP) - ss.SIGNAL_GAP, 1080)
        self.assertGreater(61 * (w + 1 + ss.SIGNAL_GAP) - ss.SIGNAL_GAP, 1080, "and no narrower than need be")
        shown, w = ss.fit_bars(500, 1080)
        self.assertEqual(w, ss.SIGNAL_MIN_BAR)
        self.assertEqual(shown, 1084 // (ss.SIGNAL_MIN_BAR + ss.SIGNAL_GAP))
        self.assertEqual(ss.fit_bars(0, 1080), (0, 0))
        self.assertEqual(ss.fit_bars(5, 3), (0, 0))

    def test_the_bars_of_a_band_span_its_width(self):
        bands = ss.signal_bands({"wifi": [{"id": i, "rssi": -100 + i} for i in range(60)]})
        band = ss.signal_layout(bands, 1280, 696, 0.0)["bands"][0]
        x0, _, w0, _ = band["baseline"]
        first, last = band["bars"][0], band["bars"][-1]
        self.assertEqual(first[0], x0)
        self.assertGreater(last[0] + last[2], x0 + w0 - ss.SIGNAL_SCALE - 60, "the bars reach across the band")
        self.assertLessEqual(last[0] + last[2], x0 + w0 - ss.SIGNAL_SCALE, "and leave the scale its room")

    def test_many_more_than_fit_show_the_strongest_and_say_so(self):
        bands = ss.signal_bands({"wifi": [{"id": i, "rssi": -100 + i % 70} for i in range(140)], "gps": [{"ss": 40}]})
        layout = ss.signal_layout(bands, 1280, 696, 0.0)
        wifi = layout["bands"][0]
        shown = len(wifi["bars"])
        self.assertLess(shown, 140)
        self.assertEqual(wifi["caption"][2], f"WI-FI  140 NETWORKS, STRONGEST {shown} SHOWN")
        self.assertEqual([k for *_, k in wifi["bars"]], bands[0]["bars"][:shown])
        self.assertEqual(layout["bands"][3]["caption"][2], "GPS  1 SATELLITE")

    def test_everything_stays_on_the_screen_whenever_it_is(self):
        bands = ss.signal_bands({"wifi": [{"id": i, "rssi": -100 + i % 70} for i in range(2000)], "bt": [{"rssi": -30}] * 25,
                                 "mesh": [{"snr": 12}], "gps": [{"ss": 0}]})
        pitch = ss.SIGNAL_SEGMENT + ss.SIGNAL_SEGMENT_GAP
        for t in (0.0, 13.7, 100.0, 1e6):
            layout = ss.signal_layout(bands, 1280, 696, t)
            for band in layout["bands"]:
                x, y, w, h = band["baseline"]
                self.assertTrue(0 <= x and x + w <= 1280 and 0 <= y and y + h <= 696)
                for sx, sy, sw, _text in band["scale"]:
                    self.assertTrue(0 <= sx and sx + sw <= 1280 and 0 <= sy and sy + 16 <= 696)
                xs = [bx for bx, *_ in band["bars"]]
                self.assertEqual(xs, sorted(set(xs)), "in order and no two in one place")
                for bx, base, bw, on, k in band["bars"]:
                    self.assertTrue(0 <= bx and bx + bw <= 1280 and base <= 696, (t, bx, bw))
                    self.assertTrue(1 <= on <= band["segments"])
                    self.assertGreaterEqual(base - on * pitch, band["caption"][1] + 24, "below its caption")
                for (a, *_), (b, *_) in zip(band["bars"], band["bars"][1:]):
                    self.assertGreaterEqual(b - a, ss.SIGNAL_MIN_BAR + ss.SIGNAL_GAP)

    def test_the_bands_stack_without_overlapping_and_stronger_bars_light_more_blocks(self):
        bands = ss.signal_bands({"wifi": [{"rssi": -30}, {"rssi": -90}], "bt": [{"rssi": -50}]})
        layout = ss.signal_layout(bands, 1280, 696, 0.0)["bands"]
        for upper, lower in zip(layout, layout[1:]):
            self.assertLess(upper["baseline"][1] + upper["baseline"][3], lower["caption"][1])
        lit = [on for _, _, _, on, _ in layout[0]["bars"]]
        self.assertGreater(lit[0], lit[1])
        self.assertEqual(lit[0], layout[0]["segments"])
        self.assertEqual(ss.segments_lit(0.0, 14), 1, "even the weakest shows")
        self.assertEqual(ss.segments_lit(0.5, 14), 7)

    def test_the_whole_picture_drifts_but_the_bars_keep_their_order_and_spacing(self):
        bands = ss.signal_bands({"wifi": [{"id": i, "rssi": -50 - i} for i in range(5)]})
        offsets, shapes = set(), set()
        for t in range(0, 600, 10):
            layout = ss.signal_layout(bands, 1280, 696, t)
            dx, dy = layout["offset"]
            self.assertTrue(0 <= dx <= 2 * ss.SIGNAL_WANDER and 0 <= dy <= 2 * ss.SIGNAL_WANDER)
            offsets.add((dx, dy))
            bars = layout["bands"][0]["bars"]
            shapes.add(tuple((x - bars[0][0], k) for x, _, _, _, k in bars))
        self.assertGreater(len(offsets), 10)
        self.assertEqual(len(shapes), 1, "only the place changes, never the order")

    def test_the_scale_ends_come_from_the_sources_so_they_match_the_scaling(self):
        layout = ss.signal_layout(ss.signal_bands({}), 1280, 696, 0.0)["bands"]
        for band, (key, _t, _o, _m, _f, lo, hi, unit) in zip(layout, ss.SIGNAL_SOURCES):
            self.assertEqual(band["key"], key)
            self.assertEqual(band["scale"][0][3], f"{hi:g} {unit}")
            self.assertEqual(band["scale"][1][3], f"{lo:g}")
        self.assertEqual(ss.scale_text(-100.0, -30.0, "dBm"), ("-100", "-30 dBm"))
        self.assertEqual(ss.scale_text(0.0, 50.0, "dB-Hz"), ("0", "50 dB-Hz"))

    def test_when_nothing_is_heard_the_bands_are_dim_and_empty_with_one_message(self):
        layout = ss.signal_layout(ss.signal_bands({"wifi": [], "bt": None}), 1280, 696, 0.0)
        self.assertEqual([b["key"] for b in layout["bands"]], self.KEYS)
        for band in layout["bands"]:
            self.assertTrue(band["dim"])
            self.assertEqual(band["bars"], [])
            self.assertIsNone(band["note"], "the one message says it")
        x, y, w, text = layout["message"]
        self.assertEqual(text, "NOTHING BEING RECEIVED")
        self.assertLessEqual(abs(x + w / 2 - 640), ss.SIGNAL_WANDER, "centred")
        tops = [b["caption"][1] for b in layout["bands"]]
        self.assertTrue(tops[1] < y < tops[2] - 24, "in an empty room, not over a title")
        moved = ss.signal_layout(ss.signal_bands({}), 1280, 696, 200.0)
        self.assertNotEqual(moved["message"][:2], (x, y), "and it drifts")

    def test_a_band_with_nothing_says_whether_it_is_listening(self):
        layout = ss.signal_layout(ss.signal_bands({"wifi": [{"rssi": -50}], "bt": [], "gps": [{"ss": "x"}]}), 1280, 696, 0.0)
        self.assertIsNone(layout["message"])
        notes = [b["note"][2] if b["note"] else None for b in layout["bands"]]
        self.assertEqual(notes, [None, "NOTHING HEARD", "NOT LISTENING", "NOTHING HEARD"])
        self.assertEqual([b["dim"] for b in layout["bands"]], [False, True, True, True])

    def test_blocks_run_from_the_partner_colour_up_to_the_feature_colour_and_weak_bars_are_dimmer(self):
        bg, low, high = "#000000", "#ff8a00", "#4c8dff"
        self.assertEqual(ss.segment_colour(0, 14, 1.0, bg, low, high), low)
        self.assertEqual(ss.segment_colour(13, 14, 1.0, bg, low, high), high)
        self.assertEqual(ss.segment_colour(0, 1, 1.0, bg, low, high), high)
        bright = lambda c: sum(int(c[i:i + 2], 16) for i in (1, 3, 5))
        self.assertLess(bright(ss.segment_colour(0, 14, 0.0, bg, low, high)), bright(low))
        self.assertGreater(bright(ss.segment_colour(0, 14, 0.0, bg, low, high)), 0, "dim, never gone")
        for i in range(14):
            self.assertRegex(ss.segment_colour(i, 14, i / 13, bg, low, high), r"^#[0-9a-f]{6}$")

    def test_a_tiny_screen_gets_nothing_rather_than_an_error(self):
        self.assertEqual(ss.signal_layout(ss.signal_bands({"wifi": [{"rssi": -50}]}), 40, 40, 0.0), {})
        self.assertEqual(ss.signal_layout(ss.signal_bands({"wifi": [{"rssi": -50}]}), 1280, 120, 0.0), {})


class StarInkTests(unittest.TestCase):
    def test_most_stars_are_plain_and_some_take_the_feature_colour_and_its_partner(self):
        inks = [ss.star_ink(i, "#ffffff", "#4c8dff", "#ff8a00") for i in range(240)]
        self.assertEqual(inks.count("#4c8dff"), 60, "one in four")
        self.assertEqual(inks.count("#ff8a00"), 20, "one in twelve")
        self.assertEqual(inks.count("#ffffff"), 160)
        self.assertEqual(ss.star_ink(1, "t", "a", "b"), "t")


class MandelbrotTests(unittest.TestCase):
    def test_points_in_the_set_never_leave_and_points_far_outside_leave_at_once(self):
        self.assertEqual(ss.smooth(0.0, 0.0, 50), -1.0)
        self.assertEqual(ss.smooth(-1.0, 0.0, 50), -1.0)
        self.assertLess(ss.smooth(2.5, 2.5, 50), 4)
        self.assertGreaterEqual(ss.smooth(2.5, 2.5, 50), 0.0)
        self.assertLess(ss.smooth(0.5, 0.5, 50), 10)

    def test_the_count_changes_evenly_so_there_are_no_bands(self):
        # along a line running away from the set the whole-number count falls in steps; this one falls evenly
        values = [ss.smooth(0.30 + i * 0.002, 0.0, 400) for i in range(200)]
        self.assertTrue(all(v >= 0 for v in values))
        self.assertTrue(any(v != int(v) for v in values), "it has a fraction")
        steps = [a - b for a, b in zip(values, values[1:])]
        self.assertTrue(all(step > 0 for step in steps), "always falling, never flat then a jump")
        self.assertLess(max(steps[100:]), 0.5)

    def test_the_dive_starts_from_the_whole_set_and_ends_on_its_target(self):
        for target in ss.TARGETS:
            cx, cy, span = ss.view(0, target)
            self.assertAlmostEqual(span, ss.START_SPAN)
            self.assertLess(cx - span / 2, -1.9, "all but the very tip of the set is in the first picture")
            self.assertGreater(cx + span / 2, 0.47, "and so is its right edge")
            cx, cy, span = ss.view(40, target)
            self.assertLess(abs(cx - target[0]), span / 2, "the target is still in a deep picture")
            self.assertLess(abs(cy - target[1]), span * 9 / 16 / 2)

    def test_each_level_is_closer_and_looks_harder_within_a_cap(self):
        spans = [ss.view(n, ss.TARGETS[0])[2] for n in range(60)]
        self.assertEqual(spans, sorted(spans, reverse=True))
        self.assertEqual(spans[0], ss.START_SPAN, "the dive starts from the whole set")
        self.assertGreater(ss.limit_for(20), ss.limit_for(0), "more steps the deeper it goes")
        self.assertEqual(ss.limit_for(0), 48)
        self.assertLessEqual(ss.limit_for(10 ** 6), ss.ITER_CAP, "but never past the cap, so it stays affordable")
        self.assertEqual(ss.limit_for(10 ** 6), ss.ITER_CAP)

    def test_every_picture_lies_inside_the_one_before_so_magnifying_never_shows_an_edge(self):
        cols, rows = 640, 360
        for target in ss.TARGETS:
            for level in range(40):
                for part in (0.0, 0.25, 0.5, 0.75, 1.0):
                    x, y, w, h = ss.window_in(ss.view(level, target), ss.view(level + part, target), cols, rows)
                    self.assertGreaterEqual(x, -1e-6, (target, level, part))
                    self.assertGreaterEqual(y, -1e-6, (target, level, part))
                    self.assertLessEqual(x + w, cols + 1e-6, (target, level, part))
                    self.assertLessEqual(y + h, rows + 1e-6, (target, level, part))

    def test_a_picture_seen_from_its_own_view_is_the_whole_picture(self):
        v = ss.view(7, ss.TARGETS[1])
        self.assertEqual(ss.window_in(v, v, 640, 360), (0.0, 0.0, 640.0, 360.0))
        self.assertEqual(ss.placed((0.0, 0.0, 640.0, 360.0), 640, 360, 1280, 720),
                         ((0.0, 0.0, 640.0, 360.0), (0.0, 0.0, 1280.0, 720.0)))

    def test_a_window_that_runs_off_the_picture_is_cut_down_and_so_is_its_place_on_screen(self):
        take, put = ss.placed((-64.0, 0.0, 640.0, 360.0), 640, 360, 1280, 720)
        self.assertEqual(take, (0.0, 0.0, 576.0, 360.0))
        self.assertEqual(put, (128.0, 0.0, 1152.0, 720.0))
        self.assertIsNone(ss.placed((700.0, 0.0, 100.0, 50.0), 640, 360, 1280, 720))
        self.assertIsNone(ss.placed((0.0, 0.0, 0.0, 0.0), 640, 360, 1280, 720))

    def test_the_zoom_is_steady_and_waits_one_step_past_the_newest_picture(self):
        self.assertAlmostEqual(ss.glide(3.0, ss.SECONDS_PER_LEVEL / 2, 3), 3.5)
        self.assertEqual(ss.glide(3.9, ss.SECONDS_PER_LEVEL, 3), 4.0, "it waits there for the next picture")
        self.assertEqual(ss.glide(4.0, 1.0, 3), 4.0)

    def test_every_target_is_on_the_edge_where_there_is_something_to_see(self):
        for target in ss.TARGETS:
            cx, cy, span = ss.view(12, target)
            counts = {int(n) for y in range(0, 24, 3) for n in ss.smooth_row(y, 32, 24, cx, cy, span, ss.limit_for(12))}
            self.assertGreater(len(counts), 6, target)

    def test_a_row_is_one_number_per_point_and_the_picture_is_symmetrical_on_the_real_axis(self):
        top = ss.smooth_row(2, 40, 30, -0.6, 0.0, 3.4, 60)
        bottom = ss.smooth_row(27, 40, 30, -0.6, 0.0, 3.4, 60)
        self.assertEqual(len(top), 40)
        self.assertEqual(top, bottom)

    def test_numpy_works_out_the_same_picture(self):
        np = ss.numpy_or_none()
        if np is None:
            self.skipTest("numpy is not installed")
        cx, cy, span = ss.view(9, ss.TARGETS[0])
        fast = ss.smooth_rows_np(np, 3, 9, 48, 27, cx, cy, span, 120)
        self.assertEqual(fast.shape, (6, 48))
        for i, y in enumerate(range(3, 9)):
            for got, want in zip(fast[i].tolist(), ss.smooth_row(y, 48, 27, cx, cy, span, 120)):
                self.assertAlmostEqual(got, want, places=9)

    def test_working_a_picture_out_covers_every_row_rests_between_strips_and_stops_when_told(self):
        np = ss.numpy_or_none()
        if np is None:
            self.skipTest("numpy is not installed")
        got, rests, clock = [], [], iter(range(1000))
        job = (16, 10, ss.view(2, ss.TARGETS[0]), 30)
        done = ss.work_rows(np, job, lambda y, numbers: got.append((y, len(numbers))), lambda: True, duty=0.25,
                            strip=4, clock=lambda: float(next(clock)), sleep=rests.append)
        self.assertTrue(done)
        self.assertEqual(got, [(0, 4), (4, 4), (8, 2)])
        self.assertEqual(rests, [3.0, 3.0], "each strip took 1 on this clock, so it rests 3: a quarter of the time")
        got = []
        done = ss.work_rows(np, job, lambda y, numbers: got.append(y), lambda: len(got) < 1, strip=4, sleep=lambda s: None)
        self.assertFalse(done)
        self.assertEqual(got, [0])

    def test_the_set_is_the_background_colour_and_the_rest_cycles_through_the_ramp(self):
        colours = ss.ramp("#000000", "#4c8dff", "#ff8a00")
        self.assertEqual(colours[0], "#000000")
        self.assertIn("#4c8dff", colours)
        self.assertIn("#ff8a00", colours)
        for colour in colours:
            self.assertRegex(colour, r"^#[0-9a-f]{6}$")
        size = len(ss.ramp("#000000", "#4c8dff", "#ff8a00", ss.PALETTE))
        self.assertEqual(size, ss.PALETTE + 1)
        self.assertEqual(ss.colour_index(-1.0, size), 0, "the set")
        self.assertEqual(ss.colour_index(0.0, size), 1)
        self.assertEqual(ss.colour_index((size - 1) / ss.DENSITY, size), 1, "it wraps round")
        self.assertTrue(all(1 <= ss.colour_index(n / 7.0, size) < size for n in range(5000)))
        self.assertEqual(ss.colour_words(["#000000", "#4c8dff"]), [0xff000000, 0xff4c8dff])

    # The old screensaver stopped at a fixed depth, held, then jumped back out to the whole set at a new place.
    # That restart is gone: the dive now samples the real set until a float can no longer tell points apart,
    # then falls into seeded procedural detail and keeps falling, the zoom only ever growing. These tests hold
    # the new, continuous behaviour. The procedural field's own parts are in test_mandelbrot_procedural.
    def test_it_dives_far_deeper_than_the_old_fixed_depth_before_a_float_gives_out(self):
        self.assertFalse(ss.at_precision_floor(0), "the whole set is nowhere near the floor")
        self.assertFalse(ss.at_precision_floor(26), "the old restart depth is nowhere near it either")
        spans = [ss.span_at(n) for n in range(80)]
        self.assertEqual(spans, sorted(spans, reverse=True), "the view only ever shrinks")
        floor = next(n for n in range(200) if ss.at_precision_floor(n))
        self.assertGreater(floor, 60, "the real set is sampled far past the old fixed depth of 26")
        self.assertTrue(1e-15 <= ss.span_at(floor) <= 1e-12, "and the procedural hand-off is right at the float floor")

    def test_the_zoom_increases_steadily_until_the_next_picture_is_reached(self):
        zoom, dt = 0.0, ss.SECONDS_PER_LEVEL / 10
        seen = [zoom]
        for _ in range(12):                                 # shown at 0, next picture at 1, not yet finished
            zoom, action = ss.dive_step(zoom, dt, 0.0, 1.0, work_done=False)
            seen.append(zoom)
            self.assertEqual(action, "none")
        self.assertEqual(seen, sorted(seen), "it only ever moves inward")
        self.assertGreater(seen[-1], seen[0])
        self.assertLessEqual(max(seen), 1.0, "but never magnifies past the newest finished picture")
        zoom, action = ss.dive_step(1.0, dt, 0.0, 1.0, work_done=True)
        self.assertEqual(action, "advance", "once that picture is ready and reached, step on to it")

    def test_the_zoom_never_resets_at_the_procedural_hand_off(self):
        # Past the floor the next picture is procedural, one level deeper, and is reached by magnifying on into
        # it exactly like any other: there is no special 'handoff' that jumps the zoom back out. The depth only
        # ever grows, so the eye never sees it zoom back out.
        self.assertFalse(ss.enter_deep(26, False), "mid-dive, with detail, the real set keeps going")
        self.assertTrue(ss.enter_deep(70, False), "at the float floor it falls into procedural detail")
        self.assertTrue(ss.enter_deep(10, True), "and so it does the moment a picture goes flat, floor or not")
        floor = next(n for n in range(200) if ss.at_precision_floor(n))
        zoom, action = ss.dive_step(floor + 1.0, 0.1, float(floor), floor + 1.0, work_done=True)
        self.assertEqual(action, "advance", "the first procedural picture is stepped into, not jumped to")
        self.assertGreaterEqual(zoom, float(floor), "the zoom carries on from the depth it was at, never resetting")

    def test_every_target_is_an_edge_point_where_the_real_dive_has_detail_to_start_on(self):
        for target in ss.TARGETS:
            self.assertTrue(ss.on_boundary(*target), target)
        self.assertFalse(ss.on_boundary(0.0, 0.0), "deep inside the set there is nothing to see")
        self.assertFalse(ss.on_boundary(-0.5, 0.0), "the middle of the cardioid is not an edge")
        self.assertFalse(ss.on_boundary(2.0, 2.0), "well outside it there is nothing either")

    def test_the_working_set_stays_bounded_so_nothing_off_screen_is_kept(self):
        a, b, c, d = {"level": 1}, {"level": 2}, {"level": 3}, {"level": 4}
        self.assertEqual(ss.live_pictures(b, c, a), [b, c, a], "on screen, being worked out, fading out")
        for shown, work, fade in ((a, b, None), (a, b, a), (None, b, None), (a, None, None)):
            self.assertLessEqual(len(ss.live_pictures(shown, work, fade)), 3, (shown, work, fade))
        self.assertEqual(ss.live_pictures(a, a, a), [a], "the same picture in two roles is kept once")
        self.assertEqual(ss.live_pictures(None, None, None), [], "nothing clung to when there is nothing")
        # a long dive never grows the set: whatever the depth, only these few roles are ever live.
        self.assertEqual(len(ss.live_pictures({"level": 999}, {"level": 1000}, {"level": 998})), 3)


class StarTests(unittest.TestCase):
    def test_a_star_comes_closer_and_one_that_passes_starts_again_far_away(self):
        rng = random.Random(1)
        star = [0.1, 0.1, 0.5]
        ss.star_step(star, 1.0, rng)
        self.assertLess(star[2], 0.5)
        star = [0.1, 0.1, 0.03]
        ss.star_step(star, 1.0, rng)
        self.assertGreaterEqual(star[2], 0.6)

    def test_a_near_star_is_bigger_and_brighter_and_one_off_the_screen_is_not_drawn(self):
        far = ss.star_at([0.1, 0.1, 0.95], 1280, 696)
        near = ss.star_at([0.02, 0.02, 0.1], 1280, 696)
        self.assertGreater(near[2], far[2])
        self.assertGreater(near[3], far[3])
        self.assertIsNone(ss.star_at([0.9, 0.9, 0.1], 1280, 696))


class RainTests(unittest.TestCase):
    def test_drops_fall_and_start_again_above_the_top(self):
        rng = random.Random(2)
        drops = [{"col": 3, "y": 10.0, "speed": 10.0, "length": 5}, {"col": 5, "y": 60.0, "speed": 10.0, "length": 5}]
        ss.rain_step(drops, 44, 1.0, rng)
        self.assertEqual(drops[0]["y"], 20.0)
        self.assertEqual(drops[1]["col"], 5)
        self.assertLessEqual(drops[1]["y"], 0)

    def test_a_drop_is_brightest_at_its_head_and_only_its_cells_on_the_screen_are_drawn(self):
        cells = ss.drop_cells({"col": 0, "y": 2.4, "speed": 1, "length": 5}, 44)
        self.assertEqual([r for r, _ in cells], [2, 1, 0])
        self.assertEqual(cells[0][1], 1.0)
        self.assertGreater(cells[0][1], cells[-1][1])
        self.assertEqual(ss.drop_cells({"col": 0, "y": -3.0, "speed": 1, "length": 5}, 44), [])


class ClockTests(unittest.TestCase):
    def test_the_clock_stays_on_the_screen_and_never_stays_put(self):
        seen = set()
        for t in range(0, 4000, 7):
            x, y = ss.drift(t, 1280, 696, 520, 190)
            self.assertTrue(0 <= x <= 1280 - 520 and 0 <= y <= 696 - 190, (t, x, y))
            seen.add((x, y))
        self.assertGreater(len(seen), 300)

    def test_a_window_smaller_than_the_clock_does_not_send_it_off_the_edge(self):
        self.assertEqual(ss.drift(123, 400, 100, 520, 190), (0, 0))


class SystemTests(unittest.TestCase):
    def test_the_history_keeps_only_the_last_readings_and_fills_a_gap_with_the_last_one(self):
        h = []
        for v in range(200):
            ss.push(h, v, keep=50)
        self.assertEqual(len(h), 50)
        self.assertEqual(h[-1], 199.0)
        ss.push(h, None, keep=50)
        self.assertEqual(h[-1], 199.0)
        self.assertEqual(ss.push([], None), [0.0])

    def test_the_graph_puts_the_newest_reading_at_the_right_and_keeps_inside_its_box(self):
        pts = ss.graph_points([0, 50, 100, 250], 0, 100, 400, 100)
        self.assertEqual(pts[-1], (400, 0))                    # over the top is held at the top
        self.assertEqual([y for _, y in pts[:3]], [100, 50, 0])
        self.assertEqual([x for x, _ in pts], sorted(x for x, _ in pts))
        self.assertEqual(ss.graph_points([], 0, 100, 400, 100), [])
        self.assertEqual(ss.graph_points([1, 2], 5, 5, 400, 100), [])

    def test_a_bar_lights_in_proportion_and_a_missing_reading_lights_nothing(self):
        self.assertEqual(ss.lit(50, 100, 40), 20)
        self.assertEqual(ss.lit(100, 100, 40), 40)
        self.assertEqual(ss.lit(130, 100, 40), 40)
        self.assertEqual(ss.lit(None, 100, 40), 0)
        self.assertEqual(ss.lit(-5, 100, 40), 0)


class WakingTests(unittest.TestCase):
    """What the window does with it is in app.py; these hold the lines that matter."""

    def test_the_key_or_button_that_wakes_the_app_does_nothing_else(self):
        import inspect
        from ops_gui import app
        source = inspect.getsource(app)
        self.assertIn("return lambda *a: fn() if self.shortcuts_live() else None", source)
        # the guard still refuses while typing or the screensaver blocks: shortcuts_live is fed both
        self.assertIn("self.typing(), self.saver_blocks(), getattr(self, \"nav_sending\", False))", source)
        self.assertIn("if self.saver_wake():", source[source.index("def act(self, action)"):][:300])
        self.assertIn("QEvent.Type.ShortcutOverride", source)

    def test_it_never_switches_a_rail_or_saves_anything_itself(self):
        import inspect
        text = inspect.getsource(ss)
        for word in ("toggle_rail", "subprocess", "save_settings", "aiov2_ctl"):
            self.assertNotIn(word, text)


class WifiHeardTests(unittest.TestCase):
    def test_the_ordinary_scans_networks_are_heard_as_well_as_the_surveys(self):
        scan = [{"bssid": "AA:BB:CC:00:00:01", "signal_dbm": -60}, {"bssid": "aa:bb:cc:00:00:02", "signal_dbm": -75}]
        self.assertEqual(ss.wifi_heard(None, scan), [{"id": "aa:bb:cc:00:00:01", "rssi": -60},
                                                     {"id": "aa:bb:cc:00:00:02", "rssi": -75}])
        bands = ss.signal_bands({"wifi": ss.wifi_heard(None, scan)})
        self.assertEqual(bands[0]["caption"], "WI-FI  2 NETWORKS")

    def test_a_network_in_both_is_counted_once_with_the_surveys_reading(self):
        survey = [{"bssid": "aa:bb:cc:00:00:01", "signal": "-48 dBm"}]
        scan = [{"bssid": "AA:BB:CC:00:00:01", "signal_dbm": -60}, {"bssid": "aa:bb:cc:00:00:03", "signal_dbm": -80}]
        self.assertEqual(ss.wifi_heard(survey, scan), [{"id": "aa:bb:cc:00:00:01", "rssi": -48.0},
                                                       {"id": "aa:bb:cc:00:00:03", "rssi": -80}])

    def test_rows_without_a_reading_or_an_address_are_left_out(self):
        self.assertEqual(ss.wifi_heard([{"bssid": "x", "signal": ""}, {"signal": "-50 dBm"}, "junk"],
                                       [{"bssid": "y"}, {"bssid": "z", "signal_dbm": True}, None]), [])
        self.assertEqual(ss.wifi_heard(None, None), [])



class MandelPaletteTests(unittest.TestCase):
    """The Mandelbrot dive's own palette (ss.mandel_palette): themed to the accent, yet vivid and ranged.

    Measured independently of the module's own helpers, by converting each colour to HSV/luminance here."""

    @staticmethod
    def _comps(hexcol):
        r, g, b = (int(hexcol[i:i + 2], 16) / 255.0 for i in (1, 3, 5))
        h, s, v = colorsys.rgb_to_hsv(r, g, b)
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        chroma = max(r, g, b) - min(r, g, b)
        return h * 360.0, s, v, lum, chroma

    @staticmethod
    def _hue_gap(ha, hb):
        d = abs(ha - hb) % 360.0
        return min(d, 360.0 - d)

    def _measure(self, accent, accent2):
        pal = ss.mandel_palette(accent, accent2, ss.PALETTE)
        self.assertGreater(len(pal), 200, "a full ring of colours plus the set")
        for c in pal:
            self.assertRegex(c, r"^#[0-9a-f]{6}$")
        comps = [self._comps(c) for c in pal]
        ha = self._comps(accent)[0]
        # hues that actually read as a colour (ignore the near-black set shade and any grey midpoints)
        hues = [h for (h, s, v, lum, chroma) in comps if chroma > 0.08]
        self.assertGreater(len(hues), 10)
        return pal, comps, hues, ha

    def _assert_anchored_and_ranged(self, accent, accent2):
        pal, comps, hues, ha = self._measure(accent, accent2)

        # (a) anchored on the accent: the accent's own hue is present, and a real share of the
        # coloured bands sit close to it, so the accent dominates and themes the image.
        self.assertLess(min(self._hue_gap(h, ha) for h in hues), 6.0,
                        "the accent hue itself appears in the palette")
        near = sum(1 for h in hues if self._hue_gap(h, ha) <= 55.0) / len(hues)
        self.assertGreater(near, 0.25, "a substantial share of the bands stay near the accent hue")

        # (b) NOT monochrome: wide hue spread, with chroma and luminance variation, so a pure-blue
        # accent still yields a ranged palette rather than one flat wash.
        spread = max(self._hue_gap(a, b) for a in hues for b in hues)
        self.assertGreater(spread, 90.0, "the bands span a wide range of hues, not a single hue")
        chroma = [c[4] for c in comps]
        lum = [c[3] for c in comps]
        self.assertGreater(max(chroma) - min(chroma), 0.25, "vivid highlights against a deep base")
        self.assertGreater(max(lum) - min(lum), 0.40, "dark-to-pale luminance range for legible detail")
        self.assertGreater(max(chroma), 0.5, "stays vivid, not washed out")

    def test_a_pure_blue_accent_still_gives_a_ranged_palette(self):
        # The device's theme accent is blue (#4c8dff); even when the second colour is blue too (the
        # old monochrome case), the palette must not collapse to a single blue wash.
        self._assert_anchored_and_ranged("#4c8dff", "#4c8dff")
        self._assert_anchored_and_ranged("#4c8dff", "#ff8a00")

    def test_another_accent_is_themed_to_that_accent(self):
        for accent in ("#2fbf71", "#ff5a5f", "#b06cff"):
            self._assert_anchored_and_ranged(accent, accent)

    def test_the_first_colour_is_a_dark_shade_so_the_set_reads_dark(self):
        pal = ss.mandel_palette("#4c8dff", "#4c8dff", ss.PALETTE)
        self.assertEqual(ss.colour_index(-1.0, len(pal)), 0, "the set takes the first colour")
        _h, _s, v, lum, _c = self._comps(pal[0])
        self.assertLess(lum, 0.22, "the set colour is dark")
        self.assertLess(v, 0.30)


class ScaleAndCacheTests(unittest.TestCase):
    """The pixel-cheap drawing (#312): nearest-neighbour scale maths and the cached-frame decision."""

    def test_quantise_snaps_to_a_grid(self):
        self.assertEqual(ss.quantise(0.24, 0.5), 0)
        self.assertEqual(ss.quantise(0.26, 0.5), 1)
        self.assertEqual(ss.quantise(-0.26, 0.5), -1)
        self.assertEqual(ss.quantise(10.0, 1.0), 10)

    def test_values_in_one_cell_quantise_the_same(self):
        self.assertEqual(ss.quantise(4.01, 0.5), ss.quantise(4.24, 0.5),
                         "a sub-cell wobble must not count as a move")
        self.assertNotEqual(ss.quantise(4.01, 0.5), ss.quantise(4.49, 0.5))

    def test_rect_cell_snaps_each_edge_and_passes_none_through(self):
        self.assertIsNone(ss.rect_cell(None))
        self.assertEqual(ss.rect_cell((0.1, 0.1, 100.1, 50.1)), (0, 0, 200, 100))
        near = ss.rect_cell((0.1, 0.1, 100.2, 50.2))
        self.assertEqual(near, (0, 0, 200, 100), "within half a pixel is the same cell")
        self.assertNotEqual(ss.rect_cell((0.1, 0.1, 101.0, 50.1)), (0, 0, 200, 100))

    def test_cache_is_invalid_when_nothing_is_cached(self):
        self.assertFalse(ss.cache_valid(None, ("sig",)))

    def test_cache_is_valid_only_for_a_matching_signature(self):
        img = object()
        cache = (((800, 480), ("plain", (7, ((0, 0, 200, 100), (0, 0, 1600, 960))))), img)
        same = ((800, 480), ("plain", (7, ((0, 0, 200, 100), (0, 0, 1600, 960)))))
        self.assertTrue(ss.cache_valid(cache, same))
        moved = ((800, 480), ("plain", (7, ((1, 0, 200, 100), (0, 0, 1600, 960)))))
        self.assertFalse(ss.cache_valid(cache, moved), "a moved view must redraw")
        resized = ((801, 480), ("plain", (7, ((0, 0, 200, 100), (0, 0, 1600, 960)))))
        self.assertFalse(ss.cache_valid(cache, resized), "a resize must redraw")

    def test_the_cached_image_rides_along_with_the_signature(self):
        img = object()
        sig = (("x",),)
        self.assertIs(ss.cache_valid((sig, img), sig) and img, img)


if __name__ == "__main__":
    unittest.main()
