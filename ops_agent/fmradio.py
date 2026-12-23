"""Retro FM radio: a thin coordinating layer over the SDR receiver (#512).

This holds no DSP of its own. The dongle, the WFM demodulator, the spectrum and the RDS decoder all
live in ops_agent.sdr; this module just drives that one engine for the simple "listen to local radio"
case: stay inside the FM broadcast band, step up and down in 0.1 or 0.01 MHz clicks, snap to the nearest strong
station using the receiver's own signal readings, remember favourites, and surface the RDS station name
that sdr.py already decodes.

Everything that is pure band arithmetic, snap selection and the favourites store is kept as plain
functions and a small store class, so it can be tested with no screen and no dongle. FmRadio itself only
coordinates and holds state; it never touches IQ samples. Receive only: nothing here can transmit.
"""
import json
import os

from . import favourites
from .persistence import atomic_write_text
from .preferences import PREFERENCES_DIR

# The FM broadcast band and the tuning grid, fixed for the simple radio face.
FM_BAND_LOW_MHZ = 87.5
FM_BAND_HIGH_MHZ = 108.0
FM_STEP_MHZ = 0.1
FM_FINE_STEP_MHZ = 0.01
FM_PROFILE_NAME = "FM BC"

# How strong, in dB above the local noise, a peak must be before "snap to station" will stop on it.
DEFAULT_SNAP_MIN_DB = 8.0
# Full-scale for the signal meter: the reading in dB that fills the bar.
SIGNAL_FULL_DB = 40.0

FM_FAVOURITES_PATH = os.path.join(PREFERENCES_DIR, "fm_favourites.json")

# A fresh radio starts with no presets (#524): a fixed list of names is only right for one transmitter area,
# so names come from RDS or from what the user saves. Existing saved presets are never touched. The old list
# lives on as the optional, labelled built-in set in ops_agent.fm_stations.
DEFAULT_FAVOURITES = []

MAX_FAVOURITES = 50
NAME_LEN = 24


# ---- pure band arithmetic (no engine, no screen) -------------------------------------------------

def clamp(mhz):
    """Hold a frequency inside the FM band."""
    return max(FM_BAND_LOW_MHZ, min(FM_BAND_HIGH_MHZ, float(mhz)))


def snap_step(mhz, step=FM_STEP_MHZ):
    """Round a frequency onto the selected tuning grid measured from the bottom of the band."""
    steps = round((float(mhz) - FM_BAND_LOW_MHZ) / step)
    return clamp(round(FM_BAND_LOW_MHZ + steps * step, 2))


def in_band(mhz):
    """True when a frequency sits within the FM band (small tolerance for float error)."""
    return FM_BAND_LOW_MHZ - 1e-9 <= float(mhz) <= FM_BAND_HIGH_MHZ + 1e-9


def step_freq(mhz, direction, step=FM_STEP_MHZ):
    """One tuning click up (direction > 0) or down, wrapping round the ends of the band.

    Stepping up off the top lands on the bottom; stepping down off the bottom lands on the top, so a
    one-thumb D-pad can run right round the dial.
    """
    sign = 1 if direction >= 0 else -1
    nxt = round(snap_step(mhz, FM_FINE_STEP_MHZ) + sign * step, 2)
    if nxt > FM_BAND_HIGH_MHZ + 1e-9:
        return FM_BAND_LOW_MHZ
    if nxt < FM_BAND_LOW_MHZ - 1e-9:
        return FM_BAND_HIGH_MHZ
    return nxt


def next_strong(mhz, direction, candidates, min_db=DEFAULT_SNAP_MIN_DB):
    """The nearest station strictly beyond `mhz` in `direction`, strong enough and inside the band.

    `candidates` is an iterable of dicts with "freq_mhz" and "db" (exactly what the receiver's own
    station scan returns). Only the signal level decides whether a peak counts, so no DSP is repeated
    here. Wraps round the band ends so seeking never gets stuck, and returns None when nothing clears
    the threshold.
    """
    current = snap_step(mhz, FM_FINE_STEP_MHZ)
    sign = 1 if direction >= 0 else -1
    strong = [
        c for c in candidates
        if c.get("db") is not None and float(c["db"]) >= min_db and in_band(c.get("freq_mhz", 0.0))
        and abs(snap_step(c["freq_mhz"]) - current) > FM_STEP_MHZ / 2.0 + 1e-9
    ]
    if not strong:
        return None
    ahead = [c for c in strong if (float(c["freq_mhz"]) - current) * sign > 0]
    if ahead:
        pick = min(ahead, key=lambda c: abs(float(c["freq_mhz"]) - current))
        return snap_step(pick["freq_mhz"])
    # Nothing ahead: wrap to the far end and take the furthest station in the travel direction.
    wrapped = max(strong, key=lambda c: float(c["freq_mhz"]) * -sign)
    return snap_step(wrapped["freq_mhz"])


def signal_fraction(signal_db, full_db=SIGNAL_FULL_DB):
    """A 0..1 fill for the signal meter from a dB-above-noise reading, or 0.0 when there is none."""
    if signal_db is None:
        return 0.0
    return max(0.0, min(1.0, float(signal_db) / full_db))


def clean_name(text):
    """Trim a favourite's label to something tidy and bounded."""
    return "".join(ch for ch in str(text or "") if ch >= " ").strip()[:NAME_LEN]


# ---- favourites store (atomic, like the other stores) --------------------------------------------

class FavouritesStore:
    """A tiny ordered list of favourite FM stations, written atomically under the preferences dir.

    Document shape: {"v": 1, "stations": [{"f": 98.8, "n": "Radio 1"}, ...]}. Frequencies are MHz on the
    0.01 grid; a fresh store starts empty. No engine or screen is needed to use it.
    """

    def __init__(self, path=None, defaults=None):
        self.path = path or FM_FAVOURITES_PATH
        # The default store is the one shared saved-items document; an explicit path keeps the old
        # stand-alone fm_favourites.json format, so the tests and any import of an old file still work.
        self._shared = self.path == FM_FAVOURITES_PATH
        self._defaults = DEFAULT_FAVOURITES if defaults is None else defaults

    @staticmethod
    def _to_item(station):
        """An FM favourite ({'f': MHz, 'n'}) as a shared-store frequency item ({'f': Hz, 'm': 'wfm'})."""
        return {"n": station.get("n", ""), "f": int(round(float(station["f"]) * 1e6)), "m": "wfm"}

    @staticmethod
    def _from_item(it):
        """A shared-store frequency item back as an FM favourite in MHz."""
        return {"f": (it.get("f") or 0) / 1e6, "n": it.get("n", "")}

    def _normalise(self, stations):
        out = []
        seen = set()
        for item in stations or []:
            try:
                if not in_band(item["f"]):
                    continue
                freq = snap_step(item["f"], FM_FINE_STEP_MHZ)
            except (KeyError, TypeError, ValueError):
                continue
            if not in_band(freq) or freq in seen:
                continue
            seen.add(freq)
            out.append({"f": freq, "n": clean_name(item.get("n"))})
            if len(out) >= MAX_FAVOURITES:
                break
        return out

    def load(self):
        if self._shared:
            doc = favourites.load()
            items = favourites.fm_presets(doc)
            if favourites.group(doc, favourites.FM_GID) is not None:
                return self._normalise(self._from_item(it) for it in items)
            stations = self._normalise(self._defaults)
            favourites.set_fm_presets(doc, [self._to_item(s) for s in stations])
            favourites.save(doc)
            return stations
        try:
            with open(self.path, encoding="utf-8") as f:
                doc = json.load(f)
            stations = self._normalise(doc.get("stations"))
        except (OSError, ValueError, AttributeError):
            stations = self._normalise(self._defaults)
            self._write(stations)
        return stations

    def _write(self, stations):
        if self._shared:
            doc = favourites.load()
            favourites.set_fm_presets(doc, [self._to_item(s) for s in stations])
            favourites.save(doc)
            return stations
        doc = {"v": 1, "stations": stations}
        atomic_write_text(self.path, json.dumps(doc, indent=1), mode=0o600)
        return stations

    def contains(self, mhz):
        target = snap_step(mhz, FM_FINE_STEP_MHZ)
        return any(s["f"] == target for s in self.load())

    def add(self, mhz, name="", *, step=FM_STEP_MHZ):
        """Add (or rename) a station and return the new list. Out-of-band frequencies are ignored."""
        try:
            raw = float(mhz)
        except (TypeError, ValueError):
            return self.load()
        # Guard the raw value: snap_step clamps into the band, so check before snapping.
        if not (FM_BAND_LOW_MHZ - step / 2.0 <= raw <= FM_BAND_HIGH_MHZ + step / 2.0):
            return self.load()
        target = snap_step(raw, step)
        stations = [s for s in self.load() if s["f"] != target]
        stations.append({"f": target, "n": clean_name(name)})
        stations.sort(key=lambda s: s["f"])
        return self._write(stations[:MAX_FAVOURITES])

    def remove(self, mhz):
        target = snap_step(mhz, FM_FINE_STEP_MHZ)
        stations = [s for s in self.load() if s["f"] != target]
        return self._write(stations)

    def toggle(self, mhz, name=""):
        """Drop the station if it is already a favourite, otherwise add it. Returns the new list."""
        return self.remove(mhz) if self.contains(mhz) else self.add(mhz, name, step=FM_FINE_STEP_MHZ)


# ---- the coordinator -----------------------------------------------------------------------------

def _fm_profile(sdr):
    """The engine's FM broadcast band profile, so tunes land with the right mode and width."""
    for profile in getattr(sdr, "BAND_PROFILES", []):
        if profile.get("name") == FM_PROFILE_NAME:
            return profile
    return None


class FmRadio:
    """Drives the shared SDR engine as a plain FM radio. Holds state and coordinates only."""

    def __init__(self, sdr, favourites=None):
        self._sdr = sdr
        self.step_mhz = FM_STEP_MHZ
        self.favourites = favourites if favourites is not None else FavouritesStore()

    @property
    def active(self):
        return bool(getattr(self._sdr, "active", False))

    @property
    def mhz(self):
        pending = getattr(self._sdr, "pending_freq", None)
        freq = pending if pending is not None else getattr(self._sdr, "freq_mhz", FM_BAND_LOW_MHZ)
        return snap_step(freq, FM_FINE_STEP_MHZ)

    def _apply(self, mhz):
        """Point the receiver at an FM frequency in WFM. All the real work happens in sdr.py."""
        target = snap_step(mhz, FM_FINE_STEP_MHZ)
        self._sdr.band_profile_name = FM_PROFILE_NAME
        self._sdr.preset_name = None
        if getattr(self._sdr, "modulation", None) != "WFM":
            self._sdr.set_modulation("WFM")
        self._sdr.request_tune(target, recenter=True)
        return target

    def tune(self, mhz, *, step=None):
        """Go to a typed/clicked frequency, snapped to the band and the selected grid."""
        return self._apply(snap_step(mhz, self.step_mhz if step is None else step))

    def tune_up(self):
        return self._apply(step_freq(self.mhz, 1, self.step_mhz))

    def tune_down(self):
        return self._apply(step_freq(self.mhz, -1, self.step_mhz))

    def candidates(self):
        """Strong peaks the receiver currently sees across the FM band (its own scan, no new DSP)."""
        return self._sdr.station_scan_candidates(limit=16, profile=_fm_profile(self._sdr), remember=False)

    def seek(self, direction, min_db=DEFAULT_SNAP_MIN_DB):
        """Snap to the next strong station in a direction, or stay put when none clears the threshold."""
        target = next_strong(self.mhz, direction, self.candidates(), min_db=min_db)
        return self._apply(target) if target is not None else None

    def seek_up(self, min_db=DEFAULT_SNAP_MIN_DB):
        return self.seek(1, min_db=min_db)

    def seek_down(self, min_db=DEFAULT_SNAP_MIN_DB):
        return self.seek(-1, min_db=min_db)

    def _rds(self):
        pending = getattr(self._sdr, "pending_freq", None)
        if pending is not None and pending != getattr(self._sdr, "freq_mhz", None):
            return {}  # RDS still belongs to the previous station while the tune is queued.
        state = self._sdr.rds_state() if hasattr(self._sdr, "rds_state") else None
        return state or {}

    def station_name(self):
        """The RDS programme service name sdr.py has decoded, or None when there is not one yet."""
        return (self._rds().get("ps") or "").strip() or None

    def radiotext(self):
        return (self._rds().get("radiotext") or "").strip() or None

    def stereo(self):
        """True/False from RDS when known, else None (no decode yet)."""
        return self._rds().get("stereo")

    def signal_db(self):
        reading = getattr(self._sdr, "signal_db", None)
        if reading is None and callable(getattr(self._sdr, "snr_db", None)):        # the receiver's own name for it
            reading = self._sdr.snr_db()
        return reading

    def signal_fraction(self, full_db=SIGNAL_FULL_DB):
        return signal_fraction(self.signal_db(), full_db=full_db)

    # ---- favourites passthrough, so the face talks to one object
    def list_favourites(self):
        return self.favourites.load()

    def is_favourite(self, mhz=None):
        return self.favourites.contains(self.mhz if mhz is None else mhz)

    def toggle_favourite(self, name=""):
        return self.favourites.toggle(self.mhz, name=name or (self.station_name() or ""))

    def save_favourite(self, name=""):
        return self.favourites.add(self.mhz, name, step=FM_FINE_STEP_MHZ)

    def remove_favourite(self):
        return self.favourites.remove(self.mhz)

    def play_favourite(self, mhz):
        return self._apply(mhz)
