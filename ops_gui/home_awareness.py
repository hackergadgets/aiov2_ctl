"""Summarise already-collected radio observations for the Home ticker."""
import math

from . import position, survey

ASSESSMENT_MAX_AGE = 15 * 60
PROXIMITY_MAX_AGE = 5 * 60


def recent(timestamp, now, limit):
    return (type(timestamp) in (int, float) and math.isfinite(timestamp)
            and 0 <= now - timestamp <= limit)


def flagged_trackers(devices, page, now):
    """Use the same travel rule and ownership marks as the Bluetooth panel."""
    travel, memory = getattr(page, "travel", None), getattr(page, "memory", None)
    if travel is None or memory is None:
        return 0
    addresses = {device.get("addr") for device in devices
                 if isinstance(device, dict) and survey.heard_now(device, now)
                 and isinstance(device.get("addr"), str)}
    return sum(bool(travel.tracker_facts(addr)) and not memory.is_mine(addr) for addr in addresses)


def indicators(snapshot, bluetooth_page, now):
    """Return compact labels, tones and their accessible explanations."""
    wifi = snapshot["wifi"]["data"]
    bt = snapshot["bt"]["data"]
    mesh = snapshot["mesh"]["data"]
    gps = snapshot["gps"]
    items = []

    if recent(wifi.get("assessment_at"), now, ASSESSMENT_MAX_AGE):
        # One likely finding per network name. Informational reports about the
        # owner's radios and ambiguous copies stay in the full Wi-Fi report.
        findings = sum(row.get("category") == "evil_twin" and row.get("severity") == "high"
                       for row in wifi.get("assessment_findings", ()) if isinstance(row, dict))
        if findings:
            items.append(("WI-FI", findings, "hot", f"Likely Wi-Fi lookalikes: {findings}"))
    trackers = flagged_trackers(bt.get("devices", ()), bluetooth_page, now)
    if trackers:
        items.append(("BT", trackers, "warn", f"Bluetooth trackers flagged by the travel rule: {trackers}"))
    crossings = sum(row.get("kind") == "proximity"
                    and recent(row.get("recorded_at"), now, PROXIMITY_MAX_AGE)
                    for row in mesh.get("recent_alerts", ()) if isinstance(row, dict))
    if crossings:
        items.append(("MESH", crossings, "data", f"Recent mesh proximity alerts: {crossings}"))

    fix = gps["data"].get("fix")
    if position.good_fix(fix):
        mode = f"{fix['mode']}D"
        return (*items, ("GPS", mode, "good", f"GPS has a {mode} fix"))
    if gps["state"] == "off":
        return (*items, ("GPS", "OFF", "dim", "GPS is off"))
    return (*items, ("GPS", "NO FIX", "dim", "GPS has no current fix"))
