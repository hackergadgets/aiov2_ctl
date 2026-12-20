"""
The SPIRIT BOX as a spirit box sweeps: a set time on each channel of the FM raster, up or down the dial, the
sound left running so each step is a short fragment, at most a short linger on a real station, as few gaps as
the hardware allows, and a wait (not a crash, not a runaway) while the receiver is away in a drop-out.
It only listens. For fun, not evidence. No hardware is touched: the receiver is the fake from the drop-out tests.
"""
import unittest

from ops_agent import sdr as sdrmod
from ops_gui import clicks, ghost_tools as gt

try:
    from .test_sdr_dropouts import poll, streaming_sdr, unplug
except ImportError:
    from test_sdr_dropouts import poll, streaming_sdr, unplug

FM = next(p for p in sdrmod.SDR.BAND_PROFILES if p["name"] == "FM BC")


def run_sweep(config, ticks, start=98.0, strong=(), tick_s=gt.SWEEP_TICK_MS / 1000.0, link=lambda i: True):
    """Drive the pure sweep the way the tab does. Returns (state, [(tick, command)])."""
    config = gt.sweep_config(config)
    channels = gt.band_channels(FM)
    s, commands = gt.new_sweep(start, start), []
    for i in range(ticks):
        snr = 30.0 if s["freq"] in strong else 0.0
        s, cmd = gt.sweep_step(s, snr, snr, True, i * tick_s, channels=channels,
                               hop_s=config["rate_ms"] / 1000.0, hold_s=config["linger_s"],
                               direction=config["direction"], link_ok=link(i))
        if cmd:
            commands.append((i, cmd))
    return s, commands


class SettingsTests(unittest.TestCase):
    def test_whatever_a_file_held_becomes_sound_settings(self):
        default = {"rate_ms": 200, "direction": 1, "linger_s": 1.0}
        for junk in (None, 7, [], {"rate_ms": 17}, {"rate_ms": True, "direction": "down", "linger_s": 99},
                     {"rate_ms": 200.0}):
            self.assertEqual(gt.sweep_config(junk), default, junk)
        self.assertEqual(gt.sweep_config({"rate_ms": 350, "direction": -1, "linger_s": 0}),
                         {"rate_ms": 350, "direction": -1, "linger_s": 0.0})
        self.assertEqual(gt.normalise({"sweep": {"rate_ms": 100}})["sweep"]["rate_ms"], 100)

    def test_the_rate_steps_along_the_list_and_stops_at_each_end(self):
        c = gt.sweep_config(None)
        seen = [c["rate_ms"]]
        for _ in range(10):
            c = gt.sweep_adjust(c, "sweep_faster")
            seen.append(c["rate_ms"])
        self.assertEqual(seen[:4], [200, 150, 100, 100])
        for _ in range(10):
            c = gt.sweep_adjust(c, "sweep_slower")
        self.assertEqual(c["rate_ms"], gt.SWEEP_RATES_MS[-1])
        self.assertLess(gt.SWEEP_TICK_MS, min(gt.SWEEP_RATES_MS), "the tab looks more often than any rate")

    def test_reverse_and_linger(self):
        c = gt.sweep_adjust(None, "sweep_reverse")
        self.assertEqual(c["direction"], -1)
        self.assertEqual(gt.sweep_adjust(c, "sweep_reverse")["direction"], 1)
        lingers = []
        for _ in range(len(gt.SWEEP_LINGERS_S)):
            c = gt.sweep_adjust(c, "sweep_linger")
            lingers.append(c["linger_s"])
        self.assertEqual(sorted(lingers), sorted(gt.SWEEP_LINGERS_S))
        self.assertEqual(gt.sweep_adjust(c, "nonsense"), gt.sweep_config(c))

    def test_the_tile_menu_says_what_each_choice_would_make_it(self):
        ids = [i for i, _ in gt.sweep_menu(None)]
        self.assertEqual(ids, ["sweep_faster", "sweep_slower", "sweep_reverse", "sweep_linger"])
        labels = dict(gt.sweep_menu(None))
        self.assertEqual(labels["sweep_faster"], "Sweep faster (150 ms a channel)")
        self.assertEqual(labels["sweep_reverse"], "Sweep down the dial")
        self.assertEqual(dict(gt.sweep_menu({"direction": -1}))["sweep_reverse"], "Sweep up the dial")
        self.assertNotIn("sweep_faster", dict(gt.sweep_menu({"rate_ms": 100})))
        self.assertNotIn("sweep_slower", dict(gt.sweep_menu({"rate_ms": 350})))
        self.assertEqual(gt.sweep_text({"rate_ms": 150, "direction": -1, "linger_s": 0}), "150 MS/CH  DOWN  NO LINGER")

    def test_the_spirit_box_tile_menu_carries_them_and_other_tiles_do_not(self):
        plain = clicks.context_menu_items("ghost_tool", {"is_main": True})
        self.assertEqual([i for i, _ in plain], ["stop"])
        items = clicks.context_menu_items("ghost_tool", {"is_main": False, "extra": gt.sweep_menu(None)})
        self.assertEqual([i for i, _ in items], ["stop", "main", "sweep_faster", "sweep_slower", "sweep_reverse",
                                                 "sweep_linger"])


class RasterTests(unittest.TestCase):
    def test_the_channels_come_from_the_fm_profiles_own_raster(self):
        self.assertEqual(FM["raster_mhz"], 0.1)
        channels = gt.band_channels(FM)
        self.assertEqual((channels[0], channels[-1], len(channels)), (87.5, 108.0, 206))
        self.assertEqual(channels, gt.fm_channels())
        self.assertEqual(gt.band_channels(dict(FM, raster_mhz=0.2))[:3], [87.5, 87.7, 87.9])

    def test_a_profile_without_a_usable_raster_falls_back_to_fm(self):
        for bad in (None, {}, {"range_low_mhz": 1, "range_high_mhz": 2}, dict(FM, raster_mhz=0),
                    dict(FM, raster_mhz=1e-9), dict(FM, range_high_mhz="x")):
            self.assertEqual(gt.band_channels(bad), gt.fm_channels())

    def test_reverse_steps_down_and_wraps_to_the_top(self):
        channels = [98.0, 98.1, 98.2]
        window = gt.sweep_window(98.0)
        self.assertEqual(gt.next_hop(98.2, channels, window, -1), (98.1, False))
        self.assertEqual(gt.next_hop(98.0, channels, window, -1), (98.2, False))
        self.assertEqual(gt.next_hop(98.0, channels, window, 1), (98.1, False))
        self.assertEqual(gt.next_hop(98.0, [], window, -1), (98.0, False))

    def test_a_retune_puts_the_hardware_ahead_in_the_direction_of_travel(self):
        channels = gt.fm_channels()
        self.assertEqual(gt.sweep_centre(90.0, channels, 1), 91.0)
        self.assertEqual(gt.sweep_centre(90.0, channels, -1), 89.0)
        self.assertEqual(gt.sweep_centre(107.9, channels, 1), 108.0, "never beyond the band")
        self.assertEqual(gt.sweep_centre(87.6, channels, -1), 87.5)
        low, high = gt.sweep_window(91.0)
        self.assertTrue(low <= 90.0 and 92.0 <= high, "the landed channel and the 20 after it are in the window")


class SweepTests(unittest.TestCase):
    def test_each_channel_gets_the_chosen_time(self):
        for rate in gt.SWEEP_RATES_MS:
            _s, commands = run_sweep({"rate_ms": rate, "linger_s": 0}, 200)
            gaps = {b - a for (a, _), (b, _) in zip(commands[1:], commands[2:])}
            self.assertEqual(gaps, {rate // gt.SWEEP_TICK_MS}, rate)

    def test_a_pass_lands_on_every_channel_once_with_few_retunes(self):
        for direction in (1, -1):
            _s, commands = run_sweep({"rate_ms": 100, "direction": direction, "linger_s": 0}, 2 * 206 + 1, start=87.5)
            tunes = [cmd["tune"] for _, cmd in commands][:206]
            self.assertEqual(sorted(tunes), gt.fm_channels(), direction)
            retunes = [cmd for _, cmd in commands[:206] if cmd["recenter"]]
            self.assertLessEqual(len(retunes), 11, "about one hardware retune every 2 MHz, not every 1 MHz")
            for cmd in retunes:
                low, high = gt.sweep_window(cmd["center"])
                self.assertTrue(low <= cmd["tune"] <= high)
                self.assertGreaterEqual((cmd["center"] - cmd["tune"]) * direction, 0, "the window lies ahead")

    def test_reverse_goes_down_the_dial(self):
        _s, commands = run_sweep({"direction": -1, "linger_s": 0}, 30, start=98.0)
        tunes = [cmd["tune"] for _, cmd in commands]
        self.assertEqual(tunes[:3], [97.9, 97.8, 97.7])

    def test_with_no_linger_it_never_stops_but_notes_the_station(self):
        s, commands = run_sweep({"rate_ms": 100, "linger_s": 0}, 60, start=98.0, strong=(98.3,))
        gaps = {b - a for (a, _), (b, _) in zip(commands[1:], commands[2:])}
        self.assertEqual(gaps, {2}, "no step is longer than any other: no long stay, no silence")
        self.assertIn(98.3, s["recent"])

    def test_a_linger_is_short_and_bounded(self):
        s, commands = run_sweep({"rate_ms": 100, "linger_s": 1.0}, 120, start=98.0, strong=(98.3,))
        landed = next(i for i, cmd in commands if cmd["tune"] == 98.3)
        left = next(i for i, cmd in commands if i > landed)
        stay = (left - landed) * gt.SWEEP_TICK_MS / 1000.0
        self.assertGreaterEqual(stay, 1.0)
        self.assertLessEqual(stay, 1.0 + 0.2, "a fragment, then on")
        self.assertIn(98.3, s["recent"])

    def test_it_waits_through_a_drop_out_and_carries_on_from_the_same_channel(self):
        away = range(20, 60)
        s, commands = run_sweep({"rate_ms": 100, "linger_s": 0}, 80, start=98.0, link=lambda i: i not in away)
        self.assertFalse([i for i, _ in commands if i in away], "nothing is tuned while the receiver is away")
        before = [cmd["tune"] for i, cmd in commands if i < 20]
        after = [cmd["tune"] for i, cmd in commands if i >= 60]
        self.assertAlmostEqual(after[0] - before[-1], 0.1, places=6, msg="no channel skipped, none repeated")
        waiting, _ = gt.sweep_step(gt.new_sweep(98.0, 98.0), 0.0, None, True, 1.0, link_ok=False)
        self.assertEqual((waiting["phase"], waiting["vu"]), ("wait", 0.0))

    def test_the_reading_says_it_is_waiting_and_why(self):
        r = gt.spiritbox_live({"mhz": 98.0}, {"phase": "wait", "freq": 98.0})
        self.assertEqual((r["says"], r["readout"]), (gt.SWEEP_WAIT_SAYS, "WAITING"))
        self.assertIn("dropped out", r["really"])
        self.assertIn("never switches it on by itself", r["really"])
        self.assertTrue(r["really"].startswith("Really:"))
        # the spectrum is gone during a drop-out, so the SDR source reads as absent: still a wait, not "turn it on"
        self.assertEqual(gt.spiritbox_live(None, {"phase": "wait", "freq": 98.0})["says"], gt.SWEEP_WAIT_SAYS)
        self.assertEqual(gt.spiritbox_live(None, None)["state"], "prompt")

    def test_the_face_gets_the_settings_and_a_session_does_not_keep_them(self):
        r = gt.spiritbox_live({"mhz": 98.0}, {"phase": "hop", "freq": 98.0, "config": gt.sweep_config(None)})
        self.assertEqual(r["data"]["sweep"], "200 MS/CH  UP  LINGER 1 S")
        self.assertNotIn("sweep", gt.for_session(r)["data"])

    def test_the_for_fun_wording_is_still_there(self):
        r = gt.spiritbox_live({"mhz": 98.0}, {"phase": "hop", "freq": 98.0})
        self.assertIn("For fun; it cannot detect ghosts.", r["why"])
        self.assertIn("never a voice", r["really"])
        self.assertIn("FOR FUN, NOT EVIDENCE", gt.INTRO_FOOT)
        self.assertIn("NOBODY IS SPEAKING TO YOU", gt.FACE_NOTES["spiritbox"])


class EngineStepTests(unittest.TestCase):
    """SDR.sweep_tune: the immediate step the sweep uses in place of the dial's delayed tune."""

    def test_a_step_inside_the_window_moves_the_sound_at_once_without_a_restart(self):
        s, dongle = streaming_sdr(self)
        started = len(dongle.commands)
        self.assertTrue(s.sweep_tune(104.8))
        self.assertEqual(len(dongle.commands), started, "no capture restart, so no gap in the sound")
        self.assertEqual((s.freq_mhz, s.center_mhz), (104.8, 104.3))
        self.assertAlmostEqual(s.audio_offset_hz, 500000.0, places=3)
        self.assertIsNone(s.pending_freq)
        self.assertFalse(s.changing_freq)

    def test_a_step_with_a_new_centre_restarts_the_capture_there(self):
        s, dongle = streaming_sdr(self)
        self.assertTrue(s.sweep_tune(90.0, 91.0))
        cmd = dongle.commands[-1]
        self.assertEqual(cmd[cmd.index("-f") + 1], str(int(s.hw_mhz(91.0) * 1e6)))
        self.assertEqual((s.freq_mhz, s.center_mhz), (90.0, 91.0))
        self.assertAlmostEqual(s.audio_offset_hz, -1000000.0, places=3)
        self.assertTrue(s.sweep_tune(90.1, 91.0))
        self.assertIs(dongle.commands[-1], cmd, "the next channel in the same window needs no restart")

    def test_a_centre_out_of_reach_of_the_channel_is_not_used(self):
        s, dongle = streaming_sdr(self)
        self.assertTrue(s.sweep_tune(90.0, 95.0))
        self.assertEqual(s.center_mhz, 90.0)

    def test_nothing_moves_while_the_receiver_is_away(self):
        s, dongle = streaming_sdr(self)
        unplug(s, dongle)
        s.read_panadapter()
        started = len(dongle.commands)
        self.assertFalse(s.sweep_tune(90.0, 91.0))
        self.assertEqual(len(dongle.commands), started, "the sweep does not fight the reopen")
        self.assertEqual((s.freq_mhz, s.center_mhz), (104.3, 104.3))
        dongle.present = True
        poll(s)
        s.read_panadapter()
        self.assertTrue(s.sweep_tune(104.4))

    def test_a_sweep_only_ever_runs_the_receive_capture(self):
        s, dongle = streaming_sdr(self)
        channels = gt.band_channels(FM)
        state = gt.new_sweep(s.center_mhz, s.freq_mhz)
        for i in range(260):
            state, cmd = gt.sweep_step(state, 0.0, None, True, i * 0.1, channels=channels, hop_s=0.1, hold_s=0.0)
            if cmd:
                self.assertTrue(s.sweep_tune(cmd["tune"], cmd.get("center")))
                s.read_panadapter()
        self.assertTrue(dongle.commands and all(cmd[0] == "rtl_sdr" for cmd in dongle.commands))
        self.assertLessEqual(len(dongle.commands), 16)
        self.assertEqual(s.drop_counts, {}, "stepping is not mistaken for a drop-out")


if __name__ == "__main__":
    unittest.main()
