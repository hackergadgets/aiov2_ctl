"""
The GPS tab: fix, position, speed, accuracy, a sky plot and per satellite signal bars.

It reads gpsd through the same engine as the ops console (ops_agent.gps.GPS), so there is one
backend. The socket is only open while this tab is showing, and nothing is ever sent anywhere.
The helpers at the top are pure so they can be tested without a screen or a receiver.
"""
import math
import os
import time

COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")
FIX_NAMES = {0: "Unknown", 1: "No fix", 2: "2D fix", 3: "3D fix"}
TICK_MS = 500
NOTE_SECONDS = 4          # how long "copied" or "saved" stays before the receiver's state returns


# ---- the hardware clock (#529) ---------------------------------------------------------------------------------
# The card only asks the controller: `aiov2_ctl --rtc` to read, and `--rtc-from-gps --yes` to set, which itself
# refuses without a real GPS fix and never touches the system clock. Nothing here writes a clock.
CLOCK_CONTROLLER = "/usr/local/bin/aiov2_ctl"
CLOCK_IDLE = "Hardware clock: press Check clock to read it."
CLOCK_BUSY = "Hardware clock: working..."
CLOCK_SET_QUESTION = ("Write GPS time to the hardware clock now?\n\nIt needs a GPS fix, so the GPS rail has to be "
                      "on with a view of the sky. The system clock is not changed.")
CLOCK_NEEDS_TERMINAL = ("Hardware clock not changed: setting it needs your password here. "
                        "In a terminal: sudo aiov2_ctl --rtc-from-gps")


def clock_readout(code, text):
    """One line for the card from what `aiov2_ctl --rtc` printed: its OK, INFO and WARN findings."""
    found = []
    for line in (text or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0] in ("OK", "INFO", "WARN"):
            found.append(parts[1].strip())
    if not found:
        return "Hardware clock: could not be read."
    return "Hardware clock: " + " ".join(found)


def clock_set_result(code, text):
    """One line for the card from what `sudo -n aiov2_ctl --rtc-from-gps --yes` printed."""
    text = text or ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    if code == 0:
        return "Hardware clock: " + (last or "set from GPS.")
    if "password is required" in text or "terminal is required" in text:
        return CLOCK_NEEDS_TERMINAL
    return "Hardware clock not changed: " + (last or "the command did not run.")


def clock_run(args, run=None, timeout=90):
    """Run one controller command and return (exit code, everything it printed)."""
    import subprocess
    done = (run or subprocess.run)(list(args), capture_output=True, text=True, timeout=timeout)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


# ---- which satellites the receiver uses (#541) ------------------------------------------------------------------
# The card only asks the controller, which keeps the choice, sends it, and sends it again after each power on.
SYSTEMS = (("glonass", "GPS + GLONASS"), ("beidou", "GPS + BeiDou"), ("default", "Leave alone"))
SYSTEMS_BUSY = "Satellites: working. This can take half a minute."


def systems_saved(choice):
    title = dict(SYSTEMS).get(choice)
    return f"Satellites: {title}, set each time the GPS comes on." if title else \
        "Satellites: the receiver's own setting, GPS + GLONASS."


def systems_question(choice):
    if choice == "default":
        return ("Leave the receiver alone from now on?\n\nIt goes back to its own setting when the GPS rail is next "
                "switched off and on.")
    return (f"Use {dict(SYSTEMS)[choice]}?\n\nThe fix can drop out for a moment. The choice "
            "is kept and set again each time the GPS comes on.")


def systems_result(code, text):
    """One line for the card from what `aiov2_ctl --gps-systems` printed."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return "Satellites: " + (lines[-1] if lines else "the command did not run.")


def fix_label(mode):
    return FIX_NAMES.get(mode, "No fix")


def format_coords(lat, lon, digits=5):
    """'51.50740 N, 0.12780 W' or '' when there is no position."""
    if lat is None or lon is None:
        return ""
    return (f"{abs(lat):.{digits}f} {'N' if lat >= 0 else 'S'}, "
            f"{abs(lon):.{digits}f} {'E' if lon >= 0 else 'W'}")


def compass_point(degrees):
    if degrees is None:
        return "-"
    return COMPASS[int(((degrees % 360) + 11.25) // 22.5) % 16]


def speed_text(mps):
    if mps is None:
        return "-"
    return f"{mps * 3.6:.1f} km/h  ({mps * 2.23694:.1f} mph)"


def metres(value):
    return "-" if value is None else f"{value:.0f} m"


def fix_age_text(seconds):
    """How old a last-known fix is, in words: '12s ago', '3m ago', '2h ago', or '' when there is no fix."""
    if seconds is None:
        return ""
    s = int(seconds)
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    return f"{s // 3600}h ago"


def fix_headline(mode, live, have_last_known):
    """The big label over the coordinates: the live fix quality, or 'Last known' for an old one, or 'No fix'.

    This is what tells a current position apart from a stale one at a glance, so the two never look the same.
    """
    if live:
        return fix_label(mode)
    if have_last_known:
        return "Last known"
    return "No fix"


def sky_xy(az, el, radius):
    """Position of a satellite on a polar plot: zenith in the centre, horizon on the rim."""
    if az is None or el is None:
        return None
    r = (90 - max(0.0, min(90.0, el))) / 90.0 * radius
    rad = math.radians(az)
    return r * math.sin(rad), -r * math.cos(rad)


def sat_rows(sky_data):
    """Satellites that have a signal, strongest first, used ones before unused at equal strength."""
    rows = [s for s in (sky_data or []) if s.get("ss")]
    return sorted(rows, key=lambda s: (-(s["ss"] or 0), not s.get("used")))


def sky_signature(sats):
    """The fields the sky plot actually draws: each satellite's position, strength, use and label.

    Two reports with the same signature produce an identical plot, so there is nothing to repaint.
    """
    return tuple((s.get("prn"), s.get("az"), s.get("el"), s.get("ss"), bool(s.get("used")))
                 for s in (sats or []))


def bars_signature(rows):
    """The fields the signal bars actually draw: ordered label, strength and use for the first 24."""
    return tuple((s.get("prn"), s.get("ss"), bool(s.get("used"))) for s in (rows or [])[:24])


def waypoint_line(tpv, when=None):
    """One CSV line for a saved waypoint, or None when there is no position."""
    from .gps_track import fix_height, valid_position
    if not valid_position(tpv) or ("mode" in tpv and tpv["mode"] not in (2, 3)):
        return None
    stamp = when or time.strftime("%Y-%m-%dT%H:%M:%S%z")
    height = fix_height(tpv)
    alt = "" if height is None else f"{height:.1f}"
    return f"{stamp},{tpv['lat']:.6f},{tpv['lon']:.6f},{alt}\n"


def waypoint_path():
    return os.path.join(os.path.expanduser("~"), "aiov2-captures", "waypoints.csv")


WAYPOINT_HEADER = "time,lat,lon,alt_m\n"


def save_waypoint(tpv, path=None):
    """Append a waypoint to a private file. Returns the path, or None if there was no position. The header is
    written when the file is missing or empty. A torn previous line is archived separately. The line is flushed to disk so it survives losing power a moment
    later."""
    from . import gps_track
    line = waypoint_line(tpv)
    if line is None:
        return None
    path = path or waypoint_path()
    gps_track.append_record(path, line, WAYPOINT_HEADER, gps_track.complete_waypoint_tail)
    return path


def gnss_text(verdicts):
    """One line per jamming or spoofing indicator, warnings first; empty when the sky looks normal."""
    return "\n".join(("Warning: " if v.level == "warning" else "Note: ") + v.reason for v in verdicts or [])


def gnss_withdraw_keys(before, active):
    """The withdraw keys for GNSS warning kinds that were showing (`before`) but are no longer live (`active`),
    so a condition that has returned to normal clears its stale notice from the corner."""
    return ["gnss:" + kind for kind in before - active]


def gpstime_readout(tracking, sources):
    """A one-line readout of the GPS-disciplined clock for the GPS tab (#467): the selected time source, its
    stratum and the current system-time offset. Pure: it reads the dicts gpstime.read_status produces and
    touches no clock. tracking/sources come from gpstime.parse_tracking/parse_sources."""
    from ops_agent import gpstime
    if not tracking and not sources:
        return "Chrony status unavailable. Check chronyc and the service."
    sel = gpstime.selected_source(tracking, sources or [])
    if not sel:
        return "Not synchronised to GPS time yet"
    kind = gpstime.source_kind(sel)
    bits = ["Synchronised to %s (%s)" % (sel.get("name"), kind)]
    stratum = tracking.get("stratum")
    if stratum is not None:
        bits.append("stratum %d" % stratum)
    offset = tracking.get("offset_s")
    if offset is not None:
        bits.append("off by %+.1f us" % (offset * 1e6))
    return ", ".join(bits)


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate)."""
    import threading

    from PyQt6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QColor, QPainter, QPalette, QPen, QPixmap
    from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                                 QScrollArea, QTabWidget, QVBoxLayout, QWidget)
    from .foldertabs import FolderTabWidget
    from . import gps_track, notify, style, together_views
    from ops_agent import gnss_watch, gpstime

    def gnss_warning_colour():
        """The skin's alert colour for the jamming and spoofing line, read live so it follows the Spectral
        skin and the light theme instead of a fixed orange."""
        mode = "light" if getattr(win, "theme", "dark") == "light" else "dark"
        return style.TOKENS[mode]["toast_hot"]

    class GpsTimeSignals(QObject):
        ready = pyqtSignal(str, bool)
        finished = pyqtSignal()
        networks = pyqtSignal(object)

    class ClockSignals(QObject):
        done = pyqtSignal(str)

    class SkyView(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumSize(200, 140)
            self.sats = []
            self._sig = None
            self._compass = None
            self._compass_key = None

        def set_sats(self, sats):
            """Store satellites and repaint only when the drawn plot would differ."""
            sig = sky_signature(sats)
            if sig == self._sig:
                return
            self._sig = sig
            self.sats = list(sats)
            self.update()

        def _compass_bg(self):
            """A crisp compass background, drawn once per size and reused between ticks."""
            text = self.palette().color(QPalette.ColorRole.WindowText)
            key = (self.width(), self.height(), text.rgba())
            if self._compass_key == key:
                return self._compass
            side = min(self.width(), self.height()) - 36
            cx, cy, radius = self.width() / 2, self.height() / 2, side / 2
            pix = QPixmap(max(1, self.width()), max(1, self.height()))
            pix.fill(Qt.GlobalColor.transparent)
            p = QPainter(pix)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            ring = QColor(text)
            ring.setAlpha(70)
            p.setPen(QPen(ring, 1))
            for frac in (1.0, 2 / 3, 1 / 3):
                p.drawEllipse(QPointF(cx, cy), radius * frac, radius * frac)
            p.drawLine(QPointF(cx - radius, cy), QPointF(cx + radius, cy))
            p.drawLine(QPointF(cx, cy - radius), QPointF(cx, cy + radius))
            p.setPen(text)
            for label, dx, dy in (("N", 0, -1), ("E", 1, 0), ("S", 0, 1), ("W", -1, 0)):
                p.drawText(QRectF(cx + dx * (radius + 16) - 10, cy + dy * (radius + 16) - 10, 20, 20),
                           Qt.AlignmentFlag.AlignCenter, label)
            p.end()
            self._compass, self._compass_key = pix, key
            return pix

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            text = self.palette().color(QPalette.ColorRole.WindowText)
            side = min(self.width(), self.height()) - 36
            cx, cy, radius = self.width() / 2, self.height() / 2, side / 2
            p.drawPixmap(0, 0, self._compass_bg())
            p.setPen(text)
            for s in self.sats:
                pos = sky_xy(s.get("az"), s.get("el"), radius)
                if not pos:
                    continue
                used = s.get("used")
                size = 5 + (s.get("ss") or 0) / 8
                p.setPen(QPen(QColor("#111111"), 1))
                p.setBrush(QColor("#43a047" if used else "#8b93a1"))
                p.drawEllipse(QPointF(cx + pos[0], cy + pos[1]), size, size)
                p.setPen(text)
                p.drawText(QPointF(cx + pos[0] + size + 2, cy + pos[1] + 4), str(s.get("prn") or ""))
            p.end()

    class BarsView(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumHeight(80)
            self.rows = []
            self._sig = None

        def set_rows(self, rows):
            """Store bar rows and repaint only when the drawn bars would differ."""
            sig = bars_signature(rows)
            if sig == self._sig:
                return
            self._sig = sig
            self.rows = rows
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            text = self.palette().color(QPalette.ColorRole.WindowText)
            base = self.height() - 18
            n = max(1, len(self.rows))
            w = min(34, (self.width() - 10) / n)
            for i, s in enumerate(self.rows[:24]):
                ss = max(0, min(60, s.get("ss") or 0))
                h = (base - 6) * ss / 60
                x = 6 + i * w
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor("#43a047" if s.get("used") else "#8b93a1"))
                p.drawRect(QRectF(x, base - h, w - 4, h))
                p.setPen(text)
                p.drawText(QRectF(x - 4, base + 2, w + 4, 14), Qt.AlignmentFlag.AlignCenter, str(s.get("prn") or ""))
            if not self.rows:
                p.setPen(text)
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No satellites heard yet")
            p.end()

    class LivePage(QWidget):
        def __init__(self):
            super().__init__()
            self.on_fix = None
            self.gps = None
            self.tpv = None
            self.gnss = gnss_watch.GnssWatch()
            self.gnss_alerts = notify.GnssAlerter()
            self._gnss_warned = set()      # GNSS warning kinds currently notified, for withdraw-on-clear
            self._sky_seen = None
            self._tpv_seen_at = None
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            # The Live page scrolls rather than squeezing: at short window heights (480px) the stat grid,
            # GPS time card and buttons were crushed below their text height and drew over each other.
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.content = QWidget()
            self.scroll.setWidget(self.content)
            outer.addWidget(self.scroll)
            root = QVBoxLayout(self.content)

            top = QFrame()
            top.setObjectName("card")
            tl = QHBoxLayout(top)
            self.fix = QLabel("No fix")
            self.fix.setStyleSheet("font-size: 24pt; font-weight: bold;")
            self.coords = QLabel("")
            self.coords.setStyleSheet("font-size: 18pt;")
            col = QVBoxLayout()
            col.addWidget(self.fix)
            col.addWidget(self.coords)
            self.format = QComboBox()
            for key, label in gps_track.FORMATS:
                self.format.addItem(label, key)
            self.format.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.format.currentIndexChanged.connect(self.set_format)
            tl.addLayout(col, 1)
            self.status = QLabel("")
            self.status.setWordWrap(True)
            self.status.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            side = QVBoxLayout()
            side.addWidget(self.format)
            side.addWidget(self.status)
            tl.addLayout(side, 1)
            root.addWidget(top)
            self.gnss_note = QLabel("")
            self.gnss_note.setWordWrap(True)
            self.gnss_note.setStyleSheet("font-size: 12pt; color: %s;" % gnss_warning_colour())
            self.gnss_note.hide()
            root.addWidget(self.gnss_note)

            mid = QHBoxLayout()
            box = QFrame()
            box.setObjectName("card")
            grid = QGridLayout(box)
            grid.setVerticalSpacing(0)
            self.values = {}
            for r, (key, name) in enumerate((("alt", "Altitude"), ("speed", "Speed"), ("track", "Heading"),
                                             ("acc", "Accuracy"), ("dop", "Dilution"), ("sats", "Satellites"),
                                             ("time", "UTC time"), ("grid", "Grid square"),
                                             ("near", "Nearest place"))):
                a = QLabel(name)
                a.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
                b = QLabel("-")
                b.setStyleSheet("font-size: 14pt;")
                grid.addWidget(a, r, 0)
                grid.addWidget(b, r, 1)
                self.values[key] = b
            self.near_name = a                          # the last row, shown only while Together is on (#557)
            self.values["near"].setWordWrap(True)
            self.show_near({})
            mid.addWidget(box, 1)
            sky = QFrame()
            sky.setObjectName("card")
            sl = QVBoxLayout(sky)
            self.sky = SkyView()
            sl.addWidget(self.sky)
            sky.setMinimumHeight(160)
            mid.addWidget(sky, 1)
            root.addLayout(mid, 3)

            bars = QFrame()
            bars.setObjectName("card")
            bl = QVBoxLayout(bars)
            cap = QLabel("Signal per satellite (green = used in the fix)")
            cap.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            self.bars = BarsView()
            bl.addWidget(cap)
            bl.addWidget(self.bars)
            root.addWidget(bars, 1)

            # GPS time (#467): read chrony's view of the GPS-disciplined clock and, behind the gpstime_apply
            # gate, let chrony take its time from the GPS. Reads run in a worker; the clock is never touched
            # unless Apply is pressed and the gate is on.
            self.gpstime_expiry = QTimer(self)
            self.gpstime_expiry.setSingleShot(True)
            self.gpstime_expiry.timeout.connect(self.expire_gpstime)
            self.gpstime_signals = GpsTimeSignals()
            self.gpstime_signals.ready.connect(self.show_gpstime)
            self.gpstime_signals.finished.connect(self.gpstime_done)
            self._gpstime_busy = False
            timecard = QFrame()
            timecard.setObjectName("card")
            tcl = QVBoxLayout(timecard)
            tcl.addWidget(QLabel("GPS time"))
            self.gpstime_label = QLabel("Reading GPS time...")
            self.gpstime_label.setTextFormat(Qt.TextFormat.PlainText)
            self.gpstime_label.setWordWrap(True)
            self.gpstime_label.setStyleSheet("font-size: 12pt;")
            tcl.addWidget(self.gpstime_label)
            # Serving NTP to other kit on chosen adapters; the choice is saved and written into the chrony
            # fragment next time Apply is pressed.
            self.gpstime_signals.networks.connect(self.show_serve_networks)
            self._gpstime_nets = {}
            self.serve_label = QLabel()
            self.serve_label.setTextFormat(Qt.TextFormat.PlainText)
            self.serve_label.setWordWrap(True)
            self.serve_label.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            tcl.addWidget(self.serve_label)
            self.use_pps = QCheckBox("Use /dev/pps0 directly (only if verified as GPS)")
            tcl.addWidget(self.use_pps)
            trow = QHBoxLayout()
            trow.setProperty("aceCassette", True)
            self.gpstime_refresh_b = QPushButton("Refresh")
            self.gpstime_apply_b = QPushButton("Apply GPS time")
            self.serve_b = QPushButton("NTP adapter...")
            self.serve_b.setToolTip("Choose one device. Untick it to remove this fragment's client rules.")
            self.serve_b.clicked.connect(self.pick_serve_adapter)
            for b in (self.gpstime_refresh_b, self.gpstime_apply_b, self.serve_b):
                b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                b.setProperty("aceCompact", True)
                b.setStyleSheet("font-size: 12pt; padding: 0px 12px;")
                trow.addWidget(b)
            tcl.addLayout(trow)
            tcl.setAlignment(trow, Qt.AlignmentFlag.AlignLeft)
            # The hardware clock (#529): read it, or set it once from a GPS fix after asking.
            self.clock_signals = ClockSignals()
            self.clock_signals.done.connect(self.clock_done)
            self._clock_busy = False
            crow = QHBoxLayout()
            ckeys = QHBoxLayout()
            ckeys.setProperty("aceCassette", True)
            self.clock_check_b = QPushButton("Check clock")
            self.clock_set_b = QPushButton("Set clock from GPS")
            self.clock_set_b.setToolTip("Writes GPS time to the hardware clock, once. Needs a GPS fix.")
            for b in (self.clock_check_b, self.clock_set_b):
                b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                b.setProperty("aceCompact", True)
                b.setStyleSheet("font-size: 12pt; padding: 0px 12px;")
                ckeys.addWidget(b)
            crow.addLayout(ckeys)
            self.clock_label = QLabel(CLOCK_IDLE)
            self.clock_label.setTextFormat(Qt.TextFormat.PlainText)
            self.clock_label.setWordWrap(True)
            self.clock_label.setStyleSheet("font-size: 11pt;")
            crow.addWidget(self.clock_label, 1)
            tcl.addLayout(crow)
            self.clock_check_b.clicked.connect(self.check_clock)
            self.clock_set_b.clicked.connect(self.set_clock)
            # Which satellites the receiver uses alongside GPS (#541).
            self.systems_signals = ClockSignals()
            self.systems_signals.done.connect(self.systems_done)
            srow = QHBoxLayout()
            skeys = QHBoxLayout()
            skeys.setProperty("aceCassette", True)
            self.systems_buttons = {}
            for key, title in SYSTEMS:
                b = self.systems_buttons[key] = QPushButton(title)
                b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                b.setProperty("aceCompact", True)
                b.setStyleSheet("font-size: 12pt; padding: 0px 12px;")
                b.clicked.connect(lambda _=False, key=key: self.choose_systems(key))
                skeys.addWidget(b)
            srow.addLayout(skeys)
            from .battery_guard import controller
            try:
                saved = controller().gps_systems_choice()
            except Exception:
                saved = None
            self.systems_label = QLabel(systems_saved(saved))
            self.systems_label.setTextFormat(Qt.TextFormat.PlainText)
            self.systems_label.setWordWrap(True)
            self.systems_label.setStyleSheet("font-size: 11pt;")
            srow.addWidget(self.systems_label, 1)
            tcl.addLayout(srow)
            root.addWidget(timecard)
            self.gpstime_refresh_b.clicked.connect(self.refresh_gpstime)
            self.gpstime_apply_b.clicked.connect(self.apply_gpstime)
            self.sync_gpstime_gate()

            row = QHBoxLayout()
            position_keys = QHBoxLayout()
            position_keys.setProperty("aceCassette", True)
            self.copy_b = QPushButton("Copy coordinates")
            self.save_b = QPushButton("Save waypoint")
            for b in (self.copy_b, self.save_b):
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.setProperty("aceCompact", True)
                b.setStyleSheet("font-size: 12pt; padding: 0px 12px;")
                position_keys.addWidget(b)
            row.addLayout(position_keys)
            self.position_note = QLabel()
            self.position_note.setWordWrap(True)
            row.addWidget(self.position_note, 1)
            self.grid_b = QPushButton("Copy grid square")
            self.grid_b.setToolTip("For programs that ask for your locator, such as WSJT-X, JS8Call and Pat.")
            self.grid_b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.grid_b.setProperty("aceCompact", True)
            self.grid_b.setStyleSheet("font-size: 12pt; padding: 0px 12px;")
            position_keys.addWidget(self.grid_b)
            self.set_position_ready(False)
            root.addLayout(row)
            self.copy_b.clicked.connect(self.copy)
            self.save_b.clicked.connect(self.save)
            self.grid_b.clicked.connect(self.copy_grid)

        def set_position_ready(self, live):
            self.copy_b.setEnabled(live)
            self.save_b.setEnabled(live)
            self.grid_b.setEnabled(live)
            self.position_note.setText("" if live else "Waiting for a live position.")

        # ---- the hardware clock (#529)
        def run_clock(self, args, render):
            if self._clock_busy:
                return
            self._clock_busy = True
            self.clock_check_b.setEnabled(False)
            self.clock_set_b.setEnabled(False)
            self.clock_label.setText(CLOCK_BUSY)

            def work():
                try:
                    code, text = clock_run(args)
                except Exception as exc:
                    code, text = 1, str(exc)
                self.clock_signals.done.emit(render(code, text))
            threading.Thread(target=work, daemon=True).start()

        def clock_done(self, text):
            self._clock_busy = False
            self.clock_check_b.setEnabled(True)
            self.clock_set_b.setEnabled(True)
            self.clock_label.setText(text)

        def check_clock(self):
            self.run_clock([CLOCK_CONTROLLER, "--rtc"], clock_readout)

        def set_clock(self):
            if self._clock_busy:
                return
            from . import dialogs
            if not dialogs.confirm(self, CLOCK_SET_QUESTION, "Set hardware clock", yes="Set clock"):
                return
            self.run_clock(["sudo", "-n", CLOCK_CONTROLLER, "--rtc-from-gps", "--yes"], clock_set_result)

        # ---- which satellites (#541)
        def choose_systems(self, key):
            from . import dialogs
            if not dialogs.confirm(self, systems_question(key), "Satellites", yes="Leave alone" if key == "default"
                                   else "Use it"):
                return
            for b in self.systems_buttons.values():
                b.setEnabled(False)
            self.systems_label.setText(SYSTEMS_BUSY)

            def work():
                try:
                    code, text = clock_run([CLOCK_CONTROLLER, "--gps-systems", key])
                except Exception as exc:
                    code, text = 1, str(exc)
                self.systems_signals.done.emit(systems_result(code, text))
            threading.Thread(target=work, daemon=True).start()

        def systems_done(self, text):
            for b in self.systems_buttons.values():
                b.setEnabled(True)
            self.systems_label.setText(text)

        # ---- GPS time (#467)
        def gpstime_apply_on(self):
            flag = getattr(win, "flag", None)
            try:
                return callable(flag) and flag("gpstime_apply") is True
            except Exception:
                return False

        def sync_gpstime_gate(self):
            """The Apply button appears only when the gpstime_apply Settings gate is on. Off keeps the readout
            but never lets chrony take the GPS clock, so nothing changes until the feature is switched on."""
            on = self.gpstime_apply_on()
            self.gpstime_apply_b.setVisible(on)
            self.serve_b.setVisible(on)
            self.serve_label.setVisible(on)
            self.use_pps.setVisible(on)
            if not on:
                self.use_pps.setChecked(False)

        def serve_prefs(self):
            try:
                from ops_agent.preferences import load_preferences
                return load_preferences()
            except Exception:
                return {}

        def show_serve_networks(self, nets):
            self._gpstime_nets = nets if isinstance(nets, dict) else {}
            if not self.gpstime_apply_on():
                return
            choices = gpstime.chosen_adapters(self.serve_prefs())
            preview = gpstime.serve_text(choices, self._gpstime_nets)
            try:
                disk = gpstime.fragment_text(gpstime.read_fragment())
            except (OSError, ValueError):
                disk = "Cannot confirm the GPS time fragment on disk. Review it before applying."
            self.serve_label.setText(disk + "\n" + preview)

        def pick_serve_adapter(self):
            """A keyboard friendly menu of adapters with an address; picking one ticks or unticks it."""
            if self._gpstime_busy or not self.gpstime_apply_on():
                return
            from PyQt6.QtWidgets import QMenu
            chosen = gpstime.chosen_adapters(self.serve_prefs())
            names = sorted(set(self._gpstime_nets) | set(chosen))
            menu = QMenu(self)
            if not names:
                act = menu.addAction("No adapters with an address")
                act.setEnabled(False)
            for name in names:
                act = menu.addAction(name)
                act.setCheckable(True)
                act.setChecked(name in chosen)
                act.setEnabled(not chosen or name in chosen)
                act.setData(name)
            picked = menu.exec(self.serve_b.mapToGlobal(self.serve_b.rect().bottomLeft()))
            if picked is not None and picked.data():
                self.toggle_serve_adapter(picked.data(), chosen)

        def toggle_serve_adapter(self, name, reviewed):
            if self._gpstime_busy or not self.gpstime_apply_on():
                return
            from ops_agent.preferences import load_preferences, save_preferences
            try:
                prefs = load_preferences()
                if gpstime.chosen_adapters(prefs) != reviewed:
                    self.show_serve_networks(self._gpstime_nets)
                    self.show_gpstime("NTP selection changed. Review the current adapter and try again.")
                    return
                saved = save_preferences(gpstime.toggle_adapter(prefs, name))
            except Exception:
                saved = False
            self.show_serve_networks(self._gpstime_nets)
            if not saved:
                self.show_gpstime("Could not confirm the saved NTP selection. Refresh and check before applying.")
                return
            self.show_gpstime("Press Apply GPS time to update what chrony serves")

        def refresh_gpstime(self):
            """Read chrony's view of the clock in a worker and show it; never blocks the Qt thread."""
            self.sync_gpstime_gate()
            if self._gpstime_busy:
                return
            self.show_gpstime("Reading GPS time...")
            read_adapters = self.gpstime_apply_on()
            self._gpstime_busy = True
            self.gpstime_refresh_b.setEnabled(False)
            self.gpstime_apply_b.setEnabled(False)
            self.serve_b.setEnabled(False)
            def work():
                snapshot = False
                try:
                    tracking, sources = gpstime.read_status()
                    snapshot = bool(tracking)
                    text = gpstime_readout(tracking, sources)
                except Exception as exc:                     # a status read must never take the tab down
                    text = "GPS time unavailable: %s" % exc
                self.gpstime_signals.ready.emit(text, snapshot)
                try:
                    self.gpstime_signals.networks.emit(gpstime.read_adapter_networks() if read_adapters else {})
                except Exception:
                    self.gpstime_signals.networks.emit({})
                self.gpstime_signals.finished.emit()
            threading.Thread(target=work, daemon=True).start()

        def show_gpstime(self, text, snapshot=False):
            self.gpstime_expiry.stop()
            self.gpstime_label.setText(text)
            if snapshot:
                self.gpstime_expiry.start(60_000)

        def expire_gpstime(self):
            self.show_gpstime("Clock reading expired. Refresh GPS time to check synchronisation.")

        def apply_gpstime(self):
            """Behind the gpstime_apply gate, build a chrony fragment (using a kernel PPS line when present) and
            let chrony take its time from the GPS. Runs the privileged steps in a worker."""
            if self._gpstime_busy or not self.gpstime_apply_on():
                return
            from PyQt6.QtWidgets import QMessageBox
            chosen = gpstime.chosen_adapters(self.serve_prefs())
            if len(chosen) > 1 or any(not gpstime.valid_adapter(name) for name in chosen):
                self.show_gpstime("Untick invalid or extra adapters. Chrony binds to one device.")
                return
            try:
                existing = gpstime.read_fragment()
            except (OSError, ValueError) as exc:
                self.show_gpstime(f"Cannot confirm existing GPS time rules: {exc}")
                return
            reviewed = {name: list(nets) for name, nets in self._gpstime_nets.items()}
            if any(not reviewed.get(name) for name in chosen):
                self.show_gpstime("Refresh or deselect adapters without addresses before applying.")
                return
            pps = gpstime.detect_pps() if self.use_pps.isChecked() else None
            if self.use_pps.isChecked() and not pps:
                self.show_gpstime(gpstime.PPS_UNAVAILABLE + " Untick direct PPS to use gpsd only.")
                return
            prompt = ("Replace the GPS time fragment and restart chrony? This can adjust the system clock. "
                      "%s.\nSource: gpsd%s.\n%s.\n"
                      "Binding affects all chrony NTP and NTS server sockets. Removing it can expose other "
                      "chrony rules on more adapters. Hiding these controls leaves the file in place."
                      % (gpstime.fragment_text(existing), (" and " + pps) if pps else "",
                         gpstime.serve_text(chosen, reviewed)))
            buttons = QMessageBox.StandardButton
            if QMessageBox.question(self, "Apply GPS time", prompt, buttons.Yes | buttons.No, buttons.No) != buttons.Yes:
                return
            if existing and existing["networks"] and not chosen:
                warning = ("Remove the GPS fragment's NTP client rules and any device binding? "
                           "Other chrony rules could then apply on additional adapters.")
                if QMessageBox.question(self, "Remove NTP rules", warning, buttons.Yes | buttons.No,
                                        buttons.No) != buttons.Yes:
                    return
            if not self.gpstime_apply_on() or self._gpstime_busy:
                return
            if chosen != gpstime.chosen_adapters(self.serve_prefs()) or self.use_pps.isChecked() != bool(pps):
                self.show_gpstime("Selection changed. Review and apply again.")
                return
            self._gpstime_busy = True
            self.gpstime_refresh_b.setEnabled(False)
            self.show_gpstime("Applying GPS time settings...")
            self.use_pps.setEnabled(False)
            self.serve_b.setEnabled(False)
            self.gpstime_apply_b.setEnabled(False)
            def work():
                # A failed address check must not keep advertising the old client networks.
                current = {} if chosen else reviewed
                try:
                    if chosen:
                        current = gpstime.read_adapter_networks()
                    if pps and gpstime.detect_pps() != pps:
                        raise ValueError("PPS input changed. Review and apply again.")
                    fragment = gpstime.checked_fragment(chosen, reviewed, current, pps)
                    if gpstime.read_fragment() != existing:
                        raise ValueError("GPS time rules changed. Refresh and review before applying.")
                    ok, message = gpstime.apply_fragment(fragment)
                except Exception as exc:
                    ok, message = False, "could not apply GPS time: %s" % exc
                snapshot = False
                if ok:
                    try:
                        tracking, sources = gpstime.read_status()
                        message += " " + gpstime_readout(tracking, sources)
                        snapshot = bool(tracking)
                    except Exception:
                        message += " Refresh to check the clock."
                self.gpstime_signals.ready.emit(message, snapshot)
                self.gpstime_signals.networks.emit(current)
                self.gpstime_signals.finished.emit()
            threading.Thread(target=work, daemon=True).start()

        def gpstime_done(self):
            self._gpstime_busy = False
            self.gpstime_refresh_b.setEnabled(True)
            self.use_pps.setEnabled(True)
            self.gpstime_apply_b.setEnabled(True)
            self.serve_b.setEnabled(True)

        def activate(self):
            if self.gps:
                return
            try:
                from ops_agent.gps import GPS
                self.gps = GPS()
            except Exception as e:
                self.status.setText(f"GPS engine unavailable: {e}")
                return
            self.timer.start(TICK_MS)
            self.tick()
            self.refresh_gpstime()

        def reset_gnss(self):
            # Do not compare a new connection against the previous receiver session.
            self.gnss = gnss_watch.GnssWatch()
            self._sky_seen = None
            self._tpv_seen_at = None
            self.show_gnss([])

        def deactivate(self):
            self.timer.stop()
            self.reset_gnss()
            self.set_position_ready(False)
            self.tpv = None
            self.note_until = 0.0
            self.status.setText("GPS inactive")
            self.fix.setText("No fix")
            self.coords.clear()
            for label in self.values.values():
                label.setText("-")
            self.sky.set_sats([])
            self.bars.set_rows([])
            engine, self.gps = self.gps, None
            if engine:
                engine.close()

        def tick(self):
            g = self.gps
            if not g:
                return
            data = g.read()
            if data:
                self.tpv = data
                if self.on_fix:
                    self.on_fix(data)
            gnss = getattr(self, "gnss", None)
            if gnss is not None and not g.connected:
                if self._sky_seen is not None or self._tpv_seen_at is not None:
                    self.reset_gnss()
            elif gnss is not None:
                from ops_agent.gps import FIX_TTL
                if data:
                    self._tpv_seen_at = time.monotonic()
                    gnss.feed_tpv(data)
                elif self._tpv_seen_at is not None and time.monotonic() - self._tpv_seen_at > FIX_TTL:
                    # SKY reports can continue while position reports have stopped.
                    gnss.tpv_verdicts.clear()
                    self._tpv_seen_at = None
                sky = getattr(g, "sky_data", None)
                if sky is not self._sky_seen:      # learn from each SKY report once, not once per tick
                    self._sky_seen = sky
                    if g.sky_quality:
                        gnss.feed_sky(sky)
                    else:
                        # No report is not a measured loss of satellite signals.
                        gnss.sky_verdicts.clear()
                self.show_gnss(gnss.verdicts())
            if time.monotonic() >= getattr(self, "note_until", 0.0):
                self.status.setText(g.get_status())
            tpv = g.last_valid_tpv or {}
            now = time.time()
            live = g.has_live_fix(now)
            have_last_known = (tpv.get("lat") is not None and tpv.get("lon") is not None
                               and (tpv.get("mode") or 0) >= 2)
            pos_text = gps_track.format_position(tpv.get("lat"), tpv.get("lon"), win.gps_format)
            self.fix.setText(fix_headline(tpv.get("mode"), live, have_last_known))
            if live:
                self.coords.setText(pos_text or "Waiting for a position")
            elif have_last_known and pos_text:
                self.coords.setText(f"Last known: {pos_text}  ({fix_age_text(g.fix_age(now))})")
            else:
                self.coords.setText("Waiting for a position")
            q = g.sky_quality or {}
            if not live:
                tpv = {}  # only the labelled last-known coordinates may outlive a fix
            # altitude is real only with a 3D fix; a 2D fix carries no usable height
            self.values["alt"].setText(metres(gps_track.fix_height(tpv)) if tpv.get("mode") == 3 else "-")
            self.values["speed"].setText(speed_text(tpv.get("speed")))
            self.values["track"].setText("-" if tpv.get("track") is None
                                         else f"{tpv['track']:.0f} deg  {compass_point(tpv['track'])}")
            ex, ey = tpv.get("epx"), tpv.get("epy")
            self.values["acc"].setText("-" if ex is None or ey is None else f"+/- {max(ex, ey):.0f} m")
            dop = [f"{k.upper()} {q[k]:.1f}" for k in ("hdop", "pdop") if isinstance(q.get(k), (float, int))]
            self.values["dop"].setText("   ".join(dop) or "-")
            self.values["sats"].setText(f"{q['used']} used of {q['visible']} visible" if q else "-")
            self.values["time"].setText(tpv.get("time") or "-")
            self.values["grid"].setText(gps_track.maidenhead(tpv.get("lat"), tpv.get("lon")) or "-")
            self.show_near(tpv)
            self.sky.set_sats(g.sky_data)
            self.bars.set_rows(sat_rows(g.sky_data))
            # copy, save and check-in act on the position, so they need a fresh fix, not a last-known one
            self.set_position_ready(live)

        def show_near(self, tpv):
            on = bool(getattr(win, "together_on", False))
            for label in (self.near_name, self.values["near"]):
                label.setVisible(on)
            if on:
                self.values["near"].setText(together_views.beside(win, tpv.get("lat"), tpv.get("lon")) or "-")

        def show_gnss(self, verdicts):
            """Jamming and spoofing indicators above the fix card, and a notification when a warning starts."""
            text = gnss_text(verdicts)
            self.gnss_note.setText(text)
            self.gnss_note.setStyleSheet("font-size: 12pt; color: %s;" % gnss_warning_colour())
            self.gnss_note.setVisible(bool(text))
            notify_user = getattr(win, "notify_user", None)
            before = set(self._gnss_warned)
            for event in self.gnss_alerts.update(verdicts):
                if notify_user:
                    notify_user("gnss", *event)
            # GnssAlerter raises each kind once until it clears; track the live kinds so a condition that
            # has returned to normal defensively withdraws its still-showing notice from the corner.
            now_active = set(self.gnss_alerts.active)
            self._gnss_warned = now_active
            w = getattr(getattr(win, "notifier", None), "withdraw", None)
            if callable(w):
                for key in gnss_withdraw_keys(before, now_active):
                    w(key)

        def set_format(self, _=0):
            win.gps_format = self.format.currentData()
            self.tick()

        def tell(self, text):
            """Say how a press went, and leave it there long enough to read before the receiver's own state returns."""
            self.status.setText(text)
            self.note_until = time.monotonic() + NOTE_SECONDS

        def copy(self):
            t = self.gps.current_fix() if self.gps else None
            if t is None:
                self.tell("A live GPS fix is needed to copy coordinates.")
                return
            QApplication.clipboard().setText(f"{t.get('lat'):.6f}, {t.get('lon'):.6f}")
            self.tell("Coordinates copied.")

        def copy_grid(self):
            t = self.gps.current_fix() if self.gps else None
            grid = gps_track.maidenhead(t.get("lat"), t.get("lon")) if t else ""
            if not grid:
                self.tell("A live GPS fix is needed to copy the grid square.")
                return
            QApplication.clipboard().setText(grid)
            self.tell(f"Grid square {grid} copied.")

        def save(self):
            t = self.gps.current_fix() if self.gps else None
            if t is None:
                self.tell("A live GPS fix is needed to save a waypoint.")
                return
            try:
                path = save_waypoint(t)
            except OSError:
                # A failed directory sync can follow a successful append.
                self.tell("Waypoint save unconfirmed. Check the file before retrying.")
                return
            self.tell(f"Waypoint saved to {path}" if path else "No position to save.")
            if path:
                win.gps_track_page.load_waypoints()

        def menu_target(self):
            """The right-click menu for the fix/coords card: save a waypoint and copy the coordinates, offered
            only while there is a fix (the same condition that enables the Copy button)."""
            return ("gps_card", {"enabled": self.copy_b.isEnabled()})

        def menu_do(self, item_id):
            if item_id == "save":
                self.save()
            elif item_id == "copy":
                self.copy()

    class Panel(FolderTabWidget):
        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setObjectName("subtabs")
            win.gps_format = "decimal"
            self.live = LivePage()
            win.gps_track_page = gps_track.build_page(win, Switch, waypoint_path)
            self.live.on_fix = win.gps_track_page.feed
            self.addTab(self.live, "Live")
            self.addTab(win.gps_track_page, "Track")
            from . import return_compass
            from .spaceweather_view import build_view
            self.back = return_compass.build_page(win, self.live)
            self.addTab(self.back, "Back")
            self.propagation = build_view(win)
            self.addTab(self.propagation, "Propagation")
            from . import daylight_view
            self.sun_places = daylight_view.build_view(win, self.live, waypoint_path)
            self.addTab(self.sun_places, "Sun and places")
            self.active = False
            self.currentChanged.connect(self.changed)

        def changed(self, _=0):
            win.gps_track_page.load_waypoints()
            if self.active and self.currentWidget() is self.back:
                self.back.entering()
            else:
                self.back.leaving()
            if self.active and self.currentWidget() is self.propagation:
                self.propagation.activate()
            else:
                self.propagation.deactivate()
            if self.active and self.currentWidget() is self.sun_places:
                self.sun_places.activate()
            else:
                self.sun_places.deactivate()

        def activate(self):
            self.active = True
            self.live.activate()
            self.changed()

        def deactivate(self):
            self.active = False
            self.back.leaving()
            win.gps_track_page.leaving()
            self.live.deactivate()
            self.propagation.deactivate()
            self.sun_places.deactivate()

    panel = Panel()
    return panel, panel.activate, panel.deactivate
