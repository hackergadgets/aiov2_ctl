"""Antenna A/B comparison (#488). Pure: no Qt, no radio.

When a band test has run, each station's frequency, its best and latest signal over noise, the noise floor
under it and the capture signature (gain, bandwidth, ppm, converter) are kept as a record named after the
antenna. Two records are compared station by station. Signal over noise is a ratio, so it survives automatic
gain better than absolute levels do, but the noise floor is an absolute dB figure and only means something
when both runs used the same fixed gain: compare() says so instead of pretending.
"""
import json
import math
import os
import re
import time

FILE_NAME = "antenna_ab.json"
NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,20}$")
NAME_HELP = "Antenna names are 1 to 20 letters, digits, dot, dash or underscore: test save whip"


def data_path(env=None, home=None):
    """The per-user data file, beside the app's other data under ~/.local/share/aiov2_ctl."""
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")
    root = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    return os.path.join(root, "aiov2_ctl", FILE_NAME)


def valid_name(name):
    return isinstance(name, str) and bool(NAME_RE.fullmatch(name))


def signature_dict(signature):
    """The panel's capture signature tuple (bandwidth kHz, gain mode, gain dB, ppm, converter MHz) as a dict."""
    if isinstance(signature, dict):
        return dict(signature)
    bw, mode, gain, ppm, conv = signature
    return {"if_bw_khz": bw, "gain_mode": mode, "gain_db": gain, "ppm": ppm, "converter_mhz": conv}


def _median(values):
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    mid = len(vals) // 2
    return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0


def _r(v, nd=2):
    return None if v is None else round(float(v), nd)


def snapshot(test, signature, name="", saved=None):
    """A record of a band test's stations. None when no station was ever read (nothing to compare)."""
    stations = []
    for s in getattr(test, "stations", None) or []:
        best, now = s.get("best"), s.get("now")
        if best is None and now is None:
            continue
        stations.append({"mhz": round(float(s["mhz"]), 6), "best": _r(best), "now": _r(now),
                         "floor": _r(s.get("floor"))})
    if not stations:
        return None
    return {"name": name, "saved": saved or time.strftime("%Y-%m-%d %H:%M"),
            "low": _r(getattr(test, "low", None), 6), "high": _r(getattr(test, "high", None), 6),
            "channel_khz": getattr(test, "channel_khz", None), "modulation": getattr(test, "modulation", None),
            "sample_rate": getattr(test, "sample_rate", None),
            "signature": signature_dict(signature), "stations": stations,
            "floor": _r(_median(s["floor"] for s in stations))}


def _number(value):
    return type(value) in (float, int) and abs(value) < 1e12 and math.isfinite(value)


def valid_record(record):
    if not isinstance(record, dict) or not valid_name(record.get("name")):
        return False
    if (not isinstance(record.get("signature"), dict) or not _number(record.get("channel_khz"))
            or record["channel_khz"] <= 0):
        return False
    stations = record.get("stations")
    return isinstance(stations, list) and bool(stations) and all(
        isinstance(row, dict) and _number(row.get("mhz")) and _number(_level(row))
        and (row.get("floor") is None or _number(row["floor"])) for row in stations)


def load_all(path, strict=False):
    """{lower-case name: record}; an absent or broken file is just empty."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except RecursionError as exc:
        if strict:
            raise ValueError("Invalid antenna file. Check the saved runs.") from exc
        return {}
    except (OSError, ValueError):
        if strict:
            raise
        return {}
    records = data.get("antennas") if isinstance(data, dict) else None
    if not isinstance(records, dict):
        if strict:
            raise ValueError("Invalid antenna file. Keep a backup and check the saved runs.")
        return {}
    valid = {k: v for k, v in records.items() if valid_record(v) and k == v["name"].lower()}
    if strict and len(valid) != len(records):
        raise ValueError("Invalid antenna record. Check the saved runs before replacing them.")
    return valid


def save_record(path, name, record, *, replace=True):
    """Store `record` under `name` (case-insensitive key, replacing any earlier run). Written atomically."""
    if not valid_name(name):
        raise ValueError(NAME_HELP)
    import fcntl
    from ops_agent.persistence import ensure_directory

    # The file inode changes at each atomic replace. Hold its stable parent
    # across the read, duplicate check and publication, as Favourites does.
    parent = os.path.dirname(os.path.abspath(path))
    ensure_directory(parent)
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        return _save_locked(path, name, record, replace)
    finally:
        os.close(directory)


def _save_locked(path, name, record, replace):
    from ops_agent.persistence import atomic_write_text
    records = load_all(path, strict=True)
    if not replace and name.lower() in records:
        raise ValueError("That antenna name is now in use. Choose another name.")
    records[name.lower()] = dict(record, name=name)
    if not valid_record(records[name.lower()]):
        raise ValueError("No valid antenna readings to save")
    atomic_write_text(path, json.dumps({"antennas": records}, indent=1, sort_keys=True, allow_nan=False))
    return records[name.lower()]


def load_record(path, name):
    return load_all(path).get((name or "").lower())


def list_names(path):
    """Saved antennas, newest first: [(name, saved, station count)]."""
    recs = sorted(load_all(path).values(), key=lambda r: str(r.get("saved", "")), reverse=True)
    return [(r.get("name", "?"), r.get("saved", ""), len(r["stations"])) for r in recs]


def _level(station):
    return station["best"] if station.get("best") is not None else station.get("now")


def compare(a, b):
    """B against A. Stations match when they are within half a channel width of each other.
    Returns {"rows": [(mhz, a_db, b_db, diff)], "only_a", "only_b", "median", "floor_diff", "warnings"}:
    diff and median are B minus A in dB (positive means B hears it better)."""
    width = min(a["channel_khz"], b["channel_khz"]) / 2000.0
    floors = []
    rows, used = [], set()
    only_a = []
    for sa in sorted(a["stations"], key=lambda s: s["mhz"]):
        best_j, best_d = None, None
        for j, sb in enumerate(b["stations"]):
            d = abs(sb["mhz"] - sa["mhz"])
            if j not in used and d <= width + 1e-9 and (best_d is None or d < best_d):
                best_j, best_d = j, d
        la = _level(sa)
        if best_j is None or la is None or _level(b["stations"][best_j]) is None:
            only_a.append(sa["mhz"])
            continue
        used.add(best_j)
        lb = _level(b["stations"][best_j])
        rows.append((sa["mhz"], la, lb, round(lb - la, 2)))
        floors.append((sa.get("floor"), b["stations"][best_j].get("floor")))
    only_b = sorted(sb["mhz"] for j, sb in enumerate(b["stations"]) if j not in used)
    median = _median(r[3] for r in rows)
    floor_diff = _median(y - x for x, y in floors if x is not None and y is not None)
    warnings = []
    sa_sig, sb_sig = a.get("signature") or {}, b.get("signature") or {}
    if sa_sig != sb_sig:
        changed = sorted(k for k in set(sa_sig) | set(sb_sig) if sa_sig.get(k) != sb_sig.get(k))
        warnings.append("Different settings (" + ", ".join(changed) + "): not a fair comparison.")
    if "auto" in (sa_sig.get("gain_mode"), sb_sig.get("gain_mode")):
        warnings.append("Auto gain: levels are not comparable, set RF gain to Manual.")
    elif any(sig.get("gain_mode") not in ("manual", "weak")
             or not _number(sig.get("gain_db"))
             for sig in (sa_sig, sb_sig)):
        warnings.append("Fixed RF gain unknown. Noise floors cannot be compared.")
    if a.get("sample_rate") != b.get("sample_rate"):
        warnings.append("Different sample rates.")
    if a.get("modulation") != b.get("modulation") or a.get("channel_khz") != b.get("channel_khz"):
        warnings.append("Different channel widths or modulation.")
    if not rows:
        warnings.append("No stations in common.")
    return {"a": a.get("name", "A"), "b": b.get("name", "B"), "rows": rows, "only_a": only_a, "only_b": only_b,
            "median": None if median is None else round(median, 2),
            "floors": floors, "floor_diff": None if warnings or floor_diff is None else round(floor_diff, 2),
            "warnings": warnings}


def _db(v):
    return "  --" if v is None else f"{v:+5.1f}"


def table_lines(result, rows_fit, columns=1):
    """Text for the side-by-side table in zone B: a heading, station rows (in up to `columns` columns, as many
    as fit), then a summary. Every line is plain text so the painter only lays it out."""
    head = f"{'MHz':>9} {'A dB':>5} {'B dB':>5} {'B-A':>5}"
    cells = [f"{mhz:9.3f} {_db(x)} {_db(y)} {_db(d)}" for mhz, x, y, d in result["rows"]]
    per_col = max(1, rows_fit)
    cols = max(1, columns)
    shown = cells[:per_col * cols]
    lines = [" | ".join([head] * min(cols, max(1, -(-len(shown) // per_col))))]
    for i in range(min(per_col, len(shown))):
        lines.append(" | ".join(shown[i + k * per_col] for k in range(cols) if i + k * per_col < len(shown)))
    med = "--" if result["median"] is None else f"{result['median']:+.1f} dB"
    floor = "--" if result["floor_diff"] is None else f"{result['floor_diff']:+.1f} dB"
    more = len(cells) - len(shown)
    summary = f"A {result['a']}, B {result['b']}: median {med}, floor {floor}"
    if more > 0:
        summary += f", {more} more"
    if result["only_a"] or result["only_b"]:
        summary += f", unmatched {len(result['only_a'])}/{len(result['only_b'])}"
    return lines, summary, list(result["warnings"])
