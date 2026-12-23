"""
The Wi-Fi tab: scan every radio, compare them, see the channels, and revisit saved scans.

It runs `aiov2_ctl --wifi scan --json`, so the command line and this tab share one backend. A scan is
passive (a normal managed mode scan, plus the Flipper's Marauder board when it answers), only runs when
the button is pressed, and is only saved to disk when "Save each scan" is on.
The helpers at the top are pure so they can be tested without a screen or a radio.
"""
import glob
import json
import os
import re
import subprocess
import threading
import time

CAPTURES = os.path.join(os.path.expanduser("~"), "aiov2-captures")
SCAN_TIMEOUT = 90
BANDS = (("", "All bands"), ("2.4", "2.4 GHz"), ("5", "5 GHz"), ("6", "6 GHz"))
CHANNELS_5 = (36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144,
              149, 153, 157, 161, 165)
IFACE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
FLIPPER_RADIO = "flipper-marauder"


def scan_args(radio="", save=False):
    """The aiov2_ctl arguments for a scan. An odd radio name is dropped rather than passed on."""
    args = ["aiov2_ctl", "--wifi", "scan", "--json"]
    if radio and (IFACE_RE.match(radio) or radio == FLIPPER_RADIO):
        args += ["--iface", radio]
    if save:
        args.append("--save")
    return args


def band_of(n):
    f = n.get("freq_mhz")
    if isinstance(f, (int, float)) and f:
        return "2.4" if f < 3000 else "5" if f < 5925 else "6"
    ch = n.get("channel")
    return "2.4" if isinstance(ch, int) and 1 <= ch <= 14 else "5" if isinstance(ch, int) else "?"


def _dbm(n):
    s = n.get("signal_dbm")
    return s if isinstance(s, (int, float)) else None


def bars(dbm):
    from .data import signal_bars

    return signal_bars(dbm)


def filter_networks(networks, radio="", band="", text=""):
    out = []
    needle = (text or "").strip().lower()
    for n in networks or []:
        if not isinstance(n, dict):
            continue
        if radio and n.get("radio") != radio:
            continue
        if band and band_of(n) != band:
            continue
        if needle and needle not in f"{n.get('ssid', '')} {n.get('bssid', '')}".lower():
            continue
        out.append(n)
    return out


def merged_rows(networks):
    """One row per network, strongest first, with what each radio heard of it.

    Networks are the same when they share a BSSID (or, when a radio cannot see the BSSID, an SSID and channel).
    """
    groups = {}
    for n in networks or []:
        if not isinstance(n, dict):
            continue
        key = (n.get("bssid") or f"{n.get('ssid', '')}|{n.get('channel')}").lower()
        groups.setdefault(key, []).append(n)
    rows = []
    for key, items in groups.items():
        items.sort(key=lambda n: _dbm(n) if _dbm(n) is not None else -999, reverse=True)
        best = items[0]
        top = _dbm(best)
        heard = " | ".join(f"{n.get('radio') or '?'} {_dbm(n)}" if _dbm(n) is not None
                           else str(n.get("radio") or "?") for n in items)
        security = best.get("security") or "?"
        rows.append({
            "ssid": best.get("ssid") or "(hidden)", "bssid": best.get("bssid") or "",
            "channel": str(best.get("channel", "?")), "band": band_of(best),
            "signal": "-" if top is None else f"{bars(top)}  {top} dBm", "dbm": top if top is not None else -999,
            "security": security, "open": security.lower() == "open", "heard": heard,
        })
    rows.sort(key=lambda r: r["dbm"], reverse=True)
    return rows


def summary_line(scan, rows):
    radios = [r for r in (scan or {}).get("radios") or [] if isinstance(r, dict)]
    up = [r.get("name", "?") for r in radios if r.get("up")]
    opens = sum(1 for r in rows if r["open"])
    bits = [f"{len(rows)} networks", f"scanned with {', '.join(up)}" if up else "no radio up"]
    if opens:
        bits.append(f"{opens} open")
    return "  |  ".join(bits)


def channel_chart(networks, band):
    """[(channel, networks on it, strongest dBm)] for a band, channels with nothing included for 2.4 and 5."""
    seen = {}
    for n in networks or []:
        if isinstance(n, dict) and band_of(n) == band and isinstance(n.get("channel"), int):
            count, top = seen.get(n["channel"], (0, -999))
            d = _dbm(n)
            seen[n["channel"]] = (count + 1, max(top, d if d is not None else -999))
    base = list(range(1, 14)) if band == "2.4" else list(CHANNELS_5) if band == "5" else []
    return [(c, seen.get(c, (0, None))[0], seen.get(c, (0, None))[1] if c in seen else None)
            for c in sorted(set(base) | set(seen))]


def channel_advice(networks):
    """Plain advice lines: the quietest of 1, 6 and 11, and the emptiest wide 5 GHz channels."""
    lines = []
    if not any(isinstance(n, dict) for n in networks or []):
        return ["Scan first to see the channels."]
    two = {c: n for c, n, _ in channel_chart(networks, "2.4")}
    if two:
        load = {c: sum(n for ch, n in two.items() if abs(ch - c) < 5) for c in (1, 6, 11)}
        best = min(load, key=lambda c: (load[c], c))
        lines.append(f"Quietest 2.4 GHz choice: channel {best} ({load[best]} overlapping).")
    five = {c: n for c, n, _ in channel_chart(networks, "5")}
    if five:
        empty = [c for c in CHANNELS_5 if five.get(c, 0) == 0]
        lines.append(f"Empty 5 GHz channels: {', '.join(map(str, empty[:8]))}" + (" ..." if len(empty) > 8 else "")
                     if empty else "Every standard 5 GHz channel has a network on it.")
    return lines or ["Scan first to see the channels."]


SEVERITY_COLOUR = {"high": "#e03131", "warn": "#f59f00", "info": "#9e9e9e", "ok": "#37b24d"}
SEVERITY_WORD = {"high": "Serious", "warn": "Look at this", "info": "For information", "ok": "All good"}


def severity_colour(severity):
    """The card accent colour for a finding's severity."""
    return SEVERITY_COLOUR.get(severity, "#9e9e9e")


def defensive_confirm_text():
    """What the Defensive tab asks before the device check sends any traffic on your own subnet."""
    return ("Check your devices? This lists what is on your network, and sends a gentle ARP sweep of your own "
            "subnet and an ordinary TCP connection to about twenty common ports on each host, to spot exposed "
            "services. It never leaves your network. Only do this on a network you own. Choose No to list the "
            "devices your system already knows without sending anything.")


def saved_scans(directory=None):
    """[(path, label)] of saved scans, newest first."""
    out = []
    for path in sorted(glob.glob(os.path.join(directory or CAPTURES, "wifi-scan-*.json")), reverse=True):
        m = re.search(r"wifi-scan-(\d{8})-(\d{6})", os.path.basename(path))
        label = os.path.basename(path)
        if m:
            try:
                label = time.strftime("%d %b %Y %H:%M:%S", time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S"))
            except ValueError:
                pass
        out.append((path, label))
    return out


def load_scan(path):
    """A saved scan as a dict with a networks list, or {} when it is not one."""
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and isinstance(data.get("networks"), list) else {}


def radio_names(scan):
    return [r.get("name") for r in (scan or {}).get("radios") or [] if isinstance(r, dict) and r.get("name")]


def radio_text(r):
    state = "up" if r.get("up") else "down"
    kind = str(r.get("kind", "")).replace("-", " ")
    return f"{r.get('name', '?')}   {kind}   {r.get('driver') or 'no driver'}   {state}"


def build_panel(win, Switch):
    from .panel_widgets import no_focus_button as button, compact_card as card
    from PyQt6.QtCore import QObject, QRectF, Qt, pyqtSignal
    from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
    from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
                                 QLineEdit, QListWidget, QSizePolicy, QTabWidget,
                                 QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)
    from .foldertabs import FolderTabWidget

    class Signals(QObject):
        done = pyqtSignal(object)
        df_done = pyqtSignal(object)
        drill_done = pyqtSignal(object)
        claude_done = pyqtSignal(object)

    def muted(text=""):
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
        return lab

    class Chart(QWidget):
        def __init__(self):
            super().__init__()
            self.setMinimumHeight(150)
            self.items = []

        def paintEvent(self, _):
            p = QPainter(self)
            text = self.palette().color(QPalette.ColorRole.WindowText)
            if not self.items:
                p.setPen(text)
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Scan to see the channels")
                p.end()
                return
            top = max([n for _, n, _ in self.items] + [1])
            slot = self.width() / len(self.items)
            base = self.height() - 22
            for i, (ch, n, strongest) in enumerate(self.items):
                x = i * slot
                h = (base - 16) * n / top
                colour = QColor("#37b24d" if n == 0 else "#f59f00" if n < 3 else "#e03131")
                p.setPen(QPen(QColor("#111111"), 1))
                p.setBrush(colour if n else QColor(text.red(), text.green(), text.blue(), 40))
                p.drawRect(QRectF(x + 2, base - max(h, 3), max(slot - 4, 2), max(h, 3)))
                p.setPen(text)
                p.drawText(QRectF(x, base + 2, slot, 16), Qt.AlignmentFlag.AlignCenter, str(ch))
                if n:
                    p.drawText(QRectF(x, base - h - 16, slot, 14), Qt.AlignmentFlag.AlignCenter, str(n))
            p.end()

    class Panel(FolderTabWidget):
        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setObjectName("subtabs")
            self.scan_data, self.shown_networks, self.running = {}, [], False
            self.table_rows = []
            self.signals = Signals()
            self.signals.done.connect(self.show_scan)
            self.addTab(self.build_networks(), "Networks")
            self.addTab(self.build_channels(), "Channels")
            self.addTab(self.build_radios(), "Radios and saved")
            from . import sense
            self.sense = sense.build_page(win)
            self.addTab(self.sense, "Sense")
            from . import survey
            self.survey = survey.build_page(win, self.sense_network)
            self.addTab(self.survey, "Survey")
            self.addTab(self.build_defensive(), "Defensive")
            self.signals.df_done.connect(self.show_defensive)
            self.signals.drill_done.connect(self.show_drilldown)
            self.signals.claude_done.connect(self.show_claude)
            self.refresh_saved()

        def sense_network(self, bssid, channel):
            """Survey's "Sense this network": show the Sense page and have it watch that one access point."""
            self.setCurrentIndex(self.indexOf(self.sense))
            self.sense.watch_only(bssid, channel)

        # ---- pages
        def build_defensive(self):
            from PyQt6.QtWidgets import QScrollArea
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(4, 2, 4, 2)
            lay.setSpacing(3)
            head, hl = card()
            self.df_status = QLabel("Defensive checks of your own network, read-only. Nothing is sent unless you "
                                    "confirm the device check.")
            self.df_status.setStyleSheet("font-size: 13pt; font-weight: bold;")
            self.df_status.setWordWrap(True)
            row = QHBoxLayout()
            row.setSpacing(6)
            self.df_running = False
            self.df_cards_by_subject = {}
            self.df_posture_b = button("Check my networks", self.run_posture)
            self.df_devices_b = button("Check my devices", self.run_devices)
            row.addWidget(self.df_posture_b)
            row.addWidget(self.df_devices_b)
            row.addStretch(1)
            hl.addWidget(self.df_status)
            hl.addLayout(row)
            lay.addWidget(head)
            box, bl = card()
            bl.setContentsMargins(2, 2, 2, 2)
            self.df_scroll = QScrollArea()
            self.df_scroll.setWidgetResizable(True)
            self.df_scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.df_cards = QWidget()
            self.df_cards_lay = QVBoxLayout(self.df_cards)
            self.df_cards_lay.setContentsMargins(0, 0, 0, 0)
            self.df_cards_lay.setSpacing(6)
            self.df_cards_lay.addStretch(1)
            self.df_scroll.setWidget(self.df_cards)
            bl.addWidget(self.df_scroll)
            lay.addWidget(box, 1)
            return page

        def run_assess(self, tag, extra):
            if self.df_running:
                return
            self.df_running = True
            self.df_posture_b.setEnabled(False)
            self.df_devices_b.setEnabled(False)
            self.df_status.setText("Running the check... Nothing is sent except the confirmed device check.")
            args = ["aiov2_ctl", "--assess", tag, "--json"] + extra

            def work():
                try:
                    out = subprocess.run(args, text=True, capture_output=True, timeout=SCAN_TIMEOUT).stdout
                    data = json.loads(out)
                except Exception:
                    data = {}
                self.signals.df_done.emit({"tag": tag, "report": data if isinstance(data, dict) else {}})

            threading.Thread(target=work, daemon=True).start()

        def run_posture(self):
            self.run_assess("posture", [])

        def run_devices(self):
            # The device check sends an ARP sweep and TCP connects, so confirm first, exactly like the Network
            # tab. No means the passive inventory from what the system already knows, with nothing sent.
            extra = ["--yes"] if win.ask(defensive_confirm_text()) else []
            self.run_assess("devices", extra)

        def show_defensive(self, result):
            self.df_running = False
            self.df_posture_b.setEnabled(True)
            self.df_devices_b.setEnabled(True)
            from . import assess
            report = (result or {}).get("report") or {}
            findings = assess.by_severity(report.get("findings") or [])
            if (result or {}).get("tag") == "posture":
                self.defence_report = report
                self.defence_report_at = time.time()
            self.df_cards_by_subject = {}
            while self.df_cards_lay.count() > 1:
                item = self.df_cards_lay.takeAt(0)
                w = item.widget()
                if w:
                    w.deleteLater()
            if not findings:
                self.df_status.setText("No findings. Nothing stood out on your own network.")
            else:
                self.df_status.setText(f"{len(findings)} finding(s). Most serious first.")
            for f in findings:
                self.df_cards_lay.insertWidget(self.df_cards_lay.count() - 1, self.finding_card(f))

        def finding_card(self, f):
            box, bl = card()
            colour = severity_colour(f.get("severity"))
            box.setStyleSheet(f"#card {{ border-left: 4px solid {colour}; }}")
            title = QLabel(f"{SEVERITY_WORD.get(f.get('severity'), '')}: {f.get('what', '')}")
            title.setWordWrap(True)
            title.setStyleSheet(f"font-size: 13pt; font-weight: bold; color: {colour};")
            bl.addWidget(title)
            if f.get("why"):
                why = muted("Why it matters: " + f["why"])
                bl.addWidget(why)
            if f.get("fix"):
                fix = muted("How to fix: " + f["fix"])
                bl.addWidget(fix)
            subject = (f.get("subject") or "").strip()
            if subject:
                # "Look closer": run the passive drill-down CLI for this subject BSSID and
                # show the dossier below. Reuses the same threaded, JSON pattern as run_assess.
                look = button("Look closer", lambda _=False, b=subject: self.run_drilldown(b))
                bl.addWidget(look)
                detail = QWidget()
                detail.setVisible(False)
                dl = QVBoxLayout(detail)
                dl.setContentsMargins(0, 4, 0, 0)
                dl.setSpacing(3)
                box._drill_detail = detail
                box._drill_layout = dl
                self.df_cards_by_subject[subject.lower()] = box
                bl.addWidget(detail)
            # Right-click the finding card: look closer (the same passive drill-down as the button), show the
            # subject in the Networks table, or copy its address. A finding with no subject names nothing, so its
            # menu is empty and none is shown. "Ask Claude" stays on its own button.
            box.menu_target = (lambda subj=subject: ("finding", {"subject": subj}))
            box.menu_do = (lambda item_id, subj=subject: self._finding_menu_do(item_id, subj))
            return box

        def _finding_menu_do(self, item_id, subject):
            if not subject:
                return
            if item_id == "drill":
                self.run_drilldown(subject)
            elif item_id == "show":
                self.find.setText(subject)
                self.setCurrentIndex(0)
            elif item_id == "copy_addr":
                win.copy_text(subject, "Address copied.")

        def run_drilldown(self, subject):
            # Passive: aiov2_ctl --assess explain is read-only, same no-transmit boundary as the rest.
            args = ["aiov2_ctl", "--assess", "explain", "--subject", subject, "--json"]
            box = self.df_cards_by_subject.get((subject or "").lower())
            if box is not None:
                self.df_status.setText("Looking closer... Nothing is sent.")

            def work():
                try:
                    out = subprocess.run(args, text=True, capture_output=True, timeout=SCAN_TIMEOUT).stdout
                    data = json.loads(out)
                except Exception:
                    data = {}
                self.signals.drill_done.emit({"subject": subject, "dossier": data if isinstance(data, dict) else {}})

            threading.Thread(target=work, daemon=True).start()

        def show_drilldown(self, result):
            subject = (result or {}).get("subject") or ""
            dossier = (result or {}).get("dossier") or {}
            box = self.df_cards_by_subject.get(subject.lower())
            if box is None or not hasattr(box, "_drill_layout"):
                return
            dl = box._drill_layout
            while dl.count():
                item = dl.takeAt(0)
                w = item.widget()
                if w:
                    w.deleteLater()
            if not dossier:
                dl.addWidget(muted("Could not build the drill-down (the scan found nothing to compare)."))
                box._drill_detail.setVisible(True)
                self.df_status.setText("")
                return
            # Map the drill-down verdict onto the existing severity colours.
            verdict_sev = {"own_router": "ok", "benign_mesh": "info",
                           "unknown_lookalike": "warn", "likely_evil_twin": "high"}
            sev = verdict_sev.get(dossier.get("verdict"), "info")
            colour = severity_colour(sev)
            head = QLabel("%s - %s (confidence: %s)" % (
                dossier.get("verdict", "?"), dossier.get("ssid", "") or "(no name)",
                dossier.get("confidence", "?")))
            head.setWordWrap(True)
            head.setStyleSheet("font-size: 12pt; font-weight: bold; color: %s;" % colour)
            dl.addWidget(head)
            if dossier.get("summary"):
                dl.addWidget(muted(dossier["summary"]))
            for r in dossier.get("evidence") or []:
                tags = []
                if r.get("is_subject"):
                    tags.append("subject")
                if r.get("mine"):
                    tags.append("yours")
                elif r.get("same_device_as_mine"):
                    tags.append("same device as yours")
                sig = ("%s dBm" % r.get("signal")) if isinstance(r.get("signal"), (int, float)) else "signal ?"
                dl.addWidget(muted("%s  %s  %s  ch %s  %s  %s/%s%s" % (
                    r.get("bssid", ""), r.get("vendor") or "??", r.get("band", ""),
                    r.get("channel"), sig, r.get("security_class", ""), r.get("security_grade", ""),
                    ("  [" + ", ".join(tags) + "]") if tags else "")))
            for line in dossier.get("reasons") or []:
                dl.addWidget(muted("Why: " + line))
            for line in dossier.get("actions") or []:
                dl.addWidget(muted("Do: " + line))
            # Opt-in "Ask Claude": only when the owner enabled it AND a key is set.
            from . import data as _cdata
            key = ""
            try:
                if (getattr(win, "settings", None) or {}).get("claude_reasoning"):
                    key = _cdata.load_claude_key()
            except Exception:
                key = ""
            if key:
                dl.addWidget(button("Ask Claude",
                             lambda _=False, d=dossier, s=subject: self.ask_claude_for(d, s)))
            box._drill_detail.setVisible(True)
            self.df_status.setText("")

        def ask_claude_for(self, dossier, subject):
            # Sends the SAME dossier already on screen - no extra data gathered - to
            # Anthropic with the owner's own key, after an explicit confirm. Threaded
            # like the rest so the UI never blocks. The key never leaves claude_assist.
            from . import data as _cdata
            key = _cdata.load_claude_key()
            if not key:
                self.df_status.setText("No API key set. Add one in Settings to use Ask Claude.")
                return
            if not win.ask("This sends these finding details to Anthropic using your API key. Continue?"):
                return
            self.df_status.setText("Asking Claude... sending this finding to Anthropic.")

            def work():
                from . import claude_assist
                ok, text = claude_assist.ask_claude(dossier, key)
                self.signals.claude_done.emit({"subject": subject, "ok": bool(ok), "text": text or ""})

            threading.Thread(target=work, daemon=True).start()

        def show_claude(self, result):
            subject = (result or {}).get("subject") or ""
            box = self.df_cards_by_subject.get(subject.lower())
            if box is None or not hasattr(box, "_drill_layout"):
                return
            dl = box._drill_layout
            ok = (result or {}).get("ok")
            text = (result or {}).get("text") or ""
            head = muted("Claude's analysis:" if ok else "Ask Claude could not complete:")
            head.setStyleSheet("font-size: 12pt; font-weight: bold;")
            dl.addWidget(head)
            dl.addWidget(muted(text))
            box._drill_detail.setVisible(True)
            self.df_status.setText("")

        def build_networks(self):
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(4, 2, 4, 2)
            lay.setSpacing(3)
            head, hl = card()
            self.status = QLabel("Press Scan to listen for networks. Passive only.")
            self.status.setStyleSheet("font-size: 13pt; font-weight: bold;")
            # On a line of its own above the controls, so it can wrap (a long line no longer runs past its
            # space in the pixel look) and so the filters sit next to Scan, where an arrow from Scan finds them.
            self.status.setWordWrap(True)
            self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
            row = QHBoxLayout()
            row.setSpacing(6)
            self.scan_b = button("Scan", self.scan)
            self.radio = QComboBox()
            self.radio.addItem("All radios", "")
            self.band = QComboBox()
            for key, label in BANDS:
                self.band.addItem(label, key)
            self.find = QLineEdit()
            self.find.setPlaceholderText("Filter by name or address")
            for w in (self.radio, self.band):
                w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                w.currentIndexChanged.connect(self.apply_filters)
            self.find.textChanged.connect(self.apply_filters)
            self.save = Switch()
            self.save.setAccessibleName("Save survey observations")
            self.save.clicked.connect(self.toggle_save)
            self.save_on = False
            row.addWidget(self.scan_b)
            row.addWidget(self.radio, 1)
            row.addWidget(self.band, 1)
            row.addWidget(self.find, 2)
            # Keep the navigable controls adjacent so the table cannot intercept
            # a left arrow from the save switch when Scan is compact.
            row.addWidget(self.save)
            row.addWidget(QLabel("Save each scan"))
            hl.addWidget(self.status)
            from . import usb_offer                                 # #525: the internal card is on the USB rail
            self.usb_offer = usb_offer.build(win, "Scanning with the internal Wi-Fi card",
                                             "The USB rail is off, so only the built-in Wi-Fi scans. The internal "
                                             "card (wlan1) needs the rail, and so does the Bluetooth tab.")
            hl.addWidget(self.usb_offer)
            hl.addLayout(row)
            lay.addWidget(head)
            box, bl = card()
            bl.setContentsMargins(2, 2, 2, 2)
            self.table = QTableWidget(0, 6)
            self.table.setHorizontalHeaderLabels(["Network", "Ch", "Band", "Signal", "Security", "Heard by"])
            self.table.verticalHeader().setVisible(False)
            self.table.verticalHeader().setDefaultSectionSize(24)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            h = self.table.horizontalHeader()
            h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for c in (1, 2, 3, 4, 5):
                h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
            bl.addWidget(self.table)
            lay.addWidget(box, 1)
            # Right-click a network row for its menu. QApplication.widgetAt returns the table's viewport, so the
            # hooks live there and the row is read with rowAt (see #220's table-hook pattern).
            vp = self.table.viewport()
            vp.menu_target_at = self._net_menu_target_at
            vp.menu_do = self._net_menu_do
            return page

        def _net_menu_target_at(self, pos):
            """The menu for a Wi-Fi network row: Sense it (when Sense can watch it), show only it, copy its
            address and name. The network is read by its address now and acted on by that, as the table refills."""
            from . import sense, survey
            r = self.table.rowAt(pos.y())
            rows = getattr(self, "table_rows", [])
            if not (0 <= r < len(rows)):
                return None
            row = rows[r]
            bssid, ssid = row.get("bssid") or "", row.get("ssid") or ""
            target, _words = survey.sense_offer(row, sense.air_available(), sense.read_levels())
            self._net_pick = {"bssid": bssid, "ssid": ssid, "channel": row.get("channel"),
                              "target": target}
            named = bool(ssid) and ssid != "(hidden)"
            return ("wifi_net", {"can_sense": target is not None, "can_filter": bool(bssid or named),
                                 "addr": bool(bssid), "name": named})

        def _net_menu_do(self, item_id):
            pick = getattr(self, "_net_pick", None)
            if not pick:
                return
            if item_id == "sense" and pick["target"] is not None:
                self.sense_network(pick["bssid"], pick["channel"])
            elif item_id == "filter":
                self.find.setText(pick["bssid"] or pick["ssid"])
                self.apply_filters()
            elif item_id == "copy_addr":
                win.copy_text(pick["bssid"], "Address copied.")
            elif item_id == "copy_name":
                win.copy_text(pick["ssid"], "Name copied.")

        def build_channels(self):
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(4, 2, 4, 2)
            lay.setSpacing(3)
            box, bl = card()
            bar = QHBoxLayout()
            self.chart_band = QComboBox()
            self.chart_band.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.chart_band.addItem("2.4 GHz", "2.4")
            self.chart_band.addItem("5 GHz", "5")
            self.chart_band.currentIndexChanged.connect(self.update_chart)
            bar.addWidget(QLabel("Networks per channel"))
            bar.addStretch(1)
            bar.addWidget(self.chart_band)
            bl.addLayout(bar)
            self.chart = Chart()
            bl.addWidget(self.chart, 1)
            self.advice = muted("")
            bl.addWidget(self.advice)
            lay.addWidget(box, 1)
            return page

        def build_radios(self):
            page = QWidget()
            lay = QHBoxLayout(page)
            left, ll = card()
            ll.addWidget(muted("Radios"))
            self.radio_list = QListWidget()
            self.radio_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            ll.addWidget(self.radio_list)
            lay.addWidget(left, 1)
            right, rl = card()
            rl.addWidget(muted("Saved scans (private, in ~/aiov2-captures)"))
            self.saved = QListWidget()
            self.saved.itemSelectionChanged.connect(lambda: self.load_b.setEnabled(self.saved.currentRow() >= 0))
            rl.addWidget(self.saved, 1)
            self.load_b = button("Show this scan", self.load_saved)
            self.load_b.setEnabled(False)
            rl.addWidget(self.load_b)
            lay.addWidget(right, 1)
            vp = self.saved.viewport()
            vp.menu_target_at = self._saved_menu_target_at
            vp.menu_do = self._saved_menu_do
            return page

        def _saved_menu_target_at(self, pos):
            """A saved-scan row's menu: show that scan, copy its file path. No Forget: there is no delete."""
            r = self.saved.indexAt(pos).row()
            items = getattr(self, "saved_items", [])
            if not (0 <= r < len(items)):
                return None
            self._saved_pick = items[r][0]                 # the path; the row is found again by it in menu_do
            return ("wifi_saved", {"path": bool(self._saved_pick)})

        def _saved_menu_do(self, item_id):
            path = getattr(self, "_saved_pick", "")
            if item_id == "copy_path":
                win.copy_text(path, "File path copied.")
                return
            if item_id == "show":
                r = next((i for i, (p, _l) in enumerate(self.saved_items) if p == path), -1)
                if r >= 0:
                    self.saved.setCurrentRow(r)
                    self.load_saved()

        # ---- scanning
        def toggle_save(self):
            self.save_on = not self.save_on
            self.save.show_state(self.save_on)

        def scan(self):
            if self.running:
                return
            self.running = True
            self.scan_b.setEnabled(False)
            self.status.setText("Scanning...")
            args = scan_args(self.radio.currentData() or "", self.save_on)

            def work():
                try:
                    out = subprocess.run(args, text=True, capture_output=True, timeout=SCAN_TIMEOUT).stdout
                    data = json.loads(out)
                except Exception:
                    data = {}
                self.signals.done.emit(data if isinstance(data, dict) else {})

            threading.Thread(target=work, daemon=True).start()

        def show_scan(self, scan):
            self.running = False
            self.scan_b.setEnabled(True)
            if not scan or not isinstance(scan.get("networks"), list):
                self.status.setText("No scan result. Is the Wi-Fi radio up? Try: aiov2_ctl --wifi radios")
                return
            self.set_scan(scan, "")
            self.refresh_saved()

        def set_scan(self, scan, note):
            self.scan_data = scan
            from . import registry, survey
            new, events = win.bssid_registry.observe_wifi_scan((scan or {}).get("networks"))
            if new:
                win.bssid_registry.save()
            told = getattr(self, "_reg_told", None)
            if told is None:
                told = self._reg_told = {}                          # (kind, bssid) -> last notify time
            now_reg = time.time()
            for event in events:                                    # a toast, if that kind is switched on in Settings
                if survey.registry_recently_told(told, event, now_reg):
                    win.notifier.add(*registry.describe(event))
            keep = self.radio.currentData()
            self.radio.blockSignals(True)
            self.radio.clear()
            self.radio.addItem("All radios", "")
            for name in radio_names(scan):
                self.radio.addItem(name, name)
            idx = self.radio.findData(keep)
            self.radio.setCurrentIndex(idx if idx >= 0 else 0)
            self.radio.blockSignals(False)
            self.note = note
            self.apply_filters()
            self.radio_list.clear()
            self.radio_list.addItems([radio_text(r) for r in scan.get("radios") or [] if isinstance(r, dict)])
            self.update_chart()

        def apply_filters(self, *_):
            nets = filter_networks(self.scan_data.get("networks"), self.radio.currentData() or "",
                                   self.band.currentData() or "", self.find.text())
            self.shown_networks = nets
            rows = merged_rows(nets)
            self.table_rows = rows                      # kept so the row's right-click menu can name its network
            self.table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, key in enumerate(("ssid", "channel", "band", "signal", "security", "heard")):
                    self.table.setItem(r, c, QTableWidgetItem(row[key]))
            if self.scan_data:
                self.status.setText((self.note + "  " if getattr(self, "note", "") else "") +
                                    summary_line(self.scan_data, rows))

        def update_chart(self, *_):
            band = self.chart_band.currentData()
            self.chart.items = channel_chart(self.scan_data.get("networks"), band) if self.scan_data else []
            self.chart.update()
            self.advice.setText("\n".join(channel_advice(self.scan_data.get("networks"))) if self.scan_data else "")

        # ---- saved scans
        def refresh_saved(self):
            self.saved_items = saved_scans()
            self.saved.clear()
            self.saved.addItems([label for _, label in self.saved_items])

        def load_saved(self):
            row = self.saved.currentRow()
            if 0 <= row < len(self.saved_items):
                scan = load_scan(self.saved_items[row][0])
                if scan:
                    self.set_scan(scan, f"Saved scan from {self.saved_items[row][1]}.")
                    self.setCurrentIndex(0)
                else:
                    self.status.setText("That saved scan could not be read.")

    return Panel()
