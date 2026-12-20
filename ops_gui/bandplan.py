"""
Band plan lookups for the strip under the waterfall.

Nothing here touches a radio. It reads a small JSON file of UK and IARU Region 1 allocations (amateur bands with
their segments, PMR446, marine VHF, airband, ISM, broadcast FM and DAB) and answers three questions: what lies
inside a span, what is the name at a frequency, and where can the user jump to. Each band carries the plan its
figures come from, so the app can show the source on hover.

The figures are kept conservative and are for display only. A user copy (bandplan.json in the preferences folder,
or the file named by the sdr_bandplan_path preference) replaces the shipped file; the strip and Settings edit and
reloads it. Malformed entries in a user copy are dropped rather than breaking the strip.

File shape (frequencies in Hz):
    {"name": ..., "date": ..., "bands": [
        {"name": "2 m amateur", "lo": 144000000, "hi": 146000000, "kind": "amateur", "source": "...",
         "segments": [{"name": "CW", "lo": ..., "hi": ...}],               optional
         "channels": [{"name": "Ch 16", "freq": ..., "width": 25000}]}]}   optional
"""

import json
import math
from pathlib import Path

from ops_agent.persistence import atomic_write_text
from ops_agent.preferences import PREFERENCES_DIR, load_preferences

DEFAULT_PATH = Path(__file__).with_name("data") / "bandplan_uk.json"
USER_PATH = Path(PREFERENCES_DIR) / "bandplan.json"
PREF_KEY = "sdr_bandplan_path"


def user_path(prefs=None):
    """Where the editable copy lives: the 'sdr_bandplan_path' preference when set, else USER_PATH."""
    if prefs is None:
        try:
            prefs = load_preferences()
        except Exception:
            prefs = {}
    custom = prefs.get(PREF_KEY) if isinstance(prefs, dict) else None
    if isinstance(custom, str) and custom.strip():
        try:
            return Path(custom.strip()).expanduser()
        except RuntimeError:
            return USER_PATH
    return USER_PATH


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e18 and math.isfinite(v)


def _span_ok(d):
    return (isinstance(d, dict) and isinstance(d.get("name"), str) and _num(d.get("lo")) and _num(d.get("hi"))
            and d["lo"] < d["hi"])


def _channel_ok(c):
    return (isinstance(c, dict) and isinstance(c.get("name"), str) and _num(c.get("freq"))
            and _num(c.get("width", 0)) and c.get("width", 0) >= 0)


def validate(plan):
    """A copy of the plan with malformed entries dropped: a band or segment needs a name and numeric lo < hi, a
    channel a name, a numeric freq and a non-negative width. None if the plan is not a dict with a bands list."""
    if not isinstance(plan, dict) or not isinstance(plan.get("bands"), list):
        return None
    bands = []
    for band in plan["bands"]:
        if not _span_ok(band):
            continue
        band = dict(band)
        if not isinstance(band.get("kind", ""), str):
            band["kind"] = ""
        band.setdefault("date", plan.get("date", ""))
        if not isinstance(band.get("source"), str):
            band["source"] = ""
        segs, chans = band.get("segments", []), band.get("channels", [])
        band["segments"] = [s for s in segs if _span_ok(s)] if isinstance(segs, list) else []
        band["channels"] = [c for c in chans if _channel_ok(c)] if isinstance(chans, list) else []
        bands.append(band)
    return dict(plan, bands=bands)


def parse_edit(text):
    """Explicit edits must never silently discard a broken row or fall back."""
    raw = json.loads(text)
    plan = validate(raw)
    if not plan or not plan["bands"] or len(plan["bands"]) != len(raw["bands"]):
        raise ValueError("Each band needs a name and increasing frequency limits in Hz.")
    for original, band in zip(raw["bands"], plan["bands"]):
        if any(not isinstance(original.get(k, ""), str) for k in ("kind", "source")) or not isinstance(band["date"], str):
            raise ValueError(f"{band['name']}: use text for kind, source and date.")
        for key in ("segments", "channels"):
            if original.get(key, []) != band[key]:
                raise ValueError(f"{band['name']}: check {key}.")
    return plan


def load(path=None):
    """The plan as a dict, from the given file (default: the user copy) or the shipped one. A missing or broken
    user file, or one with no usable bands, falls back to the shipped plan, so the strip never goes blank."""
    for p in (Path(path) if path else USER_PATH, DEFAULT_PATH):
        try:
            data = validate(json.loads(Path(p).read_text(encoding="utf-8")))
        except (OSError, ValueError, RecursionError):
            continue
        if data and data["bands"]:
            return data
    return {"bands": []}


def export_default(path=None, overwrite=False):
    """Seed an editable copy of the shipped plan at path (default: the user copy) and return its path. An
    existing file is kept unless overwrite is set, so a user's edits are never lost."""
    dest = Path(path) if path else USER_PATH
    if dest.exists() and not overwrite:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(str(dest), DEFAULT_PATH.read_text(encoding="utf-8"))
    return dest


def _items(plan):
    """Every band, segment and channel as a flat entry with lo, hi, name, level, band and source."""
    for band in plan.get("bands", []):
        src = band.get("source", "")
        if src and band.get("date"):
            src += f" ({band['date']})"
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


def edit_dialog(parent, apply_plan=None):
    """Edit the user's JSON in place, including a damaged copy that needs repair."""
    from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QMessageBox, QPlainTextEdit, QVBoxLayout

    try:
        path = user_path()
        if path.resolve() == DEFAULT_PATH.resolve():
            raise ValueError("Choose a user copy instead of the installed plan.")
        text = (path if path.exists() else DEFAULT_PATH).read_text(encoding="utf-8")
    except (OSError, ValueError, RuntimeError) as exc:
        QMessageBox.warning(parent, "Cannot open band plan", str(exc))
        return
    dialog = QDialog(parent)
    dialog.setWindowTitle("Edit band plan")
    layout = QVBoxLayout(dialog)
    info = QLabel(f"{path} • Frequencies in Hz")
    info.setWordWrap(True)
    layout.addWidget(info)
    editor = QPlainTextEdit(text)
    layout.addWidget(editor)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    layout.addWidget(buttons)

    def save():
        raw = editor.toPlainText()
        try:
            plan = parse_edit(raw)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(str(path), raw)
        except (ValueError, OSError, RecursionError) as exc:
            info.setText(f"Check band plan: {exc}")
            return
        if apply_plan:
            apply_plan(plan)
        dialog.accept()

    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    dialog.resize(560, 360)
    dialog.exec()
