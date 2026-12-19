"""The antenna aid's band test: survey, start reading, repeated passes, and what it shows. No Qt, no dongle."""
import inspect
import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

try:
    import numpy  # noqa: F401
    from ops_gui import sdr_panel as sp
except ImportError:
    sp = None

try:
    from .test_sdr_screen import spectrum, RATE
except ImportError:
    from test_sdr_screen import spectrum, RATE

FM = (87.5, 108.0)


def inside(inner, outer):
    return (inner[0] >= outer[0] - 1e-6 and inner[1] >= outer[1] - 1e-6
            and inner[0] + inner[2] <= outer[0] + outer[2] + 1e-6 and inner[1] + inner[3] <= outer[1] + outer[3] + 1e-6)


class Air:
    """The dongle and the air: moves its window by the engine's own rule, and gives a fresh spectrum a tick."""

    def __init__(self, center, signals):
        self.center = center
        self.signals = list(signals)
        self.frame = 0
        self.retunes = 0
        self.now = 0.0

    def run(self, test, seconds, until=None):
        messages = []
        end = self.now + seconds
        while test.active and self.now < end:
            self.now += 0.1
            self.frame += 1
            action = test.step(self.now, spectrum(self.center, self.signals, seed=self.frame), self.center, False)
            if action:
                mhz, message = action
                if mhz is not None and sp.needs_retune(mhz, self.center, RATE):
                    self.center = mhz
                    self.retunes += 1
                if message:
                    messages.append(message)
            if until and until(test):
                break
        return messages


SPREAD = [(88.1, 180, 25), (88.5, 180, 25), (88.9, 180, 25), (89.3, 180, 25),
          (95.0, 180, 25), (101.7, 180, 25), (105.3, 180, 25), (107.1, 180, 25)]


def started(signals=SPREAD, home=101.7):
    test = sp.BandTest()
    air = Air(home, signals)
    test.begin(home, FM[0], FM[1], RATE, 0.0, channel_khz=200, modulation="WFM", was_listening=True)
    return test, air


@unittest.skipIf(sp is None, "numpy not installed")
class SurveyTests(unittest.TestCase):
    def test_the_band_is_cut_into_pieces_one_window_can_see(self):
        segs = sp.survey_segments(*FM, RATE)
        self.assertEqual(segs[0][0], 87.5)
        self.assertEqual(segs[-1][1], 108.0)
        self.assertEqual(len(segs), 12)
        for lo, hi in segs:
            self.assertLessEqual(hi - lo, 2 * sp.usable_half(RATE))

    def test_tuning_brings_a_range_into_view_by_the_engines_own_rule(self):
        self.assertIsNone(sp.plan_tune(100.0, 100.5, 100.2, RATE))
        mhz, final = sp.plan_tune(104.0, 105.0, 100.0, RATE)
        self.assertTrue(final and sp.needs_retune(mhz, 100.0, RATE))
        u = sp.usable_half(RATE)
        self.assertTrue(mhz - u <= 104.0 and 105.0 <= mhz + u)
        mhz, final = sp.plan_tune(100.9, 101.9, 100.0, RATE)        # close by: still moves the dongle
        self.assertTrue(sp.needs_retune(mhz, 100.0, RATE) or not final)

    def test_stations_are_picked_steady_and_spread_not_six_neighbours(self):
        found = [{"mhz": m, "db": db, "spread": 1.0} for m, _w, db in SPREAD]
        found.append({"mhz": 99.0, "db": 40, "spread": 8.0})        # strong but not steady
        picked = [f["mhz"] for f in sp.pick_test_stations(found, *FM)]
        self.assertEqual(len(picked), 6)
        self.assertNotIn(99.0, picked)
        for m in (95.0, 101.7, 107.1 if 107.1 in picked else 105.3):
            self.assertIn(m, picked)
        self.assertLessEqual(len([m for m in picked if m < 90]), 3)
        self.assertEqual(picked, sorted(picked))

    def test_signals_seen_in_only_some_frames_are_not_steady(self):
        merged = sp.merge_frames([[(100.0, 20.0), (102.0, 15.0)], [(100.01, 21.0)], [(99.99, 22.0)]], 0.1)
        self.assertEqual(len(merged), 1)
        self.assertAlmostEqual(merged[0]["db"], 21.0)
        self.assertAlmostEqual(merged[0]["spread"], 2.0)

    def test_stations_in_one_window_are_read_together(self):
        st = [{"mhz": m} for m in (100.0, 100.8, 101.6, 104.0)]
        self.assertEqual([[s["mhz"] for s in g] for g in sp.group_stations(st, RATE)],
                         [[100.0, 100.8, 101.6], [104.0]])

    def test_a_survey_finds_spread_stations_then_takes_a_start_reading(self):
        test, air = started()
        messages = air.run(test, 120, until=lambda t: t.state == "running")
        self.assertEqual(test.state, "running", messages)
        mhz = [s["mhz"] for s in test.stations]
        self.assertEqual(len(mhz), 6)
        self.assertIn(95.0, mhz)
        self.assertIn(101.7, mhz)
        self.assertLessEqual(len([m for m in mhz if m < 90]), 3)
        for s in test.stations:
            self.assertIsNotNone(s["baseline"])
            self.assertGreater(s["baseline"], 15)
        self.assertTrue(any("Testing on 6 stations" in m for m in messages))

    def test_too_few_signals_says_so_and_stops(self):
        test, air = started([(101.7, 180, 25)])
        messages = air.run(test, 120)
        self.assertFalse(test.active)
        self.assertTrue(test.ended)
        self.assertIn(sp.TEST_TOO_FEW, messages)
        self.assertEqual(test.home_mhz, 101.7)                       # kept so the radio can be put back

    def test_a_silent_radio_stops_the_test(self):
        test, _air = started()
        self.assertEqual(test.step(20.0, [], None, False)[1], "Test stopped: no fresh spectrum from the radio.")
        self.assertTrue(test.ended)

    def test_no_reading_is_taken_from_the_old_window(self):
        test, air = started()
        test.step(0.1, spectrum(101.7, SPREAD, seed=1), 101.7, False)    # asks to move to the band's low end
        self.assertEqual(test.task["phase"], "wait")
        for i in range(5):                                            # the old picture keeps coming
            test.step(0.2 + i * 0.1, spectrum(101.7, SPREAD, seed=2 + i), 101.7, False)
        self.assertEqual(test.task["frames"], [])


@unittest.skipIf(sp is None, "numpy not installed")
class RunningTests(unittest.TestCase):
    def running(self):
        test, air = started()
        air.run(test, 120, until=lambda t: t.state == "running")
        self.assertEqual(test.state, "running")
        return test, air

    def test_passes_repeat_with_few_retunes_and_report_their_time(self):
        test, air = self.running()
        before = air.retunes
        air.run(test, 60, until=lambda t: t.passes >= 3)
        self.assertGreaterEqual(test.passes, 3)
        self.assertGreater(test.pass_s, 0)
        per_pass = (air.retunes - before) / 2.0
        self.assertLessEqual(per_pass, len(test.groups) + 1)
        self.assertLess(len(test.groups), len(test.stations))         # some stations shared a window
        self.assertIn("s each", test.progress())

    def test_a_three_dB_gain_at_the_low_end_shows_in_the_bars_and_the_summary(self):
        test, air = self.running()
        air.run(test, 60, until=lambda t: t.passes >= 2)
        s = test.summary()
        self.assertLess(abs(s["avg"]), sp.NO_CHANGE_DB)
        air.signals = [(m, w, db + 3 if m < 97.75 else db) for m, w, db in SPREAD]
        start = test.passes
        air.run(test, 200, until=lambda t: t.passes >= start + 6)
        s = test.summary()
        self.assertGreater(s["low"], 2.0)
        self.assertLess(abs(s["high"]), 1.5)
        self.assertTrue(s["split"].startswith("low end +"), s)
        bars, zero = sp.test_bars(test.stations, (0, 0, 400, 100), *FM)
        low_bars = [b for b, st in zip(bars, test.stations) if st["mhz"] < 97.75]
        self.assertTrue(all(b["colour"] == "good" and b["y"] < zero for b in low_bars))

    def test_reset_takes_a_new_start_reading(self):
        test, air = self.running()
        self.assertTrue(test.new_baseline(air.now))
        self.assertEqual(test.state, "baseline")
        self.assertTrue(all(s["baseline"] is None for s in test.stations))
        air.run(test, 60, until=lambda t: t.state == "running")
        self.assertTrue(all(s["baseline"] is not None for s in test.stations))
        self.assertFalse(sp.BandTest().new_baseline(0.0))


@unittest.skipIf(sp is None, "numpy not installed")
class SummaryAndBarsTests(unittest.TestCase):
    def st(self, mhz, base, now, best=None):
        return {"mhz": mhz, "baseline": base, "now": now, "best": best if best is not None else max(base, now)}

    def test_summary_wording(self):
        s = sp.band_change_summary([self.st(90, 20, 24), self.st(105, 20, 19)], *FM)
        self.assertAlmostEqual(s["avg"], 1.5)
        self.assertEqual(s["number"], "+1.5")
        self.assertEqual(s["split"], "low end +4, high end -1")
        self.assertIn("Better by 1.5 dB", s["words"])
        s = sp.band_change_summary([self.st(90, 20, 21), self.st(105, 20, 20.5)], *FM)
        self.assertEqual(s["split"], "")
        self.assertEqual(s["words"], "No real change since the start")
        empty = sp.band_change_summary([{"mhz": 90, "baseline": None, "now": None}], *FM)
        self.assertEqual(empty["number"], "--")

    def test_trend_hysteresis(self):
        self.assertEqual(sp.test_trend(2.0, "steady"), "better")
        self.assertEqual(sp.test_trend(1.0, "better"), "better")
        self.assertEqual(sp.test_trend(0.5, "better"), "steady")
        self.assertEqual(sp.test_trend(-1.6, "steady"), "worse")
        self.assertIsNone(sp.test_trend(None))

    def test_bars_sit_along_the_band_inside_the_plot(self):
        plot = (100, 20, 400, 80)
        stations = [self.st(88.0, 20, 26), self.st(98.0, 20, 20.5), self.st(107.5, 20, 14, best=21)]
        bars, zero = sp.test_bars(stations, plot, *FM)
        self.assertEqual(zero, 60)
        xs = [b["centre"] for b in bars]
        self.assertEqual(xs, sorted(xs))
        for b in bars:
            self.assertTrue(inside((b["x"], b["y"], b["w"], b["h"]), plot), b)
            if b["best_y"] is not None:
                self.assertTrue(20 <= b["best_y"] <= 100)
        self.assertEqual([b["colour"] for b in bars], ["good", "muted", "warn"])
        self.assertLess(bars[0]["y"], zero)
        self.assertEqual(bars[2]["y"], zero)
        self.assertEqual(bars[0]["label"], "88.0")
        self.assertEqual(sp.test_span(stations), 6.0)


@unittest.skipIf(sp is None, "numpy not installed")
class GlueTests(unittest.TestCase):
    class Engine:
        def __init__(self):
            self.freq_mhz, self.pending_freq, self.changing_freq = 101.7, None, False
            self.audio_enabled, self.modulation, self.if_bw_khz = True, "WFM", 200
            self.sample_rate, self.spectrum, self.spectrum_center_mhz = RATE, [], 101.7
            self.squelch_level, self.dirty, self.calls = 30, False, []

        def active_band_profile(self):
            return {"range_low_mhz": 87.5, "range_high_mhz": 108.0}

        def tune_limits(self):
            return (24.0, 1766.0)

        def stop_audio(self):
            self.calls.append("stop_audio")
            self.audio_enabled = False

        def start_audio(self):
            self.calls.append("start_audio")
            self.audio_enabled = True

        def request_tune(self, mhz, recenter=True):
            self.calls.append(("tune", mhz))
            self.pending_freq = mhz

        def set_modulation(self, mode):
            self.calls.append(("mode", mode))
            self.modulation = mode

    def test_listening_is_paused_and_everything_is_put_back_at_the_end(self):
        e = self.Engine()
        test = sp.BandTest()
        sp.start_band_test(test, e, 0.0)
        self.assertEqual((test.low, test.high), FM)
        self.assertEqual(e.calls, ["stop_audio"])
        self.assertTrue(test.was_listening)
        e.pending_freq, e.modulation = 95.0, "NFM"                  # hopped round the band
        sp.finish_band_test(test, e)
        self.assertEqual(e.calls[1:], [("tune", 101.7), ("mode", "WFM"), "start_audio"])
        self.assertFalse(test.active)
        self.assertEqual(e.squelch_level, 30)

    def test_hand_tuning_stops_and_restores_and_the_hand_tune_wins(self):
        body = inspect.getsource(sp.build_panel)
        halt = body.split("def halt")[1].split("\n        def ")[0]
        self.assertIn("self.stop_test()", halt)
        for part in ("def deactivate", "def toggle_ant", "def seek(", "def toggle_scan"):
            self.assertIn("test", body.split(part)[1].split("\n        def ")[0], part)
        stop = body.split("def stop_test")[1].split("\n        def ")[0]
        self.assertIn("finish_band_test", stop)

    def test_the_test_never_touches_bias_or_squelch_or_transmits(self):
        source = inspect.getsource(sp.BandTest) + inspect.getsource(sp.start_band_test) + \
            inspect.getsource(sp.run_band_test) + inspect.getsource(sp.finish_band_test)
        for word in ("bias", "squelch_level =", "set_squelch", "transmit"):
            self.assertNotIn(word, source.split('"""')[0] + "".join(source.split('"""')[2::2]), word)


@unittest.skipIf(sp is None, "numpy not installed")
class TestLayoutTests(unittest.TestCase):
    SIZES = ((1232, 407), (1264, 508), (864, 172), (464, 112))

    def test_the_test_tab_and_bar_area_fit(self):
        for w, h in self.SIZES:
            lay = sp.antenna_strip_layout(w, h)
            tab = lay["test_tab"]
            self.assertTrue(inside(tab, (0, 0, w, h)), (w, h))
            self.assertGreaterEqual(tab[2], len("TEST ON") * 12)
            if lay["zone_b"]:
                for name in ("test_note", "test_plot", "test_labels"):
                    self.assertTrue(inside(lay[name], lay["zone_b"]), (w, h, name))
                self.assertLessEqual(lay["test_note"][1] + 16, lay["test_plot"][1])

    def test_taps(self):
        lay = sp.antenna_strip_layout(1232, 407)
        tab, a, strip = lay["test_tab"], lay["zone_a"], lay["strip"]
        self.assertEqual(sp.aid_hit(lay, tab[0] + 2, tab[1] + 2), "test")
        self.assertEqual(sp.aid_hit(lay, a[0] + 10, a[1] + 10), "reset")
        self.assertEqual(sp.aid_hit(lay, lay["zone_c"][0] + 10, strip[1] + 10), "strip")
        self.assertIsNone(sp.aid_hit(lay, 10, 10))

    def test_zone_a_shows_the_average_change_while_testing(self):
        test, air = started()
        za = sp.zone_a_text(sp.AntennaMeter(), test)
        self.assertEqual((za["number"], za["dim"], za["unit"]), ("--", True, sp.TEST_UNIT))
        self.assertIn("Finding steady stations", za["third"])
        test.stations = [{"mhz": 90.0, "baseline": 20, "now": 23, "best": 23},
                         {"mhz": 105.0, "baseline": 20, "now": 20, "best": 20}]
        test.trend = "better"
        za = sp.zone_a_text(sp.AntennaMeter(), test)
        self.assertEqual((za["number"], za["word"], za["colour"]), ("+1.5", "BETTER", "good"))
        self.assertEqual(za["third"], "low end +3, high end +0")
        self.assertEqual(sp.zone_a_text(sp.AntennaMeter())["unit"], sp.AID_UNIT)

    def test_the_words_say_what_is_measured(self):
        self.assertEqual(sp.TEST_NOTE[0].format(n=5),
                         "Change in signal over noise since the test started, on 5 stations. Measured.")
        self.assertEqual(sp.TEST_PAUSED, "Listening paused during the test")


if __name__ == "__main__":
    unittest.main()



def test_hunt_reuses_survey_across_bands_and_repeats():
    from types import SimpleNamespace
    from unittest.mock import Mock

    profiles = [
        {"name": "first", "range_low_mhz": 99.7, "range_high_mhz": 100.3,
         "modulation": "WFM", "if_bw_khz": 200},
        {"name": "second", "range_low_mhz": 109.7, "range_high_mhz": 110.3,
         "modulation": "NFM", "if_bw_khz": 12},
    ]
    engine = SimpleNamespace(BAND_PROFILES=profiles, tune_limits=lambda: (24, 1766),
                             channel_plan=lambda p: (), freq_mhz=100, pending_freq=None,
                             modulation="WFM", audio_enabled=True, sample_rate=RATE, stop_audio=Mock())
    hunt = sp.HuntSweep()
    assert hunt.begin_hunt(engine, 0)
    engine.stop_audio.assert_called_once()
    hunt.watch(20)
    air = Air(100, [(100.1, 180, 30), (110.1, 20, 30)])
    air.run(hunt, 30, until=lambda h: h.passes == 1)
    assert hunt.passes == 1
    assert {h["band"] for h in hunt.results()} == {"first", "second"}
    assert {h["mode"] for h in hunt.results()} == {"WFM", "NFM"}
    assert len(hunt.alerts) == 2
    air.run(hunt, 30, until=lambda h: h.passes == 2)
    assert hunt.passes == 2
    assert len(hunt.alerts) == 2


def test_hunt_tune_plan_respects_tuner_lower_edge():
    target, final = sp.plan_tune(0.531, 0.8, 100, RATE, (0.01, 1641))
    assert 0.01 <= target <= 1641
    assert final
    assert target - sp.usable_half(RATE) <= 0.531
    assert target + sp.usable_half(RATE) >= 0.8
