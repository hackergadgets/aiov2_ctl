"""
Band plan lookups for the strip under the waterfall.

Nothing here touches a radio. It reads a small JSON file of UK and IARU Region 1 allocations (amateur bands with
their segments, PMR446, marine VHF, airband, ISM, broadcast FM and DAB) and answers three questions: what lies
inside a span, what is the name at a frequency, and where can the user jump to. Each band carries the plan its
figures come from, so the app can show the source on hover.

The figures are kept conservative and are for display only. A user copy in Settings can replace the shipped file.

File shape (frequencies in Hz):
    {"name": ..., "date": ..., "bands": [
        {"name": "2 m amateur", "lo": 144000000, "hi": 146000000, "kind": "amateur", "source": "...",
         "segments": [{"name": "CW", "lo": ..., "hi": ...}],               optional
         "channels": [{"name": "Ch 16", "freq": ..., "width": 25000}]}]}   optional
"""

import json
from pathlib import Path

DEFAULT_PATH = Path(__file__).with_name("data") / "bandplan_uk.json"


def load(path=None):
    """The plan as a dict, from the given file or the shipped one. A missing or broken user file falls back to
    the shipped plan, so the strip never goes blank."""
    for p in ([Path(path)] if path else []) + [DEFAULT_PATH]:
        try:
            data = json.loads(Path(p).read_text())
            if isinstance(data.get("bands"), list):
                return data
        except (OSError, ValueError, AttributeError):
            continue
    return {"bands": []}


def _items(plan):
    """Every band, segment and channel as a flat entry with lo, hi, name, level, band and source."""
    for band in plan.get("bands", []):
        src = band.get("source", "")
        yield {"name": band["name"], "lo": band["lo"], "hi": band["hi"], "level": "band",
               "kind": band.get("kind", ""), "band": band["name"], "source": src}
        for seg in band.get("segments", []):
            yield {"name": seg["name"], "lo": seg["lo"], "hi": seg["hi"], "level": "segment",
                   "kind": band.get("kind", ""), "band": band["name"], "source": src}
        for ch in band.get("channels", []):
            half = ch.get("width", 0) / 2
            yield {"name": ch["name"], "lo": ch["freq"] - half, "hi": ch["freq"] + half, "level": "channel",
                   "kind": band.get("kind", ""), "band": band["name"], "source": src, "freq": ch["freq"]}


def overlapping(plan, lo, hi, levels=("band", "segment", "channel")):
    """Entries that overlap the span lo to hi in Hz, sorted by start, each clipped edges included as given."""
    if lo > hi:
        lo, hi = hi, lo
    found = [e for e in _items(plan) if e["level"] in levels and e["lo"] < hi and e["hi"] > lo]
    return sorted(found, key=lambda e: (e["lo"], e["hi"]))


def name_at(plan, freq):
    """The most specific name at a frequency: channel, then segment, then band, as 'Band: part'. None if the
    frequency is outside every entry."""
    rank = {"channel": 0, "segment": 1, "band": 2}
    hits = [e for e in _items(plan) if e["lo"] <= freq <= e["hi"]]
    if not hits:
        return None
    best = min(hits, key=lambda e: (rank[e["level"]], e["hi"] - e["lo"]))
    return best["name"] if best["level"] == "band" else f"{best['band']}: {best['name']}"


def jump_list(plan, kinds=None):
    """(label, centre Hz, span Hz) for each band in frequency order, for a jump menu. kinds limits the list."""
    out = []
    for band in plan.get("bands", []):
        if kinds and band.get("kind") not in kinds:
            continue
        out.append((band["name"], (band["lo"] + band["hi"]) // 2, band["hi"] - band["lo"]))
    return sorted(out, key=lambda j: j[1])
