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

Below the passes sits the pictures browser: the pictures SatDump made, grouped by pass, read from the Files
tab's satellite folder through files_panel.picture_groups (the one FilesStore guard, no second file system).
Left and right step to the next picture, a pass folder still being written shows "● recording", and with no
pictures at all it says so plainly.

See build_panel's docstring and the WIRING note at the foot for exactly how the app registers this.
"""
import os
import time

from ops_agent import satpass
from ops_agent.satpass import compass, countdown  # noqa: F401 (re-exported for callers and tests)

TICK_MS = 1000             # how often the countdowns and the "on now" highlight refresh
RECOMPUTE_S = 60.0         # how often the pass list is worked out again (orbit maths is not cheap)
PASS_HOURS = 12.0          # how far ahead to look
PASS_MIN_EL = 10.0         # ignore passes whose highest point never clears this many degrees
ROW_H = 46                 # pixels per pass row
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
        return ("No satellite pictures yet. Record a Meteor-M LRPT pass with SatDump (Decoders tab) and its "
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
    from PyQt6.QtCore import QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
    from PyQt6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout,
                                 QWidget)

    from ops_agent.files_store import FilesStore

    from . import files_panel, style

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

    class PassList(QWidget):
        """The scrolling list of passes, painted by hand so every colour is read live from the theme."""

        def __init__(self, on_pick):
            super().__init__()
            self._on_pick = on_pick
            self.rows = []
            self.selected = -1
            self.empty = ""
            self.setMinimumHeight(ROW_H * 2)       # the panel scrolls below this; see SatPass._build

        def set_rows(self, rows, empty):
            self.rows = rows
            self.empty = empty
            if self.selected >= len(rows):
                self.selected = len(rows) - 1
            if rows and self.selected < 0:
                self.selected = 0
            self.update()

        def selected_row(self):
            return self.rows[self.selected] if 0 <= self.selected < len(self.rows) else None

        def mousePressEvent(self, e):
            idx = int(e.position().y()) // ROW_H
            if 0 <= idx < len(self.rows):
                self.selected = idx
                self.update()
                self._on_pick()

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            face = QColor(t["field"] if theme() == "dark" else t["card"])
            p.fillRect(self.rect(), face)
            w = self.width()
            if not self.rows:
                p.setPen(QColor(t["muted"]))
                p.setFont(QFont(self.font().family(), 10))
                p.drawText(QRectF(14, 0, w - 28, max(ROW_H, self.height())),
                           int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                           self.empty or "")
                p.end()
                return
            good = QColor(style.good_colour(theme()))
            for i, row in enumerate(self.rows):
                y = i * ROW_H
                if i == self.selected:
                    sel = QColor(t["accent"])
                    sel.setAlpha(40)
                    p.fillRect(QRectF(0, y, w, ROW_H), sel)
                    p.setPen(QPen(QColor(t["accent"]), 2))
                    p.drawLine(0, y, 0, y + ROW_H)
                p.setPen(QColor(t["text"]))
                p.setFont(QFont(self.font().family(), 11, QFont.Weight.Bold))
                p.drawText(QRectF(14, y + 4, w - 180, 20),
                           int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), row["name"])
                p.setFont(QFont(self.font().family(), 9))
                p.setPen(good if row["on_now"] else QColor(t["muted"]))
                p.drawText(QRectF(w - 170, y + 4, 156, 20),
                           int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight),
                           "%s  %s" % (row["start"], row["when"]))
                p.setPen(QColor(t["accent2"]))
                p.drawText(QRectF(14, y + 22, w - 28, 18),
                           int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                           "%s, %s" % (row["elevation"], row["direction"]))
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
            self._read_at = 0.0
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(6)
            head = QHBoxLayout()
            self.title = QLabel("Pictures")
            self.title.setFont(QFont(self.font().family(), 12, QFont.Weight.Bold))
            self.passes = QComboBox()
            self.passes.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.passes.currentIndexChanged.connect(lambda _=0: self._pass_changed())
            head.addWidget(self.title)
            head.addStretch(1)
            head.addWidget(self.passes)
            root.addLayout(head)
            self.image = QLabel("")
            self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.image.setWordWrap(True)
            self.image.setMinimumHeight(64)
            root.addWidget(self.image, 1)
            row = QHBoxLayout()
            self.prev_b = QPushButton("\u25c0")
            self.next_b = QPushButton("\u25b6")
            self.files_b = QPushButton("Open in Files")
            for b, slot in ((self.prev_b, lambda: self.step(-1)), (self.next_b, lambda: self.step(1)),
                            (self.files_b, self._open_files)):
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.clicked.connect(slot)
            self.caption = QLabel("")
            self.caption.setWordWrap(True)
            row.addWidget(self.prev_b)
            row.addWidget(self.caption, 1)
            row.addWidget(self.next_b)
            row.addWidget(self.files_b)
            root.addLayout(row)

        def group(self):
            i = self.passes.currentIndex()
            return self.groups[i] if 0 <= i < len(self.groups) else None

        def reload(self, now=None, force=False):
            now = time.time() if now is None else now
            if not force and now - self._read_at < PICTURES_EVERY_S:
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
            if path is None:
                self._shown = None
                self.image.setPixmap(QPixmap())
                self.image.setText(empty if empty or not g else picture_caption(g, 0))
            elif path != self._shown or self.image.pixmap() is None or self.image.pixmap().isNull():
                pm = QPixmap(path)
                if pm.isNull():
                    self.image.setPixmap(QPixmap())
                    self.image.setText("That picture could not be read.")
                else:
                    self.image.setPixmap(pm.scaled(max(self.image.width(), 160), max(self.image.height(), 120),
                                                   Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation))
                self._shown = path
            self.caption.setText(picture_caption(g, self.index) if g else "")
            recording = bool(g and g.get("recording"))
            self.title.setStyleSheet("color: %s;" % t["text"])
            self.caption.setStyleSheet("color: %s;" % (style.good_colour(theme()) if recording else t["muted"]))
            self.image.setStyleSheet("background: %s; color: %s; border: 1px solid %s;"
                                     % (t["field"] if theme() == "dark" else t["card"], t["muted"], t["border"]))

    class SatPass(QWidget):
        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._cache = satpass.TleCache()
            self._passes = []
            self._compute_key = None
            self._last_compute = 0.0
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self._build()

        def _build(self):
            root = QVBoxLayout(self)
            root.setContentsMargins(14, 14, 14, 14)
            root.setSpacing(10)

            head = QHBoxLayout()
            self.title = QLabel("Satellite passes")
            self.title.setFont(QFont(self.font().family(), 15, QFont.Weight.Bold))
            self.age = QLabel("")
            head.addWidget(self.title)
            head.addStretch(1)
            head.addWidget(self.age)
            root.addLayout(head)

            # Everything under the header scrolls, so on a short screen (480 px) the list, the pictures browser
            # and its keys keep their minimum sizes instead of being squashed over each other.
            self.scroll = QScrollArea()
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            body = QWidget()
            body.setObjectName("satBody")
            self.scroll.setObjectName("satScroll")
            self.scroll.setStyleSheet("QScrollArea#satScroll, QWidget#satBody { background: transparent; }")
            self.scroll.viewport().setAutoFillBackground(False)
            lay = QVBoxLayout(body)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(10)
            self.scroll.setWidget(body)
            root.addWidget(self.scroll, 1)

            self.list = PassList(self._on_pick)
            lay.addWidget(self.list, 1)

            self.pictures = Pictures()
            lay.addWidget(self.pictures, 1)

            keys = QHBoxLayout()
            self.tune_b = QPushButton("Tune to pass")
            self.tune_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.tune_b.clicked.connect(self._tune)
            keys.addWidget(self.tune_b)
            keys.addStretch(1)
            lay.addLayout(keys)

            self.status = QLabel("")
            self.status.setWordWrap(True)
            lay.addWidget(self.status)

        # ---- working out the passes
        def _recompute(self, now):
            fix = gps_fix()
            try:
                self._cache.refresh()
            except Exception:
                pass                                    # a failed fetch keeps the last file; sats() copes
            sats = self._cache.sats()
            if fix is None or not sats:
                self._passes = []
                self._compute_key = None
                self._last_compute = now
                return
            lat, lon = fix["lat"], fix["lon"]
            alt_m = fix.get("alt") or 0.0
            found = []
            for name, l1, l2 in sats:
                try:
                    sat = satpass.Satellite(name, l1, l2)
                    found.extend(satpass.passes(sat, lat, lon, start=now, hours=PASS_HOURS,
                                                min_el=PASS_MIN_EL, alt_m=alt_m))
                except satpass.SatError:
                    continue                            # deep space or decayed: skip, keep the rest
                except Exception:
                    continue
            self._passes = found
            self._compute_key = (round(lat, 2), round(lon, 2), int(now // 86400))
            self._last_compute = now

        def _maybe_recompute(self, now):
            fix = gps_fix()
            key = None if fix is None else (round(fix["lat"], 2), round(fix["lon"], 2), int(now // 86400))
            due = (now - self._last_compute) >= RECOMPUTE_S
            if key != self._compute_key or due:
                self._recompute(now)

        def tick(self):
            now = time.time()
            self._maybe_recompute(now)
            fix = gps_fix()
            live = upcoming(self._passes, now)
            rows = [pass_row(p, now) for p in live]
            empty = empty_state_text(fix is not None, bool(self._cache.sats()), bool(live))
            self.list.set_rows(rows, empty)
            self.age.setText(self._cache.words())
            self.tune_b.setEnabled(bool(rows))
            t = tok()
            self.title.setStyleSheet("color: %s;" % t["text"])
            self.age.setStyleSheet("color: %s;" % t["muted"])
            self.status.setStyleSheet("color: %s;" % t["muted"])
            self.pictures.reload(now)

        def _on_pick(self):
            row = self.list.selected_row()
            if row is None:
                return
            mhz = downlink_mhz(row)
            if mhz is None:
                self.status.setText("%s has no listed receivable downlink." % row["name"])
            else:
                self.status.setText("%s downlink %.3f MHz; press Tune to pass to hand it to the SDR."
                                    % (row["name"], mhz))

        def _tune(self):
            row = self.list.selected_row()
            if row is None:
                self.status.setText("Pick a pass first.")
                return
            eng = sdr()
            mhz = downlink_mhz(row)
            did, msg = tune_message(row, mhz, eng is not None, bool(getattr(eng, "active", False)))
            if did:
                eng.request_tune(mhz, recenter=True)
            self.status.setText(msg)

        def keyPressEvent(self, e):
            k = e.key()
            if k == Qt.Key.Key_Up and self.list.selected > 0:
                self.list.selected -= 1
                self.list.update()
                self._on_pick()
            elif k == Qt.Key.Key_Down and self.list.selected < len(self.list.rows) - 1:
                self.list.selected += 1
                self.list.update()
                self._on_pick()
            elif k in (Qt.Key.Key_Left, Qt.Key.Key_Right):
                self.pictures.step(1 if k == Qt.Key.Key_Right else -1)
            elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                self._tune()
            else:
                super().keyPressEvent(e)

        # ---- tab lifecycle
        def activate(self):
            if self.timer.isActive():                   # already open: do not force another synchronous recompute
                return
            self._last_compute = 0.0                    # force a fresh compute on opening
            self.pictures._read_at = 0.0                # and a fresh read of the pictures folder
            self.timer.start(TICK_MS)
            self.tick()

        def deactivate(self):
            self.timer.stop()                           # idempotent: QTimer.stop() on a stopped timer is fine

    panel = SatPass()
    return panel, panel.activate, panel.deactivate


# =================================================================================================
# WIRING (for the shared-file register pass, not done here so no existing file is edited)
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
