"""The Transmit area: one screen over the gated builders (txmodes, signalling, remotes_tx, rdstx), where
every send goes through ops_agent.txguard and nothing else.

This front end is deliberately thin, exactly like the Decoders index. The frames themselves are built by the
already-tested ops_agent backends; here we only gather the modes that have a single named target, show the
gating state (callsign set? band allowed? target single?) before any button enables, and run a dry-run preview
through txguard.send(dry_run=True). There is NO transmit-capable radio on this kit yet, so a real send refuses
inside txguard; today the screen previews and builds frames and logs the intent to the on-kit audit log, and the
log is shown below. There is no ungated path on this screen: the only button is Preview, and it calls a backend
that routes through txguard.send.

The station callsign is a Setting (tx_callsign); the ham modes refuse outright when it is not set, which is
txguard's callsign gate, shown here before the send. The single-target field feeds each mode's one recipient;
txguard refuses a broadcast or wildcard target.

Every colour and font is read live from ops_gui.style.TOKENS for the current theme (plus style.good_colour and
style.MUTED), so the screen looks right in both the default and the Spectral skins and repaints when the look is
switched. British English throughout; nothing here transmits.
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

NO_RADIO_BANNER = ("Transmit needs a TX-capable radio. None is fitted on this kit yet, so Preview builds the "
                   "frame, runs every txguard rail and logs the intent, without opening a radio. A real send "
                   "refuses until a transmit radio arrives.")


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
    {"error": "..."} when a rail or a field refuses. This is the ONLY send path on the screen, and it is gated:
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


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the shape every tab uses.

    activate() re-reads the callsign Setting, recomputes the gating and refreshes the audit log; deactivate() is
    a no-op (this screen holds no radio of its own). The custom-painted parts read ops_gui.style.TOKENS live, so
    the screen repaints for both skins; the standard controls are given the theme's field/text colours on every
    refresh. Qt is imported here so the pure helpers above load on a dev box with no screen.
    """
    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QFont, QPainter, QPolygonF
    from PyQt6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea,
                                 QVBoxLayout, QWidget)

    from . import data, style
    from .sdr_panel import chamfer_points

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def callsign():
        return str((getattr(win, "settings", {}) or {}).get("tx_callsign") or "").strip().upper()

    class Banner(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumHeight(74)

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(t["border"]))
            p.setBrush(QColor(t["card"]))
            frame = chamfer_points(1, 1, self.width() - 2, self.height() - 2)
            p.drawPolygon(QPolygonF([QPointF(px, py) for px, py in frame]))
            fam = self.font().family()
            p.setFont(QFont(fam, 11, QFont.Weight.Bold))
            p.setPen(QColor(t["accent2"]))
            p.drawText(QRectF(14, 8, self.width() - 28, 20), Qt.AlignmentFlag.AlignVCenter,
                       "No transmit radio fitted")
            p.setFont(QFont(fam, 10))
            p.setPen(QColor(style.MUTED[theme()]))
            p.drawText(QRectF(14, 30, self.width() - 28, self.height() - 34),
                       int(Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), NO_RADIO_BANNER)
            p.end()

    class Rails(QWidget):
        """The three gating rails, painted live from the tokens: each one green when it passes, accent when not."""
        def __init__(self):
            super().__init__()
            self.rows = []
            self.setMinimumHeight(86)

        def set_rows(self, rows):
            self.rows = rows
            self.update()

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            fam = self.font().family()
            y = 4
            for name, ok, detail in self.rows:
                p.setFont(QFont(fam, 10, QFont.Weight.Bold))
                p.setPen(QColor(style.good_colour(theme()) if ok else t["accent2"]))
                mark = "OK" if ok else "needs"
                p.drawText(QRectF(2, y, 70, 20), Qt.AlignmentFlag.AlignVCenter, mark)
                p.setPen(QColor(t["text"]))
                p.drawText(QRectF(74, y, 150, 20), Qt.AlignmentFlag.AlignVCenter, name)
                p.setFont(QFont(fam, 10))
                p.setPen(QColor(style.MUTED[theme()]))
                p.drawText(QRectF(228, y, self.width() - 232, 20),
                           Qt.AlignmentFlag.AlignVCenter, str(detail))
                y += 26
            p.end()

    class Lines(QWidget):
        """A plain painted block of lines (the preview result and the audit log), from the tokens."""
        def __init__(self, title):
            super().__init__()
            self.title = title
            self.lines = []
            self.setMinimumHeight(120)

        def set_lines(self, lines):
            self.lines = list(lines)
            self.setMinimumHeight(max(120, 30 + 20 * len(self.lines)))
            self.update()

        def paintEvent(self, _):
            t = tok()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(t["border"]))
            p.setBrush(QColor(t["card"]))
            frame = chamfer_points(1, 1, self.width() - 2, self.height() - 2)
            p.drawPolygon(QPolygonF([QPointF(px, py) for px, py in frame]))
            fam = self.font().family()
            p.setFont(QFont(fam, 11, QFont.Weight.Bold))
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(12, 8, self.width() - 24, 20), Qt.AlignmentFlag.AlignVCenter, self.title)
            p.setFont(QFont(fam, 10))
            p.setPen(QColor(style.MUTED[theme()]))
            y = 32
            for line in self.lines:
                p.drawText(QRectF(12, y, self.width() - 24, 18), Qt.AlignmentFlag.AlignVCenter, line)
                y += 20
            p.end()

    body = QWidget()
    col = QVBoxLayout(body)
    col.setContentsMargins(12, 12, 12, 12)
    col.setSpacing(10)

    banner = Banner()
    col.addWidget(banner)

    picker_row = QHBoxLayout()
    mode_label = QLabel("Mode")
    mode_box = QComboBox()
    for m in MODES:
        mode_box.addItem("%s  -  %s" % (m.title, m.module), m.key)
    picker_row.addWidget(mode_label)
    picker_row.addWidget(mode_box, 1)
    col.addLayout(picker_row)

    freq_row = QHBoxLayout()
    freq_label = QLabel("Frequency (MHz)")
    freq_edit = QLineEdit()
    freq_row.addWidget(freq_label)
    freq_row.addWidget(freq_edit, 1)
    col.addLayout(freq_row)

    target_row = QHBoxLayout()
    target_label = QLabel("Target")
    target_edit = QLineEdit()
    target_row.addWidget(target_label)
    target_row.addWidget(target_edit, 1)
    col.addLayout(target_row)

    msg_row = QHBoxLayout()
    msg_label = QLabel("Payload")
    msg_edit = QLineEdit()
    msg_row.addWidget(msg_label)
    msg_row.addWidget(msg_edit, 1)
    col.addLayout(msg_row)

    rails = Rails()
    col.addWidget(rails)

    preview_btn = QPushButton("Preview (dry run)")
    col.addWidget(preview_btn, 0, Qt.AlignmentFlag.AlignLeft)

    result_block = Lines("Preview")
    col.addWidget(result_block)
    audit_block = Lines("Audit log")
    col.addWidget(audit_block)
    col.addStretch(1)

    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setWidget(body)

    state = {"loading": False}

    def current_mode():
        return MODE_BY_KEY.get(mode_box.currentData(), MODES[0])

    def load_mode():
        state["loading"] = True
        m = current_mode()
        freq_edit.setText(m.mhz)
        target_label.setText(m.target_label)
        target_edit.setText(m.target_default)
        has_msg = bool(m.msg_label)
        msg_label.setText(m.msg_label or "Payload")
        msg_label.setVisible(has_msg)
        msg_edit.setVisible(has_msg)
        msg_edit.setText(m.msg_default)
        state["loading"] = False
        recompute()

    def recompute():
        if state["loading"]:
            return
        m = current_mode()
        g = gating(m, freq_edit.text(), target_edit.text(), callsign())
        rails.set_rows(g["rows"])
        preview_btn.setEnabled(bool(g["can_preview"]))

    def do_preview():
        m = current_mode()
        result = preview(m, freq_edit.text(), target_edit.text(),
                         msg_edit.text() if msg_edit.isVisible() else "", callsign())
        result_block.set_lines(result_lines(result))
        audit_block.set_lines(audit_lines())

    def controls_sheet():
        t = tok()
        edit = ("QLineEdit, QComboBox { background: %s; color: %s; border: 1px solid %s; padding: 4px; "
                "font-size: 12pt; }" % (t["field"], t["text"], t["border"]))
        lab = "QLabel { color: %s; font-size: 11pt; }" % t["text"]
        btn = ("QPushButton { background: %s; color: %s; border: 1px solid %s; padding: 6px 14px; "
               "font-size: 12pt; } QPushButton:disabled { color: %s; }"
               % (t["btn"], t["text"], t["border"], style.MUTED[theme()]))
        for w in (freq_edit, target_edit, msg_edit, mode_box):
            w.setStyleSheet(edit)
        for w in (mode_label, freq_label, target_label, msg_label):
            w.setStyleSheet(lab)
        preview_btn.setStyleSheet(btn)

    def recolour():
        controls_sheet()
        banner.update()
        rails.update()
        result_block.update()
        audit_block.update()

    def refresh():
        recompute()
        audit_block.set_lines(audit_lines())
        controls_sheet()

    def activate():
        refresh()
        recolour()

    def deactivate():
        pass

    mode_box.currentIndexChanged.connect(lambda _=0: load_mode())
    freq_edit.textChanged.connect(lambda _=0: recompute())
    target_edit.textChanged.connect(lambda _=0: recompute())
    preview_btn.clicked.connect(do_preview)

    scroll.recolour = recolour
    load_mode()
    audit_block.set_lines(audit_lines())
    controls_sheet()
    return scroll, activate, deactivate
