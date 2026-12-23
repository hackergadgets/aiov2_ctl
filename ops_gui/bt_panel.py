"""
The Bluetooth page: the Bluetooth Low Energy devices advertising around you, heard passively.

It has a tab of its own, shown while the internal card's Bluetooth radio is there (the USB rail is on). It runs
`aiov2_ctl --bt-scan` (root through an exact sudoers rule) on that radio, which the app did not use before. The scan is passive: the radio only receives what devices broadcast anyway. It never sends a
scan request, never connects, never pairs and never advertises.

What it can and cannot tell you: a name (if the device sends one), who made it (from the maker number it sends, or
from a public address), what sort of address it uses and how strong its signal is here. It cannot tell you where a
device is, how far away it is, or who it belongs to, and it does not try. Phones, watches and earbuds change their
address every few minutes for privacy, so one device can appear as several rows over time.
The Known column and the line about several places come from bt_memory, which holds the rules and the wording.
Item trackers (AirTag and other Find My accessories, SmartTag, Tile, Chipolo, Google Find My Device) are named from
markers in the advertisement by bt_trackers. That only says what kind of device it claims to be.
The helpers at the top are pure so they can be tested without a radio or a screen.
"""
import json
import math
import os
import subprocess
import threading
import time

from ops_agent import bleadv, trackers, wardrive16

from . import bt_memory, bt_trackers, drones_view, flock_view, position, sense, survey, tracker_ring, trackers_view

ADAPTER = "hci1"                         # the internal USB card's Bluetooth radio
SECONDS = 600
COLUMNS = (("Name", "name"), ("Maker", "maker"), ("Address", "addr"), ("Address type", "kind"), ("Known", "known"),
           ("Signal", "signal"),
           ("Best", "best"), ("Heard", "count"), ("Seen", "seen"), ("Says it is", "what"))
NO_NAME = "(sends no name)"
SAVE_EVERY = 300                         # seconds between timed saves of the position log while a scan runs
# A tracker or tally address stays quiet this long after it has been announced once, so a device that lingers
# nearby does not re-notify on every scan.
BT_NOTIFY_DEDUPE_SECONDS = 1800.0

# Other pages (Wi-Fi sense) listen to this scan rather than starting a second one. Each listener is called as
# listener(addr, rssi, t) for every device heard in a snapshot; a listener that fails never stops the scan.
BEACON_LISTENERS = []


def add_beacon_listener(listener):
    if listener not in BEACON_LISTENERS:
        BEACON_LISTENERS.append(listener)


def remove_beacon_listener(listener):
    if listener in BEACON_LISTENERS:
        BEACON_LISTENERS.remove(listener)


def publish_beacons(snap, listeners=None):
    """Hand each device heard now in this snapshot to every beacon listener. Returns how many readings went out."""
    listeners = list(BEACON_LISTENERS if listeners is None else listeners)
    if not listeners or not isinstance(snap, dict):
        return 0
    sent = 0
    for d in snap.get("devices") or []:
        if not isinstance(d, dict):
            continue
        addr, rssi = d.get("addr"), d.get("rssi")
        if not addr or not isinstance(rssi, (int, float)) or not survey.heard_now(d, snap.get("t")):
            continue
        t = d.get("rssi_at", d.get("last", snap.get("t")))
        if not isinstance(t, (int, float)) or not math.isfinite(t) or not math.isfinite(rssi):
            continue
        for listener in listeners:
            try:
                listener(addr, rssi, t)
            except Exception:       # noqa: BLE001 - another page's bug must not break the Bluetooth scan
                pass
        sent += 1
    return sent


def should_tell(told, addr, now, window=BT_NOTIFY_DEDUPE_SECONDS):
    """True the first time an address is announced, then False until the window has passed, so a lingering
    tracker or tally does not re-notify on every scan. `told` is a dict (address -> last notify time) kept by
    the caller; an empty address always tells."""
    if not addr:
        return True
    last = told.get(addr)
    if last is not None and (now - last) < window:
        return False
    told[addr] = now
    if len(told) > 512:                     # bound the dict: drop anything older than the window
        for a, t in list(told.items()):
            if now - t >= window:
                del told[a]
    return True


def scan_args():
    """The aiov2_ctl command, in exactly the form the sudoers rule allows."""
    return ["sudo", "-n", "aiov2_ctl", "--bt-scan", "--adapter", ADAPTER, "--seconds", str(SECONDS), "--json"]


def adapter_available(sys_bt="/sys/class/bluetooth"):
    return os.path.isdir(os.path.join(sys_bt, ADAPTER))


def parse_snapshot(line):
    """One scan snapshot from the listener, or None for anything else."""
    try:
        snap = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(snap, dict) or not isinstance(snap.get("devices"), list) or not isinstance(snap.get("t"), (int, float)):
        return None
    if not all(isinstance(d, dict) and isinstance(d.get("addr"), str) for d in snap["devices"]):
        return None
    return snap


def ago(now, then):
    s = max(0, int(now - then))
    return "now" if s < 3 else f"{s}s ago" if s < 90 else f"{s // 60}m ago"


def dbm_text(value):
    return f"{value:.0f} dBm" if isinstance(value, (int, float)) else "-"


def device_rows(snap, now=None, memory=None, travel=None, session_start=None):
    """One row of text per device, strongest signal first, as the listener sent them. Known says whether the
    address was heard before this scan (from `memory`) and at how many places in this one (from `travel`)."""
    now = snap["t"] if now is None else now
    session_start = now if session_start is None else session_start
    rows = []
    for d in snap["devices"]:
        facts = travel.tracker_facts(d["addr"]) if travel else None
        known = bt_memory.known_text(d.get("kind"), memory.known(d["addr"]) if memory else None, now,
                                     session_start, travel.places(d["addr"]) if travel else 0)
        if facts:
            known = ", ".join(p for p in (known, bt_memory.tracker_mark(facts)) if p)
        rows.append({
            "known": known,
            "name": d.get("name") or NO_NAME, "maker": d.get("maker") or "-", "addr": d["addr"],
            "kind": d.get("kind") or "-", "signal": dbm_text(d.get("rssi")), "best": dbm_text(d.get("best")),
            "count": str(d.get("count", 0)), "seen": ago(now, d.get("last", now)),
            "what": what_text(d),
        })
    return rows


def known_tooltip(device, travel=None):
    """The Known cell's tooltip: how addresses are remembered, then the tracker facts if its address met the rule."""
    facts = travel.tracker_facts(device["addr"]) if travel else None
    return "\n\n".join(t for t in (bt_memory.known_tip(device.get("kind") or ""),
                                    bt_memory.tracker_text(facts) if facts else "") if t)


def what_text(device):
    """The Says it is column: a tracker label first when the advertisement carries a known marker, then the
    short hint bleadv reads from the advertisement (such as 'AirPods Pro 2' or 'Windows laptop'), then the
    services it lists. Each is shown once."""
    found = bt_trackers.identify(device)
    parts = [found["label"]] if found else []
    hint = bleadv.device_hint(device)
    if hint and not any(hint.lower() in p.lower() for p in parts):
        parts.append(hint)
    parts += [s for s in (device.get("services") or []) if s not in parts]
    return ", ".join(parts) or "-"


def advert_tip(device):
    """The decoded advertisement fields for a row's tooltip, one per line, read by bleadv from the
    maker and service data the scan already heard. Empty when there is nothing to decode."""
    return "\n".join(f"{label}: {value}" for label, value in bleadv.device_lines(device))


def tracker_tip(device):
    """Why a row was named a tracker, for its tooltip. Empty when it was not."""
    found = bt_trackers.identify(device)
    return f"Named from the advertisement: {found['basis']}. {bt_trackers.NOTE}" if found else ""


def summary(snap):
    """A plain count of what is in the table. Rows, not people or even devices: private addresses change."""
    devices = snap["devices"]
    named = sum(1 for d in devices if d.get("name"))
    private = sum(1 for d in devices if str(d.get("kind", "")).startswith("private"))
    text = f"{len(devices)} addresses heard" if len(devices) != 1 else "1 address heard"
    parts = ([f"{named} with a name"] if named else []) + ([f"{private} private (they change)"] if private else [])
    return text + (": " + ", ".join(parts) if parts else "")


AURACAST_NOTE = ("Codec and channel details appear only when the report includes a Basic Audio Announcement "
                 "(BASE). The passive scan does not request periodic sync or listen to audio.")


def auracast_text(b):
    """One line for an Auracast broadcast from bleadv.auracast."""
    enc = {True: "encrypted (needs a code)", False: "not encrypted"}.get(b.get("encrypted"), "encryption not said")
    parts = [b.get("name") or "(no broadcast name)", enc]
    parts += [p for p in (b.get("quality"), b.get("program") and f'programme "{b["program"]}"',
                          b.get("language") and f"language {b['language']}") if p]
    parts.extend(bleadv.stream_text(stream) for stream in b.get("streams", ()))
    identity = "ID " + b["broadcast_id"] if b.get("broadcast_id") else "ID unavailable"
    return ", ".join(parts) + f"  [{identity}]"


def auracast_rows(devices):
    """(address, line) for each device in a scan that announces an Auracast broadcast, strongest first as given."""
    out = []
    for d in devices or []:
        b = bleadv.auracast(d)
        if b:
            out.append((d.get("addr", ""), auracast_text(b)))
    return out


def build_auracast_list():
    """The Auracast section: a heading, a focusable list (arrow keys and trackball move through it, no tap
    targets) and the note about what a passive scan cannot see. Hidden until a broadcast is heard."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QFrame, QLabel, QListWidget, QVBoxLayout

    class Auracast(QFrame):
        def __init__(self):
            super().__init__()
            self.setObjectName("card")
            lay = QVBoxLayout(self)
            lay.setContentsMargins(10, 4, 10, 4)
            lay.setSpacing(2)
            self.title = QLabel("Auracast broadcasts")
            self.title.setStyleSheet("font-size: 12pt; font-weight: bold;")
            self.list = QListWidget()
            self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.list.setMaximumHeight(84)
            self.list.setWordWrap(True)
            self.list.setTextElideMode(Qt.TextElideMode.ElideNone)
            self.list.setAccessibleName("Auracast broadcasts")
            self._rows = []
            self.note = QLabel(AURACAST_NOTE)
            self.note.setWordWrap(True)
            self.note.setStyleSheet("font-size: 10pt;")
            for w in (self.title, self.list, self.note):
                lay.addWidget(w)
            self.hide()

        def update_from(self, devices):
            rows = auracast_rows(devices)
            row = self.list.currentRow()
            if self._rows != rows:
                previous = self._rows[row] if 0 <= row < len(self._rows) else None
                self._rows = rows
                if previous in rows:
                    row = rows.index(previous)
                self.list.clear()
                for addr, text in rows:
                    self.list.addItem(text)
                    self.list.item(self.list.count() - 1).setToolTip(addr)
                if rows:
                    self.list.setCurrentRow(min(max(row, 0), len(rows) - 1))
            n = len(rows)
            self.title.setText("Auracast broadcasts" + (f" ({n})" if n else ""))
            self.setVisible(bool(rows))
            return n

    return Auracast()


class BtLog(survey.WigleLog):
    """Bluetooth devices heard while the GPS had a fix, each kept with the position where it was strongest, in the
    same WiGLE CSV file format as the Wi-Fi wardriving log (rows of type BLE)."""
    prefix = "bluetooth"

    def add(self, snap, tpv, now=None):
        """Record the devices in a snapshot at the current position. Returns how many are new."""
        if not position.good_fix(tpv):
            return 0
        now = snap.get("t") if now is None else now
        new = 0
        for d in snap["devices"]:
            addr, rssi = d.get("addr"), d.get("rssi")
            if not addr or not isinstance(rssi, (int, float)) or not survey.heard_now(d, snap.get("t")):
                continue
            known = self.nets.get(addr)
            if known is None:
                new += 1
            best = known is None or rssi > known["rssi"]
            survey.keep_heard(self.nets, addr, known, survey.heard_extras(mfgr=wardrive16.mfgr_of(d)),
                              survey.net_fields(d.get("name") or "", "[LE]", 0, rssi, tpv, now,
                                                first=known["first"] if known else now, type="BLE")
                              if best else None)
        return new


def log_note(rail_on, logging, tpv, count):
    """The one line under the table about logging with position: what is happening, or what it is waiting for."""
    if not rail_on:
        return "Switch the GPS rail on to log what is heard with its position."
    if not logging:
        return "The GPS rail is on: tick Log with position to keep where each device was heard."
    if not position.good_fix(tpv):
        return "Waiting for a GPS fix. Nothing is logged without one."
    return f"Logging: {count} address{'es' if count != 1 else ''} with a position."


RESUME_LIMIT = 2                         # times one scan carries on by itself after the radio restarts
RESUME_WAIT = 5.0                        # seconds the card is given to come back before the scan starts again
RESUME_GIVE_UP = 30.0                    # and how long to wait for it before saying so and stopping


def radio_restarted(error):
    """True when the scan died the way it does when the card's radio restarts under it.
    The internal card now and then fails to answer one command. The kernel logs 'hci1: command tx timeout',
    resets the card, and it is back within a few seconds. It has happened with nothing scanning at all (one
    plain read after hours idle), and could not be made to happen on demand: not by idle gaps up to eight
    minutes, nor by the card's Wi-Fi half scanning at the same time. The scan command dies with a broken pipe."""
    low = (error or "").lower()
    return "broken pipe" in low or "errno 32" in low or "network is down" in low or "errno 100" in low


def adapter_up(text):
    """True when `hciconfig hci1` says the radio is switched on. After a restart the card is listed again a few
    seconds before it is up, and a scan started in between dies at once."""
    return any("UP" in line.split() and "RUNNING" in line.split() for line in (text or "").splitlines())


def adapter_ready(run=subprocess.run):
    """Listed and switched on. Asking is a local question to the kernel: nothing is sent to the card."""
    if not adapter_available():
        return False
    try:
        return adapter_up(run(["hciconfig", ADAPTER], capture_output=True, text=True, timeout=5).stdout)
    except (OSError, subprocess.SubprocessError):
        return False


def resume_step(resumes, waited, adapter_there, limit=RESUME_LIMIT, wait=RESUME_WAIT, give_up=RESUME_GIVE_UP):
    """What to do while waiting for a restarted radio: 'wait', 'start' again, or 'stop' for good.
    `resumes` counts this one included. Past the limit it stops: a radio restarting over and over is a fault
    to be told about, not one to paper over."""
    if resumes > limit or waited > give_up:
        return "stop"
    return "start" if adapter_there and waited >= wait else "wait"


def scan_again(error, logging, code=0):
    """True when a scan that has just ended should be started again by itself: it ran its full time without an
    error, and it is logging with position. A walk lasts longer than one scan; a scan nobody is logging is left
    to end, so the radio is not kept listening for no reason. `code` is what the scan command ended with: anything
    but 0 is a failure even when it printed no reason, and a failed scan is never started again blindly."""
    return not (error or "").strip() and code == 0 and bool(logging)


def stop_reason(error):
    """What to tell someone when the scan ended by itself, from the last line the command printed."""
    text = (error or "").strip()
    low = text.lower()
    if not text:
        return ""
    if radio_restarted(text):
        return ("The Bluetooth radio keeps restarting itself, so the scan has stopped. It comes back by itself in "
                "a few seconds: start the scan again, or switch the USB rail off and on if it carries on.")
    if "password is required" in low or "not allowed" in low or "sudo:" in low:
        return "The scan is not allowed to run yet. Run 'sudo aiov2_ctl --setup-sudoers' once, then try again."
    return text[len("Error: "):] if text.startswith("Error: ") else text


class Feed(sense.AirFeed):
    """The scan process. Stopping it is enough: it switches scanning off itself, and no Wi-Fi radio is involved."""

    def stop(self, runner=None):
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def build_page(win):
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal

    from . import style
    from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton,
                                 QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

    class Page(QWidget):
        memory_read = pyqtSignal(object)                             # the file, read off the screen's thread

        def __init__(self):
            super().__init__()
            self.feed, self.log, self.saved_at = None, BtLog(), 0.0
            self.checkpointed_at = 0.0                            # last rolling recovery checkpoint while logging
            # A walk that did not finish leaves a recovery checkpoint; pick it up so it can be saved or exported
            # without starting a scan again. Starting one saves it first (see start()).
            recovered = BtLog.recover()
            self.recovered = bool(recovered and recovered.nets)
            if self.recovered:
                self.log = recovered
            # What was heard on other days (a private file) and where each fixed address was heard on this
            # outing (never written anywhere). Neither is reset by the scan restarting itself.
            self.memory, self.travel = bt_memory.Memory(), bt_memory.Travel()
            self._bt_told = {}                 # address -> last time we notified, so a lingering device stays quiet
            self.session_start, self.cleared = time.time(), bt_memory.cleared()
            self.last_snap, self.row_info, self.picked, self.banner_mode = None, [], None, None
            self.memory_read.connect(self.use_memory)
            threading.Thread(target=lambda: self.memory_read.emit(bt_memory.Memory().load()), daemon=True).start()
            self.resumes, self.waiting = 0, 0.0                    # radio restarts ridden through; waiting since
            self.heard = 0                                          # addresses in the last scan, for the Home screen
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.context_timer = QTimer(self)                        # follows the GPS rail while the page shows
            self.context_timer.timeout.connect(self.sync_context)
            root = QVBoxLayout(self)
            root.setContentsMargins(4, 2, 4, 2)
            root.setSpacing(3)
            head = QFrame()
            head.setObjectName("card")
            hl = QVBoxLayout(head)
            hl.setContentsMargins(10, 4, 10, 4)
            hl.setSpacing(3)
            self.state = QLabel("Bluetooth scan is off.")
            self.state.setStyleSheet("font-size: 14pt; font-weight: bold;")
            self.state.setWordWrap(True)
            self.go = QPushButton("Start scan")
            self.go.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.go.clicked.connect(self.toggle)
            row = QHBoxLayout()
            row.setSpacing(6)
            self.drive = QCheckBox("Log with position")
            self.drive.setToolTip("Needs the GPS rail on and a fix")
            self.export = QPushButton("Save log")
            # Drones: the Remote ID broadcasts this same scan hears, in a list of their own (drones_view).
            self.drones = drones_view.shared(win)                    # the Survey page and the map use the same one
            self.drones_btn = QPushButton("Drones")
            self.drones_btn.setCheckable(True)
            self.drones_btn.setToolTip("Drones broadcasting Remote ID, heard by this scan")
            self.drones_btn.toggled.connect(self.show_drones)
            self.near = trackers.Watch()                             # trackers heard here, in memory only (#474)
            self.trackers_btn = QPushButton("Trackers")
            self.trackers_btn.setCheckable(True)
            self.trackers_btn.setToolTip("Item trackers near you, and whether they say they are away from their owner")
            self.trackers_btn.toggled.connect(self.show_trackers)
            for w in (self.drive, self.export, self.drones_btn, self.trackers_btn):
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.drive.toggled.connect(lambda _=False: self.sync_context())
            self.export.clicked.connect(self.save_log)
            row.addWidget(self.state, 1)
            row.addWidget(self.drive)
            row.addWidget(self.export)
            row.addWidget(self.drones_btn)
            row.addWidget(self.trackers_btn)
            row.addWidget(self.go)
            hl.addLayout(row)
            self.detail = QLabel(
                "Listens for the Bluetooth devices advertising nearby, using the internal card. The scan sends nothing. It "
                "does not ask devices for more, connect or pair. Phones, watches and earbuds change their address "
                "every few minutes, so one device can show as several rows.")
            self.detail.setWordWrap(True)
            self.detail.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            hl.addWidget(self.detail)
            from . import usb_offer                                 # #525: hci1 is the internal card, on the USB rail
            self.usb_offer = usb_offer.build(win, "The Bluetooth scan", "The Bluetooth scan needs the internal "
                                             "card's radio (hci1), and the USB rail that powers it is off.")
            hl.addWidget(self.usb_offer)
            self.log_line = QLabel("")
            self.log_line.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            hl.addWidget(self.log_line)
            self.places_line = QLabel("")
            self.places_line.setWordWrap(True)
            self.places_line.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            hl.addWidget(self.places_line)
            self.banner = QLabel("")                                 # addresses heard at several places, if any
            self.banner.setWordWrap(True)
            self.banner.hide()
            hl.addWidget(self.banner)
            pick = QHBoxLayout()
            pick.setSpacing(6)
            self.pick_line = QLabel("")
            self.pick_line.setWordWrap(True)
            self.pick_line.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            self.mine = QPushButton("Mark as mine")
            self.mine.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.mine.clicked.connect(self.toggle_mine)
            pick.addWidget(self.pick_line, 1)
            pick.addWidget(self.mine)
            self.ring = QPushButton("Ring my tracker…")
            self.ring.setToolTip("Check for Immediate Alert on your connected tracker. You must confirm before sending.")
            self.ring.hide()
            self.ring.clicked.connect(self.ring_tracker)
            pick.addWidget(self.ring)
            hl.addLayout(pick)
            self.pick_line.hide()
            self.mine.hide()
            root.addWidget(head)
            self.table = QTableWidget(0, len(COLUMNS))
            self.table.setHorizontalHeaderLabels([title for title, _ in COLUMNS])
            self.table.verticalHeader().setVisible(False)
            self.table.verticalHeader().setDefaultSectionSize(24)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
            for c in range(len(COLUMNS)):
                self.table.horizontalHeader().setSectionResizeMode(
                    c, QHeaderView.ResizeMode.Stretch if c in (0, len(COLUMNS) - 1) else QHeaderView.ResizeMode.ResizeToContents)
            self.table.cellClicked.connect(self.pick_row)
            # Right-click a device row for its menu. widgetAt returns the table's viewport, so the hooks live there
            # and the row is read with rowAt; its (addr, kind, name) is remembered as the table refills each second.
            self.table.viewport().menu_target_at = self._menu_target_at
            self.table.viewport().menu_do = self._menu_do
            self.stack = QStackedWidget()
            self.stack.addWidget(self.table)
            self.drones_page = drones_view.build_view(win, self.drones)
            self.stack.addWidget(self.drones_page)
            self.trackers_page = trackers_view.build_view()
            self.stack.addWidget(self.trackers_page)
            root.addWidget(self.stack, 1)
            self.auracast = build_auracast_list()
            root.addWidget(self.auracast)
            self.tracker_note = QLabel(bt_trackers.NOTE + " " + bt_memory.TRACKER_HELP)
            self.tracker_note.setWordWrap(True)
            self.tracker_note.setStyleSheet("font-size: 10pt; color: #9e9e9e;")
            root.addWidget(self.tracker_note)
            if self.recovered:
                n = len(self.log.nets)
                self.sync_context(f"Recovered {n} address{'es' if n != 1 else ''} from a walk that did not finish. "
                                  "Save log to keep them, or start a scan (it saves these first).")

        def show_drones(self, on):
            """Swap the device table for the Drones list and back; the scan carries on either way."""
            if on:
                self.trackers_btn.setChecked(False)
            self.stack.setCurrentWidget(self.drones_page if on else self.table)
            self.tracker_note.setVisible(not on)
            self.show_pick()
            self.drones_btn.setText("Devices" if on else "Drones")
            if on:
                if self.last_snap:
                    self.drones.feed(self.last_snap)
                self.drones_page.refresh_style()
                self.drones_page.refresh()
                self.drones_page.table.setFocus()
            else:
                self.drones.clear()
                self.drones_page.refresh()

        def show_trackers(self, on):
            """Swap the device table for the Trackers list and back; the scan carries on either way."""
            if on:
                self.drones_btn.setChecked(False)
            self.stack.setCurrentWidget(self.trackers_page if on else self.table)
            self.tracker_note.setVisible(not on)
            self.trackers_btn.setText("Devices" if on else "Trackers")
            if on:
                self.fill_trackers()
                self.trackers_page.table.setFocus()

        def fill_trackers(self):
            if self.trackers_btn.isChecked() and self.last_snap:
                self.trackers_page.show_rows(self.near.rows(time.time(), self.memory.is_mine))

        def use_memory(self, loaded):
            """The file has been read. Anything heard in the moment before it arrived is kept."""
            for addr, entry in self.memory.entries.items():
                loaded.entries.setdefault(addr, entry)
            loaded.dirty = self.memory.dirty
            self.memory = loaded

        def check_cleared(self):
            """Clear local data in Settings removed the file: forget what is held here too."""
            if self.cleared != bt_memory.cleared():
                self.cleared = bt_memory.cleared()
                self.memory.clear()
                self.drones.clear()
                self.drones_page.refresh()
                self.travel.clear()
                self.near.clear()
                self.fill_trackers()
                self.session_start = time.time()

        def save_memory(self, wait=False):
            """Write the memory file: in the background while scanning, at once when stopping. The memory is only
            counted as saved once the write has reached disk, so a failed background write stays dirty and the
            next due() tries it again; a late older write never overwrites newer saved state."""
            self.check_cleared()
            memory = self.memory
            rev, text = memory.prepare_save(time.time())
            path = bt_memory.memory_path()
            if wait:
                bt_memory.commit(rev, text, path, memory)
            else:
                threading.Thread(target=bt_memory.commit, args=(rev, text, path, memory),
                                 daemon=True).start()

        def _menu_target_at(self, pos):
            """The menu for a Bluetooth device row: mark as mine / not mine (only when the address is one that can
            be remembered and has been seen before), copy its address, copy its name."""
            r = self.table.rowAt(pos.y())
            if not (0 <= r < len(self.row_info)):
                return None
            addr, kind, name = self.row_info[r]
            self._menu_pick = (addr, kind, name)
            can = bool(bt_memory.rememberable(kind) and self.memory.known(addr) is not None)
            return ("bt_dev", {"can_mine": can, "is_mine": bool(self.memory.is_mine(addr)),
                               "addr": bool(addr), "name": bool(name)})

        def _menu_do(self, item_id):
            pick = getattr(self, "_menu_pick", None)
            if not pick:
                return
            addr, _kind, name = pick
            if item_id == "mine":
                self.picked = pick
                self.toggle_mine()
            elif item_id == "copy_addr":
                win.copy_text(addr, "Address copied.")
            elif item_id == "copy_name":
                win.copy_text(name, "Name copied.")

        def pick_row(self, row, _column):
            if 0 <= row < len(self.row_info):
                self.picked = self.row_info[row]
                self.show_pick()

        def show_pick(self):
            if not self.picked:
                return
            addr, kind, name = self.picked
            can = bt_memory.rememberable(kind) and self.memory.known(addr) is not None
            mine = self.memory.is_mine(addr)
            self.pick_line.setText(bt_memory.pick_line(addr, kind, name, mine))
            self.mine.setText("Not mine" if mine else "Mark as mine")
            self.mine.setEnabled(can)
            self.pick_line.show()
            self.mine.show()
            self.ring.setVisible(bool(self.ring_candidate()))

        def ring_candidate(self):
            if self.drones_btn.isChecked() or self.cleared != bt_memory.cleared():
                return None
            return tracker_ring.candidate(self.picked, self.last_snap, self.memory, time.time(), ADAPTER)

        def ring_tracker(self):
            from PyQt6.QtWidgets import QMessageBox

            def confirm(prompt):
                buttons = QMessageBox.StandardButton
                return QMessageBox.question(self, "Ring my tracker", prompt, buttons.Yes | buttons.No,
                                            buttons.No) == buttons.Yes

            self.ring.setEnabled(False)
            try:
                self.detail.setText(tracker_ring.ring(self.ring_candidate, confirm, win.activity.add))
            finally:
                self.ring.setEnabled(True)
                self.show_pick()

        def toggle_mine(self):
            if not self.picked:
                return
            addr = self.picked[0]
            if self.memory.set_mine(addr, not self.memory.is_mine(addr)):
                self.save_memory()
                win.activity.add("Bluetooth: an address was marked as yours" if self.memory.is_mine(addr)
                                 else "Bluetooth: an address is no longer marked as yours")
            self.show_pick()
            if self.last_snap:
                self.fill_table(self.last_snap)
            self.sync_context()

        def show_places(self, rail_on, tpv):
            """The line about the several-places check, and the banner when an address has met the rule."""
            flagged = self.travel.flagged(self.memory)
            self.places_line.setText(bt_memory.places_note(rail_on, tpv, bool(self.feed), len(self.travel.tallies),
                                                           len(flagged)))
            text = bt_memory.banner_text(flagged)
            mode = "light" if getattr(win, "theme", "dark") == "light" else "dark"
            if mode != self.banner_mode:                             # readable on both themes
                self.banner_mode, tok = mode, style.TOKENS[mode]
                self.banner.setStyleSheet(f"font-size: 12pt; color: {tok['text']}; background: {tok['row']}; "
                                          f"border: 2px solid {tok['accent2']}; padding: 4px;")
            if text != self.banner.text():
                self.banner.setText(text)
            self.banner.setVisible(bool(text))

        def showEvent(self, event):
            super().showEvent(event)
            self.sync_context()
            self.context_timer.start(3000)

        def hideEvent(self, event):
            super().hideEvent(event)
            self.context_timer.stop()

        def sync_context(self, note=None):
            """Logging with position is only offered while the GPS rail is on; the line says where things stand."""
            rail_on = position.gps_rail_on(getattr(win, "snap", None))
            self.drive.setVisible(rail_on)
            self.export.setVisible(rail_on or bool(self.log.nets))
            logging = rail_on and self.drive.isChecked()
            # The position is asked for while logging or scanning; with the rail off there is none to ask for.
            tpv = position.current(win) if (logging or self.feed) else None
            self.log_line.setText(note or log_note(rail_on, logging, tpv, len(self.log.nets)))
            self.check_cleared()
            self.ring.setVisible(bool(self.ring_candidate()))
            self.show_places(rail_on, tpv)
            self.fill_trackers()                                    # one that has gone quiet stops counting as near
            return logging, tpv

        def save_log(self):
            if not self.log.nets:
                self.sync_context("Nothing to save yet: nothing has been heard with a GPS fix.")
                return
            path = self.log.save()
            self.recovered = False
            BtLog.clear_recovery()                                  # on disk for keeps now, not just a checkpoint
            self.sync_context(f"Saved {len(self.log.nets)} addresses to {path} (private).")
            win.activity.add(f"Bluetooth log saved: {os.path.basename(path)}")

        def toggle(self):
            self.stop() if (self.feed or self.waiting) else self.start()

        def start(self, resuming=False):
            if not adapter_available():
                self.state.setText("The internal Bluetooth radio is not there.")
                self.detail.setText("Switch the USB rail on, wait a few seconds, then try again.")
                return
            try:
                self.feed = Feed(args=scan_args(), parse=parse_snapshot)
            except OSError as exc:
                self.state.setText("Could not start the scan.")
                self.detail.setText(str(exc))
                return
            self.waiting = 0.0
            self.timer.start(1000)
            self.go.setText("Stop scan")
            self.state.setText("Listening...")
            if resuming == "again":                                 # logging a walk: same log, next ten minutes
                self.detail.setText("Still logging with position, so the scan started again by itself. Nothing "
                                    "is sent. Untick Log with position, or press Stop, to end it.")
                win.activity.add("Bluetooth scan started again (logging with position)")
                return
            if resuming:                                            # same scan: keep the list and the log
                self.detail.setText("The Bluetooth radio restarted itself and the scan has carried on. Nothing is "
                                    f"sent; it stops by itself after {SECONDS // 60} minutes.")
                win.activity.add("Bluetooth scan carried on after the radio restarted")
                return
            if self.log.nets:                                       # a recovered walk still in memory: keep it safe
                self.save_log()
            self.log, self.saved_at, self.resumes = BtLog(), time.time(), 0   # first timed save: five minutes on
            self.recovered, self.checkpointed_at = False, time.time()
            self.session_start = time.time()                        # "new" means first heard from here on
            self.detail.setText("Devices appear as they are heard. Nothing is sent; the scan stops by itself after "
                                f"{SECONDS // 60} minutes.")
            win.activity.add("Bluetooth scan started")

        def stop(self, why="Bluetooth scan is off."):
            self.timer.stop()
            self.waiting = 0.0
            if self.feed:
                self.feed.stop()
                self.feed = None
            self.go.setText("Start scan")
            self.state.setText(why)
            if self.log.nets:
                self.save_log()
            if self.memory.dirty:
                self.save_memory(wait=True)                         # the app may be closing: do not leave it to a thread
            win.activity.add("Bluetooth scan stopped")

        def leaving(self):
            if self.feed:
                self.stop()

        def tick(self):
            if self.waiting:                                        # the radio restarted: carry on when it is back
                step = resume_step(self.resumes, time.time() - self.waiting, adapter_ready())
                if step == "start":
                    self.start(resuming=True)
                elif step == "stop":
                    self.stop("The scan stopped.")
                    self.detail.setText(stop_reason("broken pipe"))
                return
            done = bool(self.feed) and self.feed.finished()     # asked first, so its last snapshots are not missed
            snaps = self.feed.records() if self.feed else []
            for snap in snaps:
                publish_beacons(snap)
                if self.drones_btn.isChecked():
                    self.drones.feed(snap)
            if snaps:
                self.show_snapshot(snaps[-1])
            if done and not snaps:
                error, code = self.feed.problem(), self.feed.exit_code()
                if radio_restarted(error) and self.resumes < RESUME_LIMIT:
                    self.resumes += 1
                    self.feed, self.waiting = None, time.time()
                    self.state.setText("The Bluetooth radio restarted itself.")
                    self.detail.setText("It comes back in a few seconds and the scan carries on by itself.")
                    win.activity.add("Bluetooth radio restarted during the scan")
                    return
                logging, _tpv = self.sync_context()
                if scan_again(error, logging, code):
                    if self.log.nets:
                        self.save_log()                             # each ten minutes is on disk before the next
                    self.feed, self.resumes = None, 0
                    self.start(resuming="again")
                    return
                self.stop("The scan stopped." if error else "The scan finished.")
                self.detail.setText(stop_reason(error) if error else
                                    f"It ran its {SECONDS // 60} minutes. Press Start scan to listen again.")

        def fill_table(self, snap):
            rows = device_rows(snap, memory=self.memory, travel=self.travel, session_start=self.session_start)
            self.heard = len(rows)
            self.row_info = [(d["addr"], d.get("kind") or "", d.get("name") or "") for d in snap["devices"]]
            flock_hits = flock_view.check_ble(win, snap["devices"], snap.get("t"))      # empty while the watch is off
            self.table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                hit = flock_hits.get(snap["devices"][r].get("addr"))
                for c, (_, key) in enumerate(COLUMNS):
                    text = row[key]
                    if key == "what" and hit:
                        text = flock_view.mark(hit) + ("" if text == "-" else ", " + text)
                    item = QTableWidgetItem(text)
                    if key == "known":
                        item.setToolTip(known_tooltip(snap["devices"][r], self.travel))
                    elif key == "what" and hit:
                        item.setToolTip(flock_view.tip(hit))
                    elif key == "what":
                        tip = "\n\n".join(t for t in (tracker_tip(snap["devices"][r]),
                                                      advert_tip(snap["devices"][r])) if t)
                        if tip:
                            item.setToolTip(tip)
                    self.table.setItem(r, c, item)
            self.auracast.update_from(snap["devices"])

        def show_snapshot(self, snap):
            self.check_cleared()
            self.last_snap = snap
            self.memory.see_snapshot(snap)
            self.near.feed(snap)
            self.fill_trackers()
            if self.memory.due(time.time()):
                self.save_memory()
            logging, tpv = self.sync_context()
            self.travel.add(snap, tpv)                              # notes nothing without a usable fix
            now_told = time.time()
            for tally in self.travel.to_tell(self.memory):
                if should_tell(self._bt_told, tally.get("addr"), now_told):
                    win.notify_user(*bt_memory.describe(tally))
            for addr, facts in self.travel.trackers_to_tell(self.memory):
                if should_tell(self._bt_told, addr, now_told):
                    win.notify_user(*bt_memory.describe_tracker(addr, facts))
            self.show_places(position.gps_rail_on(getattr(win, "snap", None)), tpv)
            self.fill_table(snap)
            self.state.setText("Listening: " + summary(snap))
            if logging and position.good_fix(tpv):
                self.log.add(snap, tpv)
                self.sync_context()
                if self.log.nets and time.time() - self.checkpointed_at > survey.CHECKPOINT_EVERY:
                    self.checkpointed_at = time.time()      # a crash now loses seconds, not the whole walk
                    self.log.checkpoint()
                if time.time() - self.saved_at > SAVE_EVERY and self.log.nets:   # keep what a long walk has gathered
                    self.saved_at = time.time()
                    self.save_log()

    return Page()
