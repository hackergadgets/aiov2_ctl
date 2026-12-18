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
    from PyQt6.QtCore import QRect, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPen
    from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

    from . import style

    def tok():
        return style.TOKENS["light" if getattr(win, "theme", "dark") == "light" else "dark"]

    state = {"entries": credits.credits_for(None), "start": None, "playing": False, "proc": None}

    class Roll(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumHeight(200)

        def paintEvent(self, _e):
            t = tok()
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(t["field"]))
            p.setPen(QPen(QColor(t["border"]), 2))
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
            font = style.pixel_font(16)
            p.setFont(font)
            line_h = 22
            lines = credits.roll_lines(state["entries"])
            width = max(1, self.width() - 16)
            flags = Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap
            metrics = p.fontMetrics()
            heights = [max(line_h, metrics.boundingRect(QRect(0, 0, width, 0), int(flags), text).height())
                       for text in lines]
            content_h = sum(heights)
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

    def tune_loop():
        while state["playing"]:
            proc = credits.start_tune()
            state["proc"] = proc
            if proc is None:
                return
            if not state["playing"]:
                credits.stop_tune(proc)
                return
            proc.wait()

    def fetch():
        keys = load_installed()
        state["entries"] = credits.credits_for(keys)

    timer = QTimer(w)
    timer.setInterval(TICK_MS)
    timer.timeout.connect(roll.update)

    def on_play():
        if state["playing"]:
            return
        state["playing"] = True
        state["start"] = time.monotonic()
        timer.start()
        threading.Thread(target=tune_loop, daemon=True).start()

    def on_stop():
        state["playing"] = False
        state["start"] = None
        timer.stop()
        credits.stop_tune(state["proc"])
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
