"""
The Drones view: drones broadcasting Remote ID (ASTM F3411 / ASD-STAN Open Drone ID) near you, heard passively.

It lives inside the Bluetooth page as a sub-view, because the passive Bluetooth scan already hears the 0xFFFA
service data that carries the messages; nothing extra is switched on and nothing is sent. Each snapshot from the
scan goes through ops_agent.remoteid.feed_ble_devices (the same loop `aiov2_ctl --remote-id` uses) into one
DroneTracker, and this view lists what it holds: one row per drone, with its ID, type, status, height, its position,
the operator's position and ID, the signal and how long ago it was heard. A drone not heard for AGE_OUT seconds
drops off the list and off the map.

Wi-Fi Remote ID (vendor elements in beacons, OUI FA:0B:BC) is a follow-up: the survey snapshots only carry
summaries, not the raw information elements, so it needs the monitor-mode capture to hand those over.

The helpers at the top are pure so they can be tested without a radio or a screen. The row list is a table moved
with the arrow keys / trackball; there is nothing to tap.
"""
import time

from ops_agent import remoteid

AGE_OUT = 120                            # seconds without a broadcast before a drone leaves the list and the map
COLUMNS = (("ID", "id"), ("Type", "type"), ("Status", "status"), ("Height", "height"), ("Drone at", "pos"),
           ("Operator at", "op_pos"), ("Operator ID", "op_id"), ("Signal", "signal"), ("Heard", "age"))
EMPTY = "No drone Remote ID broadcasts heard. Start the Bluetooth scan; drones show here as they are heard."


def _words(value):
    return str(value).replace("_", " ") if value not in (None, "") else "-"


def coord_text(lat, lon):
    if lat is None or lon is None:
        return "-"
    return f"{lat:.5f}, {lon:.5f}"


def age_text(now, then):
    if then is None:
        return "-"
    s = max(0, int(now - then))
    return f"{s} s ago" if s < 60 else f"{s // 60} min ago"


def row_cells(rec, now=None):
    """{column key: text} for one DroneTracker record."""
    now = time.time() if now is None else now
    height = rec.get("height_m")
    rssi = rec.get("rssi")
    return {
        "id": rec.get("serial") or rec.get("source") or "?",
        "type": _words(rec.get("ua_type")),
        "status": _words(rec.get("status")),
        "height": "-" if height is None else f"{height:.0f} m",
        "pos": coord_text(rec.get("lat"), rec.get("lon")),
        "op_pos": coord_text(rec.get("operator_lat"), rec.get("operator_lon")),
        "op_id": rec.get("operator_id") or "-",
        "signal": "-" if rssi is None else f"{rssi} dBm",
        "age": age_text(now, rec.get("last_seen")),
    }


def current(tracker, max_age=AGE_OUT):
    """The records heard within max_age, newest first."""
    return sorted(tracker.records(max_age_s=max_age), key=lambda r: -r["last_seen"])


def map_marks(records):
    """[(label, drone (lat, lon) or None, operator (lat, lon) or None)] for the map; records with neither are left
    off. The map draws a line from the operator to the drone when it has both."""
    out = []
    for r in records:
        drone = (r["lat"], r["lon"]) if r.get("lat") is not None and r.get("lon") is not None else None
        op = ((r["operator_lat"], r["operator_lon"])
              if r.get("operator_lat") is not None and r.get("operator_lon") is not None else None)
        if drone or op:
            out.append((r.get("serial") or r.get("source") or "drone", drone, op))
    return out


def summary(records):
    n = len(records)
    return "No drones heard." if not n else ("1 drone heard." if n == 1 else f"{n} drones heard.")


class Drones:
    """The tracker the Bluetooth page feeds, and what the view and the map read from it."""

    def __init__(self, clock=time.time):
        self.tracker = remoteid.DroneTracker(clock=clock)
        self.clock = clock

    def feed(self, snap):
        return remoteid.feed_ble_devices(self.tracker, (snap or {}).get("devices") or [])

    def records(self):
        recs = current(self.tracker)
        # Forget what has aged out so a long scan does not keep every drone ever heard.
        keep = {r["source"] for r in recs}
        for key in [k for k in self.tracker.drones if k not in keep]:
            del self.tracker.drones[key]
        return recs


def build_view(win, drones):
    """The list widget. Call refresh() each scan tick; it also ages rows out between snapshots."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import (QAbstractItemView, QHeaderView, QLabel, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout, QWidget)

    from . import style

    class View(QWidget):
        def __init__(self):
            super().__init__()
            self.drones = drones
            self.keys = []
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(3)
            self.note = QLabel(EMPTY)
            self.note.setWordWrap(True)
            self.note.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            root.addWidget(self.note)
            self.table = QTableWidget(0, len(COLUMNS))
            self.table.setHorizontalHeaderLabels([title for title, _ in COLUMNS])
            self.table.verticalHeader().setVisible(False)
            self.table.verticalHeader().setDefaultSectionSize(24)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            # Whole rows, one at a time: the arrow keys and the trackball move the highlight down the list.
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            for c in range(len(COLUMNS)):
                self.table.horizontalHeader().setSectionResizeMode(
                    c, QHeaderView.ResizeMode.Stretch if c == 0 else QHeaderView.ResizeMode.ResizeToContents)
            root.addWidget(self.table, 1)
            self.refresh_style()

        def refresh_style(self):
            tok = style.TOKENS["light" if getattr(win, "theme", "dark") == "light" else "dark"]
            self.table.setStyleSheet(f"QTableWidget::item:selected {{ background: {tok['accent']}; "
                                     f"color: {tok['bg']}; }}")

        def refresh(self, now=None):
            recs = self.drones.records()
            now = self.drones.clock() if now is None else now
            picked = self.keys[self.table.currentRow()] if 0 <= self.table.currentRow() < len(self.keys) else None
            self.keys = [r["source"] for r in recs]
            self.note.setText(summary(recs) if recs else EMPTY)
            self.table.setRowCount(len(recs))
            for r, rec in enumerate(recs):
                cells = row_cells(rec, now)
                for c, (_, key) in enumerate(COLUMNS):
                    item = QTableWidgetItem(cells[key])
                    if key == "id" and rec.get("self_id"):
                        item.setToolTip(rec["self_id"])
                    self.table.setItem(r, c, item)
            if picked in self.keys:                                  # keep the highlight on the same drone
                self.table.selectRow(self.keys.index(picked))
            return recs

        def row_texts(self):
            return [[self.table.item(r, c).text() for c in range(len(COLUMNS))] for r in range(self.table.rowCount())]

    return View()
