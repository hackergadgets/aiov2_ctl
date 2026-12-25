"""Transmit controls for the gated frame builders and the live HAM key.

Frame previews use txguard.send(dry_run=True). The momentary HAM key uses
txstream.Stream, with the backend checks and a session-only Allow sending gate.
Qt is imported by the widget builders so the pure helpers work without a screen.
"""
from collections import namedtuple

from ops_agent import txguard

TAB = "Transmit"

# key:      unique id.
# title:    what the mode is called on the screen.
# module:   which gated builder it drives, named for the operator.
# mhz:      the default frequency, as text.
# ham:      True when it is an amateur transmission (txguard then requires the callsign).
# band:     "ism_ham" for the shared band guard, "fm" for the RDS broadcast-band guard.
# target_label / target_default: the single recipient this mode names.
# msg_label / msg_default: the payload, or "" when the mode carries none.
Mode = namedtuple("Mode", "key title module mhz ham band target_label target_default msg_label msg_default")

MODES = (
    Mode("aprs", "APRS status", "txmodes", "144.800", True, "ism_ham",
         "Destination call", "APZAIO", "Status text", "testing, no radio fitted"),
    Mode("selcall", "Selective call (CCIR)", "signalling", "433.920", False, "ism_ham",
         "Unit digits", "12345", "", ""),
    Mode("dtmf", "DTMF", "signalling", "433.920", False, "ism_ham",
         "Keys", "1234", "", ""),
    Mode("pocsag", "POCSAG pager", "signalling", "433.920", False, "ism_ham",
         "RIC address", "1234567", "Message", "test page"),
    Mode("secplus", "Security+ remote", "remotes_tx", "433.920", False, "ism_ham",
         "Remote id", "123456", "Counter", "1"),
    Mode("keeloq", "KeeLoq remote", "remotes_tx", "433.920", False, "ism_ham",
         "Serial", "0x1A2B3C", "Hopping code", "0"),
    Mode("rds", "RDS station (FM bench)", "rdstx", "98.100", False, "fm",
         "PI code", "0xC201", "Station name", "SPECTRAL"),
)

MODE_BY_KEY = {m.key: m for m in MODES}

FM_LO, FM_HI = 88.0, 108.0        # the RDS broadcast-band guard, matching rdstx.check_fm_band

def transmit_devices():
    """Suggested hardware for the generic SoapySDR TX stream, independent of discovery."""
    return (
        ("LimeSDR Micro", "https://limemicro.com/sdr/limesdr-micro/",
         "M.2 PCIe radio intended by the HAM backend (30 MHz and up)."),
        ("LimeSDR Mini 2.0", "https://limemicro.com/sdr/limesdr-mini-2-0/",
         "Compact USB radio for portable VHF/UHF use with the SoapyLMS driver."),
        ("LimeSDR USB", "https://limemicro.com/sdr/limesdr-usb/",
         "USB radio for bench work with the SoapyLMS driver."),
    )


def setup_state_text(radio_present, callsign, allow_sending):
    """Describe the next setup step using the same callsign check as the HAM key."""
    if not radio_present:
        return "Connect a TX-capable SoapySDR radio. Preview is available without one."
    try:
        txstream.check_callsign(callsign)
    except txguard.Refused:
        return "Set your licensed station callsign in Settings > Transmit."
    if not allow_sending:
        return "Turn on Allow sending when ready for a licensed HAM transmission."
    return "Sending enabled. Check the band, mode and radio lock, then hold the key."


def compact_button(text, height=None):
    from .ace_controls import COMPACT_HEIGHT, DepthButton
    button = DepthButton(text)
    button.setProperty("aceCompact", True)
    button.setProperty("aceFixed", True)
    # Do not let the fixed-key sheet collapse the button to the font height.
    size = height or COMPACT_HEIGHT
    button.setFixedHeight(size)
    button.setStyleSheet(f"min-height: {size}px; padding: 0px 4px; border: none;")
    return button


def parse_mhz(text):
    """The frequency as a float, or None when it is not a number."""
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return None


def band_state(mode, mhz):
    """(ok, label) for the band rail of one mode, read without opening a radio.

    The FM modes use the RDS broadcast-band guard (88 to 108 MHz); every other mode uses txguard's shared guard,
    the ISM centres and the UK amateur allocations. The label names the band so the operator can see it."""
    if mhz is None:
        return (False, "not a frequency")
    if mode.band == "fm":
        from ops_agent import rdstx
        try:
            rdstx.check_fm_band(mhz)
        except rdstx.Refused:
            return (False, "outside %.1f to %.1f MHz" % (rdstx.CARRIER_LO, rdstx.CARRIER_HI))
        return (True, "FM broadcast")
    name = txguard.band_of(mhz)
    if name is None:
        return (False, "not a band this tool transmits on")
    if mode.ham and not txguard.is_ham(mhz):
        return (False, "%s is not an amateur band" % name)
    return (True, name)


def callsign_state(mhz, callsign):
    """(ok, label) for the callsign rail. A callsign is needed exactly when the ACTUAL frequency entered is a ham
    frequency (txguard.is_ham), not when the mode is nominally a ham mode: txguard decides from the real frequency
    and refuses a ham send without a callsign, so the rail must agree with it, whatever frequency is typed in."""
    if mhz is None or not txguard.is_ham(mhz):
        return (True, "not needed on this frequency")
    try:
        return (True, txguard.check_callsign(callsign))
    except txguard.Refused:
        return (False, "set a station callsign in Settings > Transmit")


def target_state(target):
    """(ok, label) for the single-target rail. txguard refuses a broadcast or wildcard, or an empty target."""
    try:
        return (True, txguard.check_target(target))
    except txguard.Refused as exc:
        return (False, str(exc))


def gating(mode, mhz_text, target_text, callsign):
    """The three rails as (label, ok, detail) rows, and whether Preview may enable. Pure: no Qt, no radio."""
    mhz = parse_mhz(mhz_text)
    call_ok, call_detail = callsign_state(mhz, callsign)
    band_ok, band_detail = band_state(mode, mhz)
    tgt_ok, tgt_detail = target_state(target_text)
    rows = [
        ("Callsign", call_ok, call_detail),
        ("Band", band_ok, band_detail),
        ("Target single", tgt_ok, tgt_detail),
    ]
    return {"rows": rows, "can_preview": call_ok and band_ok and tgt_ok}


def _as_int(text, what):
    """A field that must be a whole number, hex (0x...) or decimal, or Refused with a plain message."""
    s = str(text or "").strip()
    try:
        return int(s, 0) if s.lower().startswith(("0x", "-0x")) else int(s)
    except (TypeError, ValueError):
        raise txguard.Refused("%s must be a whole number" % what)


def preview(mode, mhz_text, target_text, msg_text, callsign):
    """Build the chosen frame and run it through txguard.send(dry_run=True). Returns the txguard result dict, or
    {"error": "..."} when a rail or a field refuses. This is the frame preview path, and it is gated:
    every branch hands its samples to the backend's own txguard.send call."""
    mhz = parse_mhz(mhz_text)
    if mhz is None:
        return {"error": "That is not a frequency."}
    call = str(callsign or "").strip().upper()
    target = str(target_text or "").strip()
    msg = str(msg_text or "")
    try:
        if mode.key == "aprs":
            from ops_agent import txmodes
            info = ">" + msg if msg else ">"
            samples = txmodes.aprs_iq(target, call, info, mhz=mhz)
            return txguard.send(samples, mhz, kind="aprs", detail="APRS %s" % info,
                                target=target, callsign=call, ham=True, dry_run=True)
        if mode.key == "selcall":
            from ops_agent import signalling
            return signalling.selcall_send("CCIR", target, mhz, callsign=call or None, dry_run=True)
        if mode.key == "dtmf":
            from ops_agent import signalling
            return signalling.dtmf_send(target, mhz, callsign=call or None, dry_run=True)
        if mode.key == "pocsag":
            from ops_agent import signalling
            return signalling.pocsag_send(_as_int(target, "the RIC address"), text=msg or None,
                                          mhz=mhz, callsign=call or None, dry_run=True)
        if mode.key == "secplus":
            from ops_agent import remotes_tx
            return remotes_tx.secplus_send(_as_int(target, "the remote id"), _as_int(msg or "0", "the counter"),
                                           mhz=mhz, target=target, dry_run=True)
        if mode.key == "keeloq":
            from ops_agent import remotes_tx
            return remotes_tx.keeloq_send(_as_int(target, "the serial"), 1, _as_int(msg or "0", "the hopping code"),
                                          mhz=mhz, target=target, dry_run=True)
        if mode.key == "rds":
            from ops_agent import rdstx
            return rdstx.send(_as_int(target, "the PI code"), msg[:8] or "SPECTRAL", msg or "SPECTRAL",
                              mhz=mhz, dry_run=True)
    except txguard.Refused as exc:
        return {"error": str(exc)}
    except Exception as exc:                      # a malformed field in a builder: shown, never raised at the UI
        return {"error": "%s" % exc}
    return {"error": "Unknown mode."}


def result_lines(result):
    """The preview result as plain lines for the screen. An error is shown as one line; a dry run as its facts."""
    if not isinstance(result, dict):
        return ["No result."]
    if result.get("error"):
        return ["Refused: " + result["error"]]
    out = ["Preview only: built and logged, nothing transmitted."]
    if result.get("mhz") is not None:
        out.append("Frequency: %.4f MHz" % result["mhz"])
    if result.get("secs") is not None:
        out.append("Length: %.3f s" % result["secs"])
    if result.get("target"):
        out.append("Target: %s" % result["target"])
    if result.get("callsign"):
        out.append("Callsign: %s" % result["callsign"])
    radios = result.get("radios")
    out.append("TX radios present: %s" % (", ".join(radios) if radios else "none"))
    return out


def audit_lines(n=12):
    """The last few audit-log emissions as plain lines, newest last, for the screen."""
    rows = txguard.audit_tail(n)
    if not rows:
        return ["No transmit intents logged yet."]
    out = []
    import time
    for r in rows:
        when = time.strftime("%H:%M:%S", time.localtime(r.get("t", 0)))
        out.append("%s  %s  %s" % (when, r.get("kind", "?"), r.get("detail", "")))
    return out


# ---------------------------------------------------------------------------
# The Ham transceiver face: VFO / MODE / BAND / STEP, a scope with the memory channels, and a hold-to-talk key.
#
# The key adds NO transmit path of its own. Every key-down goes through ops_agent.txstream.Stream.start, which
# re-runs every existing rail itself (amateur band and the Lime's 30 MHz floor, a mode that transmits, the
# callsign, the gain ceiling, the one-transmission-at-a-time claim on txguard, the radio being present) and
# carries the backend dead-man (txstream.DEADMAN without a heartbeat) and the time-out (txstream.MAX_PTT_CEIL).
# ham_gates() below reads those same rails up front so the key is disabled until every one passes, and press()
# reads them again at the moment of the press: the button state is never trusted on its own.
#
# On this side of the stream the key is held, never latched (Spectral's Ham.qml): it goes down on press and up on
# release, on a page leave, on focus loss, on the window closing, on any exception, and when the 3 Hz hold
# heartbeat goes quiet for HOLD_DEADMAN seconds (the GUI's own dead-man, in front of the stream's).
# ---------------------------------------------------------------------------

from ops_agent import txstream  # noqa: E402  (the existing streaming key and its rails)

HOLD_BEAT_MS = 333                  # the hold heartbeat while the key is down, ~3 Hz as Spectral sends it
HOLD_DEADMAN = 1.0                  # seconds with no hold heartbeat before the face unkeys (backend: 1.5 s)
HAM_MAX_PTT = txstream.DEFAULT_PTT  # the per-press cap, the stream's own (never above MAX_PTT_CEIL)

# (label, txstream mode or None when the mode does not transmit)
HAM_MODES = (("NFM", "fm"), ("USB", "usb"), ("LSB", "lsb"), ("CW", "cw"), ("AM", None), ("WFM", None))
HAM_MODE_MAP = dict(HAM_MODES)
HAM_STEPS_HZ = (5000, 6250, 10000, 12500, 25000, 100000, 1000000)
HAM_BANDS = (("10 m", 28.400, "USB"), ("6 m", 50.525, "NFM"), ("2 m", 145.500, "NFM"),
             ("70 cm", 433.500, "NFM"), ("23 cm", 1297.500, "NFM"))


def ham_step_label(hz):
    return "%g MHz" % (hz / 1e6) if hz >= 1000000 else "%g kHz" % (hz / 1000.0)


def ham_step(mhz, step_hz, direction):
    """The frequency one step up or down, worked in whole Hz so repeated steps never drift."""
    hz = int(round(float(mhz) * 1e6)) + int(direction) * int(step_hz)
    return max(0, hz) / 1e6


def ham_gates(mhz, mode_label, callsign, devices=None, busy=None):
    """Every rail the key must pass, as (label, ok, detail) rows, and can_key. Pure: no Qt, never opens a radio.

    Each rail is the existing backend check, not a copy of it: txstream.check_tx_band (txguard.check_band plus
    amateur-only and the 30 MHz floor), txstream.MODES, txstream.check_callsign, the txguard transmitter claim
    (txguard._busy, the lock Stream.start takes with txguard.claim), and a radio with a transmit channel
    (txguard.tx_devices_cached). `devices`/`busy` are callables, for tests; by default the real txguard ones.
    """
    rows = []
    try:
        f = float(mhz)
        txstream.check_tx_band(f)
        rows.append(("Band", True, txguard.band_of(f) or "amateur"))
    except (TypeError, ValueError, txguard.Refused) as exc:
        rows.append(("Band", False, str(exc) if isinstance(exc, txguard.Refused) else "not a frequency"))
    tx_mode = HAM_MODE_MAP.get(mode_label)
    if tx_mode in txstream.MODES:
        rows.append(("Mode", True, mode_label))
    else:
        rows.append(("Mode", False, "%s does not transmit" % mode_label))
    try:
        rows.append(("Callsign", True, txstream.check_callsign(callsign)))
    except txguard.Refused:
        rows.append(("Callsign", False, "set a station callsign in Settings > Transmit"))
    try:
        taken = bool((busy or (lambda: txguard._busy[0]))())
    except Exception:
        taken = True                               # fail closed
    rows.append(("Transmitter lock", not taken, "another transmission holds it" if taken else "free"))
    try:
        radios = list((devices or txguard.tx_devices_cached)() or [])
    except Exception:
        radios = []                                # fail closed
    rows.append(("TX radio", bool(radios),
                 ", ".join(str(r.get("label", "radio")) for r in radios) if radios else "no transmit radio fitted"))
    return {"rows": rows, "can_key": all(ok for _, ok, _ in rows)}


class HamKey:
    """The hold-to-talk key over one txstream.Stream. Holds no radio itself; it can only start, beat and stop the
    stream, and start is refused unless ham_gates passes at the moment of the press. Pure: tests drive it with a
    stand-in stream and clock; nothing here imports Qt or SoapySDR."""

    def __init__(self, stream=None, clock=None, devices=None, busy=None):
        import time
        self._stream = stream
        self.clock = clock or time.monotonic
        self.devices, self.busy = devices, busy
        self.down = False
        self.t0 = self.last_hold = 0.0
        self.why = ""

    @property
    def stream(self):
        if self._stream is None:                    # the real streaming key; it refuses with no radio fitted
            self._stream = txstream.Stream()
        return self._stream

    def press(self, mhz, mode_label, callsign):
        """Key down, or (False, reason). Every rail is re-read here, then Stream.start checks them all again."""
        if self.down:
            return (True, "already keyed")
        try:
            g = ham_gates(mhz, mode_label, callsign, self.devices, self.busy)
            if not g["can_key"]:
                bad = [n for n, ok, _ in g["rows"] if not ok]
                self.why = "refused: " + ", ".join(bad)
                return (False, self.why)
            self.stream.start(float(mhz), HAM_MODE_MAP[mode_label], max_ptt=HAM_MAX_PTT, callsign=callsign)
        except txguard.Refused as exc:
            self.release("refused")
            self.why = "refused: %s" % exc
            return (False, self.why)
        except Exception as exc:                    # any exception: make sure nothing is left keyed
            self.release("error")
            self.why = "error: %s" % exc
            return (False, self.why)
        self.down = True
        self.t0 = self.last_hold = self.clock()
        self.why = "on air"
        return (True, self.why)

    def hold(self):
        """The hold heartbeat: the key is still physically held. Feeds the stream's dead-man; if the stream has
        ended itself (its own dead-man or time-out), the face comes up too."""
        if not self.down:
            return False
        self.last_hold = self.clock()
        try:
            alive = bool(self.stream.beat())
        except Exception:
            alive = False
        if not alive:
            self.release("stream ended")
        return self.down

    def tick(self):
        """The face's dead-man and time cap: unkey if the hold heartbeat has gone quiet or the press is too long."""
        if not self.down:
            return False
        now = self.clock()
        if now - self.last_hold > HOLD_DEADMAN:
            self.release("lost the hold")
        elif now - self.t0 > HAM_MAX_PTT:
            self.release("time-out")
        return self.down

    def release(self, why="key up"):
        """Key up. Always safe to call, from anywhere, any number of times; never raises."""
        was = self.down
        self.down = False
        self.why = why
        if self._stream is not None:
            try:
                self._stream.stop(why)
            except Exception:
                pass
        return was


def build_ham_face(win, tok, theme):
    """The transceiver face as a QWidget with .key (the HamKey), .refresh(probe), .leave(why) and .recolour().
    Qt is imported here, so the pure helpers above load with no screen."""
    from PyQt6.QtCore import QEvent, QObject, QRectF, Qt, QTimer
    from PyQt6.QtGui import QColor, QFont, QPainter, QPen
    from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                                 QWidget)

    from . import sdr_panel, sdr_stations, style

    def callsign():
        return str((getattr(win, "settings", {}) or {}).get("tx_callsign") or "").strip().upper()

    class Scope(QWidget):
        """The shared receiver's spectrum, with the remembered stations marked on it and the VFO as a line."""
        def __init__(self):
            super().__init__()
            self.setMinimumHeight(70)
            self.snap, self.marks, self.vfo = None, [], None

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            w, h = self.width(), self.height()
            p.fillRect(0, 0, w, h, QColor(t["field"]))
            p.setPen(QColor(t["border"]))
            p.drawRect(0, 0, w - 1, h - 1)
            fam = self.font().family()
            p.setFont(QFont(fam, 9))
            if not self.snap:
                p.setPen(QColor(style.MUTED[theme()]))
                p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter,
                           "No receiver running: start the SDR to see the band here")
                p.end()
                return
            spec, center, rate = self.snap
            pts = sdr_panel.downsample(spec, max(2, w))
            lo, hi = min(pts), max(pts)
            span = (hi - lo) or 1.0
            p.setPen(QPen(QColor(t["accent2"]), 1))
            prev = None
            for i, v in enumerate(pts):
                pt = (i * w / max(1, len(pts) - 1), h - 4 - (v - lo) / span * (h - 24))
                if prev is not None:
                    p.drawLine(int(prev[0]), int(prev[1]), int(pt[0]), int(pt[1]))
                prev = pt
            for x, label, _ in self.marks:
                xp = int(x * w)
                p.setPen(QColor(style.good_colour(theme())))
                p.drawLine(xp, 14, xp, h)
                p.drawText(QRectF(xp + 2, 0, 120, 14), Qt.AlignmentFlag.AlignLeft, label[:16])
            if self.vfo is not None:
                x = sdr_panel.mhz_to_x(self.vfo, center, rate)
                if 0.0 <= x <= 1.0:
                    p.setPen(QPen(QColor(t["accent"]), 2))
                    p.drawLine(int(x * w), 0, int(x * w), h)
            p.end()

    class Rails(QWidget):
        def __init__(self):
            super().__init__()
            self.rows = []
            self.setMinimumHeight(22 * 5 + 4)

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            fam = self.font().family()
            y = 2
            for name, ok, detail in self.rows:
                p.setFont(QFont(fam, 10, QFont.Weight.Bold))
                p.setPen(QColor(style.good_colour(theme()) if ok else t["accent2"]))
                p.drawText(QRectF(2, y, 60, 20), Qt.AlignmentFlag.AlignVCenter, "OK" if ok else "needs")
                p.setPen(QColor(t["text"]))
                p.drawText(QRectF(64, y, 140, 20), Qt.AlignmentFlag.AlignVCenter, name)
                p.setFont(QFont(fam, 10))
                p.setPen(QColor(style.MUTED[theme()]))
                p.drawText(QRectF(208, y, max(10, self.width() - 210), 20), Qt.AlignmentFlag.AlignVCenter,
                           str(detail))
                y += 22
            p.end()

    from .panel_widgets import compact_card

    face, lay = compact_card()
    face.key = HamKey()
    title = QLabel("<b>HAM transceiver</b>")
    lay.addWidget(title)

    grid = QGridLayout()
    labels = [QLabel(s) for s in ("VFO", "MHz", "MODE", "BAND", "STEP", "MEM")]
    vfo_btn = compact_button("A")
    vfo_btn.setFixedWidth(64)
    freq_edit = QLineEdit("145.500")
    mode_box = QComboBox()
    for lab, _ in HAM_MODES:
        mode_box.addItem(lab, lab)
    band_box = QComboBox()
    for name, mhz, mode in HAM_BANDS:
        band_box.addItem(name, (mhz, mode))
    band_box.setCurrentIndex(2)
    step_box = QComboBox()
    for hz in HAM_STEPS_HZ:
        step_box.addItem(ham_step_label(hz), hz)
    step_box.setCurrentIndex(3)
    down_btn, up_btn = compact_button("-"), compact_button("+")
    down_btn.setAccessibleName("Tune down")
    up_btn.setAccessibleName("Tune up")
    mem_box = QComboBox()
    widgets = (vfo_btn, freq_edit, mode_box, band_box, step_box, mem_box)
    tuning = QHBoxLayout()
    tuning.setSpacing(0)
    tuning.addWidget(down_btn)
    tuning.addWidget(up_btn)
    down_btn.setFixedWidth(44)
    up_btn.setFixedWidth(44)
    for i, (lab, wdg) in enumerate(zip(labels, widgets)):
        grid.addWidget(lab, 0, i)
        grid.addWidget(wdg, 1, i)
    grid.addWidget(QLabel("TUNE"), 0, len(widgets))
    grid.addLayout(tuning, 1, len(widgets))
    grid.setColumnStretch(1, 1)
    grid.setColumnStretch(5, 1)
    lay.addLayout(grid)

    scope = Scope()
    lay.addWidget(scope)
    rails = Rails()
    lay.addWidget(rails)
    allow = QCheckBox("Allow sending")
    status = QLabel("Key up")
    ptt = compact_button("Hold to talk", 48)
    key_row = QHBoxLayout()
    key_row.addWidget(allow)
    ptt.setMinimumWidth(270)
    key_row.addWidget(ptt)
    key_row.addWidget(status, 1)
    lay.addLayout(key_row)
    setup = QLabel()
    setup.setWordWrap(True)
    lay.addWidget(setup)
    safety = QLabel("Release to stop. Lost focus or heartbeat unkeys. Maximum hold: 180 seconds. "
                    "Voice modes currently have no microphone input.")
    safety.setWordWrap(True)
    lay.addWidget(safety)

    st = {"vfo": "A", "vfos": {"A": "145.500", "B": "433.500"}, "probe": False, "loading": False}
    beat = QTimer(face)
    beat.setInterval(HOLD_BEAT_MS)
    scope_timer = QTimer(face)
    scope_timer.setInterval(500)

    def leave(why="left the page"):
        beat.stop()
        try:
            face.key.release(why)
        except Exception:
            pass
        ptt.setText("Hold to talk")
        status.setText("Key up (%s)" % why)
        refresh()

    def refresh(probe=None):
        if probe is not None:
            st["probe"] = bool(probe)
        if st["loading"] or face.key.down:              # every control change unkeys first (see set_freq etc.)
            return
        devices = face.key.devices or (None if st["probe"] else (lambda: []))   # no probe at build: key disabled
        g = ham_gates(freq_edit.text(), mode_box.currentData(), callsign(), devices=devices,
                      busy=face.key.busy)
        rails.rows = g["rows"]
        rails.update()
        ptt.setEnabled(allow.isChecked() and bool(g["can_key"]))
        radio_ok = next(ok for name, ok, _ in g["rows"] if name == "TX radio")
        setup.setText(setup_state_text(radio_ok, callsign(), allow.isChecked()))

    def refresh_scope():
        try:
            snap = sdr_panel.scope_snapshot(sdr_panel.shared_engine(win))
            scope.snap = snap
            scope.marks = sdr_panel.memory_marks(stations(), snap[1], snap[2]) if snap else []
            try:
                scope.vfo = float(freq_edit.text())
            except ValueError:
                scope.vfo = None
            scope.update()
        except Exception:
            scope.snap = None

    def stations():
        panel = (getattr(win, "pages", None) or {}).get("SDR")
        found = getattr(panel, "stations", None)
        if isinstance(found, list) and all(isinstance(s, dict) and "name" in s for s in found):
            return found
        try:
            return sdr_stations.load()
        except Exception:
            return []

    def load_memories():
        mem_box.blockSignals(True)
        mem_box.clear()
        mem_box.addItem("Memory...", None)
        for s in sdr_stations.sort_stations(stations(), "freq"):
            mem_box.addItem(sdr_stations.station_label(s), s.get("mhz"))
        mem_box.blockSignals(False)

    def set_freq(mhz):
        if face.key.down:
            leave("retuned")                              # never retune under a keyed carrier
        freq_edit.setText("%.4f" % mhz)

    def on_band(_=0):
        data = band_box.currentData()
        if data:
            st["loading"] = True
            set_freq(data[0])
            idx = mode_box.findData(data[1])
            if idx >= 0:
                mode_box.setCurrentIndex(idx)
            st["loading"] = False
            refresh()

    def on_step(direction):
        try:
            set_freq(ham_step(freq_edit.text(), step_box.currentData(), direction))
        except (TypeError, ValueError):
            pass

    def on_vfo():
        st["vfos"][st["vfo"]] = freq_edit.text()
        st["vfo"] = "B" if st["vfo"] == "A" else "A"
        vfo_btn.setText(st["vfo"])
        set_freq(float(st["vfos"][st["vfo"]] or 0))

    def on_mem(_=0):
        mhz = mem_box.currentData()
        if mhz is not None:
            set_freq(float(mhz))

    def press():
        if not allow.isChecked():
            leave("sending is off")
            return
        try:
            ok, why = face.key.press(freq_edit.text(), mode_box.currentData(), callsign())
        except Exception as exc:                          # belt and braces: HamKey.press does not raise
            leave("error: %s" % exc)
            return
        if ok and face.key.down:
            ptt.setText("ON AIR - let go to stop")
            status.setText(why)
            beat.start()
        else:
            leave(why)

    def heartbeat():
        try:
            app = QApplication.instance()
            focused = app is None or app.applicationState() == Qt.ApplicationState.ApplicationActive
            if not ptt.isDown():
                leave("key up")
            elif not focused or not face.isVisible():
                leave("lost focus")
            elif not face.key.hold() or not face.key.tick():
                leave(face.key.why or "stream ended")
        except Exception:
            leave("error")

    class Guard(QObject):
        """Unkeys when the top window loses focus, hides or closes."""
        def eventFilter(self, obj, ev):
            if face.key.down and ev.type() in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide,
                                               QEvent.Type.Close):
                leave("window %s" % ("closed" if ev.type() == QEvent.Type.Close else "lost focus"))
            return False

    guard = Guard(face)
    face._guard = guard
    if isinstance(win, QWidget):
        win.installEventFilter(guard)
    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(lambda: leave("closing"))
        app.applicationStateChanged.connect(
            lambda s: leave("lost focus") if face.key.down and s != Qt.ApplicationState.ApplicationActive else None)
    key_ref = face.key
    face.destroyed.connect(lambda *_: key_ref.release("closed"))

    def recolour():
        for label in (setup, safety):
            label.setStyleSheet("color: %s;" % tok()["muted"])
        scope.update()
        rails.update()

    allow.toggled.connect(lambda on: refresh() if on else leave("sending is off"))
    band_box.currentIndexChanged.connect(on_band)
    mode_box.currentIndexChanged.connect(lambda _=0: (leave("mode changed") if face.key.down else None, refresh()))
    freq_edit.textChanged.connect(lambda _=0: (leave("retuned") if face.key.down else None, refresh()))
    up_btn.clicked.connect(lambda: on_step(1))
    down_btn.clicked.connect(lambda: on_step(-1))
    vfo_btn.clicked.connect(on_vfo)
    mem_box.activated.connect(on_mem)
    ptt.pressed.connect(press)
    ptt.released.connect(lambda: leave("key up"))
    beat.timeout.connect(heartbeat)
    scope_timer.timeout.connect(refresh_scope)

    def activate():
        load_memories()
        refresh(probe=True)
        refresh_scope()
        scope_timer.start()

    def deactivate():
        scope_timer.stop()
        leave("left the page")
        allow.blockSignals(True)
        allow.setChecked(False)
        allow.blockSignals(False)
        refresh()

    face.leave, face.refresh, face.recolour = leave, refresh, recolour
    face.activate_face, face.deactivate_face = activate, deactivate
    face.ptt, face.freq_edit, face.mode_box, face.press_key = ptt, freq_edit, mode_box, press
    face.heartbeat = heartbeat
    face.allow_sending = allow
    load_memories()
    refresh(probe=False)
    recolour()
    return face


def build_panel(win, Switch=None):
    """Return the Transmit panel and its activation and deactivation hooks."""
    from PyQt6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                                 QPlainTextEdit, QScrollArea, QTabWidget, QVBoxLayout, QWidget)
    from . import style
    from .panel_widgets import compact_card, dress_cards

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def callsign():
        return str((getattr(win, "settings", {}) or {}).get("tx_callsign") or "").strip().upper()

    def page():
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidget(body)
        return scroll, layout

    def text_label(text, layout):
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)
        return label

    tabs = QTabWidget()
    tabs.setObjectName("subtabs")
    ham_page, ham_layout = page()
    ham_face = build_ham_face(win, tok, theme)
    ham_layout.addWidget(ham_face)
    ham_layout.addStretch(1)
    tabs.addTab(ham_page, "HAM key")

    preview_page, preview_layout = page()
    columns = QHBoxLayout()
    preview_layout.addLayout(columns, 1)
    form_card, form_col = compact_card()
    columns.addWidget(form_card, 1)
    text_label("Build and validate a frame. Preview sends no RF.", form_col)
    form = QFormLayout()
    form_col.addLayout(form)
    mode_box = QComboBox()
    for m in MODES:
        mode_box.addItem(m.title, m.key)
    freq_edit, target_edit, msg_edit = QLineEdit(), QLineEdit(), QLineEdit()
    target_label, msg_label = QLabel("Target"), QLabel("Payload")
    form.addRow("Mode", mode_box)
    form.addRow("Frequency (MHz)", freq_edit)
    form.addRow(target_label, target_edit)
    form.addRow(msg_label, msg_edit)
    rails = text_label("", form_col)
    preview_btn = compact_button("Preview (dry run)", 44)
    form_col.addWidget(preview_btn)
    form_col.addStretch(1)

    result_card, result_col = compact_card()
    columns.addWidget(result_card, 1)
    result_col.addWidget(QLabel("Preview result"))
    result_block = QPlainTextEdit()
    result_block.setReadOnly(True)
    result_block.setPlaceholderText("Run a preview to see its result.")
    result_block.setMinimumHeight(72)
    result_col.addWidget(result_block, 1)
    result_col.addWidget(QLabel("Audit log"))
    audit_block = QPlainTextEdit()
    audit_block.setReadOnly(True)
    audit_block.setMinimumHeight(72)
    result_col.addWidget(audit_block, 1)
    tabs.addTab(preview_page, "Frame preview")

    help_page, help_layout = page()
    help_card, help_col = compact_card()
    help_layout.addWidget(help_card)
    text_label("<b>Compatible transmit radios</b>", help_col)
    links = []
    for name, url, detail in transmit_devices():
        label = text_label("", help_col)
        label.setOpenExternalLinks(True)
        links.append((label, name, url, detail))
    text_label("These are hardware candidates for the SoapySDR TX path. Real RF operation has yet to be "
               "verified on this kit. The radio must expose TX channel 0, CF32 samples and 1 MS/s.", help_col)
    setup_card, help_col = compact_card()
    help_layout.addWidget(setup_card)
    text_label("<b>How to set it up</b>", help_col)
    text_label("1. Fit the radio, host driver, SoapySDR Python bindings and NumPy. Connect a suitable dummy load for bench testing. "
               "The first detected TX radio is used. Reopen Transmit to refresh detection.", help_col)
    text_label("2. Enable Transmit in Settings and enter your licensed station callsign. "
               "Use only frequencies, modes and power permitted by your licence.", help_col)
    text_label("3. Select NFM, USB, LSB or CW on an amateur band from 30 MHz upwards. Check the gates, then "
               "enable Allow sending. The desktop key currently sends silence in voice modes because "
               "its microphone input is not connected.", help_col)
    text_label("4. Hold the key to transmit. Release it to stop. Leaving the page or losing focus unkeys; "
               "the backend dead-man stops a lost heartbeat after 1.5 seconds and caps a press at 180 seconds.",
               help_col)
    wiki = text_label("", help_col)
    wiki.setOpenExternalLinks(True)
    links.append((wiki, "Transmit wiki", "https://github.com/hackergadgets/aiov2_ctl/wiki/Transmit", "Setup and safety"))
    help_layout.addStretch(1)
    tabs.addTab(help_page, "Setup and devices")

    state = {"loading": False, "active": False}

    def current_mode():
        return MODE_BY_KEY.get(mode_box.currentData(), MODES[0])

    def load_mode():
        state["loading"] = True
        m = current_mode()
        freq_edit.setText(m.mhz)
        target_label.setText(m.target_label)
        target_edit.setText(m.target_default)
        msg_label.setText(m.msg_label or "Payload")
        form.setRowVisible(msg_edit, bool(m.msg_label))
        msg_edit.setText(m.msg_default)
        state["loading"] = False
        recompute()

    def recompute():
        if state["loading"]:
            return
        g = gating(current_mode(), freq_edit.text(), target_edit.text(), callsign())
        rails.setText("\n".join("%s %s: %s" % ("OK" if ok else "Needs", name, detail)
                                for name, ok, detail in g["rows"]))
        preview_btn.setEnabled(bool(g["can_preview"]))

    def refresh_audit():
        audit_block.setPlainText("\n".join(audit_lines()))

    def do_preview():
        m = current_mode()
        result = preview(m, freq_edit.text(), target_edit.text(),
                         msg_edit.text() if m.msg_label else "", callsign())
        result_block.setPlainText("\n".join(result_lines(result)))
        refresh_audit()

    def recolour():
        for label, name, url, detail in links:
            label.setText('<a style="color:%s" href="%s">%s</a>: %s' %
                          (tok()["accent"], url, name, detail))
        ham_face.recolour()

    def change_page():
        if not state["active"]:
            return
        if tabs.currentWidget() is ham_page:
            ham_face.activate_face()
        else:
            ham_face.deactivate_face()
            refresh_audit()

    def activate():
        state["active"] = True
        recompute()
        refresh_audit()
        recolour()
        change_page()

    def deactivate():
        state["active"] = False
        ham_face.deactivate_face()

    mode_box.currentIndexChanged.connect(load_mode)
    freq_edit.textChanged.connect(recompute)
    target_edit.textChanged.connect(recompute)
    preview_btn.clicked.connect(do_preview)
    tabs.currentChanged.connect(change_page)
    tabs.recolour = recolour
    tabs.ham_face = ham_face
    dress_cards(tabs)
    load_mode()
    refresh_audit()
    recolour()
    return tabs, activate, deactivate
