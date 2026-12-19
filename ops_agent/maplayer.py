"""
The shared map layer for things heard on the air with a position of their own: ships from AIS and stations,
objects and items from APRS. Both decoders hand their fixes to one TrackStore, and the map draws one record
shape whichever receiver it came from.

Unlike the walk map's marks, these positions are the sender's own: a ship's AIS transponder and an APRS
tracker both report where they are, so the map can put them there. They are still only what was sent, and a
position can be stale or wrong at source.

A record, as records() returns it:

    {"key": "ais:235009802", "source": "ais" or "aprs", "kind": "vessel", "station", "object" or "item",
     "label": "WAVERLEY", "lat": 53.1, "lon": -1.2, "course": 92.0, "speed_kn": 11.3, "heading": 90,
     "altitude_m": None, "symbol": "/>", "comment": "", "first_seen": t, "last_seen": t, "age_s": 12.0,
     "stale": False, "count": 4, "details": {...}, "track": [(t, lat, lon), ...]}

Missing numbers are None. Records without a position yet (an AIS static report heard before any position) are
kept, so the details are ready when a fix arrives, but records() leaves them out unless asked.

Idea credited to Spectral by Stephen (github.com/stephenbuildsstuff/spectral); this is our own implementation.
Everything here is pure, so it can be tested without a screen or a radio. Receive only.
"""
import collections
import math
import threading
import time

TRACK_LEN = 200                   # track points kept per thing
MIN_MOVE_M = 25.0                 # a new fix closer than this to the last point does not add a track point
MAX_THINGS = 1000                 # beyond this the longest silent are dropped
AGE_OUT_S = 60 * 60               # forgotten after this long silent
STALE_S = 10 * 60                 # drawn as quiet after this long

FIELDS = ("source", "kind", "label", "lat", "lon", "course", "speed_kn", "heading", "altitude_m",
          "symbol", "comment")


def distance_m(lat1, lon1, lat2, lon2):
    """Great circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(a)))


def valid_position(lat, lon):
    """True for a usable latitude and longitude. 0, 0 is treated as no fix, as senders use it that way."""
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return False
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return False
    return not (lat == 0.0 and lon == 0.0)


class Thing:
    """One ship, station, object or item: the latest fields, the details and a capped track."""

    def __init__(self, key, track_len=TRACK_LEN):
        self.key = key
        self.fields = dict.fromkeys(FIELDS)
        self.details = {}
        self.track = collections.deque(maxlen=track_len)
        self.first_seen = None
        self.last_seen = None
        self.count = 0

    def update(self, fields, details, now, min_move=MIN_MOVE_M):
        if self.first_seen is None:
            self.first_seen = now
        self.last_seen = now
        self.count += 1
        for name, value in fields.items():
            if name in self.fields and name not in ("lat", "lon") and value is not None and value != "":
                self.fields[name] = value
        self.details.update({k: v for k, v in (details or {}).items() if v is not None and v != ""})
        lat, lon = fields.get("lat"), fields.get("lon")
        if valid_position(lat, lon):
            self.fields["lat"], self.fields["lon"] = float(lat), float(lon)
            last = self.track[-1] if self.track else None
            if last is None or distance_m(last[1], last[2], lat, lon) >= min_move:
                self.track.append((now, float(lat), float(lon)))

    def has_position(self):
        return valid_position(self.fields["lat"], self.fields["lon"])

    def record(self, now):
        age = max(0.0, now - self.last_seen)
        rec = {"key": self.key, **self.fields, "first_seen": self.first_seen, "last_seen": self.last_seen,
               "age_s": age, "stale": age > STALE_S, "count": self.count, "details": dict(self.details),
               "track": list(self.track)}
        if not rec["label"]:
            rec["label"] = self.key.split(":", 1)[-1]
        return rec


class TrackStore:
    """Every thing heard, keyed "ais:MMSI" or "aprs:CALL". Safe to feed from a reader thread."""

    def __init__(self, track_len=TRACK_LEN, max_things=MAX_THINGS, age_out_s=AGE_OUT_S,
                 min_move=MIN_MOVE_M, clock=time.time):
        self.track_len = track_len
        self.max_things = max_things
        self.age_out_s = age_out_s
        self.min_move = min_move
        self.clock = clock
        self.things = {}
        self.lock = threading.Lock()

    def update(self, key, fields, details=None, now=None):
        """Merge one report into the thing at key. Fields not given, or None, keep their old value."""
        now = self.clock() if now is None else now
        with self.lock:
            thing = self.things.get(key)
            if thing is None:
                thing = Thing(key, self.track_len)
                self.things[key] = thing
            thing.update(fields, details, now, self.min_move)
            extra = len(self.things) - self.max_things
            if extra > 0:
                for old in sorted(self.things.values(), key=lambda t: t.last_seen)[:extra]:
                    if old is not thing:
                        del self.things[old.key]
        return thing

    def remove(self, key):
        with self.lock:
            return self.things.pop(key, None) is not None

    def age_out(self, now=None):
        """Forget things silent for longer than age_out_s. Returns the keys removed."""
        now = self.clock() if now is None else now
        with self.lock:
            gone = [k for k, t in self.things.items() if now - t.last_seen > self.age_out_s]
            for key in gone:
                del self.things[key]
        return gone

    def records(self, now=None, source=None, with_unplaced=False):
        """Map records, most recently heard first. source limits them to "ais" or "aprs"."""
        now = self.clock() if now is None else now
        with self.lock:
            things = list(self.things.values())
            out = [t.record(now) for t in things
                   if (with_unplaced or t.has_position()) and (source is None or t.fields["source"] == source)]
        out.sort(key=lambda r: -(r["last_seen"] or 0))
        return out
