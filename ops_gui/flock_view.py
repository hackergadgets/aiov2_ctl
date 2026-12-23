"""
Flock camera watch on the Bluetooth and Survey pages.

One flock.Watch is shared through the window, so a Wi-Fi sign on the Survey page can add the cross-radio bonus to a
Bluetooth sign on the Bluetooth page. Off by default (Settings > Wi-Fi > Flock camera watch); while it is off nothing
is scored and both pages look as they did. Pure helpers, no Qt, so they are tested without a screen.
Receive only: this reads what the scans already heard and sends nothing.

While the watch is on and the GPS has a fix, a probable or high match is also saved with where the uConsole was
(ops_agent/flock_log.py), for the Map tab's Flock sightings layer.
"""
import time

from ops_agent import flock, flock_log

from . import position

# How long the same camera stays quiet after it has been announced once (seconds).
FLOCK_DEDUPE_SECONDS = 300.0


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


def recently_told(seen, key, now, window=FLOCK_DEDUPE_SECONDS):
    """True (and records the time) when a camera key has not been announced within the window; False to hold
    back a repeat. `seen` is a dict (key -> last time) kept by the caller."""
    last = seen.get(key)
    if last is not None and (now - last) < window:
        return False
    seen[key] = now
    return True


def _tell(win, hit, now=None):
    notify_user = getattr(win, "notify_user", None)
    if not (hit and hit.get("alert") and notify_user):
        return
    name = hit.get("name") or hit.get("addr") or ""
    # Dedupe per camera (name plus source) within a window so the same camera does not spam every scan,
    # while a camera we have not announced recently still raises a notice.
    seen = getattr(win, "_flock_seen", None)
    if seen is None:
        seen = {}
        win._flock_seen = seen
    t = time.monotonic() if now is None else now
    if not recently_told(seen, (name, hit.get("source", "")), t):
        return
    notify_user("flock", "Possible Flock camera", f"{name} via {hit.get('source', '')} ({hit['level']}).",
                "hot" if hit["level"] == "high" else "warn")


def keep(win, item, hit, now, writer=None):
    """Save where a match was heard: only probable or high, heard just now, and with a GPS fix."""
    from .survey import heard_now
    if hit["score"] < flock.PROBABLE or not heard_now(item, now):
        return False
    tpv = position.current(win)
    if not position.good_fix(tpv):
        return False
    return (writer or flock_log.WRITER).note(hit["addr"], tpv["lat"], tpv["lon"], hit.get("rssi"), hit["level"],
                                             hit["score"], hit["source"], hit.get("name"))


def check_ble(win, devices, now=None):
    """Score each Bluetooth device. Returns {address: hit}; empty when the watch is off. `now` is the snapshot's
    time, as it lists everything heard since the scan began."""
    if not enabled(win):
        return {}
    watch, hits = shared(win), {}
    for dev in devices or []:
        hit = watch.ble(dev)
        if hit:
            hits[dev.get("addr")] = hit
            _tell(win, hit)
            keep(win, dev, hit, now)
    return hits


def check_wifi(win, aps, now=None):
    """Score each Survey access point. Returns {bssid: hit}; empty when the watch is off."""
    if not enabled(win):
        return {}
    watch, hits = shared(win), {}
    for ap in aps or []:
        hit = watch.wifi({"ssid": ap.get("ssid") or "<hidden>", "bssid": ap.get("bssid"), "rssi": ap.get("rssi")})
        if hit:
            hits[ap.get("bssid")] = hit
            _tell(win, hit)
            keep(win, ap, hit, now)
    return hits
