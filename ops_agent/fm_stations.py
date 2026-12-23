"""Which FM broadcast stations the app names, and which ones preset stepping visits (#524).

A station name is only shown when it is true where the user is. The names come from two places: the RDS
programme service name the station itself sends (decoded in ops_agent.sdr), and the stations the user has
saved. A frequency with no known name is shown as the frequency.

The list the app first shipped with was written for one transmitter area. It is kept as one optional set,
labelled with the area it covers, and it is off unless the user turns it on (preferences ui.fm_builtin_set).

Stepping through presets visits the user's saved stations first, then what the last FM scan found, then
the built-in set when it is on. Pure functions, plus two small readers for the saved stores. Receive only.
"""
from . import favourites
from .preferences import load_preferences, update_preferences

FM_LOW_MHZ, FM_HIGH_MHZ = 87.5, 108.0
# Two entries closer than this are the same channel (FM broadcast sits on a 100 kHz raster).
SAME_CHANNEL_MHZ = 0.05
PREF_KEY = "fm_builtin_set"

BUILTIN_SET = {
    "area": "London and South East England",
    "label": "Built-in UK stations (London and South East England only)",
    # The BBC and Classic FM from Wrotham, the rest from Croydon. Checked against published lists in December 2026.
    "stations": (
        ("Radio 1", 98.8),
        ("Radio 2", 89.1),
        ("Radio 3", 91.3),
        ("Radio 4", 93.5),
        ("Classic", 100.9),
        ("Capital", 95.8),
        ("LBC", 97.3),
        ("Smooth", 102.2),
        ("Magic", 105.4),
        ("Heart", 106.2),
    ),
}


def in_band(mhz):
    try:
        return FM_LOW_MHZ - 1e-9 <= float(mhz) <= FM_HIGH_MHZ + 1e-9
    except (TypeError, ValueError):
        return False


def frequency_label(mhz):
    """How a station with no known name is shown: its frequency."""
    return "%s MHz" % format(round(float(mhz), 2), "g")


def is_frequency_label(name, mhz):
    return name == frequency_label(mhz)


def _near(mhz, entries):
    return any(abs(float(mhz) - m) < SAME_CHANNEL_MHZ for _, m in entries)


def builtin_enabled(prefs=None):
    """True only when the user has turned the built-in set on. A fresh install has it off."""
    if prefs is None:
        try:
            prefs = load_preferences()
        except Exception:  # noqa: BLE001 - a damaged preferences file leaves the set off
            return False
    ui = prefs.get("ui") if isinstance(prefs, dict) else None
    return isinstance(ui, dict) and ui.get(PREF_KEY) is True


def set_builtin_enabled(on):
    """Turn the built-in set on or off, saved atomically with the other preferences. True when saved."""
    return update_preferences({"ui": {PREF_KEY: bool(on)}})


def builtin_stations(enabled):
    return list(BUILTIN_SET["stations"]) if enabled else []


def saved_stations(doc=None):
    """The user's saved FM stations as (name, MHz), low to high: the radio's presets and any remembered
    WFM station inside the broadcast band. The name is "" when the user saved it without one."""
    if doc is None:
        try:
            doc = favourites.load()
        except Exception:  # noqa: BLE001 - no saved stations is the safe answer
            return []
    out = []
    for it in favourites.fm_presets(doc):
        try:
            mhz = round(float(it.get("f") or 0) / 1e6, 2)
        except (TypeError, ValueError):
            continue
        if in_band(mhz) and not _near(mhz, out):
            out.append(((it.get("n") or "").strip(), mhz))
    for row in favourites.stations_of(doc):
        if str(row.get("modulation") or "").upper() != "WFM":
            continue
        try:
            mhz = round(float(row.get("mhz")), 2)
        except (TypeError, ValueError):
            continue
        if in_band(mhz) and not _near(mhz, out):
            out.append(((row.get("name") or "").strip(), mhz))
    out.sort(key=lambda s: s[1])
    return out


def named(saved, builtin=()):
    """Every (name, MHz) the app may show a name for: saved names first, then the built-in set if on."""
    out = [(n, m) for n, m in saved if n]
    out += [(n, m) for n, m in builtin if not _near(m, out)]
    return out


def name_for(mhz, names):
    """The known name for a frequency, or None. Only an entry on the same channel counts."""
    try:
        mhz = float(mhz)
    except (TypeError, ValueError):
        return None
    best = min(names or (), key=lambda s: abs(s[1] - mhz), default=None)
    if best and abs(best[1] - mhz) < SAME_CHANNEL_MHZ:
        return best[0]
    return None


def step_list(saved, scanned=(), builtin=()):
    """The (label, MHz) list preset stepping walks: saved stations, then the last scan's stations not
    already saved, then the built-in set when it is on. A label is a known name or the frequency."""
    names = named(saved, builtin)
    out = []
    for name, mhz in saved:
        out.append((name or frequency_label(mhz), mhz))
    for mhz in scanned or ():
        try:
            mhz = round(float(mhz), 1)
        except (TypeError, ValueError):
            continue
        if in_band(mhz) and not _near(mhz, out):
            out.append((name_for(mhz, names) or frequency_label(mhz), mhz))
    for name, mhz in builtin:
        if not _near(mhz, out):
            out.append((name, mhz))
    return out
