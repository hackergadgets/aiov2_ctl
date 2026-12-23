"""The LoRaWAN page of the LoRa tab (#478): what LoRaWAN devices nearby send in the open. Receive only.

The radio work is `aiov2_ctl --lorawan` in its own process, so it puts the mesh back even if this app goes away."""
import json
import subprocess
import threading
from datetime import datetime

from ops_agent import lorawan

COLUMNS = ("Address", "Operator", "Frames", "Counter", "Port", "SF", "RSSI / SNR", "Last heard")
LIMITS = "Payloads stay encrypted and no keys are used. Only the open header is read."
ASK = ("Meshtastic has the LoRa radio. Pause it while this listens? You will not receive or send mesh messages until "
       "you stop. It is started again after.")


def command(region, channel, sf, down, yes=False):
    out = ["aiov2_ctl", "--lorawan", "--live", "--with-deveui", "--seconds", "86400", "--region", region,
           "--channel", str(channel), "--sf", str(sf)]
    return out + ["--down"] * bool(down) + ["--yes"] * bool(yes)


def device_rows(devices):
    """Table rows, most frames first."""
    return [(d["dev_addr"], d["operator"] or f"NetID {d['net_id'] or 'none'}", str(d["frames"]), str(d["counter"]),
             "-" if d["port"] is None else str(d["port"]), str(d["sf"]), f"{d['rssi']:g} dBm  {d['snr']:+g} dB", d["time"])
            for d in sorted(devices.values(), key=lambda d: -d["frames"])]


class Listener:
    """One run of the command, read on its own thread. `tell` gets each event, and {"event": "ended"} exactly once."""

    def __init__(self, argv, tell, popen=None):
        self.tell, self.proc, self.stopped, self.lock = tell, None, False, threading.Lock()
        threading.Thread(target=self._run, args=(argv, popen), daemon=True).start()

    def _run(self, argv, popen):
        code = None
        try:
            with self.lock:
                if not self.stopped:
                    # Its own session: closing the app must not take it down halfway through putting the mesh back.
                    self.proc = (popen or subprocess.Popen)(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                                                text=True, start_new_session=True)
            if self.proc is not None:
                for line in self.proc.stdout:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        self.tell(event)
                code = self.proc.wait()
        except OSError:
            self.tell({"event": "error", "text": "The listener could not be started"})
        self.tell({"event": "ended", "code": code})

    def stop(self):
        with self.lock:
            self.stopped = True
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()


def build_page(win, listener=Listener):
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
                                 QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

    class Signals(QObject):
        event = pyqtSignal(object, object)

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.log, self.run, self.stopping, self.wants_mesh, self.words = lorawan.Log(), None, False, False, ""
            self.where, self.changed = "", False
            self.signals = Signals()
            self.signals.event.connect(self.on_event)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            root = QVBoxLayout(self)
            root.setContentsMargins(6, 4, 6, 4)
            root.setSpacing(4)
            row = QHBoxLayout()
            self.region, self.way, self.channel, self.sf = (QComboBox() for _ in range(4))
            for key, facts in lorawan.REGIONS.items():
                self.region.addItem(facts[0], key)
            self.way.addItem("Devices sending", False)
            self.way.addItem("Networks answering", True)
            for box, name in ((self.region, "Region"), (self.way, "Direction"), (self.channel, "Channel"),
                              (self.sf, "Spreading factor")):
                box.setAccessibleName(name)
                row.addWidget(box, 1)
            self.go = QPushButton("Listen")
            self.go.clicked.connect(self.toggle)
            self.save = QPushButton("Save list")
            self.save.setToolTip("A private file with the addresses and frames. Device identities (DevEUI) are left out.")
            self.save.clicked.connect(self.export)
            row.addWidget(self.go)
            row.addWidget(self.save)
            root.addLayout(row)
            self.status, self.limit, self.count = QLabel(""), QLabel(""), QLabel("")
            self.status.setStyleSheet("font-size: 14pt; font-weight: bold;")
            for label in (self.status, self.count, self.limit):
                label.setWordWrap(True)
                root.addWidget(label)
            self.table = QTableWidget(0, len(COLUMNS))
            self.table.setAccessibleName("Devices heard")
            self.table.setHorizontalHeaderLabels(COLUMNS)
            self.table.verticalHeader().setVisible(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            root.addWidget(self.table, 3)
            self.feed = QPlainTextEdit()
            self.feed.setAccessibleName("Frames heard, newest first")
            self.feed.setReadOnly(True)
            self.feed.setStyleSheet("font-size: 11pt;")
            root.addWidget(self.feed, 2)
            self.region.activated.connect(self.fill)
            self.way.activated.connect(self.fill)
            self.channel.activated.connect(self.show_limit)
            self.sf.activated.connect(self.show_limit)
            self.fill()
            self.show_state("Not listening.")

        def picked(self):
            return self.region.currentData(), self.channel.currentData(), self.sf.currentData(), self.way.currentData()

        def fill(self, *_):
            region, down = self.region.currentData(), self.way.currentData()
            slots = lorawan.plan(region, down, "all")
            self.channel.clear()
            self.sf.clear()
            for mhz in dict.fromkeys(s[0] for s in slots):
                self.channel.addItem(f"{mhz:g} MHz", mhz)
            self.channel.addItem("All channels in turn", "all")
            self.sf.addItem("All SF in turn", "all")
            for sf in dict.fromkeys(s[1] for s in slots):
                self.sf.addItem(f"SF{sf}", sf)
            self.show_limit()

        def show_limit(self, *_):
            region, channel, sf, down = self.picked()
            self.limit.setText(lorawan.coverage(lorawan.plan(region, down, channel, sf)) + " " + LIMITS)

        def show_state(self, words):
            self.status.setText(words)
            busy = self.run is not None
            self.go.setText("Stopping" if self.stopping else "Stop" if busy else "Listen")
            self.go.setEnabled(not self.stopping)
            for box in (self.region, self.way, self.channel, self.sf):
                box.setEnabled(not busy)
            self.save.setEnabled(bool(self.log.heard))
            self.count.setText(self.log.summary())

        def toggle(self):
            if self.run is not None:
                self.stop()
            else:
                self.start()

        def start(self, yes=False):
            self.log, self.wants_mesh, self.words, self.stopping, self.changed = lorawan.Log(), False, "", False, True
            self.run = token = object()

            def tell(event):
                try:
                    self.signals.event.emit(token, event)
                except RuntimeError:                    # the page has gone
                    pass
            self.listener = listener(command(*self.picked(), yes), tell)
            self.timer.start(1000)
            self.show_state("Starting...")

        def stop(self):
            if self.run is not None and not self.stopping:
                self.stopping = True
                self.listener.stop()
                self.show_state("Stopping, and putting the radio back as it was...")

        def on_event(self, token, event):
            if token is not self.run:
                return
            kind = event.get("event")
            if kind == "frame":
                self.log.add(event["frame"])
                self.changed = True
            elif kind in ("bad", "other"):
                setattr(self.log, kind, getattr(self.log, kind) + 1)
            elif kind == "tuned" and not self.stopping:
                self.show_state(f"Listening on {event['mhz']:g} MHz at SF{event['sf']}")
            elif kind == "mesh":
                self.wants_mesh = True
            elif kind in ("error", "note"):
                self.words = event["text"].rstrip(".") + "."
            elif kind == "ended":
                self.run, self.stopping = None, False
                self.timer.stop()
                self.refresh()
                self.show_state(self.words or "Not listening.")
                if self.wants_mesh and self.isVisible() and win.ask(ASK) and self.run is None:
                    self.start(yes=True)
                elif self.wants_mesh and self.run is None:
                    self.show_state("Not listening. Meshtastic keeps the radio.")

        def tick(self):
            self.stop_if_left()
            self.refresh()

        def refresh(self):
            self.count.setText(self.log.summary())
            self.save.setEnabled(bool(self.log.heard))
            if not self.changed:
                return
            self.changed = False
            chosen = self.table.item(self.table.currentRow(), 0)
            chosen = chosen.text() if chosen else None
            rows = device_rows(self.log.devices)[:200]
            self.table.setRowCount(len(rows))
            for r, cells in enumerate(rows):
                for c, text in enumerate(cells):
                    self.table.setItem(r, c, QTableWidgetItem(text))
                if cells[0] == chosen:
                    self.table.selectRow(r)
            self.feed.setPlainText("\n".join(lorawan.frame_line(f) for f in reversed(self.log.frames)))

        def export(self):
            from ops_agent import preferences
            path = preferences.export_private(f"lorawan-{datetime.now():%Y%m%d-%H%M%S}",
                                              {"region": self.region.currentData(), **self.log.export()})
            win.say(f"Saved to {path}" if path else "It could not be saved.")

        def stop_if_left(self):
            """Leaving the LoRa tab stops it, so the mesh is never left off unnoticed. Its other pages do not."""
            tabs = self.parentWidget()
            while tabs is not None and tabs.objectName() != "subtabs":
                tabs = tabs.parentWidget()
            if tabs is None or not tabs.isVisible():
                self.stop()

    return Page()
