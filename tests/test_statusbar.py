import unittest

from ops_gui import statusbar as s


class CpuTests(unittest.TestCase):
    def test_parse_and_percent(self):
        a = s.parse_cpu("cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 1 1 1")
        b = s.parse_cpu("cpu  200 0 200 750 150 0 0 0 0 0")
        self.assertEqual(a, (200, 1000))
        self.assertEqual(b, (400, 1300))
        self.assertAlmostEqual(s.cpu_percent(a, b), 66.67, places=1)

    def test_bad_input(self):
        for bad in ("", None, "cpu  a b c", "mem 1 2"):
            self.assertIsNone(s.parse_cpu(bad))
        self.assertIsNone(s.cpu_percent(None, (1, 2)))
        self.assertIsNone(s.cpu_percent((5, 10), (5, 10)))           # no time passed

    def test_percent_is_clamped(self):
        self.assertEqual(s.cpu_percent((0, 0), (10, 10)), 100.0)
        self.assertEqual(s.cpu_percent((10, 10), (10, 20)), 0.0)


class MemTests(unittest.TestCase):
    def test_mem(self):
        used, total, pct = s.parse_mem("MemTotal: 16777216 kB\nMemAvailable: 12582912 kB\n")
        self.assertEqual((used, total, pct), (4.0, 16.0, 25.0))
        self.assertIsNone(s.parse_mem(""))
        self.assertIsNone(s.parse_mem("MemTotal: x kB"))


class TextTests(unittest.TestCase):
    def test_uptime(self):
        self.assertEqual(s.uptime_text(90), "1m")
        self.assertEqual(s.uptime_text(3725), "1h 02m")
        self.assertEqual(s.uptime_text(90000), "1d 1h")

    def test_throttle(self):
        self.assertEqual(s.throttle_text(0), "")
        self.assertEqual(s.throttle_text(0x5), "under voltage, throttled")
        self.assertEqual(s.parse_throttled("throttled=0x50005"), 0x50005)
        self.assertIsNone(s.parse_throttled("junk"))
        self.assertIsNone(s.parse_throttled(""))

    def test_levels(self):
        self.assertEqual(s.level(None, 1, 2), "ok")
        self.assertEqual(s.level(0, 70, 90), "good")
        self.assertEqual(s.level(70, 70, 90), "warn")
        self.assertEqual(s.level(95, 70, 90), "hot")


class ChipTests(unittest.TestCase):
    STATS = {"cpu": 12.4, "temp": 52.0, "mem": (2.5, 15.8, 16.0), "load": 0.31, "disk": 20.0,
             "uptime": 4000.0, "ip": "192.168.0.83", "throttled": 0}

    def test_chips(self):
        c = dict((t.split()[0], lv) for t, lv in s.chips(self.STATS))
        self.assertEqual(c["CPU"], "good")
        self.assertEqual(c["RAM"], "good")
        self.assertIn("52°C", [t for t, _ in s.chips(self.STATS)])
        self.assertIn("RAM 2.5/15.8 GB", [t for t, _ in s.chips(self.STATS)])
        self.assertEqual(s.chips({}), [])

    def test_warnings(self):
        hot = dict(self.STATS, cpu=95, temp=82.0, mem=(15, 16, 94.0), throttled=0x4)
        levels = {t.split()[0]: lv for t, lv in s.chips(hot)}
        self.assertEqual((levels["CPU"], levels["RAM"], levels["power:"]), ("hot", "hot", "hot"))

    def test_html_is_escaped_and_ordered(self):
        out = s.chips_html([("a<b", "warn")], extra=[("Battery 100%", "good")])
        self.assertLess(out.index("Battery"), out.index("a&lt;b"))
        self.assertNotIn("a<b", out)

    def test_it_reads_this_machine(self):
        stats = s.read_stats()
        self.assertIsInstance(stats, dict)
        self.assertIn("mem", stats)

    def test_the_temperature_colour_follows_the_theme(self):
        from ops_gui import pixel
        stats = dict(self.STATS)
        dark = dict((k, lv) for k, _, lv in s.chip_items(stats, dark=True))["temp"]
        light = dict((k, lv) for k, _, lv in s.chip_items(stats, dark=False))["temp"]
        self.assertEqual(dark, pixel.temp_colour(stats["temp"], True))
        self.assertEqual(light, pixel.temp_colour(stats["temp"], False))


class ThrottledMonitorTests(unittest.TestCase):
    def finish(self, monitor):
        with monitor._lock:
            worker = monitor._worker
        if worker is not None:
            worker.join(1)
            self.assertFalse(worker.is_alive())

    def test_blocked_process_is_off_the_caller_thread_and_requests_coalesce(self):
        import subprocess
        import threading
        from unittest import mock
        entered, release = threading.Event(), threading.Event()
        threads = []
        def run(*args, **kwargs):
            threads.append(threading.get_ident())
            entered.set()
            release.wait(2)
            return subprocess.CompletedProcess(args[0], 0, stdout="throttled=0x5")
        monitor = s.ThrottledMonitor(clock=lambda: 100.0)
        with mock.patch.object(s.subprocess, "run", side_effect=run) as command:
            try:
                self.assertTrue(monitor.request())
                self.assertTrue(entered.wait(1))
                self.assertNotEqual(threads[0], threading.get_ident())
                self.assertTrue(monitor.snapshot()["in_flight"])
                for _ in range(50):
                    self.assertFalse(monitor.request())
                self.assertEqual(command.call_count, 1)
                self.assertIsNone(monitor.snapshot()["value"])
            finally:
                release.set()
                self.finish(monitor)
        self.assertEqual(monitor.snapshot()["value"], 5)
        self.assertEqual(command.call_args.kwargs["timeout"], 2)

    def test_cadence_unknown_failure_and_recovery_share_the_same_cache(self):
        from unittest import mock
        now = [100.0]
        reader = mock.Mock(side_effect=[5, None, 0])
        monitor = s.ThrottledMonitor(reader=reader, clock=lambda: now[0])
        self.assertTrue(monitor.request())
        self.finish(monitor)
        self.assertEqual(monitor.snapshot()["value"], 5)
        self.assertEqual(s.throttle_warning(monitor.snapshot()), "under voltage, throttled")
        now[0] = 109.0
        self.assertFalse(monitor.request())
        now[0] = 110.0
        self.assertTrue(monitor.request())
        self.finish(monitor)
        failed = monitor.snapshot()
        self.assertIsNone(failed["value"])
        self.assertEqual(failed["last_known"], 5)
        self.assertEqual(failed["observed_at"], 100.0)
        self.assertEqual(failed["checked_at"], 110.0)
        self.assertEqual(s.throttle_warning(failed), "last known: under voltage, throttled")
        now[0] = 120.0
        self.assertTrue(monitor.request())
        self.finish(monitor)
        self.assertEqual(monitor.snapshot()["value"], 0)
        self.assertEqual(s.throttle_warning(monitor.snapshot()), "")
        self.assertEqual(reader.call_count, 3)

    def test_close_discards_late_results_without_waiting_for_the_process(self):
        import threading
        entered, release = threading.Event(), threading.Event()
        def read():
            entered.set()
            release.wait(2)
            return 5
        monitor = s.ThrottledMonitor(reader=read, clock=lambda: 100.0)
        monitor.request()
        try:
            self.assertTrue(entered.wait(1))
            monitor.close()
            self.assertFalse(monitor.request())
            self.assertIsNone(monitor.snapshot()["value"])
        finally:
            release.set()
            self.finish(monitor)
        self.assertIsNone(monitor.snapshot()["value"])
        self.assertIsNone(monitor.snapshot()["checked_at"])
        self.assertFalse(monitor.request())

    def test_command_failure_is_unknown_and_a_valid_zero_is_healthy(self):
        import subprocess
        from unittest import mock
        failures = [FileNotFoundError(), subprocess.TimeoutExpired("vcgencmd", 2)]
        for failure in failures:
            with self.subTest(failure=failure), mock.patch.object(s.subprocess, "run", side_effect=failure):
                self.assertIsNone(s.read_throttled())
        for code, output, expected in ((1, "throttled=0x0", None), (0, "junk", None),
                                       (0, "throttled=0x0", 0), (0, "throttled=0x5", 5)):
            with self.subTest(code=code, output=output), mock.patch.object(
                    s.subprocess, "run", return_value=subprocess.CompletedProcess([], code, stdout=output)):
                self.assertEqual(s.read_throttled(), expected)

    def test_unknown_power_is_labelled_and_previous_warning_is_marked_last_known(self):
        self.assertIn(("power", "power: unknown", "warn"), s.chip_items({"throttled": None}))
        self.assertIn(("power", "power: under voltage (last known)", "hot"),
                      s.chip_items({"throttled": None, "throttle_last_known": 1}))
        self.assertNotIn("power", {key for key, _, _ in s.chip_items({"throttled": 0})})


if __name__ == "__main__":
    unittest.main()


def test_kit_extra_shows_radio_silent_badge():
    from ops_gui import statusbar
    tokens = {"accent": "#fff", "toast_hot": "#f00", "muted": "#888"}
    assert ("SILENCE SET", "#f00") in statusbar.kit_extra({"silent": True}, tokens)

    for verified, label in ((True, "RADIO SILENT"), (False, "CHECK RADIOS")):
        assert (label, "#f00") in statusbar.kit_extra({"silent": True, "silence_verified": verified}, tokens)
