"""Opening in full screen at login, and getting the taskbar back (ops_gui/startup.py). No screen is needed."""
import os
import shlex
import tempfile
import unittest

from unittest.mock import patch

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
        real = lambda p: True                                       # "/repo" stands in for a real install here
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(startup.repair("/repo", home, {}, exists=real).status, "unchanged")
            self.assertFalse(startup.enabled(home, {}))             # repair never switches it on
            path = startup.set_enabled(True, "/repo", home, {}, exists=real).path
            self.assertEqual(startup.repair("/repo", home, {}, exists=real).status, "unchanged")     # already right
            with open(path, "w") as f:
                f.write("[Desktop Entry]\nExec=sh -c 'cd '\\''/repo'\\'' && exec python3 -m ops_gui --fullscreen'\n")
            self.assertEqual(startup.repair("/repo", home, {}, exists=real).status, "repaired")
            self.assertEqual(open(path).read(), startup.entry("/repo"))

    def test_switching_it_on_writes_the_file_and_off_removes_it(self):
        real = lambda p: True                                       # "/repo" stands in for a real install here
        with tempfile.TemporaryDirectory() as home:
            self.assertFalse(startup.enabled(home, {}))
            path = startup.set_enabled(True, "/repo", home, {}, exists=real).path
            self.assertTrue(startup.enabled(home, {}))
            self.assertIn("--fullscreen", open(path).read())
            startup.set_enabled(True, "/repo", home, {}, exists=real)            # on twice is still on
            self.assertTrue(startup.enabled(home, {}))
            startup.set_enabled(False, "/repo", home, {})
            self.assertFalse(os.path.exists(path))
            startup.set_enabled(False, "/repo", home, {})           # off twice is not an error

    def test_the_flag_is_what_main_looks_for(self):
        self.assertTrue(startup.wants_fullscreen(["ops_gui", "--fullscreen"]))
        self.assertFalse(startup.wants_fullscreen(["ops_gui", "--tab", "Wi-Fi"]))



    def test_running_from_a_temp_dir_does_not_change_an_existing_good_entry(self):
        on_home = lambda p: p.startswith("/home")                   # only the real home install is persistent
        with tempfile.TemporaryDirectory() as home:
            good = "/home/shane/aiov2_ctl-ace"
            path = startup.set_enabled(True, good, home, {}, exists=on_home).path
            before = open(path).read()
            # A trial build in /tmp runs repair(); it must NOT repoint the file at the temp dir.
            self.assertEqual(startup.repair("/tmp/wt-trial", home, {}, exists=on_home).status, "unchanged")
            self.assertEqual(open(path).read(), before)
            exec_line = [l[5:] for l in before.splitlines() if l.startswith("Exec=")][0]
            self.assertEqual(startup.exec_repo_path(exec_line), good)

    def test_running_from_a_temp_dir_does_not_create_an_entry(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(startup.repair("/tmp/wt-trial", home, {}).status, "unchanged")     # no file: nothing to repair
            self.assertFalse(startup.enabled(home, {}))
            self.assertEqual(startup.set_enabled(True, "/tmp/wt-trial", home, {}).status, "temporary_refused")            # switch declines a throwaway run
            self.assertFalse(startup.enabled(home, {}))

    def test_a_bad_quoted_file_with_a_real_path_is_requoted_with_the_same_path(self):
        on_home = lambda p: p.startswith("/home")
        with tempfile.TemporaryDirectory() as home:
            real = "/home/shane/aiov2_ctl-ace"
            p = startup.path(home, {})
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:                                 # old bad shell-quoting, but a real path
                f.write("[Desktop Entry]\nType=Application\n"
                        "Exec=sh -c 'cd '\\''%s'\\'' && exec python3 -m ops_gui --fullscreen'\n" % real)
            # running copy is a different /tmp trial: the path in the file must be preserved, not substituted
            self.assertEqual(startup.repair("/tmp/wt-trial", home, {}, exists=on_home).status, "repaired")
            self.assertEqual(open(p).read(), startup.entry(real))

    def test_a_dead_path_is_corrected_only_to_a_running_install(self):
        install = "/home/shane/aiov2_ctl-ace"
        here = lambda p: p in (install, os.path.join(install, "ops_gui"))   # only the running copy is real
        with tempfile.TemporaryDirectory() as home:
            p = startup.path(home, {})
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:                                 # points at a folder that has gone
                f.write("[Desktop Entry]\nType=Application\n"
                        "Exec=sh -c 'cd '\\''/home/shane/old-gone'\\'' && exec python3 -m ops_gui --fullscreen'\n")
            self.assertEqual(startup.repair(install, home, {}, exists=here).status, "repaired")
            self.assertEqual(startup.exec_repo_path(
                [l[5:] for l in open(p).read().splitlines() if l.startswith("Exec=")][0]), install)

    def test_persistent_repo_rejects_throwaway_and_missing_paths(self):
        yes = lambda p: True
        for bad in ("/tmp/x", "/var/tmp/x", "/run/x", "/dev/shm/x", "/tmp", ""):
            self.assertFalse(startup.persistent_repo(bad, exists=yes), bad)
        self.assertFalse(startup.persistent_repo("/home/u/aiov2_ctl-ace", exists=lambda p: False))
        self.assertTrue(startup.persistent_repo("/home/u/aiov2_ctl-ace", exists=yes))

    def test_exec_repo_path_round_trips_with_entry(self):
        for repo in ("/home/u/aiov2_ctl-ace", "/home/u/my ops' copy", '/home/u/50% $HOME `x` "q" \\b'):
            line = [l[5:] for l in startup.entry(repo).splitlines() if l.startswith("Exec=")][0]
            self.assertEqual(startup.exec_repo_path(line), repo)
        self.assertIsNone(startup.exec_repo_path("not an exec line"))


    def test_explicit_outcomes_and_read_only_diagnostic(self):
        with tempfile.TemporaryDirectory() as home:
            repo = "/home/shane/aio"
            real = lambda p: p in (repo, repo + "/ops_gui")
            target = startup.path(home, {})
            self.assertEqual(startup.set_enabled(True, repo, home, {}, exists=lambda p: False).status, "no_install")
            with patch("ops_gui.startup.os.replace", side_effect=PermissionError("read-only")):
                self.assertEqual(startup.set_enabled(True, repo, home, {}, exists=real).status, "write_failed")
            self.assertEqual(startup.diagnostic(home, {}, exists=real).status, "disabled")
            self.assertEqual(startup.set_enabled(True, repo, home, {}, exists=real).status, "enabled")
            with open(target, "a") as f:
                f.write("X-Test-Preserve=true\n")
            result = startup.diagnostic(home, {}, exists=real)
            self.assertEqual((result.status, result.path, result.configured_repo), ("enabled", target, repo))
            self.assertEqual(startup.set_enabled(True, "/tmp/test", home, {}, exists=real).status, "unchanged")
            self.assertEqual(startup.repair("/tmp/test", home, {}, exists=real).status, "unchanged")
            with open(target) as f:
                self.assertIn("X-Test-Preserve=true", f.read())
            self.assertEqual(startup.set_enabled(False, home=home, env={}).status, "disabled")
            self.assertEqual(startup.set_enabled(False, home=home, env={}).status, "unchanged")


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
