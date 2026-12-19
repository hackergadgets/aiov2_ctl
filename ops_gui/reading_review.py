"""A read-only review of gaps in local readings. No session, scanner or file is opened."""
import time

from . import radio_snapshot

MAX_AGE = 20  # Same window as the Places review
SOURCES = (("wifi", "Wi-Fi", "survey_aps"), ("bt", "Bluetooth", "devices"), ("sdr", "SDR", None))


def recent(age):
    return type(age) in (float, int) and 0 <= age <= MAX_AGE


def measured(value):
    return type(value) in (int, float) and -float("inf") < value < float("inf")


def status(part, field, now):
    if not isinstance(part, dict):
        return "unavailable"
    state = part.get("state")
    if state != "active":
        return {"idle": "idle", "off": "off"}.get(state, "unavailable")
    age = part.get("age")
    if not recent(age):
        return "stale or missing timestamp"
    data = part.get("data")
    if not isinstance(data, dict):
        return "no usable reading"
    if field is None:
        floor = data.get("floor")
        if data.get("local_tx"):
            return "possible local interference"
        if not measured(floor):
            return "no current spectrum reading"
        return f"one receiver window, {age:.0f} s old"
    rows = data.get(field)
    if not isinstance(rows, (list, tuple)) or not rows:
        return "no observations in this update"
    # A new snapshot can still contain entries from much earlier in the session.
    ages = [now - row["last"] for row in rows if isinstance(row, dict)
            and type(row.get("last")) in (float, int) and 0 < row["last"] <= now - age + 0.001]
    if not ages or not recent(min(ages)):
        return "no recent timed observation"
    return f"latest observation {min(ages):.0f} s old"


def report(win, session=None):
    now = time.time()
    try:
        held = radio_snapshot.capture(win, wall_now=now, include=tuple(key for key, _, _ in SOURCES))
    except (ValueError, TypeError, RuntimeError, OSError, OverflowError):
        held = {}
    lines = ["Readings cannot establish that a space is clear. Silent devices may be missed.",
             f"Local readings at {time.strftime('%H:%M:%S', time.localtime(now))} (last {MAX_AGE} s)"]
    for key, label, field in SOURCES:
        part = held.get(key) if isinstance(held, dict) else None
        lines.append(f"{label} · {status(part, field, now)}")
    if session is not None:
        samples = session.samples
        lines.append("Session samples (freshness unknown)")
        for key, label, _ in SOURCES:
            field = {"wifi": "nets", "bt": "addrs", "sdr": "noise_db"}[key]
            values = (row[key].get(field) for row in samples
                      if isinstance(row, dict) and isinstance(row.get(key), dict))
            count = sum(measured(v) if key == "sdr" else type(v) is int and v >= 0 for v in values)
            lines.append(f"{label} · {count} of {len(samples)} samples" if count
                         else f"{label} · no recorded values")
    lines.append("Gaps and zero counts do not rule out a device. No scan started.")
    return "\n".join(lines)
