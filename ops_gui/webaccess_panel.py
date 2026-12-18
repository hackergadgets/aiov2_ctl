"""
Phone web access control: open or close the read-only phone page, pick adapters, and show the pairing code.

Thin widget over ops_agent.webaccess.WebAccess. The pure helpers at the top (start, stop, clock_text,
panel_state) hold the logic and are tested without Qt or a network. Nothing serves until Open is pressed,
and the window closes by itself when its time is up.
"""
from ops_agent import webaccess

DURATIONS_MIN = (15, 30, 60)
TICK_MS = 1000


def start(wa, minutes=15):
    """Open the access window for minutes (clamped to 1 minute .. MAX_WINDOW_S). Returns the seconds opened."""
    secs = max(60, min(int(minutes) * 60, webaccess.MAX_WINDOW_S))
    wa.open_for(secs)
    return secs


def stop(wa):
    wa.close()


def clock_text(secs):
    secs = max(0, int(secs))
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def panel_state(wa, cands=None):
    """Everything the widget shows, as plain values."""
    is_open = wa.window.is_open()
    code, code_left = wa.pairing.showing()
    if cands is None:
        cands = webaccess.all_ifaces()
    chosen = wa.adapters if wa.adapters is not None else webaccess.default_adapters(cands)
    serving = wa.serving() if is_open else []
    if not is_open:
        badge = "Closed"
    elif serving:
        badge = "Open"
    else:
        badge = "Open, no adapter"
    return {
        "open": is_open,
        "badge": badge,
        "left": clock_text(wa.window.left()) if is_open else "",
        "url": wa.url() if is_open else "",
        "code": code or "",
        "code_left": clock_text(code_left) if code else "",
        "adapters": [(c["ifc"], c["label"], c["ifc"] in chosen) for c in cands],
        "paired": wa.passes.count(),
    }


try:
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget)
except ImportError:                      # pragma: no cover - logic above still importable
    QWidget = None

if QWidget is not None:
    class WebAccessPanel(QWidget):
        """Open/close switch, duration, adapter ticks, open badge, timer, URL and the pairing code."""
        code_changed = pyqtSignal()

        def __init__(self, wa=None, parent=None):
            super().__init__(parent)
            if wa is None:
                wa = webaccess.WebAccess(on_code=lambda c, s: self.code_changed.emit())
            elif wa.on_code is None:
                wa.on_code = lambda c, s: self.code_changed.emit()
            self.wa = wa
            self._boxes = {}
            lay = QVBoxLayout(self)
            top = QHBoxLayout()
            self.badge = QLabel("Closed")
            self.timer_lbl = QLabel("")
            top.addWidget(QLabel("Phone web access"))
            top.addStretch(1)
            top.addWidget(self.timer_lbl)
            top.addWidget(self.badge)
            lay.addLayout(top)
            row = QHBoxLayout()
            self.duration = QComboBox()
            for m in DURATIONS_MIN:
                self.duration.addItem("%d minutes" % m, m)
            self.toggle = QPushButton("Open")
            self.toggle.clicked.connect(self._toggle)
            row.addWidget(self.duration)
            row.addWidget(self.toggle)
            lay.addLayout(row)
            self.adapter_row = QVBoxLayout()
            lay.addLayout(self.adapter_row)
            self.url_lbl = QLabel("")
            self.url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.code_lbl = QLabel("")
            f = self.code_lbl.font()
            f.setPointSize(f.pointSize() * 2)
            f.setBold(True)
            self.code_lbl.setFont(f)
            self.paired_lbl = QLabel("")
            self.forget = QPushButton("Forget paired devices")
            self.forget.clicked.connect(self._forget)
            for w in (self.url_lbl, self.code_lbl, self.paired_lbl, self.forget):
                lay.addWidget(w)
            lay.addStretch(1)
            self.code_changed.connect(self.refresh)
            self.tick = QTimer(self)
            self.tick.timeout.connect(self.refresh)
            self.tick.start(TICK_MS)
            self.refresh(rescan=True)

        def _toggle(self):
            if self.wa.window.is_open():
                stop(self.wa)
            else:
                start(self.wa, self.duration.currentData())
            self.refresh(rescan=True)

        def _forget(self):
            self.wa.passes.forget_all()
            self.refresh()

        def _adapters_changed(self):
            self.wa.set_adapters([ifc for ifc, box in self._boxes.items() if box.isChecked()])

        def refresh(self, rescan=False):
            st = panel_state(self.wa, None if rescan or not self._boxes else
                             [{"ifc": i, "label": b.text()} for i, b in self._boxes.items()])
            if rescan:
                for b in self._boxes.values():
                    b.setParent(None)
                self._boxes = {}
                for ifc, label, on in st["adapters"]:
                    box = QCheckBox(label)
                    box.setChecked(on)
                    box.toggled.connect(self._adapters_changed)
                    self.adapter_row.addWidget(box)
                    self._boxes[ifc] = box
            self.badge.setText(st["badge"])
            self.timer_lbl.setText(st["left"])
            self.toggle.setText("Close" if st["open"] else "Open")
            self.duration.setEnabled(not st["open"])
            self.url_lbl.setText(st["url"])
            self.code_lbl.setText(("Pairing code %s (%s)" % (st["code"], st["code_left"])) if st["code"] else "")
            self.paired_lbl.setText("Paired devices: %d" % st["paired"])
            self.forget.setEnabled(st["paired"] > 0)

        def closeEvent(self, e):
            self.tick.stop()
            super().closeEvent(e)


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the house panel shape, over ops_agent.webaccess.WebAccess.

    The tab is a phone-web-access control: it shows the listening state, the URL a phone uses to reach
    the kit, the single six-digit access code and its countdown, the chosen adapters and an Open/Close
    button. It is gated behind win.flag("webaccess_enabled") and fails closed: with the flag off the
    button will not start a listener and any open window is shut at once, so a stock install serves
    nothing. Every colour is read live from ops_gui.style.TOKENS[theme()] and style.good_colour(theme())
    on each refresh, so the panel repaints in the Spectral palette the moment the skin switches; no
    colour is hard-coded. activate() starts the one-second refresh; deactivate() stops it and is
    idempotent. Qt is imported inside so the pure helpers above load without it.
    """
    from . import style

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def flag_on():
        f = getattr(win, "flag", None)
        return bool(f("webaccess_enabled")) if callable(f) else False

    class GatedWebAccessPanel(WebAccessPanel):
        """WebAccessPanel that honours the win.flag("webaccess_enabled") gate and follows the live skin."""

        def _toggle(self):
            # Fail closed: never start a listener while the feature flag is off.
            if not self.wa.window.is_open() and not flag_on():
                self.refresh(rescan=True)
                return
            super()._toggle()

        def refresh(self, rescan=False):
            if not flag_on() and self.wa.window.is_open():
                stop(self.wa)                     # the flag went off while open: shut the listener now
            super().refresh(rescan=rescan)
            off = not flag_on()
            if off and not self.wa.window.is_open():
                self.badge.setText("Off in Settings")
            self.toggle.setEnabled(not off or self.wa.window.is_open())
            self._restyle()

        def _restyle(self):
            t = tok()
            open_now = self.wa.window.is_open()
            self.badge.setStyleSheet("color: %s;" % (style.good_colour(theme()) if open_now else t["muted"]))
            self.timer_lbl.setStyleSheet("color: %s;" % t["muted"])
            self.code_lbl.setStyleSheet("color: %s;" % t["accent"])
            self.url_lbl.setStyleSheet("color: %s;" % t["text"])
            self.paired_lbl.setStyleSheet("color: %s;" % t["muted"])

    panel = GatedWebAccessPanel()

    def activate():
        panel.tick.start(TICK_MS)
        panel.refresh(rescan=True)

    def deactivate():
        panel.tick.stop()                         # idempotent: stopping a stopped QTimer is fine

    return panel, activate, deactivate


# =================================================================================================
# WIRING (for the shared-file register pass, not done here so no existing file is edited)
# -------------------------------------------------------------------------------------------------
# 1. Register beside the Network tab in ops_gui/app.py, the same eager way as radio_tuner/satpass_panel:
#        from . import webaccess_panel
#        wa_widget, self.webaccess_on, self.webaccess_off = webaccess_panel.build_panel(self, Switch)
#        self.pages["Web access"] = wa_widget
#    and drive webaccess_on()/webaccess_off() from the currentChanged handler like sdr_on()/sdr_off().
#    The tab is opt in: show it only when self.flag("webaccess_enabled") is true, exactly as the other
#    gated tabs are read in read_optional_tabs()/sync_optional_tabs(). The Platform Settings toggle that
#    writes "webaccess_enabled" already exists (settings_sections.PLATFORM_TOGGLES); another agent owns
#    settings_*.py. The panel fails closed on its own, so a missing win.flag() is treated as off.
#
# 2. resources.CONSUMERS needs an entry: "Web access": Need(). It owns no exclusive radio and nothing to
#    keep running in the background; it serves over the network only while its own access window is open,
#    so it is not background=True.
#
# 3. data.TAB_ICONS: reuse an existing bitmap, "Web access": "server" (the Network tab's icon; phone web
#    access is a local-network service, so the server bitmap reads right and no new art is needed).
#
# 4. helpview.TAB_PURPOSE: "Web access": "Open a read only status page a paired phone can reach over the
#    local network."
#
# 5. Both skins for free: every colour is read live from style.TOKENS[theme()] and style.good_colour()
#    in GatedWebAccessPanel._restyle on each refresh, so style.switch(app, look_id) repaints the badge,
#    timer, code, URL and paired count in the Spectral palette on the next tick with no change here.
