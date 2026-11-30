"""The helpers that swap between the app and the terminal console."""
import os
import shlex
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_agent import handoff  # noqa: E402


class HandoffTests(unittest.TestCase):
    def test_desktop_handoff_uses_system_python_even_inside_a_tool_virtualenv(self):
        self.assertIn("exec /usr/bin/python3 ops.py", handoff.console_command("/x"))
        self.assertIn("exec /usr/bin/python3 -m ops_gui", handoff.app_command("/x"))

    def test_display_detection(self):
        self.assertTrue(handoff.has_display({"WAYLAND_DISPLAY": "wayland-0"}))
        self.assertTrue(handoff.has_display({"DISPLAY": ":0"}))
        self.assertFalse(handoff.has_display({}))

    def test_terminal_choice_follows_what_is_installed(self):
        argv = handoff.terminal_argv("/home/u/ops", which=lambda p: p if p == "xterm" else None, env={})
        self.assertEqual(argv[:3], ["xterm", "-e", "sh"])
        self.assertIn("ops.py --no-prompts", argv[-1])
        first = handoff.terminal_argv("/home/u/ops", which=lambda p: p, env={})
        self.assertEqual(first[0], "x-terminal-emulator")           # the system's own choice comes first
        lx = handoff.terminal_argv("/home/u/ops", which=lambda p: None if p == "x-terminal-emulator" else p, env={})
        self.assertEqual(lx[0], "lxterminal")
        self.assertIsNone(handoff.terminal_argv("/x", which=lambda p: None, env={}))

    def test_paths_with_spaces_are_quoted(self):
        cmd = handoff.console_command("/home/a b/ops")
        self.assertIn("'/home/a b/ops'", cmd)
        self.assertIn("-m ops_gui --tab SDR", handoff.app_command("/x", "SDR"))
        self.assertNotIn("--tab", handoff.app_command("/x"))

    def test_delayed_wraps_for_sh(self):
        self.assertEqual(handoff.delayed("echo hi", 2), ["sh", "-c", "sleep 2; echo hi"])
        self.assertEqual(handoff.delayed(["a b", "c"], 1)[2], "sleep 1; 'a b' c")


if __name__ == "__main__":
    unittest.main()


class ConsoleFlagTests(unittest.TestCase):
    def test_no_prompts_keeps_rails_as_they_are(self):
        from ops_agent import power
        self.assertEqual(power.startup_enabled({"GPS": False, "SDR": True}), {"GPS": False, "SDR": True})
        self.assertEqual(power.startup_enabled(None), {})

    def test_the_flag_exists_and_skips_the_exit_prompt(self):
        import inspect
        import importlib
        src = inspect.getsource(importlib.import_module("ops_agent.main").main)
        self.assertIn('"--no-prompts"', src)
        self.assertIn("if not args.no_prompts:", src)


class ShiftAliasTests(unittest.TestCase):
    def test_capital_letter_is_added(self):
        out = handoff.with_shift_aliases([("shift+g", "open_app", "Open app"), ("c", "next", "x")])
        self.assertEqual(out[0], ("shift+g,G", "open_app", "Open app"))
        self.assertEqual(out[1], ("c", "next", "x"))

    def test_other_keys_are_left_alone(self):
        keys = [("shift+tab", "a", "b"), ("ctrl+g", "a", "b"), ("shift+1", "a", "b"), ("G", "a", "b")]
        self.assertEqual(handoff.with_shift_aliases(keys), keys)

    def test_not_added_twice(self):
        out = handoff.with_shift_aliases([("shift+g,G", "a", "b")])
        self.assertEqual(out[0][0], "shift+g,G")


class TerminalPreferenceTests(unittest.TestCase):
    ALL = {"lxterminal", "x-terminal-emulator", "foot", "alacritty", "xterm"}

    def which(self, have):
        return lambda name: f"/usr/bin/{name}" if name in have else None

    def test_the_terminal_variable_wins(self):
        argv = handoff.terminal_argv("/opt/ops", self.which(self.ALL | {"kitty"}), {"TERMINAL": "kitty"})
        self.assertEqual(argv[:2], ["kitty", "-e"])
        self.assertIn("ops.py --no-prompts", argv[-1])

    def test_then_the_debian_alternative(self):
        argv = handoff.terminal_argv("/opt/ops", self.which(self.ALL), {})
        self.assertEqual(argv[0], "x-terminal-emulator")

    def test_then_the_known_ones(self):
        argv = handoff.terminal_argv("/opt/ops", self.which({"foot", "xterm"}), {})
        self.assertEqual(argv[0], "foot")
        self.assertIsNone(handoff.terminal_argv("/opt/ops", self.which(set()), {}))

    def test_odd_terminal_values_are_ignored(self):
        for bad in ("/bin/sh", "-x", "a/b", "  "):
            argv = handoff.terminal_argv("/opt/ops", self.which(self.ALL), {"TERMINAL": bad})
            self.assertEqual(argv[0], "x-terminal-emulator", bad)

    def test_a_plain_terminal_has_no_command(self):
        for have, want in (({"lxterminal"}, ["lxterminal", "--no-remote", "--working-directory=/home/u"]),
                           ({"x-terminal-emulator"}, ["x-terminal-emulator"]), ({"foot"}, ["foot"]),
                           ({"xterm"}, ["xterm"])):
            argv = handoff.plain_terminal_argv("/home/u", self.which(have), {})
            self.assertEqual(argv, want)
        self.assertIsNone(handoff.plain_terminal_argv("/home/u", self.which(set()), {}))
        self.assertEqual(handoff.plain_terminal_argv("/h", self.which({"kitty"}), {"TERMINAL": "kitty"}), ["kitty"])


class WaylandTerminalTests(unittest.TestCase):
    WAYLAND = {"WAYLAND_DISPLAY": "wayland-0"}

    def which(self, names):
        return lambda program: f"/usr/bin/{program}" if program in names else None

    def resolve(self, path):
        return "/usr/bin/lxterm" if path.endswith("/x-terminal-emulator") else path

    def test_wayland_only_skips_x11_debian_alternative_for_gtk_terminal(self):
        argv = handoff.terminal_argv('/opt/ops', self.which({'x-terminal-emulator', 'lxterminal'}),
                                     self.WAYLAND, resolve=self.resolve)
        self.assertEqual(argv[:3], ['lxterminal', '--no-remote', '--working-directory=/opt/ops'])
        self.assertEqual(shlex.split(argv[-1]), ['sh', '-c', handoff.console_command('/opt/ops')])
        plain = handoff.plain_terminal_argv('/opt/ops', self.which({'x-terminal-emulator', 'lxterminal'}),
                                           self.WAYLAND, resolve=self.resolve)
        self.assertEqual(plain, argv[:3])

    def test_valid_preferred_terminal_is_preserved_on_wayland(self):
        argv = handoff.terminal_argv('/repo', self.which({'kitty', 'lxterminal'}),
                                     dict(self.WAYLAND, TERMINAL='kitty'), resolve=self.resolve)
        self.assertEqual(argv[0], 'kitty')

    def test_x11_preference_is_skipped_without_display(self):
        argv = handoff.terminal_argv('/repo', self.which({'xterm', 'lxterminal'}),
                                     dict(self.WAYLAND, TERMINAL='xterm'), resolve=self.resolve)
        self.assertEqual(argv[0], 'lxterminal')

    def test_x11_and_mixed_sessions_keep_the_debian_default(self):
        for env in ({'DISPLAY': ':0'}, dict(self.WAYLAND, DISPLAY=':0')):
            with self.subTest(env=env):
                argv = handoff.terminal_argv('/repo', self.which({'x-terminal-emulator', 'lxterminal'}),
                                             env, resolve=self.resolve)
                self.assertEqual(argv[0], 'x-terminal-emulator')

    def test_usable_wayland_debian_alternative_stays_preferred(self):
        argv = handoff.terminal_argv('/repo', self.which({'x-terminal-emulator', 'lxterminal'}),
                                     self.WAYLAND, resolve=lambda path: '/usr/bin/gnome-terminal')
        self.assertEqual(argv[0], 'x-terminal-emulator')

    def test_only_x11_terminals_is_no_usable_terminal_on_wayland(self):
        which = self.which({'x-terminal-emulator', 'xterm'})
        self.assertIsNone(handoff.terminal_argv('/repo', which, self.WAYLAND, resolve=self.resolve))
        self.assertIsNone(handoff.plain_terminal_argv('/repo', which, self.WAYLAND, resolve=self.resolve))

    def test_lxterminal_executes_shell_syntax_and_ticket_as_one_command(self):
        ticket = {handoff.SOCKET_ENV: '/private/a b/ready.sock', handoff.TOKEN_ENV: 'token'}
        folder = '/a folder/ops'
        argv = handoff.terminal_argv(folder, self.which({'lxterminal'}), self.WAYLAND,
                                     handoff_env=ticket, resolve=self.resolve)
        shell, flag, body = shlex.split(argv[-1])
        self.assertEqual((shell, flag), ('sh', '-c'))
        self.assertEqual(body, handoff.console_command(folder, ticket))
        self.assertIn('--no-remote', argv)
