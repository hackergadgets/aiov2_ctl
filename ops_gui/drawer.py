"""
The activity drawer: a panel that slides up over the bottom of the app, so you never have to leave the app
(or full screen) to see what it has been doing.

It is the app's own internal log: a short record of what the app just did (rails switched, scans,
notifications). It is read only, with no command input of its own; to work in a shell, open the Terminal tab,
or use WINDOW for your system's own terminal (the one set by $TERMINAL or Debian's x-terminal-emulator) next
to the app, and CONSOLE to swap to the ops console. The helpers at the top are pure so they can be tested
without a screen.
"""
import re
import time

ACTIVITY_LIMIT = 300
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


class ActivityLog:
    """A short, bounded record of what the app has done. Newest last."""

    def __init__(self, limit=ACTIVITY_LIMIT):
        self.limit = limit
        self.entries = []
        self.listeners = []

    def add(self, text, level="info", now=None):
        text = " ".join(str(text).split())
        if not text:
            return
        entry = (time.strftime("%H:%M:%S", time.localtime(now)), level, text)
        self.entries = (self.entries + [entry])[-self.limit:]
        for fn in list(self.listeners):
            try:
                fn(entry)
            except Exception:
                pass

    def lines(self, count=None):
        out = [f"{t}  {text}" for t, _l, text in self.entries]
        return out[-count:] if count else out


def strip_ansi(text):
    return _ANSI.sub("", text or "")


def clean_output(text):
    """Terminal output made fit to show: no colour codes, no NULs, plain line ends, backspaces applied."""
    text = strip_ansi(text).replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    while "\x08" in text:
        text = re.sub(r"[^\x08]\x08", "", text, count=1) if re.search(r"[^\x08]\x08", text) else text.replace("\x08", "")
    return text


def drawer_height(window_height):
    """About 42 percent of the window, never tiny and never most of it."""
    return max(200, min(int(window_height * 0.42), 380))


def build_drawer(win):
    from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QRect, Qt
    from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

    FONT = 'font-family: "Spleen 8x16"; font-size: 16px;'

    class Drawer(QFrame):
        def __init__(self):
            super().__init__(win)
            self.setObjectName("drawer")
            self.hide()
            self.anim = QPropertyAnimation(self, b"geometry", self)
            self.anim.setDuration(150)
            self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(10, 8, 10, 8)
            bar = QHBoxLayout()
            title = QLabel("ACTIVITY")
            title.setStyleSheet(FONT)
            bar.addWidget(title)
            bar.addStretch(1)
            self.history_btn = None
            for text, slot, tip in (("HISTORY", self.open_history, "Past notifications (source and severity filters)"),
                                    ("WINDOW", self.open_window, "Open your system terminal next to the app"),
                                    ("SWITCH TO CONSOLE", win.open_terminal, "Swap to the ops console"),
                                    ("CLOSE", self.close_drawer, "Close (Esc)")):
                b = QPushButton(text)
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.setStyleSheet(FONT)
                b.setToolTip(tip)
                b.clicked.connect(slot)
                bar.addWidget(b)
                if text == "HISTORY":
                    self.history_btn = b
            lay.addLayout(bar)
            self.log_view = QPlainTextEdit()
            self.log_view.setReadOnly(True)
            self.log_view.setStyleSheet(FONT)
            lay.addWidget(self.log_view, 1)
            win.activity.listeners.append(self.on_activity)
            from . import style
            style.crisp_fonts(self)

        # ---- showing and hiding
        def target_rect(self):
            h = drawer_height(win.height())
            return QRect(12, win.height() - h - 40, win.width() - 24, h)

        def open_drawer(self):
            rect = self.target_rect()
            reduced = win.settings.get("reduce_motion")
            self.setGeometry(rect if reduced else QRect(rect.x(), win.height(), rect.width(), rect.height()))
            self.show()
            self.raise_()
            self.anim.stop()
            if not reduced:
                self.anim.setStartValue(self.geometry())
                self.anim.setEndValue(rect)
                self.anim.start()
            self.refresh_log()
            self.update_history_badge()

        def close_drawer(self):
            self.anim.stop()
            self.hide()
            win.setFocus()

        def toggle(self):
            if self.isVisible():
                self.close_drawer()
            else:
                self.open_drawer()

        def reposition(self):
            if self.isVisible() and self.anim.state() == QPropertyAnimation.State.Stopped:
                self.setGeometry(self.target_rect())

        # ---- activity
        def refresh_log(self):
            self.log_view.setPlainText("\n".join(win.activity.lines()))
            self.log_view.verticalScrollBar().setValue(self.log_view.verticalScrollBar().maximum())

        def on_activity(self, entry):
            if self.isVisible():
                self.log_view.appendPlainText(f"{entry[0]}  {entry[2]}")

        def update_history_badge(self):
            """Show the unread notification count on the HISTORY button, so the drawer hints at what you missed."""
            if self.history_btn is None:
                return
            centre = getattr(win, "notifier", None)
            unread = int(getattr(centre, "unread", 0) or 0) if centre is not None else 0
            self.history_btn.setText(f"HISTORY ({unread})" if unread else "HISTORY")

        def open_history(self):
            """Open the past-notifications viewer. It reads the Center's bounded history and marks it read."""
            centre = getattr(win, "notifier", None)
            if centre is None:
                return
            from . import notify_history
            notify_history.view(win, centre)
            self.update_history_badge()

        def open_window(self):
            from ops_agent import handoff
            argv = handoff.plain_terminal_argv(os.path.expanduser("~"))
            if not argv or not handoff.launch_detached(argv):
                win.say("No terminal program found. Set $TERMINAL or install one (apt install lxterminal).")
            else:
                win.activity.add("opened a terminal window")

        def shutdown(self):
            pass

    return Drawer()


import os  # noqa: E402  (used by the Qt part above)
