"""How the microphone listens, for everything in the app that uses it: while a key is held, between two presses, or hands free.

Squelch and dictation are told `hold` when the key goes down and `let_go` when it comes up. The key can be one on the
keyboard, a button of the uConsole in gamepad mode, or a key on the screen held with the trackball or a finger."""
import time

from PyQt6.QtCore import QEvent, QObject, Qt, QTimer
from PyQt6.QtWidgets import QApplication

MODE, KEY = "mic_mode", "mic_key"                           # settings keys
HOLD, PRESS, FREE = "hold", "press", "free"
MODES = ((HOLD, "Push to talk"), (PRESS, "Press to start, press to stop"), (FREE, "Hands free"))
F7, RIGHT_CTRL = "f7", "rctrl"
KEYS = ((F7, "F7 (Fn and 7)"), ("f8", "F8 (Fn and 8)"), ("f9", "F9 (Fn and 9)"), (RIGHT_CTRL, "Right Ctrl"),
        ("pad-x", "X, in gamepad mode"), ("pad-y", "Y, in gamepad mode"))
SHORT = {F7: "F7", "f8": "F8", "f9": "F9", RIGHT_CTRL: "right Ctrl", "pad-x": "X", "pad-y": "Y"}
WHAT_KEYS = ("None of these types a letter. F7 always works too. X and Y stop doing their usual jobs while they are chosen. Right Ctrl "
             "still works with other keys, which ends the listening.")
CODES = {Qt.Key.Key_F7: F7, Qt.Key.Key_F8: "f8", Qt.Key.Key_F9: "f9"}
PRESSING = (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space)      # they hold down the key on the screen that has the ring
SHORTEST_S = .3                                             # held for less than this was a tap, not something said
LOST_MS = 400                                               # after the window loses the keyboard, a key counts as let go
TIP = "Hold the key down while you talk."
KINDS = (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride, QEvent.Type.MouseButtonRelease)


def saved_mode(settings):
    """Hands free until the person chooses: Conversation listens by itself and every other key is press and press again."""
    value = (settings or {}).get(MODE)
    return value if value in (HOLD, PRESS, FREE) else FREE


def saved_key(settings):
    value = (settings or {}).get(KEY)
    return value if value in SHORT else F7


def explain(settings):
    """What the chosen way means for each part of the app, with what cannot do it and what that does instead."""
    mode, key = saved_mode(settings), SHORT[saved_key(settings)]
    if mode == HOLD:
        return (f"Hold {key} while you talk and let go when you have finished. On Squelch's screen you can hold Talk or the microphone "
                "key instead, or X in gamepad mode. In a Conversation the microphone is on only while you hold.\n"
                "The Terminal tab keeps every key for itself, and other windows do not say when a key comes up. There, F7 and "
                "aiov2_ctl --dictate are press to start, press to stop.")
    if mode == PRESS:
        return ("Talk, the microphone key and F7 start with one press and stop with the next. In a Conversation, press Talk for "
                "each thing you say, and again when you have said it.")
    return ("A Conversation listens by itself and waits for a gap. This is the usual way. Talk, the microphone key, F7 and aiov2_ctl --dictate "
            "cannot start by themselves, so one press starts them and the next one stops them.")


def choose(win, key, value):
    """Keep a new way or a new key. A conversation that is open ends, as it was listening the old way."""
    from . import squelch_view
    held = getattr(win, "ptt", None)
    if held is not None:
        held.let_go(False)
    changed = key == MODE and saved_mode(win.settings) != value
    squelch_view.save(win, key, value)
    view = getattr(win, "squelch", None)
    if changed and view is not None and view.ears is not None:
        view.end_conversation("I listen a different way now. Press Conversation to carry on.")


def key_name(event):
    """Which of our keys this is, or ''. The two Ctrl keys differ only in what the keyboard itself reports."""
    if event.key() == Qt.Key.Key_Control:
        return RIGHT_CTRL if event.nativeVirtualKey() == 0xffe4 or event.nativeScanCode() == 105 else ""
    return CODES.get(event.key(), "")


class PushToTalk(QObject):
    """Follows one held key at a time. `source` is what is held, '' when nothing is."""
    kinds = KINDS

    def __init__(self, win, clock=time.monotonic):
        super().__init__(win)
        self.win, self.clock = win, clock
        self.source, self.since, self.user = "", 0.0, None
        self.lost_timer = QTimer(self)
        self.lost_timer.setSingleShot(True)
        self.lost_timer.setInterval(LOST_MS)
        self.lost_timer.timeout.connect(self.let_go)
        app = QApplication.instance()
        app.focusWindowChanged.connect(self.lost)
        app.applicationStateChanged.connect(self.lost)

    # ---- when a new press counts

    def holding(self):
        return saved_mode(self.win.settings) == HOLD

    def view(self):
        return self.win.squelch_open()

    def in_terminal(self):
        from . import terminal
        page = getattr(self.win, "pages", {}).get(terminal.TAB)
        focus = QApplication.focusWidget()
        return self.view() is None and page is not None and focus is not None and (focus is page or page.isAncestorOf(focus))

    def live(self):
        win = self.win
        return self.holding() and QApplication.activeWindow() is win and QApplication.activeModalWidget() is None and \
            QApplication.activePopupWidget() is None and getattr(win, "tour_overlay", None) is None and \
            not getattr(win, "_closing", False) and not win.saver_blocks() and not self.in_terminal()

    def on_talk_key(self):
        """The key on Squelch's screen that has the ring and is one to hold, or None."""
        view, focus = self.view(), QApplication.focusWidget()
        return focus if view is not None and focus is not None and focus.property("hold_key") and focus.isEnabled() and \
            not view.faded() else None

    # ---- what is held

    def start(self, source, field=False):
        if self.source or not self.live():
            return False
        self.source, self.since = source, self.clock()
        self.win.last_input = time.monotonic()
        view = self.view()
        if view is None:
            from . import dictate_panel
            self.user = dictate_panel.panel(self.win)
            begun = self.user.hold()
        else:
            self.user = view
            begun = view.hold(field)
        if not begun:
            self.source, self.user = "", None
        return True

    def let_go(self, said=None):
        """The key came up. `said` False means there is nothing to read, as after a tap."""
        self.lost_timer.stop()
        source, user = self.source, self.user
        self.source, self.user = "", None
        if source and user is not None:
            held = self.clock() - self.since
            user.let_go(held >= SHORTEST_S if said is None else said)

    def lost(self, *_):
        """The window may never be told that the key came up."""
        if self.source:
            self.lost_timer.start()

    # ---- where presses come from

    def seen(self, kind, event):
        """Look at an event before the rest of the app does. True when it has been used up."""
        if kind == QEvent.Type.MouseButtonRelease:
            if self.source == "pointer":                    # wherever the pointer has rolled to by now
                self.let_go()
            return False
        name = key_name(event)
        if not name and event.key() in PRESSING and (self.source == "enter" or self.holding() and self.on_talk_key() is not None):
            name = "enter"
        if self.source and self.source == name:
            if kind == QEvent.Type.KeyRelease and not event.isAutoRepeat():
                self.let_go()
            return self.used(kind, event, name)
        if self.source == RIGHT_CTRL and kind == QEvent.Type.KeyPress and event.key() != Qt.Key.Key_Control:
            self.let_go(False)                              # Ctrl and another key was a shortcut
            return False
        if not name or not (name in ("enter", F7) or name == saved_key(self.win.settings)) or not self.live():
            return False
        if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
            on = self.on_talk_key() if name == "enter" else None
            self.start(name, bool(on is not None and on.property("hold_field")))
        return self.used(kind, event, name)

    @staticmethod
    def used(kind, event, name):
        if name == RIGHT_CTRL:
            return False                                    # it stays a Ctrl key
        if kind == QEvent.Type.ShortcutOverride:
            event.accept()                                  # no shortcut fires; it comes back as a key press
        return True

    def pad(self, name, down):
        """A button of the uConsole in gamepad mode. True when it has been used up."""
        source = "pad-" + str(name)
        if not down:
            if self.source == source:
                self.let_go()
            return False
        view, on = self.view(), self.on_talk_key() if name == "a" else None
        if not name or not self.live() or not (saved_key(self.win.settings) == source or view is not None and name == "x" or on is not None):
            return False
        if view is not None:
            view.wake()
        self.start(source, bool(on is not None and on.property("hold_field")))
        return True

    def attach(self, key, field=False):
        """Make a key on the screen one that can be held."""
        key.setProperty("hold_key", True)
        key.setProperty("hold_field", field)
        key.pressed.connect(lambda: self.holding() and self.start("pointer", field))

    def clicked(self):
        """A key on the screen was clicked. True when that was the end of a hold, so it is not a press as well."""
        if not self.holding():
            return False
        if self.source == "pointer":                        # worked without the pointer, which is only a tap
            self.let_go()
        return True
