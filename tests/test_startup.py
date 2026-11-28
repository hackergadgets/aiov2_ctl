"""Opening in full screen at login, and getting the taskbar back (ops_gui/startup.py). No screen is needed."""
import os
import shlex
import tempfile
import unittest

from ops_gui import apps, startup


class AutostartTests(unittest.TestCase):
    def test_the_file_goes_in_the_persons_own_autostart_folder(self):
        self.assertEqual(startup.path("/home/u", {}), "/home/u/.config/autostart/uconsole-ops-fullscreen.desktop")
        self.assertEqual(startup.path("/home/u", {"XDG_CONFIG_HOME": "/cfg"}), "/cfg/autostart/uconsole-ops-fullscreen.desktop")

    def test_the_entry_starts_the_app_in_full_screen_from_its_folder_and_nothing_else(self):
        entry = apps.parse_entry(startup.entry("/home/u/aiov2_ctl-ace"))
        self.assertEqual(entry["Type"], "Application")
        argv = apps.command(entry["Exec"])
        self.assertEqual(argv[:2], ["sh", "-c"])
        self.assertEqual(shlex.split(argv[2]), ["cd", "/home/u/aiov2_ctl-ace", "2>/dev/null", "&&", "exec",
                                                "/usr/bin/python3", "-m", "ops_gui", "--fullscreen"])
        for rail in ("GPS", "LORA", "SDR", "USB", "aiov2_ctl "):
            self.assertNotIn(rail, entry["Exec"])

    def test_a_folder_with_a_space_or_a_quote_in_its_name_still_works(self):
        entry = apps.parse_entry(startup.entry("/home/u/my ops' copy"))
        self.assertEqual(shlex.split(apps.command(entry["Exec"])[2])[1], "/home/u/my ops' copy")

    def test_the_exec_line_is_one_the_desktop_accepts(self):
        # systemd's autostart reader refused the file over a backslash-quote inside single quotes, so the
        # app never started at login. Outside double quotes there must be no backslash at all, and inside
        # them only the escapes the Desktop Entry rules name.
        for repo in ("/home/u/aiov2_ctl-ace", "/home/u/my ops' copy", '/home/u/50% $HOME `x` "q" \\b'):
            line = [l for l in startup.entry(repo).splitlines() if l.startswith("Exec=")][0][5:]
            self.assertEqual(shlex.split(apps.command(line)[2])[1], repo)
            self.assertTrue(line.startswith('sh -c "') and line.endswith('"'), line)
            self.assertNotIn("\\'", line.replace("\\\\", ""))
            self.assertEqual(self.desktop_unquote(line[6:]),
                             f"cd {startup.quote(repo)} 2>/dev/null && exec '/usr/bin/python3' -m ops_gui --fullscreen")

    @staticmethod
    def desktop_unquote(arg):
        """Undo desktop_arg the way a launcher does: string escapes first, then the quoted argument."""
        text = arg.replace("%%", "%")
        out, i = [], 0
        while i < len(text):                       # the string level: \\ is one backslash
            if text[i] == "\\" and i + 1 < len(text) and text[i + 1] == "\\":
                out.append("\\"); i += 2
            else:
                out.append(text[i]); i += 1
        text = "".join(out)
        assert text[0] == '"' and text[-1] == '"'
        out, i, body = [], 0, text[1:-1]
        while i < len(body):                       # the quoted argument: \x is x for " ` $ and backslash
            if body[i] == "\\":
                assert body[i + 1] in '"`$\\', body
                out.append(body[i + 1]); i += 2
            else:
                assert body[i] not in '"`$', body
                out.append(body[i]); i += 1
        return "".join(out)

    def test_an_old_refused_file_is_rewritten_and_a_missing_one_is_left_missing(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertFalse(startup.repair("/repo", home, {}))
            self.assertFalse(startup.enabled(home, {}))             # repair never switches it on
            path = startup.set_enabled(True, "/repo", home, {})
            self.assertFalse(startup.repair("/repo", home, {}))     # already right
            with open(path, "w") as f:
                f.write("[Desktop Entry]\nExec=sh -c 'cd '\\''/repo'\\'' && exec python3 -m ops_gui --fullscreen'\n")
            self.assertTrue(startup.repair("/repo", home, {}))
            self.assertEqual(open(path).read(), startup.entry("/repo"))

    def test_switching_it_on_writes_the_file_and_off_removes_it(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertFalse(startup.enabled(home, {}))
            path = startup.set_enabled(True, "/repo", home, {})
            self.assertTrue(startup.enabled(home, {}))
            self.assertIn("--fullscreen", open(path).read())
            startup.set_enabled(True, "/repo", home, {})            # on twice is still on
            self.assertTrue(startup.enabled(home, {}))
            startup.set_enabled(False, "/repo", home, {})
            self.assertFalse(os.path.exists(path))
            startup.set_enabled(False, "/repo", home, {})           # off twice is not an error

    def test_the_flag_is_what_main_looks_for(self):
        self.assertTrue(startup.wants_fullscreen(["ops_gui", "--fullscreen"]))
        self.assertFalse(startup.wants_fullscreen(["ops_gui", "--tab", "Wi-Fi"]))


class PeekTests(unittest.TestCase):
    """The window is 720 tall. In full screen the bottom edge is y 718 and 719."""
    FULL = {"peeking": False, "count": 0}

    def test_a_pointer_passing_the_bottom_edge_does_nothing(self):
        state, action = startup.peek_step(self.FULL, 719, 720)
        self.assertIsNone(action)
        state, action = startup.peek_step(state, 400, 720)
        self.assertEqual((state, action), (self.FULL, None))

    def test_resting_on_the_bottom_edge_steps_out_for_the_taskbar(self):
        state, action = startup.peek_step(self.FULL, 719, 720)
        state, action = startup.peek_step(state, 718, 720)
        self.assertEqual(action, "peek")
        self.assertTrue(state["peeking"])

    def test_near_the_bottom_is_not_the_edge(self):
        state = self.FULL
        for _ in range(5):
            state, action = startup.peek_step(state, 700, 720)
            self.assertIsNone(action)

    def test_while_the_taskbar_is_showing_it_stays_until_the_pointer_is_back_in_the_app(self):
        state = {"peeking": True, "count": 0}
        for y, inside in ((660, False), (640, True), (620, True)):   # on the taskbar, then only just above it
            state, action = startup.peek_step(state, y, 680, inside)
            self.assertIsNone(action, (y, inside))
        state, action = startup.peek_step(state, 300, 680, True)
        self.assertIsNone(action, "once is not enough")
        state, action = startup.peek_step(state, 280, 680, True)
        self.assertEqual(action, "return")
        self.assertEqual(state, self.FULL)

    def test_a_pointer_that_is_not_over_the_window_never_counts(self):
        state = self.FULL
        for _ in range(4):
            state, action = startup.peek_step(state, 719, 720, inside=False)
            self.assertIsNone(action)
        state = {"peeking": True, "count": 0}
        for _ in range(4):
            state, action = startup.peek_step(state, -40, 680, inside=False)
            self.assertIsNone(action)


if __name__ == "__main__":
    unittest.main()
