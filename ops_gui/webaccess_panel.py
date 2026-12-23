"""
Phone web access control: open or close the phone status page, pick adapters, and show the pairing code.

Thin widget over ops_agent.webaccess.WebAccess. The pure helpers at the top (start, stop, clock_text,
panel_state) hold the logic and are tested without Qt or a network. Nothing serves until Turn on is pressed,
and the window closes by itself when its time is up.
"""
import subprocess

from ops_agent import webaccess

DURATIONS_MIN = (15, 30, 60)
TICK_MS = 1000


def background(work, done):
    from .media import in_background
    in_background(work, done)


def start(wa, minutes=15, wait=True):
    """Open the access window for minutes (clamped to 1 minute .. MAX_WINDOW_S). Returns the seconds opened."""
    secs = max(60, min(int(minutes) * 60, webaccess.MAX_WINDOW_S))
    wa.open_for(secs, wait)
    return secs


def stop(wa):
    wa.close()


def clock_text(secs):
    secs = max(0, int(secs))
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def status_text(is_open, serving):
    if not is_open:
        return "Closed"
    return "Open" if serving else "Open, no adapter"


def address_text(is_open, url):
    if url:
        return url
    return "Waiting for a network adapter" if is_open else "Turn on web access to see the address"


def connection_urls(primary, serving, port, tls):
    """List the backend's preferred URL first, then the other live addresses."""
    if not primary:
        return []
    scheme = "https" if tls else "http"
    return list(dict.fromkeys([primary] + ["%s://%s:%d/" % (scheme, addr, port)
                                           for addr, _ in serving]))


def qr_png(url):
    """Encode only the browser address, using the kit's existing QR utility."""
    if not url:
        return b""
    try:
        return subprocess.run(["qrencode", "-t", "PNG", "-o", "-", "-s", "4"],
                              input=url.encode("ascii"), capture_output=True,
                              check=True, timeout=5).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return b""


def panel_state(wa, cands=None):
    """Everything the widget shows, as plain values."""
    is_open = wa.window.is_open()
    code, code_left = wa.pairing.showing()
    if cands is None:
        cands = webaccess.all_ifaces()
    chosen = wa.adapters if wa.adapters is not None else webaccess.default_adapters(cands)
    serving = wa.serving() if is_open else []
    return {
        "open": is_open,
        "badge": status_text(is_open, serving),
        "serving": serving,
        "password_set": wa.admin.is_set(),
        "left": clock_text(wa.window.left()) if is_open else "",
        "url": wa.url() if is_open else "",
        "code": code or "",
        "code_left": clock_text(code_left) if code else "",
        "adapters": [(c["ifc"], c["label"], c["ifc"] in chosen) for c in cands],
        "paired": wa.passes.count(),
    }


try:
    from PyQt6 import sip
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot
    from PyQt6.QtGui import QPixmap
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel,
                                 QScrollArea, QVBoxLayout, QWidget)
    from .ace_controls import DepthButton
except ImportError:                      # pragma: no cover - logic above still importable
    QWidget = None

if QWidget is not None:
    class WebAccessPanel(QWidget):
        """Open/close switch, duration, adapter ticks, open badge, timer, URL and the pairing code."""
        code_changed = pyqtSignal()
        access_changed = pyqtSignal()

        def __init__(self, wa=None, parent=None):
            super().__init__(parent)
            if wa is None:
                wa = webaccess.WebAccess(on_code=lambda c, s: self.code_changed.emit())
            elif wa.on_code is None:
                wa.on_code = lambda c, s: self.code_changed.emit()
            self.wa = wa
            self._pending_adapters = None
            self._boxes = {}
            self._candidates = []
            self._qr_url = None
            self._scanning = self._refill = False
            self._headings = []
            lay = QVBoxLayout(self)
            lay.setContentsMargins(10, 8, 10, 8)
            lay.setSpacing(6)
            heading = QLabel("Web access")
            self._headings.append(heading)
            lay.addWidget(heading)
            intro = QLabel("View the AIO's status dashboard on a phone or laptop on the same network. "
                           "See battery, power rails, temperature, services and whether GPS has a fix. "
                           "Read only unless you allow paired, signed-in browsers to change something below.")
            intro.setWordWrap(True)
            lay.addWidget(intro)

            columns = QHBoxLayout()
            columns.setSpacing(8)
            lay.addLayout(columns, 1)

            access = self._section(columns, "Access and network", 4)
            status = QHBoxLayout()
            self.badge = QLabel("Closed")
            self.timer_lbl = QLabel("")
            status.addWidget(self.badge)
            status.addStretch(1)
            status.addWidget(self.timer_lbl)
            access.addLayout(status)
            access.addWidget(QLabel("Access closes automatically after:"))
            row = QHBoxLayout()
            self.duration = QComboBox()
            for m in DURATIONS_MIN:
                self.duration.addItem("%d minutes" % m, m)
            self.toggle = self._button("Turn on")
            self.toggle.clicked.connect(self._toggle)
            row.addWidget(self.duration, 1)
            row.addWidget(self.toggle)
            access.addLayout(row)
            access.addWidget(QLabel("Allow access on these network adapters:"))
            adapters = QScrollArea()
            adapters.setWidgetResizable(True)
            adapters.setFrameShape(QFrame.Shape.NoFrame)
            adapters.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            adapters.setMinimumHeight(64)
            adapter_list = QWidget()
            self.adapter_row = QVBoxLayout(adapter_list)
            self.adapter_row.setContentsMargins(0, 0, 0, 0)
            self.adapter_row.setSpacing(2)
            self.adapter_row.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.no_adapters = QLabel("No network adapters with an IP address found.")
            self.no_adapters.setWordWrap(True)
            self.adapter_row.addWidget(self.no_adapters)
            adapters.setWidget(adapter_list)
            access.addWidget(adapters, 1)
            self.serving_lbl = QLabel()
            self.serving_lbl.setWordWrap(True)
            access.addWidget(self.serving_lbl)

            connection = self._section(columns, "Browser address", 4)
            self.url_lbl = QLabel("")
            self.url_lbl.setWordWrap(True)
            self.url_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            connection.addWidget(self.url_lbl)
            self.url_choice = QComboBox()
            self.url_choice.setAccessibleName("Browser address for your network")
            self.url_choice.setEditable(True)
            self.url_choice.lineEdit().setReadOnly(True)
            self.url_choice.currentTextChanged.connect(self._refresh_qr)
            connection.addWidget(self.url_choice)
            self.qr_lbl = QLabel()
            self.qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.qr_lbl.setWordWrap(True)
            self.qr_lbl.setMinimumHeight(140)
            connection.addWidget(self.qr_lbl, 1)
            qr_note = QLabel("Choose your network address, then scan or type it into your browser. "
                             "For HTTPS warnings, see the kit certificate help.")
            qr_note.setWordWrap(True)
            connection.addWidget(qr_note)

            pairing = self._section(columns, "Pairing and login", 5)
            steps = QLabel('1. Open the address on your other device.\n'
                           '2. Tap "Show a code on the kit" in the browser. Enter the six digits below.\n'
                           '3. Enter or create the kit password.')
            steps.setWordWrap(True)
            pairing.addWidget(steps)
            self.code_lbl = QLabel()
            self.code_lbl.setWordWrap(True)
            pairing.addWidget(self.code_lbl)
            self.password_lbl = QLabel()
            self.password_lbl.setWordWrap(True)
            pairing.addWidget(self.password_lbl)
            self.paired_lbl = QLabel("")
            pairing.addWidget(self.paired_lbl)
            remembered = QLabel("The browser remembers your login for up to a year.")
            remembered.setWordWrap(True)
            pairing.addWidget(remembered)
            pairing.addStretch(1)
            self.forget = self._button("Forget paired devices")
            self.forget.clicked.connect(self._forget)
            pairing.addWidget(self.forget)
            self.code_changed.connect(self.refresh)
            self.tick = QTimer(self)
            self.tick.timeout.connect(self.refresh)
            self.tick.start(TICK_MS)
            self.refresh(rescan=True)

        def _section(self, columns, title, stretch):
            card = QFrame()
            card.setObjectName("card")
            layout = QVBoxLayout(card)
            layout.setContentsMargins(10, 8, 10, 8)
            layout.setSpacing(6)
            label = QLabel(title)
            self._headings.append(label)
            layout.addWidget(label)
            columns.addWidget(card, stretch)
            return layout

        @staticmethod
        def _button(text):
            button = DepthButton(text)
            button.setProperty("aceCompact", True)
            return button

        def _refresh_qr(self, url):
            if url == self._qr_url:
                return
            self._qr_url = url
            self.qr_lbl.setText("Drawing the QR code" if url else "QR code appears when access is available")

            def drawn(png):
                if sip.isdeleted(self) or url != self._qr_url:
                    return                          # the page has gone, or shows another address by now
                pixmap = QPixmap()
                if isinstance(png, bytes) and pixmap.loadFromData(png):
                    self.qr_lbl.setPixmap(pixmap)
                else:
                    self.qr_lbl.setText("QR code unavailable; use the address above")
            if url:
                background(lambda: qr_png(url), drawn)

        def _scan(self):
            """List the adapters again. One look at a time."""
            if self._scanning:
                return
            self._scanning = True

            def found(cands):
                if sip.isdeleted(self):
                    return
                self._candidates = cands if isinstance(cands, list) else []
                self._refill = True
                self.refresh()
                self._scanning = False              # after the refresh, which looks again when there are none
            background(webaccess.all_ifaces, found)

        def _toggle(self):
            if self.wa.working():
                return
            if self._pending_adapters is not None:
                self._adapters_changed()
                return
            if self.wa.window.is_open():
                stop(self.wa)
            else:
                start(self.wa, self.duration.currentData(), wait=False)
            self.refresh(rescan=True)

        def _forget(self):
            self.wa.allow_display(False)
            self.wa.allow_rails(False)
            self.wa.passes.forget_all()
            self.refresh()

        def _adapters_changed(self):
            chosen = [ifc for ifc, box in self._boxes.items() if box.isChecked()]
            try:
                self.wa.set_adapters(chosen, wait=False)
            except (OSError, ValueError):
                self._pending_adapters = chosen
            else:
                self._pending_adapters = None
            self.refresh()

        def refresh(self, rescan=False):
            if rescan or not self._boxes:
                self._scan()
            working = self.wa.working()             # asked first, so what it finished is in what follows
            st = panel_state(self.wa, self._candidates)
            if self._refill:
                self._refill = False
                for b in self._boxes.values():
                    self.adapter_row.removeWidget(b)
                    b.hide()
                    b.deleteLater()
                self._boxes = {}
                addresses = {c["ifc"]: c["addr"] for c in self._candidates}
                for ifc, label, on in st["adapters"]:
                    if ifc in self._boxes:
                        continue
                    box = QCheckBox("%s  %s" % (label, addresses[ifc]))
                    box.setChecked(on if self._pending_adapters is None else ifc in self._pending_adapters)
                    box.toggled.connect(self._adapters_changed)
                    self.adapter_row.addWidget(box)
                    self._boxes[ifc] = box
            self.no_adapters.setVisible(not self._boxes)
            self.badge.setText("Starting" if working and st["open"] and not st["serving"] else st["badge"])
            self.timer_lbl.setText("Closes in " + st["left"] if st["open"] else "")
            invalid = getattr(self.wa, "adapter_error", False) is True
            self.toggle.setEnabled(not working and (not invalid or self._pending_adapters is not None))
            self.toggle.setText("Working" if working else "Turn off" if st["open"] else "Turn on")
            self.duration.setEnabled(not st["open"])
            urls = connection_urls(st["url"], st["serving"], self.wa.port, self.wa.tls)
            self.url_choice.setVisible(len(urls) > 1)
            self.url_lbl.setVisible(len(urls) <= 1)
            if urls != [self.url_choice.itemText(i) for i in range(self.url_choice.count())]:
                selected = self.url_choice.currentText()
                self.url_choice.blockSignals(True)
                self.url_choice.clear()
                self.url_choice.addItems(urls)
                if selected in urls:
                    self.url_choice.setCurrentText(selected)
                self.url_choice.blockSignals(False)
            self.url_lbl.setText(address_text(st["open"], st["url"]))
            self._refresh_qr(self.url_choice.currentText() if urls else "")
            self.serving_lbl.setText("Serving on " + ", ".join("%s (%s)" % (ifc, addr)
                                     for addr, ifc in st["serving"]) if st["serving"] else
                                     "No network address is being served.")
            if self._pending_adapters is not None:
                self.toggle.setText("Retry save")
                self.serving_lbl.setText("Access closed. Choose up to four adapters." if len(self._pending_adapters) > 4
                                         else "Access closed. Could not confirm saving adapters. Retry before opening.")
            elif invalid:
                self.serving_lbl.setText("Access closed. Cannot read the saved choice. Select adapters again.")
            self.code_lbl.setText("Pairing code %s (%s left)" % (st["code"], st["code_left"])
                                  if st["code"] else "Pairing code: waiting for a browser request (valid for 2 minutes)")
            self.password_lbl.setText("Kit password: set" if st["password_set"] else
                                       "Kit password: create on first login (8+ characters)")
            self.paired_lbl.setText("Paired devices: %d" % st["paired"])
            self.forget.setEnabled(st["paired"] > 0)
            self.access_changed.emit()

        def shutdown(self):
            self.tick.stop()
            if self.wa.window.is_open() or self.wa.serving():
                stop(self.wa)
            self.access_changed.emit()

        def closeEvent(self, e):
            self.shutdown()
            super().closeEvent(e)


    class AccessBadge(DepthButton):
        """Keep the countdown and a close-only action available outside the network tab."""

        def __init__(self, panel):
            super().__init__("Close web access")
            self.setProperty("aceCompact", True)
            self.panel = panel
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.sync)
            self.clicked.connect(self.end_access)
            panel.access_changed.connect(self.sync)
            self.sync()

        def sync(self):
            wa = self.panel.wa
            if not wa.window.is_open():
                self.timer.stop()
                self.hide()
                return
            state = "Web open" if wa.serving() else "Web open, no adapter"
            if wa.display_allowed():
                state += " • Display changes allowed"
            if wa.rails_allowed():
                state += " • Rail switching allowed"
            self.setText(f"{state}  {clock_text(wa.window.left())}   •   Close web access")
            self.show()
            if not self.timer.isActive():
                self.timer.start(TICK_MS)

        def end_access(self):
            # Never use the panel toggle here. Expiry between paint and click must not reopen access.
            stop(self.panel.wa)
            self.sync()


def build_panel(win, Switch=None):
    """Return (widget, activate, deactivate), the house panel shape, over ops_agent.webaccess.WebAccess.

    The tab is a phone-web-access control: it shows the listening state, the URL a phone uses to reach
    the kit, the single six-digit access code and its countdown, the chosen adapters and a Turn on/off
    button. It is gated behind win.flag("webaccess_enabled") and fails closed: with the flag off the
    button will not start a listener and any open window is shut at once, so a stock install serves
    nothing. Every colour is read live from ops_gui.style.TOKENS[theme()] and style.good_colour(theme())
    on each refresh, so the panel repaints in the Spectral palette the moment the skin switches; no
    colour is hard-coded. activate() starts the one-second refresh; deactivate() stops it and is
    idempotent. Qt is imported inside so the pure helpers above load without it.
    """
    from . import data, style

    def theme():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def tok():
        return style.TOKENS[theme()]

    def flag_on():
        f = getattr(win, "flag", None)
        return bool(f("webaccess_enabled")) if callable(f) else False

    class GatedWebAccessPanel(WebAccessPanel):
        """WebAccessPanel that honours the win.flag("webaccess_enabled") gate and follows the live skin."""

        display_requested = pyqtSignal(str, str, str, bool)
        rail_requested = pyqtSignal(str, str, str, bool, str)

        def __init__(self):
            super().__init__()
            self.display_requested.connect(self.apply_display, Qt.ConnectionType.QueuedConnection)
            self.wa.on_display = self.display_requested.emit
            self.allow = QCheckBox("Allow display changes this session")
            self.allow.setToolTip("Allow paired browsers to change motion, edge glow, glow colours, "
                                  "contrast and depth controls until access closes.")
            self.allow.setEnabled(False)
            self.display_timer = QTimer(self)
            self.display_timer.timeout.connect(self.sample_display)
            self.allow.clicked.connect(self.grant_display)
            self.rail_requested.connect(self.apply_rail, Qt.ConnectionType.QueuedConnection)
            self.wa.on_rail = self.rail_requested.emit
            self.allow_rail = QCheckBox("Allow rail switching this session")
            self.allow_rail.setToolTip("Allow paired browsers to switch the GPS, SDR and USB rails until access closes. "
                                       "LoRa stays on the kit because switching it on starts Meshtastic, which transmits.")
            self.allow_rail.setEnabled(False)
            self.allow_rail.clicked.connect(self.grant_rails)
            row = QHBoxLayout()
            row.addWidget(self.allow)
            row.addWidget(self.allow_rail)
            row.addStretch(1)
            self.layout().insertLayout(2, row)

        def rails_now(self):
            """{rail: {"on", "warning"}} for the rails a phone may switch, or {} while one is being switched."""
            rails = (getattr(win, "snap", None) or {}).get("rails") or {}
            if getattr(win, "rail_busy", False):
                return {}
            return {name: {"on": rails[name] == "on",
                           "warning": data.rail_warning(name, rails[name] != "on", win.snap,
                                                        getattr(win, "radio_result", None),
                                                        getattr(win, "flip_shown", False))}
                    for name in webaccess.RAIL_PATHS.values() if rails.get(name) in ("on", "off")}

        def grant_rails(self, enabled):
            self.wa.allow_rails(enabled and flag_on() and callable(getattr(win, "toggle_rail", None)))
            self.allow_rail.setChecked(self.wa.rails_allowed())
            if self.allow_rail.isChecked():
                self.display_timer.start(1000)
            self.sample_display()
            self.access_changed.emit()

        @pyqtSlot(str, str, str, bool, str)
        def apply_rail(self, grant, digest, name, value, warning):
            # Checked again here: permission, the rail or its warning may have changed while this was queued.
            if not (flag_on() and self.allow_rail.isChecked() and self.wa.can_apply_rail(grant, digest)):
                return
            now = self.rails_now().get(name)
            if now and now["on"] != value and now["warning"] == warning:
                win.toggle_rail(name, agreed=True)
            self.sample_display()

        def sample_display(self):
            if not flag_on() or not (self.wa.display_allowed() or self.wa.rails_allowed()):
                self.display_timer.stop()
                return
            if self.wa.rails_allowed():
                self.wa.sample_rails(self.rails_now())
            if not self.wa.display_allowed():
                return

            def effective(key):
                # Use the desktop default only for absent preferences. Do not
                # turn damaged or unsupported values into a confirmed setting.
                value = win.flag(key)
                if value is None and key not in getattr(win, "settings", {}):
                    return key in ("edge_glow", "edge_glow_theme")
                return value

            self.wa.sample_display(effective)

        def grant_display(self, enabled):
            self.wa.allow_display(enabled and flag_on() and callable(getattr(win, "set_flag", None)))
            self.allow.setChecked(self.wa.display_allowed())
            if self.allow.isChecked():
                self.display_timer.start(1000)
            self.sample_display()
            self.access_changed.emit()

        @pyqtSlot(str, str, str, bool)
        def apply_display(self, grant, digest, key, value):
            # The request may have arrived just before expiry, unpairing or a local revoke.
            if not (flag_on() and self.allow.isChecked() and self.wa.can_apply_display(grant, digest)):
                return
            if key == "reduce_motion":
                win.set_flag("reduce_motion", value)
            elif key in ("edge_glow", "edge_glow_theme"):
                win.set_flag(key, value)
            elif key == "depth_controls" and callable(getattr(win, "set_depth_controls", None)):
                win.set_depth_controls(value)
            elif key == "high_contrast" and callable(getattr(win, "set_contrast", None)):
                win.set_contrast(value)
            self.sample_display()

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
                self.toggle.setEnabled(False)
            if hasattr(self, "allow"):
                self.allow.setEnabled(not off and self.wa.tls and self.wa.window.is_open()
                                      and callable(getattr(win, "set_flag", None)))
                self.allow.setChecked(self.wa.display_allowed())
                self.allow_rail.setEnabled(not off and self.wa.tls and self.wa.window.is_open()
                                           and callable(getattr(win, "toggle_rail", None)))
                self.allow_rail.setChecked(self.wa.rails_allowed())
            self._restyle()

        def _restyle(self):
            t = tok()
            open_now = self.wa.window.is_open()
            for index, label in enumerate(self._headings):
                label.setStyleSheet("color: %s; font-weight: bold; font-size: %dpx;" %
                                    (t["text"], 24 if index == 0 else 16))
            self.badge.setStyleSheet("color: %s; font-weight: bold;" %
                                     (style.good_colour(theme()) if open_now and self.wa.serving() else
                                      t["toast_warn"] if open_now else t["muted"]))
            self.timer_lbl.setStyleSheet("color: %s;" % t["muted"])
            self.code_lbl.setStyleSheet("color: %s; font-weight: bold;" % t["accent"])
            self.url_lbl.setStyleSheet("color: %s;" % t["text"])
            self.paired_lbl.setStyleSheet("color: %s;" % t["muted"])

    panel = GatedWebAccessPanel()

    def activate():
        panel.tick.start(TICK_MS)
        panel.refresh(rescan=True)

    def deactivate():
        panel.tick.stop()                         # idempotent: stopping a stopped QTimer is fine

    deactivate()  # constructing a hidden tab must not run its refresh loop
    return panel, activate, deactivate
