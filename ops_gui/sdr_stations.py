"""Remembered SDR stations: a small capped store the SDR tab organises (#279), with the helpers that
rename, note, favourite, filter, sort and undo a removal.

Live Ghost sweeps and manual station saves share this store. No position is written here.

Everything here is pure logic or plain file IO, so it tests without a screen or a dongle. The file is
written whole or not at all (a temp file renamed into place), the same way the Bluetooth memory and the
band memory are, and a missing or damaged file reads as an empty list rather than raising.
"""
import json
import os
import time

from ops_agent import favourites
from ops_agent.persistence import atomic_write_text
from ops_agent.preferences import PREFERENCES_DIR

STATIONS_PATH = os.path.join(PREFERENCES_DIR, "sdr_stations.json")
VERSION = 1
CAP = 200                       # most stations kept: favourites are never dropped, then newest-heard win
MERGE_TOL_MHZ = 0.0005          # a remember within half a kHz of one already known is the same station
NAME_MAX = 60
NOTE_MAX = 200


def new_id(mhz, when=None):
    """A stable-enough id from the frequency and the time first heard, so two stations never collide and a
    row keeps its id across edits."""
    when = time.time() if when is None else when
    return f"{int(round(float(mhz) * 1e6))}-{int(float(when) * 1000)}"


def clean_name(text, limit=NAME_MAX):
    """A tidy one-line name: inner runs of space collapsed, ends trimmed, capped."""
    return " ".join(str(text or "").split())[:limit]


def clean_note(text, limit=NOTE_MAX):
    """A note kept as typed bar the trimmed ends and the cap; its own spacing is left alone."""
    return str(text or "").strip()[:limit]


def _coerce_time(value):
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def _coerce(entry):
    """One stored row cleaned to the known shape, or None when it has no usable frequency."""
    if not isinstance(entry, dict):
        return None
    try:
        mhz = round(float(entry["mhz"]), 6)
    except (KeyError, TypeError, ValueError):
        return None
    if mhz <= 0:
        return None
    heard = _coerce_time(entry.get("heard"))
    try:
        count = max(1, int(entry.get("count") or 1))
    except (TypeError, ValueError):
        count = 1
    return {
        "id": str(entry.get("id") or new_id(mhz, heard or None)),
        "mhz": mhz,
        "name": clean_name(entry.get("name", "")),
        "modulation": str(entry.get("modulation") or ""),
        "band": str(entry.get("band") or ""),
        "note": clean_note(entry.get("note", "")),
        "favourite": bool(entry.get("favourite")),
        "heard": heard,
        "count": count,
    }


def coerce(stations):
    """A clean list of well-formed rows, duplicates by id dropped, bad rows skipped."""
    out, seen = [], set()
    for raw in stations or ():
        entry = _coerce(raw)
        if entry and entry["id"] not in seen:
            seen.add(entry["id"])
            out.append(entry)
    return out


def load(path=None):
    """The remembered stations, or [] when there are none or the file will not parse.

    With no path this reads the one shared saved-items store (ops_agent.favourites), where the heard
    stations now live alongside the frequency favourites and saved places. An explicit path still reads a
    stand-alone sdr_stations.json, so the old file format and the tests round-trip unchanged."""
    if path is None:
        return coerce(favourites.stations_of(favourites.load()))
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, dict):
        data = data.get("stations", [])
    return coerce(data)


def _dumps(stations):
    return json.dumps({"version": VERSION, "stations": stations}, separators=(",", ":"))


def save(stations, path=None, cap=CAP):
    """Write the list whole or not at all, trimmed to `cap`. Never raises; True when the bytes reached disk.

    With no path the stations are written into the one shared saved-items store; an explicit path writes a
    stand-alone sdr_stations.json in the old format."""
    trimmed = trim(coerce(stations), cap)
    if path is None:
        doc = favourites.load()
        favourites.set_stations(doc, trimmed)
        try:
            favourites.save(doc)
            return True
        except OSError:
            return False
    try:
        atomic_write_text(path, _dumps(trimmed), mode=0o600)
        return True
    except OSError:
        return False


def trim(stations, cap=CAP):
    """At most `cap` rows. Favourites are always kept (even past the cap); the rest fill what room is left,
    newest heard first. The surviving rows keep their original order."""
    stations = list(stations)
    if cap is None or len(stations) <= cap:
        return stations
    favourites = [e for e in stations if e["favourite"]]
    rest = sorted((e for e in stations if not e["favourite"]), key=lambda e: e["heard"], reverse=True)
    room = max(0, cap - len(favourites))
    keep = {e["id"] for e in favourites} | {e["id"] for e in rest[:room]}
    return [e for e in stations if e["id"] in keep]


def find(stations, sid):
    for entry in stations:
        if entry["id"] == sid:
            return entry
    return None


def remember(stations, mhz, name="", modulation="", band="", when=None, tol_mhz=MERGE_TOL_MHZ, *, hits=1):
    """Add a heard station, or fold it into the nearest one already within `tol_mhz`. Newest facts win for
    what the radio measures (the frequency moves to the fresh reading, the mode and band refresh, the
    heard-time is bumped and the count raised), while a name, note or favourite the user set is left alone.
    Returns (new list, the entry). Hits may be batched from distinct sweep passes."""
    when = time.time() if when is None else when
    stations = coerce(stations)
    mhz = round(float(mhz), 6)
    name = clean_name(name)
    match = None
    for entry in stations:
        if abs(entry["mhz"] - mhz) <= tol_mhz and (match is None or
                                                   abs(entry["mhz"] - mhz) < abs(match["mhz"] - mhz)):
            match = entry
    if match is not None:
        if when >= match["heard"]:
            match["mhz"] = mhz
            if modulation:
                match["modulation"] = str(modulation)
            if band:
                match["band"] = str(band)
            match["heard"] = when
        if name and not match["name"]:
            match["name"] = name
        match["count"] += hits
        return stations, match
    entry = _coerce({"mhz": mhz, "name": name, "modulation": modulation, "band": band,
                     "heard": when, "count": hits})
    stations.append(entry)
    return stations, entry


def remember_sweep(stations, detections):
    """Merge {MHz: (last heard, distinct passes)} into the same capped list as manual saves."""
    for mhz, (heard, passes) in detections.items():
        stations, _entry = remember(stations, mhz, modulation="WFM", band="FM BC", when=heard, hits=passes)
    return trim(stations)


def rename(stations, sid, name):
    entry = find(stations, sid)
    if entry is not None:
        entry["name"] = clean_name(name)
    return stations


def set_note(stations, sid, note):
    entry = find(stations, sid)
    if entry is not None:
        entry["note"] = clean_note(note)
    return stations


def set_favourite(stations, sid, on):
    entry = find(stations, sid)
    if entry is not None:
        entry["favourite"] = bool(on)
    return stations


def toggle_favourite(stations, sid):
    entry = find(stations, sid)
    if entry is not None:
        entry["favourite"] = not entry["favourite"]
    return stations


def remove(stations, sid):
    """Drop a station. Returns (new list, undo) where undo is (index, entry) so the removal can be put back;
    (unchanged list, None) when the id is not found."""
    for i, entry in enumerate(stations):
        if entry["id"] == sid:
            return stations[:i] + stations[i + 1:], (i, entry)
    return list(stations), None


def restore(stations, undo):
    """Put a removed station back where it was. `undo` is what remove returned; a no-op if it is None or the
    station is already back."""
    if not undo:
        return list(stations)
    index, entry = undo
    out = list(stations)
    if any(e["id"] == entry["id"] for e in out):
        return out
    out.insert(max(0, min(index, len(out))), entry)
    return out


def matches(entry, query):
    """True when every word of `query` is somewhere in the row (name, frequency, band, mode or note). An
    empty query matches everything."""
    terms = (query or "").strip().lower().split()
    if not terms:
        return True
    hay = " ".join([entry["name"], f"{entry['mhz']:.4f}", entry["band"],
                    entry["modulation"], entry["note"]]).lower()
    return all(term in hay for term in terms)


def filter_stations(stations, query="", favourites_only=False):
    out = [e for e in stations if matches(e, query)]
    if favourites_only:
        out = [e for e in out if e["favourite"]]
    return out


def sort_stations(stations, by="freq"):
    """Favourites first, then by frequency (default) or most-recently heard."""
    second = (lambda e: -e["heard"]) if by == "heard" else (lambda e: e["mhz"])
    return sorted(stations, key=lambda e: (not e["favourite"], second(e)))


def age_text(heard, now=None):
    """How long ago a station was heard, a few characters: '12s', '4m', '3h', '2d', or '' with no time."""
    if not heard:
        return ""
    now = time.time() if now is None else now
    secs = max(0, int(now - heard))
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m"
    if secs < 86400:
        return f"{secs // 3600}h"
    return f"{secs // 86400}d"


def station_label(entry, now=None):
    """One row for the browser: a star for a favourite, the name (or a placeholder), the frequency, then the
    band, mode and how long ago it was heard where those are known."""
    star = "★ " if entry["favourite"] else ""
    name = entry["name"] or "(unnamed)"
    extras = [bit for bit in (entry["band"], entry["modulation"], age_text(entry["heard"], now)) if bit]
    tail = ("   " + "  ".join(extras)) if extras else ""
    return f"{star}{name}   {entry['mhz']:.4f} MHz{tail}"


def start_range_scan(panel, group):
    """Start the SDR panel's ordinary spectrum Scan with a saved range's channel plan."""
    plan = favourites.scan_plan(group)
    if not plan or plan["kind"] != "range":
        return False, "Select a saved range group."
    engine = panel.sdr
    if engine is None or panel.bias_busy:
        return False, "The SDR receiver is not ready."
    start, stop, step = (plan[key] for key in ("start_hz", "stop_hz", "step_hz"))
    low, high = start / 1e6, stop / 1e6
    minimum, maximum = engine.tune_limits()
    if not minimum <= low <= high <= maximum:
        return False, "The saved range is outside the receiver's tuning limits."
    mode = plan["mode"].upper()
    if mode not in engine.modulations:
        return False, "The receiver does not support %s." % mode

    channels = [{"freq_mhz": hz / 1e6} for hz in range(start, stop + 1, step)]
    panel.halt()
    if getattr(engine, "seek_active", False):
        engine.stop_seek()
    panel.set_mode(mode)
    engine.preset_name = None
    engine.request_tune(low, recenter=True)
    panel.seeker.begin(1, low, low, high, engine.sample_rate, time.monotonic(), scanning=True,
                       modulation=mode, channels=channels, channel_khz=engine.if_bw_khz)
    panel.seeker.from_edge = True  # include the first channel on this pass
    engine.dirty = True
    return True, "Scanning %s. Press SCAN again to stop." % group["name"]


def files(path=None):
    """Every file this store may have written, for a Clear local data action."""
    path = path or STATIONS_PATH
    return [p for p in (path, path + ".tmp") if os.path.exists(p)]
