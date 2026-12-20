"""The satellite passes face: upcoming amateur satellite passes over the kit, with a one touch tune.

This is only the friendly front end. The orbit maths, the passes and the Doppler all live in
ops_agent.satpass (which borrows its TLE, compass and countdown helpers from ops_agent.satlib); nothing
here transmits and nothing here talks to a radio directly. "Tune to pass" simply hands the published
downlink frequency to the one shared SDR engine (win.sdr), the same receiver the SDR and Radio tabs use,
so there is never a second dongle owner.

Passes need a position, so the tab reads the current GPS fix (win.gps). With no fix, no orbit data, or no
SDR it says so plainly and still paints; it never raises. Every colour is read live from
ops_gui.style.TOKENS for the current theme and style.good_colour(theme()), so the list repaints in the
Spectral palette the moment the skin switches, with no code change here.

The tab is gated behind the win.flag("satpass_on") Settings toggle and is off by default, so a stock
install is unchanged. The pure helpers near the top (pass_row, pass_direction, downlink_mhz,
empty_state_text, upcoming) load without Qt and are what the tests exercise.

Beside the passes sits the pictures browser: the pictures SatDump made, grouped by pass, read from the Files
tab's satellite folder through files_panel.picture_groups (the one FilesStore guard, no second file system).
Left and right step to the next picture, a pass folder still being written shows "● recording", and with no
pictures at all it says so plainly.

See build_panel's docstring and the WIRING note at the foot for exactly how the app registers this.
"""
import math
import os
import queue
import shutil
import stat
import threading
import time

from ops_agent import capture_schedule, satlib, satpass
from ops_gui import sat_doppler
from ops_agent.satpass import compass, countdown  # noqa: F401 (re-exported for callers and tests)

TICK_MS = 1000             # how often the countdowns and the "on now" highlight refresh
RECOMPUTE_S = 60.0         # how often the pass list is worked out again (orbit maths is not cheap)
PASS_HOURS = 12.0          # how far ahead to look
PASS_MIN_EL = 10.0         # ignore passes whose highest point never clears this many degrees
ROW_H = 48                 # pixels per pass row
PICTURES_EVERY_S = 5.0     # how often the pictures folder is read again while the tab is showing
RECORDING_MARK = "\u25cf recording"


# ---- pure helpers (no Qt, no radio): what the tests cover -------------------------------------------

def pass_direction(p):
    """The ground track as a compass phrase, e.g. 'SW to NE', from a pass dict's bearings."""
    return "%s to %s" % (compass(p["az_aos"]), compass(p["az_los"]))


def pass_row(p, now=None):
    """One pass as display strings: name, when (a countdown or 'on now'), start clock time, max elevation
    and direction. Pure, so the list and the tests format a pass the same way."""
    now = time.time() if now is None else now
    on_now = p["aos"] <= now < p["los"]
    when = "on now" if on_now else countdown(p["aos"] - now)
    return {
        "name": p["sat"],
        "when": when,
        "on_now": on_now,
        "start": time.strftime("%H:%M", time.localtime(p["aos"])),
        "elevation": "up to %.0f deg" % p["max_el"],
        "direction": pass_direction(p),
        "id": p["id"],
        "norad": p.get("norad"),
    }


def meteor_orbits(text, now):
    """Accept checksum-correct pairs for our two satellites that SGP4 can propagate."""
    names = {entry[2]: entry[0] for entry in satlib.SATS}
    fresh = {}
    ages, stale = {}, set()
    for _, l1, l2 in satpass.parse_tles(text):
        try:
            number = int(l1[2:7])
            if number not in names or number != int(l2[2:7]):
                continue
            days = satlib.tle_epoch_age(l1, now)
            if not math.isfinite(days):
                continue
            if abs(days) > 2:
                stale.add(number)
                continue
            if number in ages and ages[number] <= abs(days):
                continue
            tle = (names[number], l1, l2)
            position, _ = satpass.Satellite(*tle, use_package=False).position(now)
            if all(math.isfinite(v) for v in position):
                fresh[number] = tle
                ages[number] = abs(days)
        except (ValueError, ArithmeticError, IndexError):
            continue
    if not fresh:
        return [], "Meteor-M: epoch over 48 h from now" if stale else "Meteor-M: invalid or missing orbits"
    age = math.ceil(max(ages.values()) * 24)
    note = f"Meteor-M: {len(fresh)} of {len(names)} orbits · epoch within {age} h"
    if stale.difference(fresh):
        note += " · other epoch beyond 48 h"
    return list(fresh.values()), note


def meteor_status(now):
    """Use only the local weather cache when opening the tab or scheduling."""
    try:
        with open(satlib.TLE_FILE, "rb") as stream:
            data = stream.read(satlib.MAX_DOWNLOAD + 1)
    except FileNotFoundError:
        return [], "Meteor-M: no saved orbits"
    except OSError:
        return [], "Meteor-M: cannot read saved orbits"
    if len(data) > satlib.MAX_DOWNLOAD:
        return [], "Meteor-M: orbit file too large"
    return meteor_orbits(data.decode("ascii", "replace"), now)


def cached_meteor(now):
    return meteor_status(now)[0]


def refresh_weather(opener=None):
    """Fetch public orbits only. No coordinates or radio actions are involved."""
    reason = "Download failed"

    def validate(text):
        nonlocal reason
        entries, detail = meteor_orbits(text, time.time())
        if not entries:
            reason = detail
            raise ValueError("no usable Meteor-M orbits")
        reason = "Could not save orbits"

    _, _, result = satlib.fetch_tle(path=satlib.TLE_FILE, max_age=0, opener=opener, validate=validate)
    return "" if result == "fetched" else reason


def downlink_hz(p):
    """The published receivable downlink for this pass in Hz, or None when the satellite has none listed."""
    dl = satpass.DOWNLINKS.get(p.get("norad"))
    return dl[1] if dl else None


def downlink_mhz(p):
    """The downlink in MHz for handing to the SDR, or None when there is no known downlink."""
    hz = downlink_hz(p)
    return None if hz is None else hz / 1_000_000.0


def upcoming(passes, now=None):
    """Passes that have not finished yet, soonest first. Pure list shaping, so it needs no clock of its own."""
    now = time.time() if now is None else now
    return sorted((p for p in passes if p["los"] > now), key=lambda p: p["aos"])


def downlink_label(p):
    """A listed receive frequency, or an explicit unknown indicator."""
    mhz = downlink_mhz(p)
    return "RX %.3f MHz" % mhz if mhz is not None else "No listed downlink"


def visible_passes(passes, now=None, filter_by="all", sort_by="time"):
    """Filter upcoming passes by listed downlink and sort, retaining time order for ties."""
    live = upcoming(passes, now)
    if filter_by == "receivable":
        live = [p for p in live if downlink_hz(p) is not None]
    elif filter_by == "unknown":
        live = [p for p in live if downlink_hz(p) is None]
    if sort_by == "receivable":
        live.sort(key=lambda p: downlink_hz(p) is None)
    elif sort_by == "frequency":
        live.sort(key=lambda p: (downlink_hz(p) is None, downlink_hz(p) or 0))
    return live


def empty_state_text(have_gps, have_orbit, have_passes):
    """The one line shown when the list is empty, saying which thing is missing."""
    if not have_gps:
        return "Waiting for a GPS fix to work out passes from your position."
    if not have_orbit:
        return "No orbit data yet; it is fetched from Celestrak about once a day."
    if not have_passes:
        return "No passes above %d degrees in the next %d hours." % (int(PASS_MIN_EL), int(PASS_HOURS))
    return ""


def tune_message(p, mhz, has_sdr, sdr_active):
    """What to say after a tune request, degrading when there is no downlink, no SDR or it is asleep.
    Returns (did_tune, message). did_tune is True only when a frequency was actually handed to the SDR."""
    name = p.get("name") or p.get("sat") or "this satellite"
    if mhz is None:
        return False, "%s has no listed receivable downlink." % name
    if not has_sdr:
        return False, "No SDR is available to tune."
    if not sdr_active:
        return False, "Open the SDR tab once to power up the receiver, then tune again."
    return True, "Tuned to %s on %.3f MHz." % (name, mhz)


def schedule_pass(schedule, p, now, kind="iq", pad_s=capture_schedule.PASS_PAD_S):
    """Add a capture covering pass dict p to the schedule. Returns (ok, message) for the status line."""
    if kind == "meteor":
        # Mirror meteor_capture.Meteor without creating a pass folder or taking the receiver.
        missing = [tool for tool in ("timeout", "nice", "satdump") if not shutil.which(tool)]
        if missing:
            return False, "Meteor-M needs " + ", ".join(missing) + ". Record I/Q instead or install the missing tools."
    try:
        job = schedule.add(capture_schedule.jobs_from_pass(p, downlink_hz(p), kind, pad_s), now)
    except capture_schedule.ScheduleError as err:
        return False, str(err)
    except OSError as err:
        return False, "Could not save the schedule: %s" % err
    if kind == "meteor":
        return True, "Meteor-M scheduled. Keep the app open, SDR power on and the receiver free."
    return True, ("Capture scheduled: %s %.3f MHz from %s to %s. The SDR tab records it."
                  % (job.label, job.freq_mhz, time.strftime("%H:%M", time.localtime(job.start_ts)),
                     time.strftime("%H:%M", time.localtime(job.stop_ts))))


def recording_block(engine, schedule, now):
    """Protect manual recordings and the scheduler's tuning window before a writer opens."""
    if any(getattr(engine, key, None) is not None for key in ("audio_recorder", "iq_recorder")):
        return "SDR recording in progress."
    jobs = schedule.list()
    if schedule.read_error:
        return "Cannot verify the capture schedule."
    if any(job.state == "running" or (job.live and job.start_ts <= now < job.stop_ts) for job in jobs):
        return "SDR reserved for a scheduled capture."
    return ""


def carried_offset_hz(follow_pass_id, offset_hz, new_pass_id):
    """The manual offset a new follow starts with: kept when the same pass is tuned again (a retap of
    Tune), reset to zero for a different pass, since an offset dialled in for one bird's drift is wrong
    for the next."""
    if follow_pass_id is not None and follow_pass_id == new_pass_id:
        return float(offset_hz)
    return 0.0


def short_sat(name):
    return str(name or "").replace("Meteor-M2 ", "M2-")


def picture_caption(group, index):
    """The line under the picture: the pass, which picture of how many, its file name, and the recording mark."""
    if not group:
        return ""
    pics = group.get("pictures") or []
    bits = [short_sat(group.get("name"))]
    if pics:
        i = min(max(int(index), 0), len(pics) - 1)
        bits.append("%d of %d" % (i + 1, len(pics)))
        bits.append(os.path.basename(pics[i]))
    else:
        bits.append("no pictures yet: SatDump makes them after the pass")
    if group.get("recording"):
        bits.append(RECORDING_MARK)
    return "  \u00b7  ".join(bits)


def pictures_empty_text(groups):
    """What the browser says when there is nothing to show; empty when there is a picture to show."""
    if not groups:
        return ("No satellite pictures yet. Choose Weather decoder to record a Meteor-M LRPT pass with SatDump. Its "
                "pictures appear here, grouped by pass.")
    if not any(g.get("pictures") for g in groups):
        if any(g.get("recording") for g in groups):
            return RECORDING_MARK + ": a pass is being recorded; its pictures appear here once SatDump makes them."
        return "No pictures in the saved passes yet."
    return ""


# ---- the panel --------------------------------------------------------------------------------------

def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    `win` is the main window. The tab reads win.gps for a position and win.sdr for the shared receiver;
    both may be absent and the tab copes. activate() starts the refresh timer and works out the passes;
    deactivate() stops the timer and is safe to call twice. Qt is imported here so the pure helpers above
    load without it.
    """
    from PyQt6.QtCore import QRectF, QSize, Qt, QTimer, pyqtSignal
    from PyQt6.QtGui import QColor, QFont, QImageReader, QPainter, QPen, QPixmap
    from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QLabel, QListWidget,
                                 QListWidgetItem, QSizePolicy, QStyle, QStyledItemDelegate, QVBoxLayout,
                                 QWidget)

    from ops_agent.files_store import FilesStore

    from . import ace_controls, files_panel, style

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def gps_fix():
        """The current position dict, or None when there is no live fix."""
        gps = getattr(win, "gps", None)
        try:
            return gps.current_fix() if gps is not None else None
        except Exception:
            return None

    def sdr():
        return getattr(win, "sdr", None)

    def compact_key(text, slot):
        button = ace_controls.DepthButton(text)
        button.setProperty("aceCompact", True)
        button.clicked.connect(slot)
        return button

    class PassDelegate(QStyledItemDelegate):
        """Paint each row using the current palette, with separate time and downlink columns."""

        def sizeHint(self, option, index):
            return QSize(0, ROW_H)

        def paint(self, p, option, index):
            row = index.data(Qt.ItemDataRole.UserRole)
            t = tok()
            r = option.rect
            p.save()
            p.translate(r.topLeft())
            w = r.width()
            p.fillRect(0, 0, w, ROW_H, QColor(t["field"]))
            if option.state & QStyle.StateFlag.State_Selected:
                sel = QColor(t["accent"])
                sel.setAlpha(40)
                p.fillRect(0, 0, w, ROW_H, sel)
                p.setPen(QPen(QColor(t["accent"]), 3))
                p.drawLine(1, 0, 1, ROW_H)
            p.setPen(QColor(t["border"]))
            p.drawLine(0, ROW_H - 1, w, ROW_H - 1)

            def line(text, x, y, width, colour, right=False):
                p.setPen(QColor(colour))
                text = p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(0, width))
                align = Qt.AlignmentFlag.AlignRight if right else Qt.AlignmentFlag.AlignLeft
                p.drawText(QRectF(x, y, width, 22), int(align | Qt.AlignmentFlag.AlignVCenter), text)

            good = style.good_colour(theme())
            column = min(206, w // 2)
            p.setFont(QFont(option.font.family(), 11, QFont.Weight.Bold))
            line(row["name"], 12, 2, w - column - 24, t["text"])
            p.setFont(QFont(option.font.family(), 9))
            line("%s  %s" % (row["start"], row["when"]), w - column - 10, 2, column,
                 good if row["on_now"] else t["muted"], True)
            line("%s, %s" % (row["elevation"], row["direction"]), 12, 24, w - column - 24, t["text"])
            line(downlink_label(row), w - column - 10, 24, column,
                 good if downlink_hz(row) is not None else t["muted"], True)
            p.restore()

    class PassList(QListWidget):
        """Native scroll and selection, including the application's D-pad navigation."""

        def __init__(self, on_pick, on_tune):
            super().__init__()
            self.rows = []
            self.empty = ""
            self.setItemDelegate(PassDelegate(self))
            self.setUniformItemSizes(True)
            self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.currentRowChanged.connect(lambda _: on_pick())
            self.itemActivated.connect(lambda _: on_tune())
            self.nav_activate = on_tune

        @property
        def selected(self):
            return self.currentRow()

        def set_rows(self, rows, empty):
            old = self.selected_row()
            self.empty = empty
            ids = [row["id"] for row in rows]
            changed = ids != [row["id"] for row in self.rows]
            self.rows = rows
            self.blockSignals(True)
            if changed:
                self.clear()
                for row in rows:
                    self.addItem(QListWidgetItem(row["name"]))
            for i, row in enumerate(rows):
                self.item(i).setData(Qt.ItemDataRole.UserRole, row)
            if changed:
                pick = ids.index(old["id"]) if old and old["id"] in ids else 0
                if rows:
                    self.setCurrentRow(pick)
                    self.scrollToItem(self.item(pick))
            self.blockSignals(False)
            self.viewport().update()
            return changed and old != self.selected_row()

        def selected_row(self):
            return self.rows[self.selected] if 0 <= self.selected < len(self.rows) else None

        def paintEvent(self, event):
            super().paintEvent(event)
            if not self.rows:
                p = QPainter(self.viewport())
                p.fillRect(self.viewport().rect(), QColor(tok()["field"]))
                p.setPen(QColor(tok()["muted"]))
                p.drawText(self.viewport().rect().adjusted(12, 8, -12, -8),
                           int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self.empty)
                p.end()

    class Pictures(QWidget):
        """The pictures browser: pick a pass, step through its pictures. Reads the Files tab's satellite folder
        through files_panel.picture_groups, so the guard and the folder are the Files tab's own."""

        def __init__(self, store=None):
            super().__init__()
            self.store = store or FilesStore(files_panel.store_roots())
            self.groups = []
            self.index = 0
            self._shown = None
            self._shown_size = None
            self._read_at = 0.0
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(6)
            head = QHBoxLayout()
            self.title = QLabel("Pictures")
            self.title.setFont(QFont(self.font().family(), 12, QFont.Weight.Bold))
            self.passes = QComboBox()
            self.passes.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.passes.setMinimumContentsLength(14)
            self.passes.setAccessibleName("Saved picture pass")
            self.passes.currentIndexChanged.connect(lambda _=0: self._pass_changed())
            head.addWidget(self.title)
            head.addStretch(1)
            self.decoder_b = compact_key("Weather decoder", self._open_decoder)
            self.decoder_b.setToolTip("Open the Meteor-M card in Decoders without starting reception.")
            head.addWidget(self.decoder_b)
            head.addWidget(self.passes)
            root.addLayout(head)
            self.image = QLabel("")
            self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.image.setWordWrap(True)
            self.image.setMinimumHeight(64)
            self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            root.addWidget(self.image, 1)
            self.prev_b = compact_key("Previous", lambda: self.step(-1))
            self.next_b = compact_key("Next", lambda: self.step(1))
            self.files_b = compact_key("Open in Files", self._open_files)
            self.caption = QLabel("")
            self.caption.setWordWrap(True)
            root.addWidget(self.caption)

        def _open_decoder(self):
            from .sdr_panel import open_decoder
            if not open_decoder(win, "wxsat"):
                self.caption.setText("Could not open Weather satellites. Enable Decoders in Settings.")

        def group(self):
            i = self.passes.currentIndex()
            return self.groups[i] if 0 <= i < len(self.groups) else None

        def reload(self, now=None, force=False):
            now = time.time() if now is None else now
            if not force and 0 <= now - self._read_at < PICTURES_EVERY_S:
                self.paint()
                return
            self._read_at = now
            keep = (self.group() or {}).get("name")
            self.groups = files_panel.picture_groups(self.store, files_panel.SAT_KEY, now=now)
            self.passes.blockSignals(True)
            self.passes.clear()
            pick = 0
            for i, g in enumerate(self.groups):
                label = short_sat(g["name"]) + ("  " + RECORDING_MARK if g["recording"] else "")
                self.passes.addItem(label)
                if g["name"] == keep:
                    pick = i
            if self.groups:
                self.passes.setCurrentIndex(pick)
            self.passes.blockSignals(False)
            if keep != (self.group() or {}).get("name"):
                self.index = 0
            self.paint()

        def _pass_changed(self):
            self.index = 0
            self.paint()

        def step(self, delta):
            g = self.group()
            n = len(g["pictures"]) if g else 0
            self.index = files_panel.step_index(self.index, n, delta)
            self.paint()

        def _open_files(self):
            ok, msg = files_panel.open_folder(win, files_panel.SAT_KEY)
            if not ok:
                self.caption.setText(msg)

        def paint(self):
            t = tok()
            g = self.group()
            pics = g["pictures"] if g else []
            empty = pictures_empty_text(self.groups)
            self.passes.setVisible(bool(self.groups))
            for b in (self.prev_b, self.next_b):
                b.setEnabled(len(pics) > 1)
            path = pics[min(self.index, len(pics) - 1)] if pics else None
            # SatDump may replace a preview in place. Qt's filename pixmap cache
            # can still return the old picture even after a same-size replacement.
            revision = None
            if path:
                try:
                    info = os.stat(path, follow_symlinks=False)
                    if stat.S_ISREG(info.st_mode):
                        revision = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                except OSError:
                    pass
            if path is None:
                self._shown = None
                self.image.setPixmap(QPixmap())
                self.image.setText(empty if empty or not g else picture_caption(g, 0))
            elif (revision != self._shown or self._shown_size != self.image.size()
                  or self.image.pixmap() is None or self.image.pixmap().isNull()):
                pm = QPixmap.fromImage(QImageReader(path).read()) if revision else QPixmap()
                if pm.isNull():
                    self.image.setPixmap(QPixmap())
                    self.image.setText("That picture could not be read.")
                else:
                    self.image.setPixmap(pm.scaled(self.image.contentsRect().size(),
                                                   Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation))
                self._shown = revision
                self._shown_size = self.image.size()
            self.caption.setText(picture_caption(g, self.index) if g else "")
            recording = bool(g and g.get("recording"))
            self.title.setStyleSheet("color: %s;" % t["text"])
            self.caption.setStyleSheet("color: %s;" % (style.good_colour(theme()) if recording else t["muted"]))
            self.image.setStyleSheet("background: %s; color: %s; border: 1px solid %s;"
                                     % (t["field"] if theme() == "dark" else t["card"], t["muted"], t["border"]))

    class SatPass(QWidget):
        weather_ready = pyqtSignal(str)

        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._cache = satpass.TleCache()
            self._amateur_result = None
            self._weather = []
            self._weather_error = ""
            self.weather_ready.connect(self._weather_done)
            self._passes = []
            self._compute_key = None
            self._last_compute = 0.0
            self.schedule = capture_schedule.Schedule()
            self._sat_by_norad = {}
            self._follow = None                         # sat_doppler.DopplerFollow while a pass is followed
            self._follow_name = ""
            self._last_offset = 0.0
            self._follow_engine = None
            self._follow_id = None                      # the pass id being followed, so the offset resets per pass
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.monitor_timer = QTimer(self)
            self.monitor_timer.timeout.connect(self._monitor_tick)
            self._build()

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(10, 6, 10, 6)
            root.setSpacing(6)

            head = QHBoxLayout()
            self.title = QLabel("Satellite passes")
            self.title.setFont(QFont(self.font().family(), 15, QFont.Weight.Bold))
            self.age = QLabel("")
            self.filter = QComboBox()
            self.filter.setAccessibleName("Filter passes by downlink")
            for label, value in (("All passes", "all"), ("Receivable only", "receivable"),
                                 ("No listed downlink", "unknown")):
                self.filter.addItem(label, value)
            self.sort = QComboBox()
            self.sort.setAccessibleName("Sort passes")
            for label, value in (("Soonest first", "time"), ("Receivable first", "receivable"),
                                 ("Downlink frequency", "frequency")):
                self.sort.addItem(label, value)
            head.addWidget(self.title)
            head.addStretch(1)
            head.addWidget(self.age)
            head.addWidget(QLabel("Filter"))
            head.addWidget(self.filter)
            head.addWidget(QLabel("Sort"))
            head.addWidget(self.sort)
            root.addLayout(head)

            body = QHBoxLayout()
            body.setSpacing(10)
            self.list = PassList(self._on_pick, self._tune)
            body.addWidget(self.list, 3)
            self.pictures = Pictures()
            body.addWidget(self.pictures, 2)
            root.addLayout(body, 1)

            self.status = QLabel("")
            self.status.setWordWrap(True)
            info = QHBoxLayout()
            info.addWidget(self.status, 1)
            self.weather_note = QLabel()
            self.weather_note.setWordWrap(True)
            info.addWidget(self.weather_note, 1)
            self.weather_b = compact_key("Fetch Meteor orbits", self._fetch_weather)
            self.weather_b.setToolTip("Download public weather orbits from CelesTrak. Your position stays local.")
            info.addWidget(self.weather_b)
            root.addLayout(info)

            keys = QHBoxLayout()
            self.tune_b = compact_key("Tune to pass", self._tune)
            keys.addWidget(self.tune_b)
            self.sched_b = compact_key("Schedule capture", self._schedule)
            self.sched_b.setToolTip("Record this pass as I/Q from a minute before it rises to a minute after it "
                                    "sets. Key: S.")
            keys.addWidget(self.sched_b)
            self.off_down_b = compact_key("Offset -", lambda: self._nudge(-1))
            self.off_up_b = compact_key("Offset +", lambda: self._nudge(1))
            self.stop_b = compact_key("Stop follow", self._stop_follow)
            for button in (self.off_down_b, self.off_up_b, self.stop_b):
                button.setEnabled(False)
                keys.addWidget(button)
            keys.addStretch(1)
            for button in (self.pictures.prev_b, self.pictures.next_b, self.pictures.files_b):
                keys.addWidget(button)
            root.addLayout(keys)
            self.filter.currentIndexChanged.connect(self._refresh_passes)
            self.sort.currentIndexChanged.connect(self._refresh_passes)
            self._on_pick()

        # ---- working out the passes
        def _fetch_weather(self):
            if not self.weather_b.isEnabled():
                return
            self.weather_b.setEnabled(False)
            self.weather_note.setText("Fetching Meteor-M orbits from CelesTrak…")

            def work():
                try:
                    reason = refresh_weather()
                except Exception:
                    reason = "Download failed"
                try:
                    self.weather_ready.emit(reason)
                except RuntimeError:
                    pass  # the window was closed during the download

            threading.Thread(target=work, daemon=True).start()

        def _weather_done(self, reason):
            self.weather_b.setEnabled(True)
            self._weather_error = reason
            self._recompute(time.time(), refresh_amateur=False)
            self._refresh_passes()

        def _refresh_amateur(self):
            if self._amateur_result is not None:
                return
            result = queue.SimpleQueue()
            refresh = self._cache.refresh

            def work():
                # No widget references or snapshots of the user's location in the worker.
                try:
                    fetched = refresh()[2] == "fetched"
                except Exception:
                    fetched = False
                result.put(fetched)

            try:
                threading.Thread(target=work, daemon=True).start()
            except RuntimeError:
                return  # still use the offline catalogue
            self._amateur_result = result

        def _recompute(self, now, refresh_amateur=True):
            fix = gps_fix()
            if refresh_amateur:
                self._refresh_amateur()
            self._weather, detail = meteor_status(now)
            if self.weather_b.isEnabled():
                error = self._weather_error
                self.weather_note.setText(f"{error} · {detail}" if error and error != detail else detail)
            # Never let an old entry in the amateur catalogue bypass the weather age limit.
            weather_ids = {str(entry[2]) for entry in satlib.SATS}
            sats = [tle for tle in self._cache.sats() if tle[1][2:7] not in weather_ids] + self._weather
            if fix is None:
                self._passes = []
                self._sat_by_norad = {}
                self._compute_key = None
                self._last_compute = now
                return
            lat, lon = fix["lat"], fix["lon"]
            alt_m = fix.get("alt") or 0.0
            found = []
            by_norad = {}
            for name, l1, l2 in sats:
                try:
                    sat = satpass.Satellite(name, l1, l2)
                    mine = satpass.passes(sat, lat, lon, start=now, hours=PASS_HOURS,
                                          min_el=PASS_MIN_EL, alt_m=alt_m)
                    found.extend(mine)
                    for p in mine:
                        by_norad[p.get("norad")] = sat
                except satpass.SatError:
                    continue                            # deep space or decayed: skip, keep the rest
                except Exception:
                    continue
            self._passes = found
            self._sat_by_norad = by_norad
            self._compute_key = (round(lat, 2), round(lon, 2), int(now // 86400))
            self._last_compute = now

        def _maybe_recompute(self, now):
            # Only the active tab polls. After re-entry use the current file and fix,
            # never a list calculated for the position or selection before deactivation.
            if self._amateur_result is not None:
                try:
                    fetched = self._amateur_result.get_nowait()
                except queue.Empty:
                    pass
                else:
                    self._amateur_result = None
                    if fetched:
                        self._recompute(now, refresh_amateur=False)
                        return
            fix = gps_fix()
            key = None if fix is None else (round(fix["lat"], 2), round(fix["lon"], 2), int(now // 86400))
            due = (now - self._last_compute) >= RECOMPUTE_S
            if key != self._compute_key or due:
                self._recompute(now)

        def _refresh_passes(self):
            now = time.time()
            live = upcoming(self._passes, now)
            shown = visible_passes(live, now, self.filter.currentData(), self.sort.currentData())
            rows = [pass_row(p, now) for p in shown]
            empty = empty_state_text(gps_fix() is not None, bool(self._weather or self._cache.sats()), bool(live))
            if live and not shown:
                empty = "No passes match the downlink filter."
            changed = self.list.set_rows(rows, empty)
            if changed:
                self._on_pick()
            self.age.setText("%d of %d passes  |  %s" % (len(rows), len(live), "Amateur: " + self._cache.words()))

        def tick(self):
            now = time.time()
            self._maybe_recompute(now)
            self._refresh_passes()
            t = tok()
            self.title.setStyleSheet("color: %s;" % t["text"])
            self.age.setStyleSheet("color: %s;" % t["muted"])
            self.status.setStyleSheet("color: %s;" % t["muted"])
            self.pictures.reload(now)
            self._follow_tick(now)

        def _on_pick(self):
            row = self.list.selected_row()
            mhz = downlink_mhz(row) if row else None
            self.tune_b.setEnabled(mhz is not None)
            self.sched_b.setEnabled(mhz is not None)
            if row is None:
                self.status.setText("Select a pass to see its downlink.")
            elif mhz is None:
                self.status.setText("%s has no listed receivable downlink." % row["name"])
            else:
                self.status.setText("%s downlink %.3f MHz | %s" %
                                    (row["name"], mhz, satpass.DOWNLINKS[row["norad"]][2]))

        def _tune(self):
            row = self.list.selected_row()
            if row is None:
                self.status.setText("Pick a pass first.")
                return
            eng = sdr()
            mhz = downlink_mhz(row)
            did, msg = tune_message(row, mhz, eng is not None, bool(getattr(eng, "active", False)))
            if not did:
                self.status.setText(msg)
                return
            now = time.time()
            blocked = recording_block(eng, self.schedule, now)
            if blocked:
                self.status.setText(blocked)
                return
            follow = self._make_follow(row)
            if follow is None:                          # no orbit or fix to hand: the plain one shot tune
                self._stop_follow()
                eng.request_tune(mhz, recenter=True)
                self.status.setText(msg)
                return
            try:
                hz = follow.step(now)
            except (satpass.SatError, ValueError, ArithmeticError):
                self.status.setText("Cannot calculate the Doppler shift for this pass.")
                return
            if hz is None:
                self.status.setText("This pass has ended.")
                return
            eng.request_tune(hz / 1e6, recenter=True)
            self._follow, self._follow_name, self._follow_id = follow, row["name"], row.get("id")
            self._follow_engine = eng
            self._tune_stamp = getattr(eng, "tune_sequence", None)
            self._last_offset = follow.offset_hz
            self._follow_buttons()
            self.status.setText(follow.words(row["name"]))

        def _make_follow(self, row):
            sat = self._sat_by_norad.get(row.get("norad"))
            fix = gps_fix()
            hz = downlink_hz(row)
            if sat is None or fix is None or hz is None:
                return None
            p = next((q for q in self._passes if q.get("id") == row.get("id")), None)
            if p is None:
                return None
            offset = carried_offset_hz(self._follow_id, self._last_offset, row.get("id"))
            return sat_doppler.DopplerFollow(sat, hz, fix["lat"], fix["lon"], fix.get("alt") or 0.0,
                                             aos=p.get("aos"), los=p.get("los"), offset_hz=offset)

        def _follow_buttons(self):
            on = self._follow is not None
            for button in (self.off_down_b, self.off_up_b, self.stop_b):
                button.setEnabled(on)

        def _follow_tick(self, now):
            f = self._follow
            if f is None:
                return
            if f.finished(now):
                self.status.setText("%s has set; stopped following." % self._follow_name)
                self._follow, self._follow_id, self._follow_engine = None, None, None
                self._follow_buttons()
                return
            eng = sdr()
            if eng is not self._follow_engine or not getattr(eng, "active", False):
                self._stop_follow()
                self.status.setText("Receiver unavailable. Press Tune to resume.")
                return
            blocked = recording_block(eng, self.schedule, now)
            if blocked:
                # The scheduler may have moved the receiver. Reacquire once it releases it.
                f.tuned_hz = None
                self._tune_stamp = getattr(eng, "tune_sequence", None)
                self.status.setText("Follow paused. " + blocked)
                return
            if self.monitor_timer.isActive() and getattr(eng, "tune_sequence", None) != self._tune_stamp:
                self._stop_follow()
                return
            try:
                hz = f.step(now)
            except (satpass.SatError, ValueError, ArithmeticError):
                f.tuned_hz = None
                self.status.setText("Cannot update Doppler. Keeping the last tune.")
                return
            if hz is not None:
                eng.request_tune(hz / 1e6, recenter=False)
                self._tune_stamp = getattr(eng, "tune_sequence", None)
            self.status.setText(f.words(self._follow_name))

        def _nudge(self, steps):
            if self._follow is None:
                return
            self._last_offset = self._follow.nudge(steps)
            self._follow.tuned_hz = None                # retune on the next step with the new offset
            self._follow_tick(time.time())

        def _stop_follow(self):
            if self._follow is None:
                return
            self._follow, self._follow_engine = None, None
            self._follow_buttons()
            self.status.setText("Stopped following; the receiver stays where it is.")

        def _schedule(self):
            row = self.list.selected_row()
            raw = next((p for p in self._passes if row and p["id"] == row["id"]), None)
            if raw is None:
                self.status.setText("Pick a pass first.")
                return
            kind = "iq"
            if raw.get("norad") in (59051, 57166):
                from . import dialogs
                kind = dialogs.menu(self, [("Record I/Q", "iq"), ("Decode Meteor-M", "meteor")],
                                    title="Schedule pass", text="SatDump requires an idle receiver and the SDR rail on.")
                if not kind:
                    return
            _ok, msg = schedule_pass(self.schedule, raw, time.time(), kind)
            self.status.setText(msg)

        def keyPressEvent(self, e):
            k = e.key()
            if k in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                step = -1 if k == Qt.Key.Key_Up else 1
                pick = self.list.selected + step
                if 0 <= pick < self.list.count():
                    self.list.setCurrentRow(pick)
                    self.list.scrollToItem(self.list.item(pick))
            elif k in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                self.pictures.step(1 if k == Qt.Key.Key_Right else -1)
            elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                self._tune()
            elif k == Qt.Key.Key_S:
                self._schedule()
            elif k in (Qt.Key.Key_Minus, Qt.Key.Key_BracketLeft):
                self._nudge(-1)
            elif k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_BracketRight):
                self._nudge(1)
            elif k == Qt.Key.Key_0 and self._follow is not None:
                self._follow.reset_offset()
                self._nudge(0)
            else:
                super().keyPressEvent(e)

        # ---- tab lifecycle
        def monitor_sdr(self):
            self.timer.stop()
            if self._follow is not None:
                self.monitor_timer.start(TICK_MS)
                self._monitor_tick()

        def _monitor_tick(self):
            self._follow_tick(time.time())
            if self._follow is None:
                self.monitor_timer.stop()

        def monitor_label(self):
            if self.monitor_timer.isActive() and self._follow is not None:
                return "Doppler paused" if self._follow.tuned_hz is None else "Doppler " + self._follow_name
            return ""

        def activate(self):
            if self.monitor_timer.isActive():
                self._monitor_tick()  # respect a manual tune just before the tab changed
                self.monitor_timer.stop()
            if self.timer.isActive():                   # already open: do not force another synchronous recompute
                return
            self._last_compute = 0.0                    # force a fresh compute on opening
            self.pictures._read_at = 0.0                # and a fresh read of the pictures folder
            self.timer.start(TICK_MS)
            self.tick()

        def deactivate(self):
            self.timer.stop()                           # idempotent: QTimer.stop() on a stopped timer is fine
            self.monitor_timer.stop()
            self._stop_follow()

    panel = SatPass()
    return panel, panel.activate, panel.deactivate


# ==========================================================================================# WIRING (for the shared-file register pass, not done here so no existing file is edited)
# -------------------------------------------------------------------------------------------------
# 1. Register beside the Radio tab in ops_gui/app.py, the same eager way as radio_tuner/sdr_panel:
#        from . import satpass_panel
#        satpass_widget, self.satpass_on, self.satpass_off = satpass_panel.build_panel(self, Switch)
#        self.pages["Satellites"] = satpass_widget
#    and drive satpass_on()/satpass_off() from the currentChanged handler like sdr_on()/sdr_off().
#    The tab is opt in: show it only when self.flag("satpass_on") is true, exactly as the other gated
#    tabs are read in read_optional_tabs()/sync_optional_tabs(), and add a Platform Settings toggle that
#    writes the "satpass_on" flag (another agent owns settings_*.py).
#
# 2. resources.CONSUMERS needs an entry: "Satellites": Need(frozenset({"sdr", "gps"})). It reads the GPS
#    fix and, only on a tune, hands a frequency to the shared SDR. It is not background=True: unlike the
#    SDR/Radio audio there is nothing to keep running once you leave it.
#
# 3. data.TAB_ICONS: reuse an existing bitmap, "Satellites": "compass" (the GPS tab's icon; passes are a
#    position-and-sky feature, so the compass bitmap reads right and no new art is needed).
#
# 4. helpview.TAB_PURPOSE: "Satellites": "See upcoming satellite passes and tune to a downlink."
#
# 5. Both skins for free: every colour is read live from style.TOKENS[theme()] and style.good_colour()
#    in PassList.paintEvent and in tick(), so style.switch(app, look_id) repaints the list in the
#    Spectral palette on the next tick with no change here.
