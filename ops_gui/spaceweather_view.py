"""GPS > Propagation (#472): solar flux, K-index, a band summary and the grey line at the current fix.

The fetch runs in a worker thread. Opening the tab fetches only when online and the cache is stale; offline it
shows the cache with its age. Refresh is a normal keyboard-focusable button (uConsole trackball and keys).
"""
import threading
import time
from datetime import datetime, timezone

from ops_agent import spaceweather

RATING_TOKEN = {"good": "toast_good", "fair": "toast_warn", "poor": "toast_hot"}


def value_text(value, digits=0):
    return "-" if value is None else ("%.*f" % (digits, value))


def status_line(age, online, error=None):
    """The line under the values: how old the data is and why it is not newer."""
    if age is None and error:
        return "Fetch failed (%s). No cached readings." % error
    if age is None:
        return "No data yet." + ("" if online else " Offline: connect and press Refresh.")
    old = "Data is %s" % spaceweather.age_text(age)
    if error:
        return "%s. Fetch failed (%s), showing cache." % (old, error)
    if not online:
        return "%s. Offline, showing cache." % old
    return old + "."


def build_view(win):
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
    from . import position, style

    def tokens():
        mode = "light" if getattr(win, "theme", "dark") == "light" else "dark"
        return style.TOKENS[mode]

    class Signals(QObject):
        done = pyqtSignal(object, str)

    class SpaceWeatherView(QWidget):
        def __init__(self):
            super().__init__()
            self.data, self.error, self.busy = None, "", False
            self.signals = Signals()
            self.signals.done.connect(self.fetched)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.redraw)
            root = QVBoxLayout(self)

            top = QFrame()
            top.setObjectName("card")
            grid = QGridLayout(top)
            self.values = {}
            for col, (key, name) in enumerate((("sfi", "Solar flux"), ("kp", "K-index"), ("a", "A-index"))):
                cap = QLabel(name)
                cap.setStyleSheet("font-size: 12pt; color: %s;" % tokens()["muted"])
                val = QLabel("-")
                val.setStyleSheet("font-size: 22pt; font-weight: bold;")
                grid.addWidget(cap, 0, col)
                grid.addWidget(val, 1, col)
                self.values[key] = val
            self.refresh_b = QPushButton("Refresh")
            self.refresh_b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.refresh_b.setStyleSheet("font-size: 12pt; padding: 4px 12px;")
            self.refresh_b.clicked.connect(self.refresh)
            grid.addWidget(self.refresh_b, 0, 3, 2, 1)
            root.addWidget(top)
            self.status = QLabel("")
            self.status.setWordWrap(True)
            self.status.setStyleSheet("font-size: 12pt; color: %s;" % tokens()["muted"])
            root.addWidget(self.status)

            mid = QHBoxLayout()
            bands = QFrame()
            bands.setObjectName("card")
            bl = QGridLayout(bands)
            bl.addWidget(QLabel("Band"), 0, 0)
            bl.addWidget(QLabel("Now"), 0, 1)
            self.band_labels = {}
            for r, band in enumerate(spaceweather.BANDS, start=1):
                bl.addWidget(QLabel(band), r, 0)
                lab = QLabel("-")
                lab.setStyleSheet("font-size: 14pt; font-weight: bold;")
                bl.addWidget(lab, r, 1)
                self.band_labels[band] = lab
            mid.addWidget(bands, 1)
            grey = QFrame()
            grey.setObjectName("card")
            gl = QVBoxLayout(grey)
            gl.addWidget(QLabel("Grey line"))
            self.grey = QLabel("Waiting for a GPS fix.")
            self.grey.setWordWrap(True)
            self.grey.setStyleSheet("font-size: 14pt;")
            gl.addWidget(self.grey)
            gl.addStretch(1)
            mid.addWidget(grey, 1)
            root.addLayout(mid, 1)
            self.data, _ = spaceweather.load_cache()

        def activate(self):
            self.redraw()
            self.timer.start(30000)
            _, age = spaceweather.load_cache()
            if spaceweather.is_online() and (age is None or age > spaceweather.STALE_SECONDS):
                self.refresh()

        def deactivate(self):
            self.timer.stop()

        def refresh(self):
            if self.busy:
                return
            if not spaceweather.is_online():
                self.error = ""
                self.redraw()
                return
            self.busy = True
            self.refresh_b.setEnabled(False)
            self.status.setText("Fetching from NOAA SWPC...")

            def work():
                try:
                    data = spaceweather.fetch()
                    spaceweather.save_cache(data)
                    self.signals.done.emit(data, "")
                except Exception as exc:              # a failed fetch keeps the cache on screen
                    self.signals.done.emit(None, str(exc) or exc.__class__.__name__)
            threading.Thread(target=work, daemon=True).start()

        def fetched(self, data, error):
            self.busy = False
            self.refresh_b.setEnabled(True)
            self.error = error
            if data:
                self.data = data
            self.redraw()

        def fix(self):
            try:
                tpv = position.current(win)
            except Exception:
                return None
            if tpv and position.good_fix(tpv):
                return tpv.get("lat"), tpv.get("lon")
            return None

        def redraw(self):
            d = self.data or {}
            self.values["sfi"].setText(value_text(d.get("sfi")))
            self.values["kp"].setText(value_text(d.get("kp"), 1))
            self.values["a"].setText(value_text(d.get("a")))
            age = None if not d else max(0.0, time.time() - float(d.get("fetched_at", 0)))
            if not self.busy:
                status = status_line(age, spaceweather.is_online(), self.error)
                ages = [label + " " + spaceweather.age_text(time.time() - d[key])
                        for label, key in (("Flux", "sfi_at"), ("Kp", "kp_at")) if d.get(key) is not None]
                if ages:
                    status = ", ".join(ages) + ". " + status.replace("Data is", "Cache is")
                self.status.setText(status)
            now = datetime.now(timezone.utc)
            here = self.fix()
            if here:
                g = spaceweather.greyline(here[0], here[1], now)
                self.grey.setText(g["text"])
                is_day = g["is_day"]
            else:
                self.grey.setText("Waiting for a GPS fix (band times assume UTC daytime).")
                is_day = 6 <= now.hour < 18
            t = tokens()
            summary = spaceweather.band_summary(d.get("sfi"), d.get("kp"), is_day) if d else {}
            for band, lab in self.band_labels.items():
                rating = summary.get(band)
                lab.setText(rating or "-")
                colour = t[RATING_TOKEN[rating]] if rating else t["muted"]
                lab.setStyleSheet("font-size: 14pt; font-weight: bold; color: %s;" % colour)

    return SpaceWeatherView()
