"""GPS > Sun and places (#532): sunrise, sunset and moon phase here, and saved places nearest first.

Worked out on the uConsole from the current fix; nothing is fetched or sent. Without a live fix it says so and
clears the times and distances, so an old answer is never taken for a current one. The text helpers at the top are
pure so they can be tested without a screen.
"""
import time
from datetime import datetime, timedelta, timezone

from ops_agent import daylight, favourites
from ops_agent.gnss_watch import parse_gps_time

from .gps_track import distance_text, favourite_places, read_waypoints_status

NO_FIX_SUN = "No GPS fix, so sunrise and sunset are not known here."
NO_FIX_PLACES = "No GPS fix, so there are no distances to show."
READ_ROWS = 2000            # the newest saved waypoints considered
SHOW_ROWS = 100             # the nearest places listed
REFRESH_MS = 2000


def fix_time(tpv):
    """The time to use with a fix, as an aware UTC datetime. The receiver's own time comes first, because the
    uConsole's clock can be wrong after a flat battery."""
    stamp = parse_gps_time((tpv or {}).get("time"))
    return datetime.fromtimestamp(time.time() if stamp is None else stamp, timezone.utc)


def local_day(now, zone=None):
    """The midnights either side of `now`, in the given time zone or the uConsole's own."""
    first = now.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    second = first + timedelta(days=1)
    # Attach the zone to each midnight separately, as a clock change can fall between them.
    if zone is None:
        return first.astimezone(), second.astimezone()
    return first.replace(tzinfo=zone), second.replace(tzinfo=zone)


def sun_text(day, zone=None):
    """The day's sunrise, sunset and length of daylight, or a plain statement that there is none."""
    if day["state"] == "up":
        return "The sun does not set today."
    if day["state"] == "down":
        return "The sun does not rise today."

    def clock(times):
        # Rounded to the nearest minute, as printed tables are.
        return " and ".join((t + timedelta(seconds=30)).astimezone(zone).strftime("%H:%M") for t in times)

    rise = f"Sunrise {clock(day['rises'])}" if day["rises"] else "No sunrise today"
    down = f"Sunset {clock(day['sets'])}" if day["sets"] else "No sunset today"
    hours, minutes = divmod(round(day["up"].total_seconds() / 60), 60)
    return f"{rise}     {down}     Daylight {hours} h {minutes:02d} min"


def moon_text(when):
    name, lit = daylight.moon_phase(when)
    return f"Moon: {name.lower()}, {lit}% lit"


def bearing_text(bearing):
    return "Here" if bearing is None else f"{round(bearing) % 360} deg  {daylight.compass_point(bearing)}"


def place_name(row):
    return row.get("name") or (row.get("time") or "").replace("T", " ")[:19] or "Saved place"


def places_caption(shown, total, status):
    """The line above the list. It says when rows are left out, so the list never passes for all of them."""
    text = "Saved places, nearest first"
    if total > shown:
        text += f" (nearest {shown} of {total})"
    if status == "partial":
        text += ". Some damaged waypoints were skipped"
    elif status == "damaged":
        text += ". The waypoint file is damaged"
    elif status == "unreadable":
        text += ". The waypoint file could not be read"
    return text


def build_view(win, live_page, waypoint_file):
    from PyQt6.QtCore import Qt, QTimer
    from PyQt6.QtWidgets import (QAbstractItemView, QFrame, QHeaderView, QLabel, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout, QWidget)

    class SunAndPlaces(QWidget):
        def __init__(self):
            super().__init__()
            self.places, self.status, self.keys = [], "empty", []
            self.day, self.day_key = None, None
            root = QVBoxLayout(self)
            top = QFrame()
            top.setObjectName("card")
            tl = QVBoxLayout(top)
            self.sun = QLabel(NO_FIX_SUN)
            self.sun.setStyleSheet("font-size: 16pt; font-weight: bold;")
            self.moon = QLabel("")
            self.moon.setStyleSheet("font-size: 14pt;")
            self.basis = QLabel("")
            for label in (self.sun, self.moon, self.basis):
                label.setWordWrap(True)
                tl.addWidget(label)
            root.addWidget(top)
            box = QFrame()
            box.setObjectName("card")
            bl = QVBoxLayout(box)
            self.caption = QLabel("")
            self.caption.setWordWrap(True)
            bl.addWidget(self.caption)
            self.note = QLabel("")
            self.note.setWordWrap(True)
            self.note.setStyleSheet("font-size: 14pt;")
            self.note.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            bl.addWidget(self.note, 1)
            self.table = QTableWidget(0, 3)
            self.table.setHorizontalHeaderLabels(["Place", "Distance", "Bearing"])
            self.table.verticalHeader().setVisible(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            header = self.table.horizontalHeader()
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            for column in (1, 2):
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
                self.table.setColumnWidth(column, 190)
            bl.addWidget(self.table, 1)
            root.addWidget(box, 1)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.refresh()

        def activate(self):
            rows, self.status = read_waypoints_status(waypoint_file(), READ_ROWS)
            try:
                rows = rows + favourite_places(favourites.load())
            except OSError:
                pass                        # the waypoints are still worth listing
            self.places = rows
            self.refresh()
            self.timer.start(REFRESH_MS)

        def deactivate(self):
            self.timer.stop()

        def refresh(self):
            engine = live_page.gps
            here = engine.current_fix() if engine else None
            now = fix_time(here)
            self.moon.setText(moon_text(now))
            if here is None:
                self.sun.setText(NO_FIX_SUN)
                self.basis.setText("The moon phase uses the uConsole's clock.")
                self.show_places([], NO_FIX_PLACES)
                return
            self.sun.setText(sun_text(self.sun_day(here["lat"], here["lon"], now)))
            self.basis.setText(f"For the current fix. Times are in the uConsole's time zone "
                               f"({now.astimezone().tzname()}).")
            rows = daylight.nearest_first(here["lat"], here["lon"], self.places)
            self.show_places(rows, "" if rows else "No saved places yet. On Live, use Save waypoint to keep one.")

        def sun_day(self, lat, lon, now):
            """The day's times, worked out again only when the day changes or we have moved about a kilometre."""
            start, end = local_day(now)
            key = (start, end, round(lat, 2), round(lon, 2))
            if key != self.day_key:
                self.day, self.day_key = daylight.sun_day(lat, lon, start, end), key
            return self.day

        def show_places(self, rows, note):
            shown = rows[:SHOW_ROWS]
            self.caption.setText(places_caption(len(shown), len(rows), self.status))
            self.note.setText(note)
            self.note.setVisible(bool(note))
            self.table.setVisible(not note)
            # The order changes as we move, so keep the selection on the same place rather than the same row.
            current = self.table.currentRow()
            chosen = self.keys[current] if 0 <= current < len(self.keys) else None
            self.keys = [(place_name(r), r["lat"], r["lon"]) for r in shown]
            self.table.setRowCount(len(shown))
            for r, row in enumerate(shown):
                for c, text in enumerate((place_name(row), distance_text(row["distance"]),
                                          bearing_text(row["bearing"]))):
                    item = self.table.item(r, c)
                    if item is None:
                        self.table.setItem(r, c, QTableWidgetItem(text))
                    elif item.text() != text:
                        item.setText(text)
            if chosen in self.keys and self.keys.index(chosen) != current:
                self.table.selectRow(self.keys.index(chosen))

    return SunAndPlaces()
