# SPDX-License-Identifier: MIT
"""The occupancy chart: time down, frequency across, each cell coloured by how far it stood out of the floor.

Built for the uConsole's trackball and keys, not touch: the chart takes focus, the arrow keys walk a cursor
over the cells and the readout under it says the frequency, the time slot, the level and where the kit was.
PageUp and PageDown jump a tenth of the chart. The panel around it picks a band, starts and stops a recording
in a background thread (ops_agent.occupancy.Recorder) and redraws from the file as passes arrive.

Mounted as the opt-in Occupancy tab (Settings, "Spectrum occupancy"). gps is the app's GPS object, or a
callable returning it (the app's shared engine comes and goes with the GPS rail), or None.
"""
import os
import threading
import time

from PyQt6.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ops_agent import occupancy
from ops_gui import style

MAX_DB = 30.0           # the top of the colour ramp


def _tokens():
    return style.TOKENS["dark" if style.theme() == "dark" else "light"]


def ramp(db, bg, accent, hot):
    """A cell's colour: the background when quiet, toward the accent past the busy line, toward hot at MAX_DB."""
    if db is None:
        return None
    f = max(0.0, min(1.0, db / MAX_DB))
    a, b = (QColor(bg), QColor(accent)) if f < 0.5 else (QColor(accent), QColor(hot))
    k = f * 2 if f < 0.5 else (f - 0.5) * 2
    return QColor(int(a.red() + (b.red() - a.red()) * k), int(a.green() + (b.green() - a.green()) * k),
                  int(a.blue() + (b.blue() - a.blue()) * k))


class OccupancyHeatmap(QWidget):
    cursorMoved = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(120)
        self.session = None
        self.matrix, self.times = [], []
        self.cur = [0, 0]           # row, column

    def set_session(self, session, buckets=120):
        self.session = session
        self.matrix, self.times = occupancy.heatmap(session, buckets) if session else ([], [])
        if self.matrix:
            self.cur[0] = min(self.cur[0], len(self.matrix) - 1)
            self.cur[1] = min(self.cur[1], len(self.matrix[0]) - 1)
        self.update()
        self.cursorMoved.emit(self.readout())

    def readout(self):
        if not self.matrix:
            return "No passes yet"
        r, c = self.cur
        s = self.session
        db = self.matrix[r][c]
        t0, _ = self.times[r]
        pos = None
        for t, p, _ in s.rows:
            if t >= t0:
                pos = p
                break
        level = "no reading" if db is None else "%.1f dB over floor" % db
        where = "%.5f, %.5f" % pos if pos else "no fix"
        return "%.4f MHz  %s  %s  %s" % (s.column_mhz(c), time.strftime("%H:%M", time.localtime(t0)), level, where)

    def keyPressEvent(self, ev):
        if not self.matrix:
            return super().keyPressEvent(ev)
        rows, cols = len(self.matrix), len(self.matrix[0])
        k = ev.key()
        step = {Qt.Key.Key_Left: (0, -1), Qt.Key.Key_Right: (0, 1), Qt.Key.Key_Up: (-1, 0),
                Qt.Key.Key_Down: (1, 0), Qt.Key.Key_PageUp: (0, -max(1, cols // 10)),
                Qt.Key.Key_PageDown: (0, max(1, cols // 10))}.get(k)
        if step is None:
            return super().keyPressEvent(ev)
        r, c = self.cur[0] + step[0], self.cur[1] + step[1]
        if not (0 <= r < rows and 0 <= c < cols):
            return super().keyPressEvent(ev)    # past the edge: let focus navigation carry on
        self.cur = [r, c]
        self.update()
        self.cursorMoved.emit(self.readout())

    def paintEvent(self, _ev):
        t = _tokens()
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(t["field"]))
        if self.matrix:
            rows, cols = len(self.matrix), len(self.matrix[0])
            cw, rh = self.width() / float(cols), self.height() / float(rows)
            for r, line in enumerate(self.matrix):
                for c, db in enumerate(line):
                    col = ramp(db, t["field"], t["accent"], t["toast_warn"])
                    if col is not None:
                        p.fillRect(QRectF(c * cw, r * rh, cw + 0.5, rh + 0.5), col)
            if self.hasFocus():
                p.setPen(QPen(QColor(t["text"]), 1))
                p.drawRect(QRectF(self.cur[1] * cw, self.cur[0] * rh, max(cw, 3), max(rh, 3)))
        else:
            p.setPen(QColor(t["muted"]))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Start a recording to fill the chart")
        if self.hasFocus():
            p.setPen(QPen(QColor(t["accent"]), 2))
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
        p.end()


class OccupancyPanel(QWidget):
    def __init__(self, gps=None, folder=None, parent=None):
        super().__init__(parent)
        self.gps, self.folder = gps, folder
        self.recorder, self.thread = None, None
        self.lock_fd = None
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.band = QComboBox()
        for key, spec in occupancy.BANDS.items():
            self.band.addItem("%s  %g to %g MHz" % (spec[0], spec[1], spec[2]), key)
        self.start_btn = QPushButton("Start")
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setEnabled(False)
        top.addWidget(self.band, 1)
        top.addWidget(self.start_btn)
        top.addWidget(self.stop_btn)
        lay.addLayout(top)
        self.chart = OccupancyHeatmap()
        lay.addWidget(self.chart, 1)
        self.readout = QLabel("No passes yet")
        self.busy = QLabel("")
        self.busy.setWordWrap(True)
        lay.addWidget(self.readout)
        lay.addWidget(self.busy)
        self.chart.cursorMoved.connect(self.readout.setText)
        self.start_btn.clicked.connect(self.start)
        self.stop_btn.clicked.connect(self.stop)
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.refresh)

    def _gps(self):
        gps = self.gps
        return gps() if callable(gps) else gps

    def _position(self):
        # Only a live fix: last_valid_tpv is kept after the fix is lost, so it would tag passes with a stale place.
        return occupancy.gps_position(self._gps())

    def _take_lock(self):
        """The one shared SDR dongle lock (the decoders' lock file), so rtl_power never fights another screen."""
        import fcntl
        from ops_agent import sensors433
        try:
            fd = os.open(sensors433._lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self.lock_fd = fd
        return True

    def _drop_lock(self):
        if self.lock_fd is not None:
            try:
                os.close(self.lock_fd)
            except OSError:
                pass
            self.lock_fd = None

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, run=None):
        if self.recorder or self.running():
            return
        if run is None and not self._take_lock():
            self.busy.setText("The SDR is in use by another screen. Stop it there first.")
            return
        try:
            session = occupancy.new_session(self.band.currentData(), folder=self.folder)
        except (OSError, ValueError) as exc:
            self._drop_lock()
            self.busy.setText("Could not start: %s" % exc)
            return
        rec = occupancy.Recorder(session, run=run, position=self._position)
        self.recorder = rec
        self.thread = threading.Thread(target=self._work, args=(rec,), daemon=True)
        self.thread.start()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.timer.start()

    def _work(self, rec):
        # The worker only ever touches its own recorder: stop() may clear self.recorder while a pass is running.
        try:
            rec.record(seconds=24 * 3600)
        except RuntimeError as exc:
            rec.last_error = str(exc)
        finally:
            rec.stopped = True

    def stop(self):
        """Ask the worker to stop. Start stays off until it has really finished (and let go of the SDR), so a
        new recording can never overlap the last one; refresh() finishes up once the thread has exited."""
        if self.recorder:
            self.recorder.stop()
        self.stop_btn.setEnabled(False)
        self.refresh()

    def _finished(self):
        self._drop_lock()
        self.timer.stop()
        self.recorder = None
        self.thread = None
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def refresh(self):
        rec = self.recorder
        if not rec:
            return
        s = rec.session
        self.chart.set_session(s)
        top = occupancy.busiest(s, 5)
        text = "  ".join("%.3f MHz %d%%" % (b["mhz"], round(b["duty"] * 100)) for b in top if not b["spur"])
        if rec.last_error:
            text = "SDR: %s  %s" % (rec.last_error, text)
        self.busy.setText(text or "Nothing busy yet")
        if not self.running():
            self._finished()
        elif rec.stopped:
            self.stop_btn.setEnabled(False)
