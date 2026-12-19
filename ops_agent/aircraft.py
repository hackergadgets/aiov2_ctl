"""
Aircraft for the map, read from the aircraft.json that readsb writes about once a second while it runs.

Each aircraft with a position goes into the shared maplayer.TrackStore as "adsb:<hex>", kind "aircraft", so the
map draws planes, ships and APRS stations from one record shape. A position is the aircraft's own report (or a
multilateration or TIS-B relay, which details.via says), so it is put where it was sent from, but it can be stale.

The rules here (altitude colour bands, the emergency squawks, the category names, a 60 s cut off for anything not
heard, the name from the flight or the hex) are ported from the aircraft logic in Spectral by Stephen Paul
(github.com/stephenbuildsstuff/spectral, MIT licence), not from its Leaflet page. Fading is our own.
Copyright (c) 2026 Stephen Paul. Pure, so it can be tested without a screen or a radio. Receive only.
"""
import json
import math

AIRCRAFT_FILE = "/run/readsb/aircraft.json"
HEARD_S = 60.0          # an aircraft not heard for this long is left off (Spectral's cut off)
FADE_FROM_S = 15.0      # a position older than this starts to fade
FADE_TO_S = 60.0        # and is at its faintest here
FAINTEST = 0.25

SQUAWK = {"7500": "Hijack", "7600": "Radio failure", "7700": "Emergency"}
CATEGORY = {"A0": "no category", "A1": "light", "A2": "small", "A3": "large", "A4": "large, high vortex",
            "A5": "heavy", "A6": "high performance", "A7": "rotorcraft", "B1": "glider", "B2": "lighter than air",
            "B3": "parachutist", "B4": "ultralight", "B6": "unmanned", "B7": "space vehicle",
            "C1": "surface, emergency", "C2": "surface, service", "C3": "obstruction"}


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def altitude(a):
    """Feet, 'ground', or None: barometric first, then GPS."""
    if a.get("alt_baro") == "ground":
        return "ground"
    for k in ("alt_baro", "alt_geom"):
        if _num(a.get(k)):
            return a[k]
    return None


def colour(alt):
    """Hex colour for an altitude band (Spectral's bands)."""
    if alt == "ground":
        return "#c8c8c8"
    if alt is None:
        return "#dddddd"
    if alt < 5000:
        return "#ffb21e"
    if alt < 15000:
        return "#ffe066"
    if alt < 30000:
        return "#3fd8ff"
    return "#b8a9ff"


def name(a):
    return (a.get("flight") or "").strip() or str(a.get("hex") or "").upper().lstrip("~")


def emergency(a):
    """The emergency in words, or None: an emergency squawk or readsb's own emergency field."""
    sq = SQUAWK.get(str(a.get("squawk") or ""))
    if sq:
        return sq
    em = a.get("emergency")
    return em if isinstance(em, str) and em not in ("", "none") else None


def fade(age_s):
    """Opacity 1.0 down to FAINTEST as a position ages from FADE_FROM_S to FADE_TO_S."""
    if not _num(age_s) or age_s <= FADE_FROM_S:
        return 1.0
    if age_s >= FADE_TO_S:
        return FAINTEST
    return 1.0 - (1.0 - FAINTEST) * (age_s - FADE_FROM_S) / (FADE_TO_S - FADE_FROM_S)


def parse(text):
    """The aircraft list from aircraft.json text, or None when it is not that file."""
    try:
        doc = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("aircraft"), list):
        return None
    return [a for a in doc["aircraft"] if isinstance(a, dict) and isinstance(a.get("hex"), str)]


def to_track(a):
    """(key, fields, details) for TrackStore.update, or None for one not heard lately or without a position."""
    seen = a.get("seen")
    if _num(seen) and seen >= HEARD_S:
        return None
    lat, lon = a.get("lat"), a.get("lon")
    if not (_num(lat) and _num(lon)):
        return None
    alt = altitude(a)
    via = "multilateration" if a.get("mlat") else "TIS-B (relayed)" if a.get("tisb") else "ADS-B"
    fields = {"source": "adsb", "kind": "aircraft", "label": name(a), "lat": lat, "lon": lon,
              "course": a.get("track") if _num(a.get("track")) else None,
              "speed_kn": a.get("gs") if _num(a.get("gs")) else None,
              "altitude_m": round(alt * 0.3048) if _num(alt) else None}
    details = {"hex": a["hex"].upper(), "altitude_ft": alt, "squawk": a.get("squawk"),
               "emergency": emergency(a), "category": CATEGORY.get(a.get("category"), a.get("category")),
               "type": a.get("t") or a.get("type"), "via": via, "rssi": a.get("rssi"),
               "seen_pos": a.get("seen_pos") if _num(a.get("seen_pos")) else None}
    return "adsb:" + a["hex"].lower(), fields, details


def feed(store, text, now=None):
    """Put every placed aircraft from aircraft.json text into the store. Returns how many, or None for bad text."""
    planes = parse(text)
    if planes is None:
        return None
    n = 0
    for a in planes:
        got = to_track(a)
        if got:
            store.update(*got, now=now)
            n += 1
    return n


def read_file(store, path=AIRCRAFT_FILE, now=None):
    """feed() from the file; None when readsb is not writing it."""
    try:
        with open(path, encoding="utf-8") as f:
            return feed(store, f.read(4 * 1024 * 1024), now)
    except OSError:
        return None
