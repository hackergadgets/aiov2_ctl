"""The Decoders area (#455, #456, #458, #459, #460, #464, #466, #468, #502): one tab that gathers every
receive-only decoder this kit can run, over the already-built ops_agent backends, and says honestly which
are ready and which need a tool installed first.

Each runnable card starts and stops its backend and shows live results (#502). This front end is thin. The heavy lifting - tuning the dongle, running rtl_433, dumphfdl,
welle-cli, OP25 and the rest, and turning their output into readings - lives in ops_agent (sensors433,
ais, aprs, aircraft, satlib, decoders, hfdl, navtex, dab, epirb, police, dmrgate, tetra). Here we only
list each decoder, name the external tool it needs, and show a live "ready" or "not installed" state from
whether that tool is on the PATH. When a decoder is started for real it reuses the one shared SDR dongle
through the app's existing resource arbitration (resources.py), exactly as the SDR and Radio tabs do.

Every colour and font is read live from ops_gui.style.TOKENS for the current theme, which already carries
the Spectral palette when the Spectral skin is on, so the cards look right in both skins and repaint when
the look is switched. British English throughout; receive only, nothing here transmits.
"""
import shutil
from collections import namedtuple

TAB = "Decoders"

# key:    unique id.
# title:  what it is called on the card.
# purpose: one plain line about what it hears.
# tools:  external binaries it needs; the decoder is "ready" only when every one is on the PATH. An empty
#         tuple means the readiness is decided by `check` instead (a backend that finds its own helper).
# check:  optional name of an ops_agent predicate ("module.function") that returns a truthy path/flag when
#         the decoder's own tool is present; used where the tool is not a plain PATH binary.
# note:   an honesty line shown under the card, or None.
Spec = namedtuple("Spec", "key title purpose tools check note")

DECODERS = (
    Spec("sensors", "433 and 868 MHz sensors",
         "Weather stations, tyre-pressure sensors, doorbells and energy meters.",
         ("rtl_433",), None, None),
    Spec("ais", "AIS ships",
         "Ships and navigation buoys on the marine AIS channels.",
         ("AIS-catcher",), None, None),
    Spec("aprs", "APRS",
         "Amateur-radio position reports, decoded through Direwolf.",
         ("rtl_fm", "direwolf"), None, None),
    Spec("adsb", "ADS-B aircraft",
         "Aircraft positions from Mode S and ADS-B.",
         ("readsb",), None, "Shown on the Map tab, drawn over the offline cached tiles."),
    Spec("wxsat", "Weather satellites",
         "Meteor-M LRPT weather-satellite passes.",
         ("satdump",), None,
         "NOAA APT is no longer sent; Meteor-M LRPT is what works. Pass prediction needs python3-ephem."),
    Spec("acars", "ACARS",
         "Aircraft ACARS messages on the VHF band.",
         ("acarsdec",), None, None),
    Spec("vdl2", "VDL Mode 2",
         "VHF Data Link mode 2 aircraft messages.",
         ("dumpvdl2",), None, None),
    Spec("sonde", "Radiosondes",
         "Weather-balloon radiosondes between 400 and 406 MHz.",
         ("rtl_fm",), None, None),
    Spec("pager", "Pagers",
         "POCSAG and FLEX pager messages.",
         ("rtl_fm", "multimon-ng"), None,
         "Pagers can carry personal data, so message text is not kept by default."),
    Spec("hfdl", "HFDL",
         "HF Data Link aircraft messages on the shortwave bands.",
         ("dumphfdl",), None, None),
    Spec("navtex", "NAVTEX",
         "Maritime safety broadcasts on 490 and 518 kHz.",
         ("rtl_fm",), None, None),
    Spec("dab", "DAB radio",
         "DAB and DAB+ ensembles and their service lists.",
         ("welle-cli",), None, None),
    Spec("epirb", "EPIRB beacons",
         "406 MHz distress-beacon bursts, decoded to a beacon identity.",
         ("rtl_fm",), None, None),
    Spec("same", "SAME weather alerts",
         "NOAA Weather Radio alert headers on the 162 MHz weather channels.",
         ("rtl_fm",), None, "A United States service: in the UK there is nothing to hear, receive only."),
    Spec("tetra", "TETRA",
         "TETRA network and control metadata from a downlink carrier.",
         (), "tetra.default_decoder",
         "Voice is out of scope: this reads the network side only, receive only."),
    Spec("p25dmr", "P25 and DMR",
         "P25 and DMR voice calls, each shown as clear or encrypted.",
         (), "_p25dmr_tool",
         "Encrypted calls are skipped and labelled, never decoded. This kit cannot break, key or "
         "descramble anything."),
)


def _p25dmr_tool(which=shutil.which):
    """OP25's trunking receiver is not a single packaged binary, so accept any of the names it ships under."""
    for name in ("op25", "rx.py", "multi_rx.py"):
        found = which(name)
        if found:
            return found
    return None


def _tetra_tool(which=shutil.which):
    try:
        from ops_agent import tetra
    except Exception:
        return None
    return tetra.default_decoder()


_CHECKS = {"tetra.default_decoder": _tetra_tool, "_p25dmr_tool": _p25dmr_tool}


def decoder_status(spec, which=shutil.which):
    """(ready, missing) for one decoder. `ready` is True when every tool it needs is present; `missing`
    is the list of tool names that are not, for the card to name. Pure: `which` is injected for tests."""
    if spec.check:
        found = _CHECKS[spec.check](which)
        return (bool(found), [] if found else [spec.check.split(".")[-1].replace("_", " ").strip()])
    missing = [name for name in spec.tools if not which(name)]
    return (not missing, missing)


def status_text(ready, missing):
    """The short state words shown on a card, from decoder_status()."""
    if ready:
        return "Ready"
    if len(missing) == 1:
        return f"Not installed: {missing[0]}"
    return "Not installed: " + ", ".join(missing)


# --- running a decoder (#502) -----------------------------------------------------------------------------
# Each adapter wraps one ops_agent backend behind the same small shape the card drives:
#   start(arg=None) -> (ok, message)   stop()   running() -> bool   lines() -> [str]   positions() -> [...]
# Every radio adapter takes the one shared SDR dongle lock through its backend (sensors433's lock file) and
# fails closed: a busy dongle, a missing tool or any error refuses to start and says why. Nothing transmits.
# positions() yields (key, label, lat, lon) for decoders that hear positions (AIS, APRS, ADS-B, HFDL), so the
# integrator can feed them to the Map and Everything tabs.

RECORDING = frozenset(("tetra", "epirb"))       # read and classify a saved IQ recording, picked by the user
MAX_LINES = 200
RUNNABLE = ("sensors", "ais", "aprs", "adsb", "dab", "navtex", "hfdl", "same", "tetra", "epirb")


class _Adapter:
    """The common shape. `busy` is set while a background job (a scan, a recording read) is going."""

    def __init__(self):
        import collections
        import threading
        self._lines = collections.deque(maxlen=MAX_LINES)
        self._lock = threading.Lock()
        self.busy = False
        self.status = "Stopped"

    def add(self, text):
        text = (text or "").strip()
        if text:
            with self._lock:
                self._lines.append(text)

    def lines(self):
        with self._lock:
            return list(self._lines)

    def positions(self):
        return []

    def running(self):
        return self.busy

    def stop(self):
        self.busy = False
        self.status = "Stopped"

    def _background(self, job):
        """Run job() on a daemon thread; its (ok, message) becomes the status."""
        import threading
        self.busy = True

        def go():
            try:
                ok, msg = job()
            except Exception as exc:            # fail closed and say so, never crash the window
                ok, msg = False, "Stopped: %s" % str(exc)[:120]
            self.status = msg
            self.busy = False
        threading.Thread(target=go, daemon=True).start()
        return True, "Working"


class RunnerAdapter(_Adapter):
    """A backend runner with start()/stop()/running()/status, whose results come back through on_line."""

    def __init__(self, runner, start_args=(), fmt=None):
        super().__init__()
        self.runner, self.start_args, self.fmt = runner, start_args, fmt

    def on_line(self, line):
        out = self.fmt(line) if self.fmt else line
        if out:
            self.add(out)

    def start(self, arg=None):
        try:
            ok, msg = self.runner.start(*self.start_args)
        except Exception as exc:
            ok, msg = False, "Could not start: %s" % str(exc)[:120]
        self.status = msg
        return ok, msg

    def stop(self):
        try:
            self.runner.stop()
        finally:
            self.status = "Stopped"

    def running(self):
        try:
            return bool(self.runner.running())
        except Exception:
            return False


def sensor_line(line):
    """One rtl_433 JSON line in plain words, or None."""
    from ops_agent import sensors433
    r = sensors433.parse_line(line)
    if not r:
        return None
    skip = {"time", "model", "id", "mic", "mod", "freq", "rssi", "snr", "noise"}
    bits = ", ".join("%s %s" % (k.replace("_", " "), v) for k, v in r.items() if k not in skip)[:140]
    return "%s %s: %s" % (r.get("model", "?"), r.get("id", ""), bits or "heard")


def _nmea(line):
    line = (line or "").strip()
    return line if line.startswith(("!AIVDM", "!AIVDO")) else None


def make_sensors(popen=None, run=None):
    from ops_agent import ais, sdr, sensors433

    class R(ais.SdrRunner):
        program = "rtl_433"
        install_hint = "apt install rtl-433"

        def commands(self):
            return [sensors433.rtl433_command(ppm=sdr.load_ppm())]

        def listening_text(self):
            return "Listening on 433.92 MHz"
    a = RunnerAdapter(None, fmt=sensor_line)
    a.runner = R(a.on_line, **_kw(popen, run))
    return a


def make_ais(popen=None, run=None, feed=None):
    """AIS-catcher's NMEA lines. A shared AisFeed (ais.py) may be passed to also put the ships on the map."""
    from ops_agent import ais
    a = RunnerAdapter(None, fmt=_nmea)

    class Feed:
        def add_line(self, line):
            a.on_line(line)
            if feed is not None:
                feed.add_line(line)
    a.runner = ais.AisRunner(Feed(), **_kw(popen, run))
    return a


def make_aprs(work_dir, popen=None, run=None):
    from ops_agent import aprs
    a = RunnerAdapter(None)
    runner = aprs.AprsRunner(work_dir, **_kw(popen, run))
    inner = runner.on_line

    def tap(line):
        inner(line)
        m = aprs.TNC2.match((line or "").strip())
        if m:
            a.add(m.group(1))
    runner.on_line = tap
    a.runner = runner
    return a


def _kw(popen, run):
    kw = {}
    if popen is not None:
        kw["popen"] = popen
    if run is not None:
        kw["run"] = run
    return kw


class AdsbAdapter(_Adapter):
    """readsb owns its own dongle as a service, so this reads its aircraft.json. Fails closed when the file is
    absent (readsb not running) rather than claiming anything is heard."""

    def __init__(self, path=None, read=None):
        super().__init__()
        from ops_agent import aircraft
        self.path = path or aircraft.AIRCRAFT_FILE
        self.read = read or (lambda p: open(p).read())
        self.on = False
        self._aircraft = []

    def start(self, arg=None):
        self.on = True
        return self.poll()

    def poll(self):
        from ops_agent import aircraft
        if not self.on:
            return False, "Stopped"
        try:
            got = aircraft.parse(self.read(self.path))
        except OSError:
            got = None
        if got is None:
            self.on = False
            self.status = "readsb is not running (no %s)" % self.path
            return False, self.status
        self._aircraft = got
        with self._lock:
            self._lines.clear()
            for a in got[:MAX_LINES]:
                self._lines.append("%s %s alt %s" % (a.get("hex"), (a.get("flight") or "").strip(),
                                                      a.get("alt_baro", "?")))
        self.status = "%d aircraft" % len(got)
        return True, self.status

    def running(self):
        return self.on

    def stop(self):
        self.on = False
        self.status = "Stopped"

    def positions(self):
        return [(a["hex"], (a.get("flight") or a["hex"]).strip(), a["lat"], a["lon"]) for a in self._aircraft
                if isinstance(a.get("lat"), (int, float)) and isinstance(a.get("lon"), (int, float))]


class NavtexAdapter(_Adapter):
    def __init__(self, runner=None):
        super().__init__()
        from ops_agent import navtex
        self.log = navtex.NavtexLog()
        self.runner = runner or navtex.NavtexRunner(self.log)

    def start(self, arg=None):
        ok, self.status = self.runner.start(518.0)
        return ok, self.status

    def stop(self):
        self.runner.stop()
        self.status = "Stopped"

    def running(self):
        return self.runner.running()

    def lines(self):
        return ["%s %s: %s" % (m.ident, m.subject_name, " ".join(m.text.split())[:160])
                for m in list(self.log.messages)[-MAX_LINES:]]


class HfdlAdapter(_Adapter):
    def __init__(self, runner=None):
        super().__init__()
        from ops_agent import hfdl
        self.tracker = hfdl.HfdlTracker()
        self.runner = runner or hfdl.HfdlRunner(self.tracker)
        self.freqs = hfdl.PRESETS[0][1]

    def start(self, arg=None):
        ok, self.status = self.runner.start(self.freqs)
        return ok, self.status

    def stop(self):
        self.runner.stop()
        self.status = "Stopped"

    def running(self):
        return self.runner.running()

    def lines(self):
        return ["%s %s via %s" % (r["flight"] or r["reg"] or r["icao"] or r["key"],
                                  "at %.2f, %.2f" % (r["lat"], r["lon"]) if r["lat"] is not None else "",
                                  r["gs"] or "?") for r in self.tracker.flight_rows()[:MAX_LINES]]

    def positions(self):
        return self.tracker.positions()


class DabAdapter(_Adapter):
    def __init__(self, runner=None):
        super().__init__()
        from ops_agent import dab
        self.runner = runner or dab.DabRunner()

    def start(self, arg=None):
        return self._background(lambda: self.runner.scan())

    def stop(self):
        try:
            self.runner.cancel_scan()
            self.runner.stop()
        finally:
            super().stop()

    def lines(self):
        return ["%s (%s, %s)" % (r["label"], r["channel"], r["ensemble"] or "?") for r in self.runner.stations.rows()]


class SameAdapter(_Adapter):
    def __init__(self, runner=None):
        super().__init__()
        from ops_agent import same
        self.runner = runner or same.SameRunner()

    def start(self, arg=None):
        ok, self.status = self.runner.start()
        return ok, self.status

    def stop(self):
        self.runner.stop()
        self.status = "Stopped"

    def running(self):
        return self.runner.running()

    def lines(self):
        return ["%s from %s: %s" % (a["event_name"], a["org_name"], ", ".join(a["states"]))
                for a in list(self.runner.decoder.alerts)[-MAX_LINES:]]


class RecordingAdapter(_Adapter):
    """TETRA and EPIRB read a saved IQ recording (from the SDR tab's recorder): receive and classify only."""

    def __init__(self, key, read=None):
        super().__init__()
        self.key, self.read = key, read

    def _default(self, path):
        if self.key == "tetra":
            from ops_agent import tetra
            return [tetra.read_recording(path)["summary"]]
        from ops_agent import epirb
        return [epirb.beacons_in(path)["summary"]]

    def start(self, arg=None):
        if not arg:
            self.status = "Pick a recording first"
            return False, self.status
        read = self.read or self._default

        def job():
            for line in read(arg):
                self.add(line)
            return True, "Read %s" % str(arg).rsplit("/", 1)[-1]
        return self._background(job)


class SubghzAdapter(_Adapter):
    def __init__(self, survey=None):
        super().__init__()
        from ops_agent import subghz_survey
        self.survey = survey or subghz_survey.run_survey_locked

    def start(self, arg=None):
        from ops_agent import subghz_survey

        def job():
            ok, msg, recs = self.survey()
            for r in recs:
                self.add(subghz_survey.summary(r))
            return ok, msg
        return self._background(job)


class RemotesAdapter(_Adapter):
    """Reads the captures the sub-GHz survey saved; no radio of its own."""

    def __init__(self, listing=None, read=None):
        super().__init__()
        self.listing, self.read = listing, read

    def start(self, arg=None):
        from ops_agent import remotes_rx, subghz_survey
        rows = (self.listing or subghz_survey.list_captures)()
        got = remotes_rx.readings_from_captures(rows, read=self.read or subghz_survey.read_capture)
        for name, words in got:
            self.add("%s: %s" % (name, words))
        self.status = "%d of %d saved capture%s read" % (len(got), len(rows), "" if len(rows) == 1 else "s")
        return True, self.status


EXTRAS = (
    Spec("subghz", "Sub-GHz survey",
         "Listens on 433.92 MHz for 20 seconds and classifies every remote it hears.",
         ("rtl_433",), None, "Receive and classify only. Nothing here replays or transmits."),
    Spec("remotes", "Garage and gate remotes",
         "Reads the saved survey captures and names rolling-code (KeeLoq) remotes.",
         (), "_always", "Rolling codes cannot be replayed or opened, and this does not try."),
)
_CHECKS["_always"] = lambda which=None: True


def make_adapter(key, work_dir=None):
    """A fresh adapter for one card, or None if the key has no runner."""
    import os
    import tempfile
    if key == "sensors":
        return make_sensors()
    if key == "ais":
        return make_ais()
    if key == "aprs":
        return make_aprs(work_dir or os.path.join(tempfile.gettempdir(), "ops-aprs"))
    return {"adsb": AdsbAdapter, "navtex": NavtexAdapter, "hfdl": HfdlAdapter, "dab": DabAdapter,
            "same": SameAdapter, "subghz": SubghzAdapter, "remotes": RemotesAdapter,
            "tetra": lambda: RecordingAdapter("tetra"),
            "epirb": lambda: RecordingAdapter("epirb")}.get(key, lambda: None)()


def start_decoder(adapter, spec, arg=None, which=shutil.which):
    """Start one decoder, failing closed when its tool is missing. Returns (ok, message)."""
    ready, missing = decoder_status(spec, which)
    if not ready:
        return False, status_text(ready, missing)
    if adapter is None:
        return False, "No runner for this decoder"
    return adapter.start(arg)


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    A scrolling column of decoder cards; each runnable card has a Start/Stop button and a live results box.
    activate() re-reads which tools are present and resumes the results timer; deactivate() stops the timer
    and every running decoder, so the dongle is released when the tab is left. Qt is imported here so the
    pure helpers above load on a dev box with no screen.
    """
    from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QPainter, QPolygonF
    from PyQt6.QtWidgets import (QFileDialog, QHBoxLayout, QPlainTextEdit, QPushButton, QScrollArea,
                                 QVBoxLayout, QWidget)

    from . import style
    from .sdr_panel import chamfer_points

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    class Card(QWidget):
        def __init__(self, spec, runnable):
            super().__init__()
            self.spec = spec
            self.ready = False
            self.missing = []
            self.adapter = None
            self.message = ""
            lay = QVBoxLayout(self)
            lay.setContentsMargins(14, 80 if spec.note else 62, 14, 10)
            self.btn = self.box = None
            if runnable:
                row = QHBoxLayout()
                self.btn = QPushButton("Start")
                self.btn.clicked.connect(self.toggle)
                row.addWidget(self.btn)
                row.addStretch(1)
                lay.addLayout(row)
                self.box = QPlainTextEdit()
                self.box.setReadOnly(True)
                self.box.setMaximumHeight(120)
                self.box.hide()
                lay.addWidget(self.box)
            self.setMinimumHeight(96 + (40 if runnable else 0))

        def refresh(self):
            self.ready, self.missing = decoder_status(self.spec)
            if self.btn is not None:
                self.btn.setEnabled(self.ready or self.running())
            self.update()

        def running(self):
            return bool(self.adapter is not None and self.adapter.running())

        def toggle(self):
            if self.running():
                self.adapter.stop()
                self.message = "Stopped"
            else:
                arg = None
                if self.spec.key in RECORDING:
                    arg, _ = QFileDialog.getOpenFileName(self, "Pick an IQ recording")
                    if not arg:
                        return
                if self.adapter is None:
                    try:
                        self.adapter = make_adapter(self.spec.key, getattr(win, "work_dir", None))
                    except Exception as exc:
                        self.adapter, self.message = None, "Unavailable: %s" % str(exc)[:100]
                        self.update()
                        return
                _, self.message = start_decoder(self.adapter, self.spec, arg)
                if self.box is not None:
                    self.box.show()
            self.tick()

        def tick(self):
            a = self.adapter
            if a is None:
                return
            if isinstance(a, AdsbAdapter) and a.running():
                a.poll()
            if a.status and a.status != "Working":
                self.message = a.status
            text = "\n".join(a.lines()[-MAX_LINES:])
            if self.box is not None and self.box.toPlainText() != text:
                self.box.setPlainText(text)
                self.box.verticalScrollBar().setValue(self.box.verticalScrollBar().maximum())
            if self.btn is not None:
                self.btn.setText("Stop" if self.running() else "Start")
            self.update()

        def stop(self):
            if self.running():
                self.adapter.stop()
            self.tick()

        def recolour(self):
            t = tok()
            if self.btn is not None:
                self.btn.setStyleSheet("QPushButton{background:%s;color:%s;border:1px solid %s;padding:4px 14px;}"
                                       "QPushButton:disabled{color:%s;}" % (t["btn"], t["text"], t["border"],
                                                                            t["muted"]))
                self.box.setStyleSheet("QPlainTextEdit{background:%s;color:%s;border:1px solid %s;}"
                                       % (t["field"], t["text"], t["border"]))
            self.update()

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(t["border"]))
            p.setBrush(QColor(t["card"]))
            frame = chamfer_points(1, 1, self.width() - 2, self.height() - 2)   # the app's cut-corner card, not a radius
            p.drawPolygon(QPolygonF([QPointF(px, py) for px, py in frame]))
            fam = self.font().family()
            x, right = 14, self.width() - 14
            p.setFont(QFont(fam, 13, QFont.Weight.Bold))
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(x, 10, right - x - 150, 22), Qt.AlignmentFlag.AlignVCenter, self.spec.title)
            if self.running():
                chip, colour = "Running", style.good_colour(theme())
            else:
                chip = status_text(self.ready, self.missing)
                colour = style.good_colour(theme()) if self.ready else t["accent2"]
            p.setFont(QFont(fam, 10, QFont.Weight.Bold))
            p.setPen(QColor(colour))
            p.drawText(QRectF(right - 150, 10, 150, 22),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, chip)
            p.setFont(QFont(fam, 10))
            p.setPen(QColor(style.MUTED[theme()]))
            p.drawText(QRectF(x, 36, right - x, 20), Qt.AlignmentFlag.AlignVCenter, self.spec.purpose)
            if self.spec.note:
                p.drawText(QRectF(x, 56, right - x, 20), Qt.AlignmentFlag.AlignVCenter, self.spec.note)
            if self.message and self.btn is not None:
                bx = self.btn.geometry()
                p.drawText(QRectF(bx.right() + 12, bx.top(), right - bx.right() - 12, bx.height()),
                           Qt.AlignmentFlag.AlignVCenter, self.message[:120])
            p.end()

    body = QWidget()
    col = QVBoxLayout(body)
    col.setContentsMargins(12, 12, 12, 12)
    col.setSpacing(10)

    class Intro(QWidget):
        def __init__(self, text):
            super().__init__()
            self.text = text
            self.setMinimumHeight(40)

        def paintEvent(self, _):
            p = QPainter(self)
            p.setFont(QFont(self.font().family(), 10))
            p.setPen(QColor(style.MUTED[theme()]))
            p.drawText(QRectF(2, 0, self.width() - 4, self.height()),
                       int(Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), self.text)
            p.end()

    intro = Intro("Receive only. Each decoder reuses the one SDR dongle when it runs, so only one listens at a "
                  "time. A decoder shown as not installed needs its tool adding first.")
    col.addWidget(intro)
    cards = [Card(spec, spec.key in RUNNABLE) for spec in DECODERS]
    for card in cards:
        col.addWidget(card)
    intro2 = Intro("Sub-GHz and remotes: receive and classify only.")
    col.addWidget(intro2)
    for spec in EXTRAS:
        card = Card(spec, True)
        cards.append(card)
        col.addWidget(card)
    col.addStretch(1)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidget(body)

    timer = QTimer(scroll)
    timer.setInterval(1000)
    timer.timeout.connect(lambda: [c.tick() for c in cards])

    def refresh():
        for card in cards:
            card.refresh()

    def recolour():
        intro.update()
        intro2.update()
        for card in cards:
            card.recolour()

    def activate():
        refresh()
        recolour()
        timer.start()

    def deactivate():
        timer.stop()
        for card in cards:
            card.stop()                          # leaving the tab frees the dongle

    def positions():
        """{decoder key: [(key, label, lat, lon)]} for the Map and Everything tabs to draw."""
        return {c.spec.key: c.adapter.positions() for c in cards if c.adapter is not None and c.running()}

    scroll.recolour = recolour
    scroll.positions = positions
    scroll.cards = cards
    refresh()
    recolour()
    return scroll, activate, deactivate
