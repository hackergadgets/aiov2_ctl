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

    def set_session(self, session, buckets=120, *, chart=None):
        self.session = session
        self.sources = None
        if chart is not None:
            self.row_count, self.matrix, self.times, self.sources = chart
        else:
            self.row_count = len(session.rows) if session else 0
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
        if db is None:
            start, end = self.times[r]
            span = time.strftime("%d %b %H:%M:%S", time.localtime(start))
            if end != start:
                span += time.strftime(" to %d %b %H:%M:%S", time.localtime(end))
            return "%.4f MHz  %s  no reading" % (s.column_mhz(c), span)
        if self.sources is not None:
            t0, pos = self.sources[r][c]
        else:
            count = len(self.matrix)
            chunk = s.rows[r * self.row_count // count:(r + 1) * self.row_count // count]
            # Position belongs to the pass that produced this cell's peak.
            t0, pos, _ = max(chunk, key=lambda row: -1 if row[2][c] == occupancy.NO_DATA else row[2][c])
        level = "%.1f dB over floor" % db
        where = "%.5f, %.5f" % pos if pos else "no fix"
        return "%.4f MHz  %s  %s  %s" % (s.column_mhz(c), time.strftime("%d %b %H:%M:%S", time.localtime(t0)), level, where)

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
    def __init__(self, gps=None, folder=None, parent=None, power=None):
        super().__init__(parent)
        self.gps, self.folder = gps, folder
        self.power = power                  # asks for the SDR rail when it is off; '' means carry on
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
        self.history = QComboBox()
        self.history.setAccessibleName("Saved occupancy recordings")
        self.history.activated.connect(self.open_saved)
        lay.addWidget(self.history)
        self.update_history()
        self.start_btn.clicked.connect(lambda _checked=False: self.start())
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

    def update_history(self):
        self.history.clear()
        self.history.addItem("Open saved recording…", None)
        for path in occupancy.sessions(self.folder):
            self.history.addItem(os.path.basename(path), path)

    def open_saved(self, index):
        path = self.history.itemData(index)
        if not path or self.recorder:
            return
        try:
            session, chart = occupancy.replay(path)
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            self.busy.setText("Cannot open recording: %s" % exc)
            return
        self.chart.set_session(session, chart=chart)
        summary = "%s • %d passes" % (session.name, self.chart.row_count)
        if session.skipped_rows:
            summary += " • %d skipped (damaged)" % session.skipped_rows
        self.busy.setText(summary)
        self.chart.setFocus()

    def _take_lock(self):
        try:
            self.lock_fd = occupancy.take_lock()
        except OSError:
            return False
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
        if run is None and self.power is not None:
            note = self.power()
            if note:                        # the rail is off: asked for here, never switched without a yes
                self.busy.setText(note)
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
        self.history.setEnabled(False)
        self.live = occupancy.LiveChart(session)
        self.chart.set_session(session)
        self.busy.setText("Recording • %s" % os.path.basename(session.path))
        self.recorder = rec
        self.thread = threading.Thread(target=self._work, args=(rec,), daemon=True)
        self.thread.start()
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.timer.start()

    def _work(self, rec):
        # The app releases the GPS engine when switching tabs. A separate gpsd client
        # keeps position available without calling Qt or relying on a previous fix.
        gps = None
        try:
            if self.lock_fd is not None:
                gps = occupancy._cli_gps()
                if gps is not None:
                    rec.position = lambda: occupancy.gps_position(gps, pump=True)
            rec.record(seconds=24 * 3600)
        except (RuntimeError, OSError, ValueError) as exc:
            rec.last_error = str(exc)
        finally:
            rec.stopped = True
            self._drop_lock()
            if gps is not None:
                gps.close()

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
        self.history.setEnabled(True)
        self.live = None
        self.update_history()
        self.recorder = None
        self.thread = None
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def refresh(self):
        rec = self.recorder
        if not rec:
            return
        s = rec.session
        running = self.running()
        if not rec.last_error and running and self.chart.row_count == len(s.rows):
            return
        width = self.live.width
        chart, top = self.live.update()
        self.chart.cur[0] = self.chart.cur[0] * width // self.live.width
        self.chart.set_session(s, chart=chart)
        text = "  ".join("%.3f MHz %d%%" % (b["mhz"], round(b["duty"] * 100)) for b in top if not b["spur"])
        if rec.last_error:
            text = "SDR: %s  %s" % (rec.last_error, text)
        self.busy.setText(text or "Nothing busy yet")
        if not running:
            self._finished()
        elif rec.stopped:
            self.stop_btn.setEnabled(False)
