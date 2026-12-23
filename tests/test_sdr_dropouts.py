"""
SDR audio drop-outs (field notes): what the receiver does when the dongle leaves the USB bus and comes back,
when reads fail or stall, when the squelch shuts on a weak signal and when the sound output stops taking audio.
Each case must say which one it is, count itself under a fixed key, and recover by itself where that is safe.
A fake capture process stands in for rtl_sdr and a fake player for paplay: no hardware is touched.
"""
import os
import tempfile
import time
import unittest
from unittest import mock

from ops_agent import sdr as sdrmod
from ops_gui import fieldlog as fl

try:
    from .sdr_helpers import FakeProc, make_sdr
except ImportError:
    from sdr_helpers import FakeProc, make_sdr

try:
    from ops_gui import sdr_panel as sp
except ImportError:                                       # numpy missing
    sp = None

GONE = "No supported devices found.\n"


class FakePipe:
    """The capture's stdout: hands out what was queued, then nothing (a non-blocking read with no data)."""

    def __init__(self):
        self.queue = []
        self.error = None

    def feed(self, data):
        self.queue.append(data)

    def read(self, _size):
        if self.error is not None:
            raise self.error
        return self.queue.pop(0) if self.queue else None

    def fileno(self):
        return -1

    def close(self):
        pass


class FakeDongle:
    """Stands in for the USB dongle behind subprocess.Popen: while `present` a started rtl_sdr runs and
    delivers samples, otherwise it exits at once saying there is no device."""

    def __init__(self):
        self.present = True
        self.commands = []
        self.procs = []

    def popen(self, cmd, **kwargs):
        self.commands.append(list(cmd))
        proc = FakeProc()
        proc.stdout = FakePipe()
        if self.present:
            proc.stdout.feed(os.urandom(8192))
        else:
            proc.rc = 1
            kwargs["stderr"].write(GONE.encode())
        self.procs.append(proc)
        return proc

    def unplug(self, text="Synchronous read failed\n"):
        self.present = False
        proc = self.procs[-1]
        proc.rc = 1
        return text


def streaming_sdr(test):
    """An engine that has a working capture and has drawn a spectrum from it."""
    s = make_sdr()
    dongle = FakeDongle()
    for patch in (mock.patch.object(sdrmod.subprocess, "Popen", dongle.popen),
                  mock.patch.object(sdrmod.os, "set_blocking"),
                  mock.patch.object(sdrmod.SDR, "_take_sdr_lock", return_value=True),
                  mock.patch.object(sdrmod, "dvb_driver_loaded", return_value=False)):
        patch.start()
        test.addCleanup(patch.stop)
    s.freq_mhz = s.center_mhz = s.tune_target_mhz = s.audio_target_mhz = 104.3
    s.set_modulation("WFM")
    s.start_panadapter()
    s.read_panadapter()
    test.assertEqual(s.link_state, "ok")
    test.assertTrue(s.spectrum)
    return s, dongle


def unplug(s, dongle, text="Synchronous read failed\n"):
    dongle.unplug()
    s._pan_stderr.write(text.encode())


def poll(s):
    """One read with any backoff already served."""
    s.next_restart_at = 0.0
    s.read_panadapter()


class DeviceLostTests(unittest.TestCase):
    def test_a_dongle_that_leaves_the_bus_is_named_and_waited_for(self):
        s, dongle = streaming_sdr(self)
        unplug(s, dongle)
        s.read_panadapter()
        self.assertEqual(s.link_state, "retrying")
        self.assertEqual(s.drop_case, sdrmod.DROP_DEVICE_LOST)
        self.assertEqual(s.get_status(), "SDR lost: rail or USB dropped, waiting for it to return")
        self.assertEqual(s.drop_status(), s.get_status())
        self.assertEqual(s.drop_counts, {sdrmod.DROP_DEVICE_LOST: 1})
        self.assertGreater(s.next_restart_at, time.time())

    def test_it_keeps_asking_past_the_old_limit_and_counts_the_drop_once(self):
        s, dongle = streaming_sdr(self)
        unplug(s, dongle)
        s.read_panadapter()
        for _ in range(s.max_device_failures * 3):       # each attempt finds no device and exits
            poll(s)                                      # starts rtl_sdr
            poll(s)                                      # sees it has exited
        self.assertEqual(s.link_state, "retrying", "a dongle that was working is waited for, not given up on")
        self.assertEqual(s.drop_counts, {sdrmod.DROP_DEVICE_LOST: 1})
        self.assertLessEqual(s.next_restart_at - time.time(), sdrmod.DROP_RETRY_MAX_S + 0.1)

    def test_it_resumes_the_same_frequency_and_mode_when_the_dongle_returns(self):
        s, dongle = streaming_sdr(self)
        first = dongle.commands[0]
        unplug(s, dongle)
        s.read_panadapter()
        poll(s)
        poll(s)
        self.assertEqual(s.link_state, "retrying")
        dongle.present = True
        poll(s)                                          # reopens the device
        s.read_panadapter()                              # and draws a spectrum from it
        self.assertEqual(s.link_state, "ok")
        self.assertIsNone(s.last_error)
        self.assertIsNone(s.drop_case)
        self.assertEqual(dongle.commands[-1], first, "the same hardware frequency, rate, gain and correction")
        self.assertEqual((s.freq_mhz, s.center_mhz, s.modulation), (104.3, 104.3, "WFM"))
        self.assertEqual(s.drop_counts[sdrmod.DROP_RECOVERED], 1)
        notice = s.take_drop_notice()
        self.assertIn("SDR back after", notice)
        self.assertIn("rail or USB had dropped", notice)
        self.assertIsNone(s.take_drop_notice(), "said once")

    def test_recovery_never_runs_anything_but_the_capture(self):
        s, dongle = streaming_sdr(self)
        unplug(s, dongle)
        with mock.patch.object(sdrmod.subprocess, "run") as run:
            s.read_panadapter()
            for _ in range(4):
                poll(s)
        run.assert_not_called()                          # no rail switch, no bias-t, no helper of any kind
        self.assertTrue(all(cmd[0] == "rtl_sdr" for cmd in dongle.commands))

    def test_it_stops_asking_after_the_limit_and_a_retune_asks_again(self):
        s, dongle = streaming_sdr(self)
        unplug(s, dongle)
        s.read_panadapter()
        s.drop_since = time.time() - sdrmod.DROP_GIVE_UP_S - 1
        poll(s)
        poll(s)
        self.assertEqual(s.link_state, "lost")
        self.assertIn("did not come back", s.get_status())
        self.assertEqual(s.drop_counts[sdrmod.DROP_GAVE_UP], 1)
        s.request_tune(104.3)
        self.assertEqual(s.link_state, "retrying")

    def test_a_dongle_another_driver_took_is_not_waited_for(self):
        s, dongle = streaming_sdr(self)
        unplug(s, dongle, "usb_open error -3\n")
        s.read_panadapter()
        self.assertEqual(s.link_state, "lost")
        self.assertIn("permission", s.get_status().lower())

    def test_a_dongle_that_was_never_there_still_gives_up_at_once(self):
        s = make_sdr()
        s.panadapter_proc = FakeProc(rc=1)
        s.panadapter_start_time = time.time()
        s._pan_stderr = tempfile.TemporaryFile()
        s._pan_stderr.write(GONE.encode())
        s.read_panadapter()
        self.assertEqual(s.link_state, "lost")
        self.assertEqual(s.drop_counts, {})

    def test_a_capture_that_exits_without_saying_why_is_its_own_case(self):
        s, dongle = streaming_sdr(self)
        unplug(s, dongle, "")
        s.read_panadapter()
        self.assertEqual(s.drop_case, sdrmod.DROP_CAPTURE_EXIT)
        self.assertIn("stopped unexpectedly", s.get_status())


class ReadFaultTests(unittest.TestCase):
    def test_a_failing_read_is_caught_named_and_retried(self):
        s, dongle = streaming_sdr(self)
        dongle.procs[-1].stdout.error = OSError(5, "Input/output error")
        s.read_panadapter()                              # must not raise into the window's timer
        self.assertEqual(s.link_state, "retrying")
        self.assertEqual(s.drop_case, sdrmod.DROP_READ_ERROR)
        self.assertEqual(s.get_status(), "SDR read failed, restarting the capture")
        self.assertTrue(dongle.procs[-1].terminated)
        poll(s)
        s.read_panadapter()
        self.assertEqual(s.link_state, "ok")
        self.assertIn("a read had failed", s.take_drop_notice())

    def test_a_running_capture_with_no_samples_has_stalled(self):
        s, dongle = streaming_sdr(self)
        now = time.time()
        s.last_fft_success_time = now - sdrmod.DROP_STALL_S - 1
        s._pan_polled_at = now - 0.1
        s.read_panadapter()
        self.assertEqual(s.drop_case, sdrmod.DROP_READ_STALL)
        self.assertEqual(s.get_status(), "SDR stalled: no samples from the dongle, restarting it")
        self.assertEqual(s.drop_counts, {sdrmod.DROP_READ_STALL: 1})
        self.assertFalse(s._restart_allowed(), "restarted after a wait, not in a tight loop")

    def test_a_window_that_was_away_is_not_a_stalled_dongle(self):
        s, dongle = streaming_sdr(self)
        now = time.time()
        s.last_fft_success_time = now - 30
        s._pan_polled_at = now - 30                      # nobody polled for half a minute (a dialog, a busy window)
        s.read_panadapter()
        self.assertIsNone(s.drop_case)
        self.assertEqual(s.link_state, "ok")
        self.assertEqual(s.drop_counts, {})

    def test_a_capture_that_never_delivers_a_first_spectrum_has_stalled(self):
        s, dongle = streaming_sdr(self)
        s.initial_fft_done = False
        s.retune_watchdog_fired = True
        s.panadapter_start_time = time.time() - sdrmod.DROP_FIRST_STALL_S - 1
        s._pan_polled_at = time.time() - 0.1
        s.read_panadapter()
        self.assertEqual(s.drop_case, sdrmod.DROP_READ_STALL)

    def test_a_short_read_ending_on_half_a_sample_does_not_swap_i_and_q(self):
        s, dongle = streaming_sdr(self)
        data = os.urandom(8192)
        s._iq_buf.clear()
        s.last_fft_time = 0
        dongle.procs[-1].stdout.feed(data)
        s.read_panadapter()
        whole = list(s.spectrum)
        s._iq_buf.clear()
        s.last_fft_time = 0
        dongle.procs[-1].stdout.feed(data + b"\x7f")     # one stray byte: half of the next sample
        s.read_panadapter()
        self.assertEqual(s.spectrum, whole)


class SquelchTests(unittest.TestCase):
    def test_a_squelch_shut_on_a_weak_signal_says_so_and_is_counted(self):
        s = make_sdr()
        s.audio_enabled = True
        s.squelch_level = 30
        s._squelch_update(20.0, now=100.0)
        self.assertIsNone(s.drop_status())
        s._squelch_update(1.0, now=101.0)
        self.assertEqual(s.drop_status(), "Squelched: signal below threshold")
        self.assertTrue(s.squelched())
        s._squelch_update(1.0, now=102.0)                # still shut: one closing, one count
        self.assertEqual(s.drop_counts, {sdrmod.DROP_SQUELCH: 1})

    def test_nothing_is_counted_or_claimed_while_not_listening(self):
        s = make_sdr()
        s.squelch_level = 30
        s._squelch_update(20.0, now=100.0)
        s._squelch_update(1.0, now=101.0)
        self.assertEqual(s.drop_counts, {})
        self.assertIsNone(s.drop_status())

    def test_a_lost_dongle_outranks_a_shut_squelch_in_the_status(self):
        s, dongle = streaming_sdr(self)
        s.audio_enabled = True
        s.squelch_level = 30
        s.squelch_open = False
        unplug(s, dongle)
        s.read_panadapter()
        self.assertIn("SDR lost", s.drop_status())

    @unittest.skipIf(sp is None, "numpy not installed")
    def test_the_sdr_status_line_names_a_shut_squelch(self):
        self.assertEqual(sp.SQUELCHED_TEXT, sdrmod.SQUELCHED_TEXT)
        line = sp.status_line("NFM", 12, listening=True, squelch_level=30, squelch_open=False)
        self.assertIn("Squelched: signal below threshold", line)
        self.assertNotIn("Listening", line)
        self.assertIn("Listening", sp.status_line("NFM", 12, listening=True, squelch_level=30))
        lost = "SDR lost: rail or USB dropped, waiting for it to return"
        self.assertEqual(sp.status_line("NFM", 12, listening=True, squelch_level=30, squelch_open=False,
                                        problem=lost), lost)


class FakePlayer(FakeProc):
    def __init__(self, rc=None):
        super().__init__(rc)
        self.stdin = mock.Mock()


class AudioSinkTests(unittest.TestCase):
    def listening(self):
        s, dongle = streaming_sdr(self)
        self.players = []

        def popen(cmd, **kwargs):
            if cmd[0] != "paplay":
                return dongle.popen(cmd, **kwargs)
            self.players.append(FakePlayer())
            return self.players[-1]
        patch = mock.patch.object(sdrmod.subprocess, "Popen", popen)
        patch.start()
        self.addCleanup(patch.stop)
        s.start_audio()
        self.addCleanup(s.stop_audio)
        self.assertTrue(s.audio_enabled)
        return s

    def test_a_player_that_exits_is_restarted_and_the_case_is_named(self):
        s = self.listening()
        self.players[0].rc = 1
        s._check_audio_health(now=1000.0)
        self.assertFalse(s.audio_enabled)
        self.assertEqual(s.audio_error, "Audio output stopped (paplay exited), restarting it")
        self.assertEqual(s.drop_status(), s.audio_error)
        self.assertEqual(s.drop_counts, {sdrmod.DROP_SINK_EXIT: 1})
        s._check_audio_health(now=1000.1)
        self.assertFalse(s.audio_enabled, "it waits before trying again")
        s._check_audio_health(now=1010.0)
        self.assertTrue(s.audio_enabled)
        self.assertIsNone(s.audio_error)
        self.assertEqual(len(self.players), 2)
        self.assertEqual(s.drop_counts[sdrmod.DROP_AUDIO_RESTARTED], 1)
        self.assertEqual(s.take_drop_notice(), "Audio output restarted")

    def test_a_player_that_stops_taking_audio_is_ended_and_restarted(self):
        s = self.listening()
        now = time.time()
        s._audio_write_since = now - sdrmod.AUDIO_STALL_S - 1     # the decoder has been stuck in one write
        s._check_audio_health(now=now)
        self.assertTrue(self.players[0].terminated)
        self.assertEqual(s.audio_error, "Audio output stalled, restarting it")
        self.assertEqual(s.drop_counts, {sdrmod.DROP_SINK_STALL: 1})
        s._check_audio_health(now=now + 10)
        self.assertTrue(s.audio_enabled)

    def test_a_write_in_progress_for_a_moment_is_not_a_stall(self):
        s = self.listening()
        now = time.time()
        s._audio_write_since = now - 0.5
        s._check_audio_health(now=now)
        self.assertTrue(s.audio_enabled)
        self.assertEqual(s.drop_counts, {})

    def test_an_output_that_keeps_failing_is_given_up_on_and_said(self):
        s = self.listening()
        now = 1000.0
        for _ in range(sdrmod.AUDIO_RESTARTS_MAX):
            self.players[-1].rc = 1
            s._check_audio_health(now=now)
            now += 10
            s._check_audio_health(now=now)
            self.assertTrue(s.audio_enabled)
        self.players[-1].rc = 1
        s._check_audio_health(now=now)
        self.assertFalse(s.audio_enabled)
        self.assertIn("keeps stopping", s.audio_error)
        s._check_audio_health(now=now + 100)
        self.assertFalse(s.audio_enabled, "no further attempts until the user asks")
        self.assertEqual(s.drop_counts[sdrmod.DROP_GAVE_UP], 1)

    def test_a_player_that_has_settled_is_given_a_fresh_set_of_attempts(self):
        s = self.listening()
        s._audio_restarts = 3
        s._check_audio_health(now=s._audio_started_at + sdrmod.AUDIO_SETTLED_S + 1)
        self.assertEqual(s._audio_restarts, 0)

    def test_turning_the_sound_off_while_a_restart_waits_cancels_it(self):
        s = self.listening()
        self.players[0].rc = 1
        s._check_audio_health(now=1000.0)
        s.stop_audio()
        self.assertIsNone(s.audio_error)
        s._check_audio_health(now=2000.0)
        self.assertFalse(s.audio_enabled)
        self.assertEqual(len(self.players), 1)

    def test_the_sound_is_not_restarted_while_the_dongle_is_away(self):
        s = self.listening()
        self.players[0].rc = 1
        s._check_audio_health(now=1000.0)
        s.link_state = "retrying"
        s._check_audio_health(now=2000.0)
        self.assertFalse(s.audio_enabled)
        s.link_state = "ok"
        s._check_audio_health(now=2000.0)
        self.assertTrue(s.audio_enabled)

    def test_a_decoder_that_failed_is_reported_not_looped_on(self):
        s = self.listening()
        s.audio_stop.set()
        s.audio_thread.join(timeout=2.0)
        s.audio_error = "Audio decoder stopped: boom"
        s._check_audio_health(now=1000.0)
        self.assertFalse(s.audio_enabled)
        self.assertEqual(s.audio_error, "Audio decoder stopped: boom")
        s._check_audio_health(now=2000.0)
        self.assertFalse(s.audio_enabled)

    def test_the_sound_keeps_its_place_through_a_lost_dongle(self):
        s = self.listening()
        dongle_procs = [p for p in (s.panadapter_proc,)]
        dongle_procs[0].rc = 1
        s._pan_stderr.write(b"Synchronous read failed\n")
        s.read_panadapter()
        self.assertEqual(s.drop_case, sdrmod.DROP_DEVICE_LOST)
        self.assertTrue(s.audio_enabled, "listening stays on, so the sound returns with the dongle")
        self.assertEqual(len(self.players), 1)


class FieldLogTests(unittest.TestCase):
    def test_only_fixed_keys_and_counts_reach_the_field_log(self):
        engine = mock.Mock()
        engine.drop_counts = {"sdr_device_lost": 2, "sdr_squelch_closed": 7, "104.3 MHz": 1, "sdr_x": "/home/a",
                              "sdr_bad": True, "sdr_zero": 0, 5: 5, "sdr_UPPER": 1}
        self.assertEqual(fl.sdr_drop_counts(engine), {"sdr_device_lost": 2, "sdr_squelch_closed": 7})
        self.assertEqual(fl.sdr_drop_counts(None), {})
        self.assertEqual(fl.sdr_drop_counts(object()), {})

    def test_every_engine_key_is_one_the_field_log_accepts(self):
        counts = dict.fromkeys(sdrmod.DROP_KEYS, 1)
        engine = mock.Mock(drop_counts=counts)
        self.assertEqual(fl.sdr_drop_counts(engine), counts)
        self.assertEqual(set(sdrmod.DROP_TEXT), {sdrmod.DROP_DEVICE_LOST, sdrmod.DROP_CAPTURE_EXIT,
                                                 sdrmod.DROP_READ_ERROR, sdrmod.DROP_READ_STALL})

    def test_a_rise_is_one_event_and_the_squelch_is_left_to_the_state_line(self):
        seen = {}
        self.assertEqual(fl.sdr_drop_events({"sdr_device_lost": 1, "sdr_squelch_closed": 4}, seen),
                         [("sdr_device_lost", 1)])
        self.assertEqual(fl.sdr_drop_events({"sdr_device_lost": 1, "sdr_squelch_closed": 9}, seen), [])
        self.assertEqual(fl.sdr_drop_events({"sdr_device_lost": 2, "sdr_recovered": 1}, seen),
                         [("sdr_device_lost", 2), ("sdr_recovered", 1)])
        self.assertEqual(fl.sdr_drop_events({}, seen), [])          # the receiver was handed back
        self.assertEqual(fl.sdr_drop_events({"sdr_device_lost": 1}, seen), [("sdr_device_lost", 1)])

    def test_the_event_line_holds_a_key_and_a_count_and_nothing_else(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            log = fl.FieldLog(lambda: True, directory=d, clock=lambda: 1795000000.0)
            self.assertTrue(log.event("sdr_drop", key="sdr_device_lost", count=1))
            with open(fl.files(d)[0], encoding="utf-8") as f:
                line = json.loads(f.readline())
        self.assertEqual(set(line), {"t", "ts", "k", "key", "count"})
        self.assertEqual((line["k"], line["key"], line["count"]), ("sdr_drop", "sdr_device_lost", 1))


if __name__ == "__main__":
    unittest.main()


def test_a_station_counts_and_hiss_does_not_and_the_dip_never_clicks():
    import time

    import numpy as np

    from ops_agent.sdr import SDR
    radio = SDR.__new__(SDR)
    radio._heard, radio._ducked, radio.duck, radio.audio_enabled, radio.audio_rate = (0.0, 0.0), 1.0, 1.0, True, 48000
    sound = (np.sin(np.arange(4800) / 10) * 8000).astype(np.int16)
    radio.audio_channel_snr = 3.0
    radio._note_heard(sound)
    assert radio.heard_level() == 0
    radio.audio_channel_snr = 20.0
    radio._note_heard(sound)
    assert radio.heard_level() > .5 and radio.heard_level(time.monotonic() + 2) == 0
    radio.audio_enabled = False
    assert radio.heard_level() == 0
    steady = np.full(4800, 10000, np.int16)
    assert radio._turned_down(steady) is steady
    radio.duck = .1
    low = radio._turned_down(steady)
    assert low[0] == 10000 and low[-1] == 1000 and np.abs(np.diff(low.astype(int))).max() < 20
    assert (radio._turned_down(steady) == 1000).all()
