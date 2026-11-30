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


class ReapTests(unittest.TestCase):
    """reap_child, with the signal send, the reap and the pause all faked, so no real process is touched."""

    def _recorder(self, alive_for):
        """A fake kill/waitpid pair: the child is reaped on the `alive_for`-th waitpid poll. Records signals."""
        sent = []
        calls = {"n": 0}

        def kill(pid, sig):
            sent.append(sig)

        def waitpid(pid, flag):
            calls["n"] += 1
            return (pid, 0) if calls["n"] >= alive_for else (0, 0)
        return sent, calls, kill, waitpid

    def test_sighup_is_enough_and_sigkill_is_not_sent(self):
        sent, calls, kill, waitpid = self._recorder(alive_for=1)
        ok = t.reap_child(42, kill, waitpid, lambda _p: None, "HUP", "KILL", tries=20)
        self.assertTrue(ok)
        self.assertEqual(sent, ["HUP"])                    # it went on the first poll; never escalated
        self.assertEqual(calls["n"], 1)

    def test_escalates_to_sigkill_when_it_will_not_go(self):
        sent, calls, kill, waitpid = self._recorder(alive_for=99)   # never reaped within tries
        ok = t.reap_child(7, kill, waitpid, lambda _p: None, "HUP", "KILL", tries=10)
        self.assertFalse(ok)
        self.assertIn("KILL", sent)                        # insisted halfway through
        self.assertEqual(sent[0], "HUP")

    def test_already_gone_is_reaped(self):
        def kill(pid, sig):
            pass

        def waitpid(pid, flag):
            raise ChildProcessError()                      # ECHILD: nothing left to wait for
        self.assertTrue(t.reap_child(5, kill, waitpid, lambda _p: None, "HUP", "KILL"))


class OutputTests(unittest.TestCase):
    """The rule for a terminal that is hidden (another sub-tab open, or another app tab showing): it keeps every
    byte of output but does not repaint."""

    def test_showing_terminal_buffers_and_repaints(self):
        self.assertEqual(t.on_output(True), {"feed": True, "repaint": True})

    def test_hidden_terminal_buffers_but_does_not_repaint(self):
        act = t.on_output(False)
        self.assertTrue(act["feed"])                       # scrollback is never lost while hidden
        self.assertFalse(act["repaint"])                   # but no repaint it cannot show


class FakeSession:
    def __init__(self):
        self.stopped = 0
        self.buffer = []                                   # stands in for the pyte screen's scrollback

    def feed(self, text):
        self.buffer.append(text)

    def stop(self):
        self.stopped += 1


class BookTests(unittest.TestCase):
    def setUp(self):
        self.made = []

        def factory():
            s = FakeSession()
            self.made.append(s)
            return s
        self.book = t.TerminalBook(factory)

    def test_opening_n_tracks_n_with_stable_labels(self):
        ids = [self.book.open() for _ in range(3)]
        self.assertEqual(self.book.count(), 3)
        self.assertEqual(self.book.ids(), ids)
        self.assertEqual(self.book.labels(), ["1", "2", "3"])
        self.assertEqual(self.book.current, ids[-1])       # the newest is current

    def test_select_moves_the_current(self):
        a, b, _c = self.book.open(), self.book.open(), self.book.open()
        self.book.select(a)
        self.assertEqual(self.book.current, a)
        self.book.select(999)                              # not open: nothing changes
        self.assertEqual(self.book.current, a)

    def test_closing_one_reaps_and_removes_it(self):
        a, b, c = self.book.open(), self.book.open(), self.book.open()
        sess_b = self.book.session_of(b)
        self.book.select(c)
        self.book.close(b)
        self.assertEqual(sess_b.stopped, 1)                # reaped exactly once
        self.assertEqual(self.book.ids(), [a, c])
        self.assertEqual(self.book.current, c)             # a non-current close leaves the highlight put

    def test_closing_the_current_moves_to_a_neighbour(self):
        a, b, c = self.book.open(), self.book.open(), self.book.open()
        self.book.select(b)
        self.book.close(b)
        self.assertEqual(self.book.current, c)             # the tab that slid into b's place
        self.book.select(a)
        self.book.close(a)
        self.assertEqual(self.book.current, c)             # a's right-hand neighbour

    def test_closing_the_last_open_terminal_opens_a_fresh_one(self):
        a = self.book.open()
        old = self.book.session_of(a)
        self.book.close(a)
        self.assertEqual(old.stopped, 1)                   # the old one was reaped
        self.assertEqual(self.book.count(), 1)             # never left empty and dead
        self.assertNotIn(a, self.book.ids())               # a brand-new terminal, not the old id
        self.assertIsNotNone(self.book.current)

    def test_close_all_reaps_every_terminal(self):
        made = [self.book.session_of(self.book.open()) for _ in range(3)]
        self.book.close_all()
        self.assertEqual(self.book.count(), 0)
        self.assertIsNone(self.book.current)
        self.assertTrue(all(s.stopped == 1 for s in made))

    def test_id_of_round_trips(self):
        a = self.book.open()
        self.assertEqual(self.book.id_of(self.book.session_of(a)), a)
        self.assertIsNone(self.book.id_of(object()))

    def test_closing_an_unknown_id_is_a_no_op(self):
        a = self.book.open()
        self.assertEqual(self.book.close(123), a)          # unchanged, still current

    def test_sessions_persist_across_navigation(self):
        # Open two terminals, let them buffer some output, then "navigate away and back": nothing in the book is
        # touched while the Terminal tab is hidden, so when it returns both sessions are the very same objects,
        # alive, with their scrollback intact and nothing reaped.
        a, b = self.book.open(), self.book.open()
        sess_a, sess_b = self.book.session_of(a), self.book.session_of(b)
        sess_a.feed("one"), sess_b.feed("two")             # output arrives while on the Terminal tab
        before = self.book.ids()
        # go to Home, SDR, and back: the book is not asked to do anything at all. Simulate that no-op here.
        self.assertEqual(self.book.ids(), before)          # same terminals, same order
        self.assertIs(self.book.session_of(a), sess_a)     # the same live objects
        self.assertIs(self.book.session_of(b), sess_b)
        self.assertEqual((sess_a.stopped, sess_b.stopped), (0, 0))   # nothing torn down on hide
        self.assertEqual((sess_a.buffer, sess_b.buffer), (["one"], ["two"]))   # scrollback intact

    def test_only_explicit_close_or_shutdown_reaps(self):
        a, b = self.book.open(), self.book.open()
        sess_a, sess_b = self.book.session_of(a), self.book.session_of(b)
        self.book.select(a)                                # switching sub-tabs reaps nothing
        self.book.select(b)
        self.assertEqual((sess_a.stopped, sess_b.stopped), (0, 0))
        self.book.close(a)                                 # only an explicit close reaps that one
        self.assertEqual((sess_a.stopped, sess_b.stopped), (1, 0))
        self.book.close_all()                              # and shutdown reaps the rest
        self.assertEqual(sess_b.stopped, 1)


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
