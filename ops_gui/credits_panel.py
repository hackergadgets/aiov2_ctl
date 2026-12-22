"""The Credits panel: a Windows 98 installer style "Setup complete" window whose Play button rolls the
credits up the screen like the end of a film, in the pixel font, with a little looping chiptune.

It only thanks people for what is installed: the list comes from ops_agent.credits.credits_for, fed by
the installer features report (aiov2_ctl --features --json). Colours and fonts are read live from
ops_gui.style on every paint, so it repaints correctly in each skin. The tune
is off until Play is pressed, and fails silent with no aplay or sound device.
"""
import subprocess
import threading
import time

from ops_agent import credits

TICK_MS = 33
CONTROLS_HIDE_MS = 3000          # the close button goes away again this long after the pointer stops


def load_installed(run=subprocess.run):
    """Installed feature keys from the features report, or None when it cannot be read (show everyone)."""
    from . import features
    try:
        out = run(features.REPORT_ARGS, capture_output=True, text=True, timeout=10).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return credits.installed_keys(features.parse_report(out))


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate). Leaving the panel stops the roll and the tune."""
    from PyQt6.QtCore import QPoint, QRect, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPen, QShortcut
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

    from . import style

    def tok():
        return style.TOKENS["light" if getattr(win, "theme", "dark") == "light" else "dark"]

    state = {"entries": credits.credits_for(None), "start": None, "session": None, "ended": False}
    volumes = []
    window_return = None
    fullscreen = fullscreen_roll = None

    def duck_audio():
        sdr = getattr(win, "sdr", None)
        if sdr is not None and sdr.audio_enabled:
            gain = sdr.audio_gain
            volumes.append(lambda: setattr(sdr, "audio_gain", gain))
            sdr.audio_gain = gain - 20  # one tenth of the original amplitude
        page = getattr(win, "media_page", lambda: None)()
        player = getattr(page, "player", None)
        if player is not None and player.playbackState() == player.PlaybackState.PlayingState:
            audio = player.audioOutput()
            if audio is not None:
                volume = audio.volume()
                volumes.append(lambda: audio.setVolume(volume))
                audio.setVolume(volume * 0.1)

    def restore_audio():
        while volumes:
            try:
                volumes.pop()()
            except RuntimeError:
                pass  # the media page may have been destroyed during shutdown

    class Roll(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumHeight(200)
            self.content_h = None

        def paint_end_card(self, p, t):
            """What the roll rests on: the thanks and the two names as pixel block letters."""
            card = credits.end_card()
            w, h = self.width(), self.height()
            widest = max(len(rows[0]) for _, rows in card["names"])
            cell = max(2, min((w - 48) // widest, h // 40))
            block = 5 * cell
            total = 40 + 28 + sum(block + 26 for _ in card["names"]) + 30
            y = max(8, (h - total) // 2)
            p.setFont(style.pixel_font(32 if w >= 700 else 16))
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(0, y, w, 40), int(Qt.AlignmentFlag.AlignCenter), card["thanks"])
            y += 40 + 28
            for index, (_name, rows) in enumerate(card["names"]):
                colour = QColor(t["accent"] if index == 0 else t["accent2"])
                left = (w - len(rows[0]) * cell) // 2
                for r, row in enumerate(rows):
                    for c, mark in enumerate(row):
                        if mark == "#":
                            p.fillRect(QRect(left + c * cell, y + r * cell, cell, cell), colour)
                y += block + 26
            p.setFont(style.pixel_font(16))
            p.setPen(QColor(t["muted"]))
            p.drawText(QRectF(0, y, w, 24), int(Qt.AlignmentFlag.AlignCenter), card["note"])

        def paintEvent(self, _e):
            t = tok()
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(t["field"]))
            p.setPen(QPen(QColor(t["border"]), 2))
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
            if state["ended"] and state["start"] is not None:
                self.paint_end_card(p, t)
                p.end()
                return
            font = style.pixel_font(16)
            p.setFont(font)
            line_h = 22
            lines = credits.roll_lines(state["entries"])
            width = max(1, self.width() - 16)
            flags = Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap
            metrics = p.fontMetrics()
            heights = [max(line_h, metrics.boundingRect(QRect(0, 0, width, 0), int(flags), text).height())
                       for text in lines]
            content_h = self.content_h = sum(heights)
            if state["start"] is None:
                y = 16.0
            else:
                elapsed = (time.monotonic() - state["start"]) * 1000
                y = credits.scroll_offset(elapsed, self.height(), content_h)
            heads = {e["role"].upper() for e in state["entries"]} | {"CREDITS"}
            top = y
            for i, (text, height) in enumerate(zip(lines, heights)):
                if top + height >= 0 and top <= self.height():
                    p.setPen(QColor(t["accent"] if text in heads or i == 0 else t["text"]))
                    p.drawText(QRectF(8, top, width, height), int(flags), text)
                top += height
            p.end()

    class Overlay(QWidget):
        """The full screen roll. Nothing but the credits shows until the pointer is really moved; then a
        small close button appears in the corner for a few seconds."""

        def __init__(self, parent):
            super().__init__(parent)
            self.setMouseTracking(True)
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.setCursor(Qt.CursorShape.BlankCursor)
            self.shown_at, self.origin = time.monotonic(), None
            self.close_b = QPushButton("X", self)
            self.close_b.setObjectName("iconbtn")
            self.close_b.setToolTip("Close the credits")
            self.close_b.setFixedSize(44, 44)
            self.close_b.hide()
            self.hide_timer = QTimer(self)
            self.hide_timer.setSingleShot(True)
            self.hide_timer.setInterval(CONTROLS_HIDE_MS)
            self.hide_timer.timeout.connect(self.hide_controls)

        def place(self):
            self.close_b.move(self.width() - self.close_b.width() - 12, 12)

        def resizeEvent(self, event):
            self.place()
            super().resizeEvent(event)

        def show_controls(self):
            self.place()
            self.close_b.show()
            self.close_b.raise_()
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.hide_timer.start()

        def hide_controls(self):
            self.close_b.hide()
            self.setCursor(Qt.CursorShape.BlankCursor)
            self.origin = None

        def mouseMoveEvent(self, event):
            here = event.position().toPoint()
            if self.origin is None:
                self.origin = QPoint(here)
            moved = (here - self.origin).manhattanLength()
            if self.close_b.isVisible() or credits.controls_due(moved, time.monotonic() - self.shown_at):
                self.show_controls()
            super().mouseMoveEvent(event)

        def mousePressEvent(self, event):
            if state["ended"]:
                on_stop()                      # resting on the end card: a click anywhere closes it
            else:
                self.show_controls()

        def keyPressEvent(self, event):
            if state["ended"]:
                on_stop()
            else:
                super().keyPressEvent(event)

    w = QWidget()
    lay = QVBoxLayout(w)
    bar = QLabel(" aiov2_ctl Setup")
    sub = QLabel("Setup has finished installing. Meet the people and projects behind it.")
    sub.setWordWrap(True)
    roll = Roll()
    play = QPushButton("Play")
    stop = QPushButton("Stop")
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(play)
    row.addWidget(stop)
    for x in (bar, sub):
        lay.addWidget(x)
    lay.addWidget(roll, 1)
    lay.addLayout(row)

    def restyle():
        t = tok()
        bar.setFont(style.pixel_font(16))
        bar.setStyleSheet(f"background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {t['accent']}, "
                          f"stop:1 {t['accent2']}); color: #ffffff; padding: 4px;")
        sub.setStyleSheet(f"color: {t['muted']};")

    def tune_loop(session):
        try:
            while not session["done"].is_set():
                proc = credits.start_tune()
                session["proc"] = proc
                if proc is None:
                    return
                if session["done"].is_set():
                    credits.stop_tune(proc)
                    return
                if proc.wait() != 0:
                    return
        finally:
            session["done"].set()

    def fetch():
        keys = load_installed()
        state["entries"] = credits.credits_for(keys)

    timer = QTimer(w)
    timer.setInterval(TICK_MS)

    def tick():
        if state["session"]["done"].is_set():
            restore_audio()
        fullscreen.setGeometry(fullscreen.parentWidget().rect())
        fullscreen.raise_()
        now = time.monotonic()
        if hasattr(win, "last_input"):
            win.last_input = now  # keep the app screensaver away during the roll
        if state["ended"]:
            return                             # resting on the end card: nothing moves
        elapsed = now - state["start"]
        if fullscreen_roll.content_h is not None and credits.roll_finished(
                elapsed * 1000, fullscreen_roll.height(), fullscreen_roll.content_h):
            # The film is over: the tune stops, other sound comes back, and the picture rests on the end card.
            state["ended"] = True
            session = state["session"]
            session["done"].set()
            credits.stop_tune(session["proc"])
            restore_audio()
        fullscreen_roll.update()

    timer.timeout.connect(tick)

    def on_play():
        nonlocal fullscreen, fullscreen_roll, window_return
        if state["session"] is not None:
            return
        window = w.window()
        if hasattr(win, "saver_stop"):
            win.saver_stop()
        if hasattr(win, "nav_drop"):
            win.nav_drop()
        fullscreen = Overlay(window)
        fullscreen.setObjectName("creditsFullscreen")
        fullscreen.setAutoFillBackground(True)
        layout = QVBoxLayout(fullscreen)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        fullscreen_roll = Roll()
        fullscreen_roll.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        fullscreen_roll.setMouseTracking(True)
        layout.addWidget(fullscreen_roll, 1)
        fullscreen.close_b.clicked.connect(on_stop)
        shortcut = QShortcut(Qt.Key.Key_Escape, fullscreen)
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(on_stop)
        if not window.isFullScreen():
            window_return = window.windowState(), window.saveGeometry()
            window.showFullScreen()
        fullscreen.setGeometry(window.rect())
        fullscreen.show()
        fullscreen.raise_()
        fullscreen.setFocus()
        session = {"done": threading.Event(), "proc": None}
        state["session"] = session
        state["ended"] = False
        state["start"] = time.monotonic()
        duck_audio()
        timer.start()
        threading.Thread(target=tune_loop, args=(session,), daemon=True).start()

    def on_stop():
        nonlocal fullscreen, fullscreen_roll, window_return
        session = state["session"]
        if session is None:
            return
        state["session"] = None
        state["start"] = None
        state["ended"] = False
        timer.stop()
        session["done"].set()
        credits.stop_tune(session["proc"])
        restore_audio()
        window = fullscreen.parentWidget()
        fullscreen.hide()
        fullscreen.deleteLater()
        fullscreen = fullscreen_roll = None
        if window_return is not None:
            previous, geometry = window_return
            window_return = None
            window.restoreGeometry(geometry)
            window.setWindowState(previous)
        play.setFocus()
        roll.update()

    play.clicked.connect(on_play)
    stop.clicked.connect(on_stop)

    def activate():
        restyle()
        threading.Thread(target=fetch, daemon=True).start()
        roll.update()

    def deactivate():
        on_stop()

    w.restyle = restyle
    restyle()
    return w, activate, deactivate
