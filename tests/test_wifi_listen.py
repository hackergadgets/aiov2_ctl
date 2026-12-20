"""
Tests for the passive Wi-Fi monitor helper used by Sense. No radio is needed.

    python3 -m unittest discover -s tests
"""
import inspect
import io
import os
import struct
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402


def radiotap(signal=-55, flags=0x10, tsft=True, channel=True):
    """A radiotap header with TSFT, flags, rate, channel and signal, as the MT7921 sends them."""
    present = (1 << 0 if tsft else 0) | 1 << 1 | 1 << 2 | (1 << 3 if channel else 0) | 1 << 5
    body = b""
    if tsft:
        body += struct.pack("<Q", 123456)
    body += bytes([flags, 12])
    if channel:
        body += struct.pack("<HH", 2437, 0x0480)
    body += struct.pack("<b", signal)
    length = 8 + len(body)
    return struct.pack("<BBHI", 0, 0, length, present) + body


def dot11(mac=b"\xaa\xbb\xcc\x00\x11\x22", kind=2):
    fc = bytes([kind << 2, 0])
    return fc + b"\x00\x00" + b"\xff" * 6 + mac + b"\xff" * 6 + b"\x00\x00" + b"payload"


class RadiotapTests(unittest.TestCase):
    def test_signal_is_read(self):
        self.assertEqual(a.radiotap_info(radiotap(-61) + dot11())[0], -61)

    def test_without_optional_fields(self):
        raw = radiotap(-70, tsft=False, channel=False) + dot11()
        self.assertEqual(a.radiotap_info(raw)[0], -70)

    def test_bad_checksum_flag(self):
        self.assertTrue(a.radiotap_info(radiotap(flags=0x50) + dot11())[1])
        self.assertFalse(a.radiotap_info(radiotap(flags=0x10) + dot11())[1])

    def test_rubbish_is_refused(self):
        for raw in (b"", b"\x01" * 20, b"\x00\x00\xff\xff\x00\x00\x00\x00" + b"\x00" * 4, radiotap()[:9]):
            self.assertIsNone(a.radiotap_info(raw))


class FrameTests(unittest.TestCase):
    def test_transmitter_and_signal(self):
        self.assertEqual(a.monitor_frame(radiotap(-58) + dot11()), ("aa:bb:cc:00:11:22", -58))

    def test_bad_frames_are_dropped(self):
        self.assertIsNone(a.monitor_frame(radiotap(flags=0x50) + dot11()))
        self.assertIsNone(a.monitor_frame(radiotap() + dot11(kind=1)))                 # control frame
        self.assertIsNone(a.monitor_frame(radiotap() + dot11(mac=b"\x01\xbb\xcc\x00\x11\x22")))  # group address
        self.assertIsNone(a.monitor_frame(radiotap() + b"\x80\x00"))                   # truncated
        self.assertIsNone(a.monitor_frame(radiotap(signal=0) + dot11()))               # impossible signal

    def test_summary(self):
        rec = a.monitor_summary([("a", -50), ("a", -60), ("b", -70)], 10.0)
        self.assertEqual(rec["frames"], 3)
        self.assertEqual(rec["links"]["a"], [2, -55.0])
        self.assertEqual(rec["rssi"], -60.0)
        empty = a.monitor_summary([], 11.0)
        self.assertEqual((empty["frames"], empty["rssi"], empty["links"]), (0, None, {}))

    def test_summary_with_times_keeps_each_reading(self):
        rec = a.monitor_summary([("a", -50, 9.2), ("a", -60, 9.7), ("b", -70, 9.9)], 10.0)
        self.assertEqual(rec["links"]["a"][:2], [2, -55.0])
        self.assertEqual(rec["links"]["a"][2], [[-0.8, -50], [-0.3, -60]])
        self.assertEqual(rec["links"]["b"][2], [[-0.1, -70]])
        self.assertEqual(rec["rssi"], -60.0)

    def test_a_busy_sender_has_its_readings_thinned(self):
        seen = [("a", -50, 9.0 + i * 0.001) for i in range(300)]
        entry = a.monitor_summary(seen, 10.0)["links"]["a"]
        self.assertEqual(entry[0], 300)
        self.assertLessEqual(len(entry[2]), a.MONITOR_READINGS_PER_LINK)

    def test_summary_keeps_every_reading_only_for_the_busiest(self):
        seen = [(f"m{i}", -50, 0.5) for i in range(20) for _ in range(i + 1)]
        links = a.monitor_summary(seen, 1.0)["links"]
        self.assertEqual(len(links), 20)                             # the quiet ones are listed, briefly
        self.assertEqual(sorted(m for m, e in links.items() if len(e) > 2), sorted(f"m{i}" for i in range(12, 20)))

    def test_summary_is_still_bounded_in_a_crowd(self):
        seen = [(f"m{i}", -50) for i in range(300) for _ in range(i % 7 + 1)]
        self.assertEqual(len(a.monitor_summary(seen, 1.0)["links"]),
                         a.MONITOR_LINKS_PER_SECOND + a.MONITOR_BRIEF_LINKS)


class CommandTests(unittest.TestCase):
    def setUp(self):
        # Claiming the radio takes a real lock file. A shared one made two copies of the suite running at once
        # fail each other, so each test has a lock folder of its own, and no claim survives the test.
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.lock_dir = folder.name
        patcher = mock.patch.object(a, "_lock_dir", return_value=self.lock_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        a._RADIO_OWNED.clear()
        self.addCleanup(self.release_radio)

    def release_radio(self):
        for fd in a._RADIO_OWNED.values():
            a.release_device_lock(fd)
        a._RADIO_OWNED.clear()

    def run_cmd(self, args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = a.monitor_command(args)
        return code, out.getvalue() + err.getvalue()

    def test_bad_arguments(self):
        for args in (["--channel", "99"], ["--channel", "x"], ["--seconds", "0"], ["--seconds", "99999"],
                     ["--iface", "../etc"], ["--bogus"], ["--channel"]):
            self.assertEqual(self.run_cmd(args)[0], 1, args)

    def test_needs_root(self):
        with mock.patch.object(a.os, "geteuid", return_value=1000):
            code, text = self.run_cmd(["--channel", "6"])
        self.assertEqual(code, 1)
        self.assertIn("root", text)

    def test_refuses_a_connected_radio(self):
        done = mock.Mock(stdout="Connected to aa:bb:cc:dd:ee:ff (on wlan1)")
        with mock.patch.object(a.os, "geteuid", return_value=0), \
                mock.patch.object(a, "_tool", return_value="/x"), \
                mock.patch.object(a.os.path, "isdir", return_value=True), \
                mock.patch.object(a, "_monitor_cmd", return_value=done) as run:
            code, text = self.run_cmd([])
        self.assertEqual(code, 1)
        self.assertIn("connected", text)
        self.assertFalse([c for c in run.call_args_list if "monitor" in c.args])

    def test_always_restores_even_when_setup_fails(self):
        import subprocess
        calls = []

        def fake(*cmd, check=True):
            calls.append(cmd)
            if "monitor" in cmd:
                raise subprocess.CalledProcessError(1, cmd, stderr="not supported")
            return mock.Mock(stdout="Not connected.")
        with mock.patch.object(a.os, "geteuid", return_value=0), \
                mock.patch.object(a, "_tool", side_effect=lambda n: "/bin/" + n), \
                mock.patch.object(a.os.path, "isdir", return_value=True), \
                mock.patch.object(a, "_monitor_cmd", side_effect=fake):
            code, text = self.run_cmd(["--channel", "6"])
        self.assertEqual(code, 1)
        self.assertIn("not supported", text)
        self.assertIn("wlan1", a._RADIO_OWNED)                          # the radio was claimed, in our own folder
        self.assertEqual(os.listdir(self.lock_dir), ["aiov2_ctl-radio-wlan1.lock"])
        self.assertTrue(any("managed" in c for c in calls))
        self.assertTrue(any(c[:5] == ("nmcli", "device", "set", "wlan1", "managed") and c[-1] == "yes" for c in calls))

    def test_restore_command(self):
        with mock.patch.object(a.os, "geteuid", return_value=0), \
                mock.patch.object(a, "monitor_restore") as r:
            self.assertEqual(self.run_cmd(["--restore"])[0], 0)
        r.assert_called_once_with("wlan1")

    def test_it_never_transmits(self):
        src = inspect.getsource(a.monitor_run) + inspect.getsource(a.monitor_frame)
        for word in (".send(", "sendto", "sendall", "inject", "deauth"):
            self.assertNotIn(word, src)


class InstallTests(unittest.TestCase):
    def test_sudoers_has_exact_monitor_rules(self):
        text = a.build_sudoers("shane")
        self.assertIn(f"{a.INSTALLED_PATH} --wifi-listen --iface wlan1 --channel 6 --seconds {a.MONITOR_SECONDS} --json", text)
        self.assertIn(f"{a.INSTALLED_PATH} --wifi-listen --restore --iface wlan1", text)
        self.assertNotIn("--wifi-listen *", text)

    def test_install_adds_missing_packages(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(a, "SYSTEM_PACKAGES", {"iw": os.path.join(directory, "iw")}), \
                mock.patch.object(a, "checked_command") as run:
            self.assertTrue(a.ensure_system_packages(say=lambda *_: None))
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[0], a.apt_install_argv(["iw"]))
        self.assertEqual(kwargs["env"]["DEBIAN_FRONTEND"], "noninteractive")
        self.assertIs(kwargs["stdin"], a.subprocess.DEVNULL)

    def test_nothing_to_do_when_present(self):
        with tempfile.NamedTemporaryFile() as target, \
                mock.patch.object(a, "SYSTEM_PACKAGES", {"iw": target.name}), \
                mock.patch.object(a, "checked_command") as run:
            self.assertTrue(a.ensure_system_packages())
        run.assert_not_called()

    def test_a_failed_install_is_not_fatal(self):
        import subprocess
        said = []
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(a, "SYSTEM_PACKAGES", {"iw": os.path.join(directory, "iw")}), \
                mock.patch.object(a, "checked_command", side_effect=subprocess.CalledProcessError(100, "apt")):
            self.assertFalse(a.ensure_system_packages(say=said.append))
        self.assertIn("sudo apt install iw", " ".join(said))

    def test_the_default_install_still_adds_them(self):
        plan = a.install_plan(a.select_features([]), {}, {})
        wanted = {pkg for step in plan if step["kind"] == "apt" for pkg in step["packages"]}
        self.assertTrue(set(a.SYSTEM_PACKAGES) <= wanted)


if __name__ == "__main__":
    unittest.main()
