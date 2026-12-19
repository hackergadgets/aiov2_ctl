"""RF fingerprint of a place (#484).

Learns what Wi-Fi, Bluetooth and the SDR noise floor normally look like at a saved place, as a small
summary per place (never raw captures), and on the next arrival lists what is new.

Only places explicitly selected in Favourites are monitored. No radio is started here.
"""
from copy import deepcopy
import json
import math
import os
import time

from ops_agent.persistence import atomic_write_text

from . import position, reports

PLACE_METRES = 150          # a fix within this of a saved place counts as being there
DWELL_SECONDS = 90          # collect this long after arriving before comparing
MIN_VISITS = 2              # a place needs this many learnt visits before differences are reported
FLOOR_RISE_DB = 6.0         # SDR noise floor this much above normal is worth mentioning
MAX_PLACES = 32
MAX_ITEMS = 400             # per radio per place
LIST_LIMIT = 3


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(min(1.0, a)))


def _num(v):
    return type(v) in (int, float) and abs(v) < 1e100 and math.isfinite(v)


def _data(snapshot, key):
    part = (snapshot or {}).get(key) or {}
    return part.get("data") or {}


def summarise(snapshot):
    """Reduce one radio snapshot to identifiers only: {wifi: {bssid: ssid}, bt: {addr: name}, sdr: {mhz: floor}}."""
    wifi = {}
    w = _data(snapshot, "wifi")
    for row in list(w.get("networks") or ()) + list(w.get("survey_aps") or ()):
        if isinstance(row, dict):
            bssid = str(row.get("bssid") or "").lower()
            if bssid:
                wifi.setdefault(bssid, str(row.get("ssid") or ""))
    bt = {}
    for row in _data(snapshot, "bt").get("devices") or ():
        if not isinstance(row, dict) or not isinstance(row.get("addr"), str):
            continue
        if str(row.get("addr_type") or "").lower() == "random":
            continue                            # rotating private addresses would always look new
        bt.setdefault(row["addr"].upper(), str(row.get("name") or ""))
    sdr = {}
    s = _data(snapshot, "sdr")
    if _num(s.get("mhz")) and _num(s.get("floor")):
        sdr[f"{s['mhz']:.1f}"] = float(s["floor"])
    return {"wifi": wifi, "bt": bt, "sdr": sdr}


def merge(a, b):
    """Union of two summaries taken during one visit; the SDR floor keeps the lowest reading."""
    out = {"wifi": dict(a.get("wifi", {})), "bt": dict(a.get("bt", {})), "sdr": dict(a.get("sdr", {}))}
    for k in ("wifi", "bt"):
        for ident, name in b.get(k, {}).items():
            if name or ident not in out[k]:
                out[k][ident] = name
    for mhz, floor in b.get("sdr", {}).items():
        out["sdr"][mhz] = min(floor, out["sdr"].get(mhz, floor))
    return out


def new_place(lat, lon, name=""):
    return {"lat": float(lat), "lon": float(lon), "name": name, "visits": 0,
            "wifi": {}, "bt": {}, "sdr": {}}


def differences(place, summary):
    """What is new compared with what the place normally looks like. Empty until it has been learnt."""
    if place.get("visits", 0) < MIN_VISITS:
        return {"wifi": [], "bt": [], "sdr": []}
    wifi = sorted((summary["wifi"][b] or b) for b in summary["wifi"] if b not in place["wifi"])
    bt = sorted((summary["bt"][a] or a) for a in summary["bt"] if a not in place["bt"])
    sdr = []
    for mhz, floor in sorted(summary["sdr"].items()):
        usual = place["sdr"].get(mhz)
        if usual is not None and floor - usual["floor"] >= FLOOR_RISE_DB:
            sdr.append((mhz, round(floor - usual["floor"], 1)))
    return {"wifi": wifi, "bt": bt, "sdr": sdr}


def learn(place, summary, now):
    """Fold one visit's summary into the place. Counts how many visits each identifier was seen on."""
    place["visits"] = place.get("visits", 0) + 1
    for k in ("wifi", "bt"):
        for ident, name in summary[k].items():
            row = place[k].setdefault(ident, {"name": name, "seen": 0, "last": now})
            row["seen"] += 1
            row["last"] = now
            row["name"] = name or row["name"]
        if len(place[k]) > MAX_ITEMS:
            keep = sorted(place[k].items(), key=lambda kv: (kv[1]["seen"], kv[1]["last"]), reverse=True)
            place[k] = dict(keep[:MAX_ITEMS])
    for mhz, floor in summary["sdr"].items():
        if mhz not in place["sdr"] and len(place["sdr"]) >= MAX_ITEMS:
            continue
        row = place["sdr"].get(mhz)
        if row is None:
            place["sdr"][mhz] = {"floor": floor, "n": 1}
        else:                                   # running mean, so one noisy visit does not reset the baseline
            row["n"] += 1
            row["floor"] += (floor - row["floor"]) / row["n"]
    return place


def _listed(items, limit=LIST_LIMIT):
    shown = ", ".join(items[:limit])
    return shown + (f" +{len(items) - limit}" if len(items) > limit else "")


def notices(place, diff):
    """(title, body, level) lines for the notification centre."""
    where = place.get("name") or "this place"
    out = []
    if diff["wifi"]:
        out.append((f"New Wi-Fi at {where}", f"{len(diff['wifi'])} new: {_listed(diff['wifi'])}", "warn"))
    if diff["bt"]:
        out.append((f"New Bluetooth at {where}", f"{len(diff['bt'])} new: {_listed(diff['bt'])}", "warn"))
    if diff["sdr"]:
        out.append((f"Noisier RF at {where}",
                    _listed([f"{m} MHz +{d:g} dB" for m, d in diff["sdr"]]), "warn"))
    return out


# ---- the private file

def store_path():
    return os.path.join(reports.state_dir(), "place_fingerprints.json")


def clean_place(raw):
    if not isinstance(raw, dict) or not (_num(raw.get("lat")) and _num(raw.get("lon"))):
        return None
    if abs(raw["lat"]) > 90 or abs(raw["lon"]) > 180:
        return None
    place = new_place(raw["lat"], raw["lon"], raw["name"] if isinstance(raw.get("name"), str) else "")
    visits = raw.get("visits")
    place["visits"] = visits if isinstance(visits, int) and not isinstance(visits, bool) and visits > 0 else 0
    for k in ("wifi", "bt"):
        for ident, row in (raw[k] if isinstance(raw.get(k), dict) else {}).items():
            if isinstance(row, dict) and isinstance(row.get("seen"), int) and _num(row.get("last")):
                place[k][str(ident)] = {"name": str(row.get("name") or ""), "seen": row["seen"],
                                        "last": float(row["last"])}
    for mhz, row in (raw["sdr"] if isinstance(raw.get("sdr"), dict) else {}).items():
        if isinstance(row, dict) and _num(row.get("floor")) and isinstance(row.get("n"), int) and row["n"] > 0:
            place["sdr"][str(mhz)] = {"floor": float(row["floor"]), "n": row["n"]}
    return place


class Store:
    def __init__(self, path=None):
        self.path = path or store_path()
        self.damaged = False
        self.places = self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, RecursionError):
            self.damaged = True
            return []
        rows = raw.get("places") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            self.damaged = True
            return []
        places = [p for p in map(clean_place, rows) if p][:MAX_PLACES]
        self.damaged = len(places) != len(rows)
        return places

    def save(self):
        if self.damaged:
            return False
        try:
            atomic_write_text(self.path, json.dumps({"places": self.places}, sort_keys=True), mode=0o600)
            return True
        except OSError:
            return False

    def near(self, lat, lon, metres=PLACE_METRES):
        best = None
        for p in self.places:
            d = haversine_m(lat, lon, p["lat"], p["lon"])
            if d <= metres and (best is None or d < best[0]):
                best = (d, p)
        return best[1] if best else None

    def save_place(self, lat, lon, name=""):
        """Mark the current spot as a place to fingerprint; reuses a saved place close by."""
        place = self.near(lat, lon)
        if place is None:
            if len(self.places) >= MAX_PLACES:
                raise ValueError("Forget a saved RF summary first.")
            place = new_place(lat, lon, name)
            self.places = (self.places + [place])[-MAX_PLACES:]
        elif name:
            place["name"] = name
        if not self.save():
            self.places = self.load()
            raise OSError("Could not save the RF summary.")
        return place

    def forget(self, place):
        old = self.places
        self.places = [p for p in old if p is not place]
        if not self.save():
            self.places = old
            raise OSError("Could not remove the RF summary.")


class Watcher:
    """Feed it snapshots; on arrival at a saved place it collects for DWELL_SECONDS, then compares once and
    learns the visit. Returns the notices to post."""

    def __init__(self, store, dwell=DWELL_SECONDS):
        self.store, self.dwell = store, dwell
        self.place = None
        self.since = None
        self.summary = None
        self.done = False

    def update(self, snapshot, now):
        fix = ((snapshot or {}).get("gps") or {}).get("data", {}).get("fix")
        here = None
        if (position.good_fix(fix) and _num(fix.get("lat")) and _num(fix.get("lon"))
                and abs(fix["lat"]) <= 90 and abs(fix["lon"]) <= 180):
            here = self.store.near(fix["lat"], fix["lon"])
        else:
            # A lost fix does not prove we left or that new readings belong here.
            return []
        if here is not self.place:
            self.place, self.since, self.summary, self.done = here, now, None, False
        if self.place is None or self.done:
            return []
        part = summarise(snapshot)
        self.summary = part if self.summary is None else merge(self.summary, part)
        if now - self.since < self.dwell or not any(self.summary.values()):
            return []
        self.done = True
        out = notices(self.place, differences(self.place, self.summary))
        old = deepcopy(self.place)
        learn(self.place, self.summary, now)
        if not self.store.save():
            self.place.update(old)
            return [("RF summary not saved", "Check storage and saved place data.", "warn")]
        return out


def install(win, center, interval_ms=15000):
    """Self-registering hook: polls radio_snapshot on a timer and posts differences to `center`."""
    from PyQt6.QtCore import QTimer
    from . import radio_snapshot

    watcher = Watcher(Store())
    timer = watcher.timer = QTimer(win)

    def tick():
        if not watcher.store.places or watcher.store.damaged:
            return
        try:
            now = time.time()
            snap = radio_snapshot.capture(win, wall_now=now, include=("wifi", "bt", "gps", "sdr"))
            for key in ("wifi", "bt", "sdr"):
                part = snap[key]
                age = part.get("age")
                if part.get("state") != "active" or not _num(age) or not 0 <= age <= 20:
                    snap.pop(key)
                    continue
                data = part["data"]
                if key == "sdr" and data.get("local_tx"):
                    snap.pop(key)
                elif key in ("bt", "wifi"):
                    data.pop("networks", None)  # one-shot scans have no survey receipt time
                    field = "devices" if key == "bt" else "survey_aps"
                    data[field] = [r for r in data.get(field, ()) if isinstance(r, dict)
                                   and _num(r.get("last")) and 0 <= now - r["last"] <= 20]
        except Exception:
            return
        for title, body, level in watcher.update(snap, time.time()):
            center.add("places", title, body, level)

    timer.timeout.connect(tick)
    timer.start(interval_ms)
    win.place_fingerprint = watcher
    return watcher
