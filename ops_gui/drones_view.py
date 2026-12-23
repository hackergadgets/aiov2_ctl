"""In-memory display of unverified Remote ID, from the Bluetooth scan and the Wi-Fi survey."""
import time

from ops_agent import bleadv, remoteid

STALE = 15
MAX_ROWS = 128
AGE_OUT = 120                            # seconds without a broadcast before a drone leaves the list and the map
COLUMNS = (("ID", "id"), ("Type", "type"), ("Status", "status"), ("Height", "height"), ("Drone at", "pos"),
           ("Reported ground point", "op_pos"), ("Point type", "op_type"), ("Signal", "signal"),
           ("Over", "over"), ("Heard", "age"))
EMPTY = "No recent Remote ID in the available Bluetooth or Wi-Fi readings. Reports are unverified."


def _words(value):
    return str(value).replace("_", " ") if value not in (None, "") else "-"


def valid_point(lat, lon):
    return (type(lat) in (int, float) and type(lon) in (int, float)
            and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0))


def coord_text(lat, lon):
    if not valid_point(lat, lon):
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
        "status": "stale" if rec.get("stale") else _words(rec.get("status")),
        "height": "-" if height is None else f"{height:.0f} m",
        "pos": coord_text(rec.get("lat"), rec.get("lon")),
        "op_pos": coord_text(rec.get("operator_lat"), rec.get("operator_lon")),
        "op_type": _words(rec.get("operator_location_type")),
        "signal": "-" if rssi is None else f"{rssi} dBm",
        "over": {"ble": "Bluetooth", "wifi": "Wi-Fi"}.get(rec.get("transport"), "-"),
        "age": age_text(now, rec.get("last_seen")),
    }


def current(tracker, max_age=AGE_OUT):
    """The records heard within max_age, newest first."""
    now = tracker.clock()
    return sorted((r for r in tracker.records(max_age_s=max_age) if r["last_seen"] <= now),
                  key=lambda r: -r["last_seen"])


def map_marks(records):
    """[(label, drone (lat, lon) or None, operator (lat, lon) or None)] for the map; records with neither are left
    off. Ground points may be a fixed or takeoff point."""
    out = []
    for r in records:
        drone = (r["lat"], r["lon"]) if valid_point(r.get("lat"), r.get("lon")) else None
        op = ((r["operator_lat"], r["operator_lon"])
              if valid_point(r.get("operator_lat"), r.get("operator_lon")) else None)
        if drone or op:
            out.append((r.get("serial") or r.get("source") or "drone", drone, op))
    return out


def summary(records):
    n = len(records)
    return "No drones heard." if not n else ("1 drone heard." if n == 1 else f"{n} drones heard.")


class Drones:
    """The tracker the Bluetooth and Survey pages feed, and what their lists and the map read from it."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self._received = None
        self.tracker = remoteid.DroneTracker(clock=lambda: self.clock() if self._received is None else self._received)
        self._latest = {}

    def clear(self):
        self.tracker.drones.clear()
        self._latest.clear()

    def feed(self, snap):
        now = self.clock()
        count = 0
        for dev in (snap or {}).get("devices") or ():
            if not isinstance(dev, dict) or not isinstance(dev.get("service_data"), dict):
                continue
            source = dev.get("addr")
            payload = dev["service_data"].get(remoteid.BLE_SERVICE_UUID)
            if not isinstance(source, str) or not isinstance(payload, (str, bytes)):
                continue
            recent = dev.get("advertisements")
            if recent:
                # Service data is cumulative. A later unrelated packet cannot date an old position.
                if not isinstance(recent, list) or not isinstance(recent[0], str) or len(recent[0]) > 1024:
                    continue
                try:
                    latest = bleadv.fields(bytes.fromhex(recent[0]))
                    body = bytes.fromhex(payload) if isinstance(payload, str) else payload
                except ValueError:
                    continue
                if not any(tag == 0x16 and data.startswith(b"\xfa\xff" + body) for tag, data in latest):
                    continue
            stamp = dev.get("last", snap.get("t", now))
            if type(stamp) not in (int, float) or not now - AGE_OUT <= stamp <= now + 1:
                continue
            # Device snapshots retain the last service payload across unrelated advertisements.
            if self._latest.get(source) == payload:
                continue
            previous = self.tracker.drones.get(source)
            if previous and stamp < previous["last_seen"]:
                continue
            self._received = min(stamp, now)
            try:
                if remoteid.feed_ble_devices(self.tracker, [dev]):
                    self._latest[source] = payload
                    count += 1
            finally:
                self._received = None
        self.records()
        return count

    def feed_wifi(self, snap):
        """Take the Remote ID senders of one Survey snapshot. Returns how many had something new."""
        now, count = self.clock(), 0
        for dev in (snap or {}).get("remote_id") or ():
            stamp = dev.get("last") if isinstance(dev, dict) else None
            if type(stamp) not in (int, float) or not now - AGE_OUT <= stamp <= now + 1:
                continue
            previous = self.tracker.drones.get(dev.get("addr")) if isinstance(dev.get("addr"), str) else None
            if previous and stamp <= previous["last_seen"]:
                continue                                    # the same broadcast, listed again
            self._received = min(stamp, now)
            try:
                count += remoteid.feed_wifi_survey(self.tracker, [dev])
            finally:
                self._received = None
        self.records()
        return count

    def records(self):
        recs = current(self.tracker)[:MAX_ROWS]
        now = self.clock()
        keep = {r["source"] for r in recs}
        for key in self.tracker.drones.keys() - keep:
            del self.tracker.drones[key]
            self._latest.pop(key, None)
        for r in recs:
            r["stale"] = now - r["last_seen"] > STALE
            for field, keys in (("position_time", ("lat", "lon", "height_m", "status")),
                                ("system_seen", ("operator_lat", "operator_lon", "operator_location_type"))):
                stamp = r.get(field)
                if stamp is not None and not 0 <= now - stamp <= STALE:
                    r["stale"] = True
                    for key in keys:
                        r[key] = None
        return recs


def shared(win):
    """The one Drones for the window, made on first use. The map reads its records through win.drone_records."""
    drones = getattr(win, "drones", None)
    if not isinstance(drones, Drones):
        drones = win.drones = Drones()
        win.drone_records = drones.records
    return drones


def build_view(win, drones):
    """The list widget. Call refresh() each scan tick; it also ages rows out between snapshots."""
    from PyQt6.QtCore import Qt, QTimer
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
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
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

        def showEvent(self, event):
            super().showEvent(event)
            self.refresh_style()
            self.refresh()
            self.timer.start(1000)

        def hideEvent(self, event):
            self.timer.stop()
            super().hideEvent(event)

        def refresh_style(self):
            tok = style.TOKENS["light" if getattr(win, "theme", "dark") == "light" else "dark"]
            self.note.setStyleSheet(f"font-size: 11pt; color: {tok['muted']};")
            self.table.setStyleSheet(f"QTableWidget::item:selected {{ background: {tok['accent']}; "
                                     f"color: {tok['bg']}; }}")

        def refresh(self, now=None):
            recs = self.drones.records()
            now = self.drones.clock() if now is None else now
            picked = self.keys[self.table.currentRow()] if 0 <= self.table.currentRow() < len(self.keys) else None
            self.keys = [r["source"] for r in recs]
            self.note.setText(summary(recs) + " Unverified reports. Positions expire after 15 s." if recs else EMPTY)
            self.table.setRowCount(len(recs))
            for r, rec in enumerate(recs):
                cells = row_cells(rec, now)
                for c, (_, key) in enumerate(COLUMNS):
                    item = QTableWidgetItem(cells[key])
                    self.table.setItem(r, c, item)
            if picked in self.keys:                                  # keep the highlight on the same drone
                self.table.selectRow(self.keys.index(picked))
            return recs

        def row_texts(self):
            return [[self.table.item(r, c).text() for c in range(len(COLUMNS))] for r in range(self.table.rowCount())]

    return View()
