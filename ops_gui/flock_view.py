"""
Flock camera watch on the Bluetooth and Survey pages.

One flock.Watch is shared through the window, so a Wi-Fi sign on the Survey page can add the cross-radio bonus to a
Bluetooth sign on the Bluetooth page. Off by default (Settings > Wi-Fi > Flock camera watch); while it is off nothing
is scored and both pages look as they did. Pure helpers, no Qt, so they are tested without a screen.
Receive only: this reads what the scans already heard and sends nothing.
"""
from ops_agent import flock


def enabled(win):
    settings = getattr(win, "settings", None)
    return bool(isinstance(settings, dict) and settings.get("flock_watch"))


def shared(win):
    """The window's Watch, made on first use."""
    watch = getattr(win, "flock_watch", None)
    if watch is None:
        watch = flock.Watch()
        win.flock_watch = watch
    return watch


def mark(hit):
    """Short text for a table cell, empty when there is no hit."""
    if not hit:
        return ""
    return f"Flock camera? ({hit['level']}, {hit['score']})"


def tip(hit):
    """Why it was flagged, for the tooltip."""
    if not hit:
        return ""
    why = "; ".join(f"{text} (+{points})" for text, points in hit.get("why") or [])
    return f"Flock camera watch, {hit.get('source', '')}: {why}. {flock.NOTE}"


def _tell(win, hit):
    notify_user = getattr(win, "notify_user", None)
    if hit and hit.get("alert") and notify_user:
        name = hit.get("name") or hit.get("addr") or ""
        notify_user("flock", "Possible Flock camera", f"{name} via {hit.get('source', '')} ({hit['level']}).",
                    "hot" if hit["level"] == "high" else "warn")


def check_ble(win, devices):
    """Score each Bluetooth device. Returns {address: hit}; empty when the watch is off."""
    if not enabled(win):
        return {}
    watch, hits = shared(win), {}
    for dev in devices or []:
        hit = watch.ble(dev)
        if hit:
            hits[dev.get("addr")] = hit
            _tell(win, hit)
    return hits


def check_wifi(win, aps):
    """Score each Survey access point. Returns {bssid: hit}; empty when the watch is off."""
    if not enabled(win):
        return {}
    watch, hits = shared(win), {}
    for ap in aps or []:
        hit = watch.wifi({"ssid": ap.get("ssid") or "<hidden>", "bssid": ap.get("bssid"), "rssi": ap.get("rssi")})
        if hit:
            hits[ap.get("bssid")] = hit
            _tell(win, hit)
    return hits
