"""The comms plan: how a group of people reach each other, kept in one private file on the device.

It holds a PACE plan (Primary, Alternate, Contingency, Emergency: four ways to make contact, tried in that
order), the check-in times, the contacts and the repeaters. Names, numbers and meeting arrangements are nobody
else's business, so the file is written 0600 in a folder of its own that is 0700, a copy that has become more
open than that is tightened when it is read. The debug report, the recovery bundle and the MQTT bridge never read it.
An assistant can, through data_sources, but only once the person turns that on or says yes on the screen: it is off for
Local AI and for Claude and Codex until then. There is no export here on purpose.

No Qt and no radio. Everything takes the path as an argument so it can be tested in a temporary folder.
"""
import json
import math
import os
import re
import stat
from collections import namedtuple

from .persistence import atomic_write_bytes, atomic_write_text, ensure_directory, regular_file_opener
from .preferences import PREFERENCES_DIR

PLAN_DIR = os.path.join(PREFERENCES_DIR, "comms")
PLAN_PATH = os.path.join(PLAN_DIR, "plan.json")
VERSION = 1
FILE_MODE, FOLDER_MODE = 0o600, 0o700
MAX_BYTES = 1024 * 1024
MAX_ROWS = 200
MAX_TEXT = 200

PACE = (("primary", "Primary"), ("alternate", "Alternate"),
        ("contingency", "Contingency"), ("emergency", "Emergency"))

Field = namedtuple("Field", "key label hint kind required")
FIELDS = {
    "pace": (Field("method", "Method", "What to use, for example PMR446 channel 3", "text", False),
             Field("details", "Details", "Who to call, when to give up and move to the next one", "text", False)),
    "checkins": (Field("time", "Time", "24 hour local time, for example 18:30", "time", True),
                 Field("who", "Who", "Who should be listening", "text", False),
                 Field("how", "How", "The channel or the way you make contact", "text", False),
                 Field("note", "Note", "", "text", False)),
    "contacts": (Field("name", "Name", "", "text", True),
                 Field("callsign", "Call sign", "", "text", False),
                 Field("reach", "Reach on", "A phone number, mesh name or channel", "text", False),
                 Field("note", "Note", "", "text", False)),
    "repeaters": (Field("name", "Name", "The call sign or the place", "text", True),
                  Field("output", "Output MHz", "What you listen on, for example 145.725", "mhz", True),
                  Field("input", "Input MHz", "What your own radio sends on", "mhz", False),
                  Field("tone", "Tone", "CTCSS tone or DMR details", "text", False),
                  Field("note", "Note", "", "text", False)),
}
LISTS = ("checkins", "contacts", "repeaters")

# state: "new" (no file yet), "ok", "damaged" (some or all of it could not be used, so a save keeps the original
# beside it) or "locked" (it could not be read, or a newer version wrote it, so a save is refused).
Loaded = namedtuple("Loaded", "plan state note")


def empty():
    return {"version": VERSION, "pace": {key: {"method": "", "details": ""} for key, _ in PACE},
            "checkins": [], "contacts": [], "repeaters": []}


# ---- validation

def clean_text(value):
    """One line of printable text with the spaces tidied. ValueError when it is not text or is too long."""
    if not isinstance(value, str):
        raise ValueError("Use text here.")
    text = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    if len(text) > MAX_TEXT:
        raise ValueError(f"Keep it to {MAX_TEXT} characters.")
    return text


def clean_time(value):
    """HH:MM from what a person types: 18:30, 1830, 18.30, 8:05 or just 8."""
    text = clean_text(value)
    match = re.fullmatch(r"([0-9]{1,2})(?:[:. ]?([0-9]{2}))?", text)
    if not match or int(match[1]) > 23 or int(match[2] or 0) > 59:
        raise ValueError("Use a 24 hour time, for example 18:30.")
    return f"{int(match[1]):02d}:{int(match[2] or 0):02d}"


def clean_mhz(value):
    """A frequency as MHz text, for example '145.725', or '' when it was left empty."""
    text = clean_text(value)
    if text.lower().endswith("mhz"):
        text = text[:-3].strip()
    if not text:
        return ""
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]*)?", text):
        raise ValueError("Use a frequency in MHz, for example 145.725.")
    mhz = float(text)
    if not math.isfinite(mhz) or not 0.1 <= mhz <= 6000:
        raise ValueError("Use a frequency in MHz between 0.1 and 6000.")
    whole, _, part = f"{mhz:.6f}".partition(".")
    return f"{whole}.{part.rstrip('0').ljust(3, '0')}"


_CLEAN = {"text": clean_text, "time": clean_time, "mhz": clean_mhz}


def clean_row(section, values):
    """A tidy copy of one row. ValueError names the field that needs another look."""
    if not isinstance(values, dict):
        raise ValueError("That entry is not readable.")
    row = {}
    for field in FIELDS[section]:
        try:
            row[field.key] = _CLEAN[field.kind](values.get(field.key, ""))
        except ValueError as exc:
            raise ValueError(f"{field.label}: {exc}") from None
        if field.required and not row[field.key]:
            raise ValueError(f"{field.label}: this one is needed.")
    return row


def clean_plan(raw):
    """(plan, skipped): everything usable in `raw`, and how many entries were not. A row that cannot be used is
    counted rather than lost quietly, so the caller can keep the original."""
    plan, skipped = empty(), 0
    if not isinstance(raw, dict):
        return plan, 1
    pace = raw.get("pace", {})
    if not isinstance(pace, dict):
        pace, skipped = {}, skipped + 1
    for key, _ in PACE:
        if key in pace:
            try:
                plan["pace"][key] = clean_row("pace", pace[key])
            except ValueError:
                skipped += 1
    for section in LISTS:
        rows = raw.get(section, [])
        if not isinstance(rows, list):
            skipped += 1
            continue
        skipped += max(0, len(rows) - MAX_ROWS)
        for row in rows[:MAX_ROWS]:
            try:
                plan[section].append(clean_row(section, row))
            except ValueError:
                skipped += 1
    plan["checkins"].sort(key=lambda r: r["time"])
    return plan, skipped


# ---- changes: each returns a new plan, so a failed save leaves the one on screen as it was

def _copy(plan):
    return json.loads(json.dumps(plan))


def set_pace(plan, key, values):
    out = _copy(plan)
    if key not in out["pace"]:
        raise ValueError("That is not one of the four PACE lines.")
    out["pace"][key] = clean_row("pace", values)
    return out


def put_row(plan, section, values, index=None):
    """Add a row, or replace the one at `index`. Check-ins stay in time order. Returns (plan, where it is now)."""
    row = clean_row(section, values)
    out = _copy(plan)
    rows = out[section]
    if index is None:
        if len(rows) >= MAX_ROWS:
            raise ValueError(f"There is room for {MAX_ROWS} here. Remove one first.")
        rows.append(row)
        index = len(rows) - 1
    elif 0 <= index < len(rows):
        rows[index] = row
    else:
        raise ValueError("That entry has gone. Choose it again.")
    if section == "checkins":
        kept = rows[index]
        rows.sort(key=lambda r: r["time"])
        index = next(i for i, r in enumerate(rows) if r is kept)
    return out, index


def remove_row(plan, section, index):
    out = _copy(plan)
    if not 0 <= index < len(out[section]):
        raise ValueError("That entry has gone. Choose it again.")
    del out[section][index]
    return out


# ---- the file

def _tighten(fd, wanted):
    """Take away any access the group or anyone else has gained."""
    if stat.S_IMODE(os.fstat(fd).st_mode) & 0o077:
        os.fchmod(fd, wanted)


def secure_folder(folder):
    """Make the plan's own folder if it is missing, and make sure only this user can open it."""
    ensure_directory(folder)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _tighten(fd, FOLDER_MODE)
    finally:
        os.close(fd)


def _read(path):
    with open(path, "rb", opener=regular_file_opener) as f:
        _tighten(f.fileno(), FILE_MODE)
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise OSError("the file is too large to be a comms plan")
    return raw


def load(path=PLAN_PATH):
    """Read the plan, tightening the file and its folder if either has become more open than it should be."""
    folder = os.path.dirname(path)
    try:
        if os.path.isdir(folder):
            secure_folder(folder)
        raw = _read(path)
    except FileNotFoundError:
        return Loaded(empty(), "new", "")
    except OSError as exc:
        return Loaded(empty(), "locked", f"The plan could not be read ({exc.strerror or exc}). "
                                         "Nothing will be saved over it.")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return Loaded(empty(), "damaged", "The saved plan is damaged. The next save keeps the old file beside it.")
    version = data.get("version") if isinstance(data, dict) else None
    if type(version) is int and version > VERSION:
        return Loaded(empty(), "locked", "A newer version of this app wrote the plan. Update the app to read it. "
                                         "Nothing will be saved over it.")
    plan, skipped = clean_plan(data)
    if skipped:
        return Loaded(plan, "damaged", f"{skipped} part{'' if skipped == 1 else 's'} of the saved plan could not "
                                       "be read. The next save keeps the old file beside it.")
    return Loaded(plan, "ok", "")


def _keep_original(path):
    """Copy a damaged file beside itself, never over an earlier copy, so a repair can still be made by hand."""
    raw = _read(path)
    for number in range(1, 100):
        kept = f"{path}.damaged-{number}"
        if not os.path.lexists(kept):
            atomic_write_bytes(kept, raw, mode=FILE_MODE)
            return kept
    raise OSError("too many damaged copies are being kept")


def save(plan, path=PLAN_PATH, state="ok"):
    """Write the plan, private from the first byte. `state` is what load() said about the file being replaced."""
    if state == "locked":
        raise OSError("the saved plan could not be read, so it will not be replaced")
    clean, skipped = clean_plan(plan)
    if skipped:
        raise ValueError("Part of the plan is not valid, so it was not saved.")
    secure_folder(os.path.dirname(path))
    if state == "damaged" and os.path.lexists(path):
        _keep_original(path)
    atomic_write_text(path, json.dumps(clean, indent=2, ensure_ascii=False) + "\n", mode=FILE_MODE)
    return clean


# ---- reading it back

def next_checkin(plan, minutes_now):
    """(row, minutes to wait) for the next check-in after `minutes_now` (minutes since midnight), or None."""
    best = None
    for row in plan["checkins"]:
        hours, minutes = row["time"].split(":")
        wait = (int(hours) * 60 + int(minutes) - minutes_now) % 1440
        if best is None or wait < best[1]:
            best = (row, wait)
    return best


def next_checkin_text(plan, minutes_now):
    found = next_checkin(plan, minutes_now)
    if found is None:
        return "No check-in times yet."
    row, wait = found
    hours, minutes = divmod(wait, 60)
    away = "now" if not wait else "in " + " ".join(
        part for part in (f"{hours} h" if hours else "", f"{minutes} min" if minutes else "") if part)
    with_who = f" with {row['who']}" if row["who"] else ""
    how = f" on {row['how']}" if row["how"] else ""
    return f"Next check-in: {row['time']}{with_who}{how}, {away}."
