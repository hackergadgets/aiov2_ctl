"""Where possible Flock cameras were heard (#471): one private CSV, written only while the watch is on and the GPS has
a fix (ops_gui/flock_view.py decides both).

The position is the uConsole's when it heard the sign best, not the camera's. A camera heard again within NEAR_M is
the same place: its times move on, and its position only when the signal is stronger. The file is the only copy, so
deleting it, here or in the Files tab, is the end of it. All reading and writing is done off the screen's thread.
Nothing here transmits or uploads.
"""
import calendar
import csv
import io
import os
import threading
import time

from . import wardrive16
from .files_store import default_roots
from .maplayer import valid_position
from .persistence import atomic_write_text, regular_file_opener

NAME = "sightings.csv"
FIELDS = ("first", "last", "latitude", "longitude", "rssi", "level", "score", "source", "name", "address")
NEAR_M = 100.0             # heard again closer than this is the same place
MAX_ROWS = 2000            # the oldest go first past this
MAX_BYTES = 2 * 1024 * 1024
AGAIN_S = 30.0             # a camera in range is written down again this often at most
BETTER_DB = 3.0            # unless it is heard this much more strongly


def folder():
    """The folder the Files tab lists as Flock camera sightings."""
    return default_roots()["flock"][0]


def path(directory=None):
    return os.path.join(directory or folder(), NAME)


def _when(text):
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S")))


def read(directory=None):
    """The saved sightings, or [] when there are none. A damaged row is left out. OSError or ValueError when the
    file cannot be read or is not one of ours, so it is never written over."""
    try:
        with open(path(directory), "rb", opener=regular_file_opener) as f:
            text = f.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(text) > MAX_BYTES:
        raise ValueError("The sightings file is too big.")
    try:
        lines = csv.DictReader(io.StringIO(text.decode("utf-8", "replace").replace("\x00", "")))
        if tuple(lines.fieldnames or ()) != FIELDS:
            raise ValueError("The sightings file is not one of ours.")
        rows = list(lines)
    except csv.Error as exc:
        raise ValueError("The sightings file is damaged.") from exc
    out = []
    for row in rows:
        try:
            got = {"first": _when(row["first"]), "last": _when(row["last"]), "lat": float(row["latitude"]),
                   "lon": float(row["longitude"]), "rssi": float(row["rssi"]), "score": int(row["score"]),
                   **{k: row[k] or "" for k in ("level", "source", "name", "address")}}
        except (TypeError, ValueError, OverflowError):
            continue
        if valid_position(got["lat"], got["lon"]) and row["address"]:
            out.append(got)
    return out


def merge(rows, new):
    """`rows` with the sighting `new` added, or folded into the same camera at the same place."""
    near = [(wardrive16.metres(r["lat"], r["lon"], new["lat"], new["lon"]), i)
            for i, r in enumerate(rows) if r["address"] == new["address"]]
    metres, i = min(near, default=(NEAR_M + 1, None))
    if metres > NEAR_M:
        rows = [*rows, new]
        return sorted(rows, key=lambda r: r["last"])[-MAX_ROWS:]
    old = rows[i]
    best = new if new["rssi"] > old["rssi"] else old
    sure = new if new["score"] >= old["score"] else old
    kept = {"first": min(old["first"], new["first"]), "last": max(old["last"], new["last"]),
            "address": old["address"], "name": new["name"] or old["name"],
            **{k: best[k] for k in ("lat", "lon", "rssi")}, **{k: sure[k] for k in ("level", "score", "source")}}
    return [*rows[:i], kept, *rows[i + 1:]]


def _text(rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(FIELDS)
    for r in rows:
        w.writerow([wardrive16.stamp(r["first"]), wardrive16.stamp(r["last"]), "%.6f" % r["lat"], "%.6f" % r["lon"],
                    "%.0f" % r["rssi"], r["level"], r["score"], r["source"], r["name"], r["address"]])
    return out.getvalue()


class Writer:
    """Takes sightings from the screen's thread and writes them on its own."""

    def __init__(self, directory=None):
        self.directory = directory
        self.error = ""
        self._disk, self._state = threading.Lock(), threading.Lock()       # always taken in this order
        self._waiting, self._told, self._thread = [], {}, None

    def note(self, address, lat, lon, rssi, level, score, source, name="", now=None):
        """Queue one sighting. False when it is not worth writing: no signal, no position, or only just written."""
        now = time.time() if now is None else now
        if not address or not wardrive16._num(rssi) or not valid_position(lat, lon):
            return False
        with self._state:
            told = self._told.get(address)
            if told and 0 <= now - told[0] < AGAIN_S and rssi < told[1] + BETTER_DB:
                return False
            self._told[address] = now, rssi
            if len(self._told) > MAX_ROWS:
                self._told = {k: v for k, v in self._told.items() if 0 <= now - v[0] < AGAIN_S}
            name = "".join(c if c.isprintable() else " " for c in str(name or ""))[:64]
            self._waiting.append({"first": now, "last": now, "lat": float(lat), "lon": float(lon), "rssi": float(rssi),
                                  "level": level, "score": int(score), "source": source, "name": name,
                                  "address": address})
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="flock-log", daemon=True)
                self._thread.start()
        return True

    def _work(self):
        while True:
            with self._disk:
                with self._state:
                    waiting, self._waiting = self._waiting, []
                    if not waiting:
                        self._thread = None
                        return
                try:
                    rows = read(self.directory)
                    for new in waiting:
                        rows = merge(rows, new)
                    where = path(self.directory)
                    os.makedirs(os.path.dirname(where), mode=0o700, exist_ok=True)
                    os.chmod(os.path.dirname(where), 0o700)
                    atomic_write_text(where, _text(rows), mode=0o600)
                    self.error = ""
                except (OSError, ValueError) as exc:
                    self.error = str(exc)

    def wait(self, timeout=5):
        """Until what is queued has been written."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def clear(self):
        """Delete every file in the folder, and anything still waiting to be written. Returns how many files went."""
        where, removed = self.directory or folder(), 0
        with self._disk:
            with self._state:
                self._waiting, self._told = [], {}
            try:
                names = os.listdir(where)
            except OSError:
                return 0
            for name in names:
                try:
                    os.remove(os.path.join(where, name))
                    removed += 1
                except OSError:
                    pass
        return removed


WRITER = Writer()
