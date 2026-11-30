import importlib
import os
import struct
import unittest

from ops_gui import terminal as t


class SwitchTests(unittest.TestCase):
    def test_user_folder_is_under_the_share_path(self):
        self.assertTrue(t.user_folder("/home/x").endswith("/.local/share/aiov2_ctl/terminal"))

    def test_wanted_follows_the_switch_file(self):
        seen = {}

        def isfile(path):
            seen["path"] = path
            return True
        self.assertTrue(t.wanted("/u", isfile=isfile))
        self.assertEqual(seen["path"], "/u/enabled")
        self.assertFalse(t.wanted("/u", isfile=lambda _p: False))


class ShellTests(unittest.TestCase):
    def test_uses_shell_env_as_a_login_shell(self):
        self.assertEqual(t.shell_command({"SHELL": "/usr/bin/zsh"}), ["/usr/bin/zsh", "-zsh"])

    def test_falls_back_to_bash(self):
        self.assertEqual(t.shell_command({}), ["/bin/bash", "-bash"])
        self.assertEqual(t.shell_command({"SHELL": "   "}), ["/bin/bash", "-bash"])


class GridTests(unittest.TestCase):
    def test_fits_whole_cells_and_keeps_a_floor(self):
        self.assertEqual(t.grid_size(800, 480, 8, 16), (100, 30))
        self.assertEqual(t.grid_size(10, 10, 8, 16), (t.MIN_COLS, t.MIN_ROWS))

    def test_bad_metrics_never_divide_by_zero(self):
        self.assertEqual(t.grid_size(800, 480, 0, 0), (t.MIN_COLS, t.MIN_ROWS))

    def test_winsize_is_four_shorts_rows_then_cols(self):
        self.assertEqual(t.winsize(24, 80, 640, 384), struct.pack("HHHH", 24, 80, 640, 384))


class ColourTests(unittest.TestCase):
    def test_default_gives_the_callers_default(self):
        self.assertEqual(t.term_colour("default", default="#abcabc"), "#abcabc")
        self.assertEqual(t.term_colour("", default="#abcabc"), "#abcabc")

    def test_named_ansi_colours_map_to_the_palette(self):
        self.assertEqual(t.term_colour("red"), t.TERM_COLOURS["red"])
        self.assertEqual(t.term_colour("cyan"), t.TERM_COLOURS["cyan"])

    def test_bold_brightens_a_base_colour(self):
        self.assertEqual(t.term_colour("green", bold=True), t.TERM_COLOURS["brightgreen"])
        # an already-bright name does not double-brighten
        self.assertEqual(t.term_colour("brightred", bold=True), t.TERM_COLOURS["brightred"])

    def test_true_colour_hex_passes_through(self):
        self.assertEqual(t.term_colour("ff8800"), "#ff8800")

    def test_unknown_gives_default(self):
        self.assertEqual(t.term_colour("chartreuse", default="#123123"), "#123123")


class KeyTests(unittest.TestCase):
    def test_ctrl_letters_fold_to_their_codes(self):
        self.assertEqual(t.ctrl_byte("c"), b"\x03")
        self.assertEqual(t.ctrl_byte("C"), b"\x03")
        self.assertEqual(t.ctrl_byte("a"), b"\x01")

    def test_ctrl_symbols(self):
        self.assertEqual(t.ctrl_byte("["), b"\x1b")
        self.assertEqual(t.ctrl_byte(" "), b"\x00")

    def test_ctrl_of_a_non_key_is_none(self):
        self.assertIsNone(t.ctrl_byte("1"))
        self.assertIsNone(t.ctrl_byte(""))
        self.assertIsNone(t.ctrl_byte("ab"))

    def test_arrow_sequences_are_the_xterm_ones(self):
        self.assertEqual(t.KEY_SEQUENCES["up"], b"\x1b[A")
        self.assertEqual(t.KEY_SEQUENCES["backspace"], b"\x7f")
        self.assertEqual(t.KEY_SEQUENCES["enter"], b"\r")


class ImportTests(unittest.TestCase):
    def test_module_imports_without_pyte_or_a_screen(self):
        # Reimporting must not pull in pyte, pty or termios at module scope.
        importlib.reload(t)
        self.assertTrue(hasattr(t, "build"))


@unittest.skipIf(not hasattr(os, "openpty"), "no pseudo terminal support")
class PtyTests(unittest.TestCase):
    def test_openpty_round_trip(self):
        # A minimal check that the platform's pty primitives behave as build() expects, without a Qt screen.
        master, slave = os.openpty()
        try:
            os.write(slave, b"hi")
            self.assertEqual(os.read(master, 2), b"hi")
        finally:
            os.close(master)
            os.close(slave)


if __name__ == "__main__":
    unittest.main()
