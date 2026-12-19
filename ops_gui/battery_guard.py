"""
The battery guard, for the app. The decisions live in aiov2_ctl.py (BatteryGuard, trusted_battery), beside
this package in the same checkout, so the app, the tray and the command line agree on one battery figure.
Nothing here needs a screen: the app passes in what to call.
"""
import os
import sys

_ctl = []


def controller():
    """The aiov2_ctl module from this checkout, or None when it cannot be loaded."""
    if _ctl:
        return _ctl[0]
    mod = None
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        if root not in sys.path:
            sys.path.insert(0, root)
        import aiov2_ctl as mod
    except Exception:
        mod = None
    _ctl.append(mod)
    return mod


def normalise(snapshot, ctl=None):
    """The snapshot with its battery figure decided again by the guard's own rule, so a reading written by an
    older tray or controller can never show a confident 100% that the voltage rules out. Unchanged without a
    controller or a battery reading."""
    ctl = ctl or controller()
    power = (snapshot or {}).get("power") if isinstance(snapshot, dict) else None
    if ctl is None or not isinstance(power, dict):
        return snapshot
    t = ctl.trusted_battery(power)
    if not t or t["percent"] is None:
        return snapshot
    fixed = dict(power, capacity=t["percent"], capacity_gauge=t["gauge"], ocv=t["ocv"],
                 capacity_source="voltage" if t["estimated"] else "gauge")
    out = dict(snapshot, power=fixed)
    if t["estimated"]:
        out["gauge_warning"] = True
    return out


def plan(event):
    """What the app does with one guard event, as (action, details):
    ('notify', (title, body, level))         a warning toast
    ('offer_safe', (title, body))            the warning plus 'Turn on safe shutdown'
    ('countdown', (title, body))             a sticky notice with Cancel
    ('notify_good', (title, body))           the countdown ended without a shutdown
    ('shutdown', None)                       run: aiov2_ctl --battery-guard check --shutdown-now"""
    kind = event.get("kind")
    if kind == "sync":
        return "sync", None
    if kind == "shed":
        return "shed", (event["title"], event["body"])
    if kind == "countdown":
        return "countdown", (event["title"], event["body"])
    if kind == "shutdown":
        return "shutdown", None
    if kind in ("stopped", "cancelled"):
        return "notify_good", (event["title"], event["body"])
    if event.get("offer") == "safe_shutdown":
        return "offer_safe", (event["title"], event["body"] + " The unit can also shut down safely when the "
                              "battery is about to cut out.")
    return "notify", (event["title"], event["body"], event.get("level", "warn"))


SHUTDOWN_COMMAND = ["aiov2_ctl", "--battery-guard", "check", "--shutdown-now", "--latched"]


# The optional "Turn on safe shutdown?" offer is a nag, not a safety action: it only helps while the pack is
# genuinely getting low. Above this percentage (for example once a charger lifts the reading) it is noise, so
# it is not raised and a still-showing one is withdrawn. The countdown and the shutdown itself are never gated.
SAFE_OFFER_MAX_PERCENT = 25
OFFER_SAFE_KEY = "safe_shutdown_offer"


def read_safe_shutdown(ctl=None):
    """Whether safe shutdown is on now, read through the controller. False when it cannot be read, so the
    three places that show this state (Settings, the Home battery toggle, the guard gate) always agree."""
    ctl = ctl or controller()
    try:
        return bool(ctl and ctl.read_safe_shutdown())
    except Exception:
        return False


def write_safe_shutdown(value, ctl=None):
    """Turn safe shutdown on or off through the controller. Returns True when it was written."""
    ctl = ctl or controller()
    try:
        return bool(ctl and ctl.write_safe_shutdown(bool(value)))
    except Exception:
        return False


def should_offer_safe(percent, safe_on, discharging):
    """Whether the optional 'Turn on safe shutdown?' offer should be raised. It is raised only while safe
    shutdown is off, the pack is discharging, and the trusted percent is at or below SAFE_OFFER_MAX_PERCENT.
    When the percent cannot be read (None) the guard's own decision stands, so a genuine critical event that
    reached here is never suppressed."""
    if safe_on:
        return False
    if percent is None:
        return True
    return percent <= SAFE_OFFER_MAX_PERCENT and bool(discharging)


def should_withdraw_safe_offer(percent, safe_on):
    """Whether a still-showing 'Turn on safe shutdown?' offer should be dismissed: safe shutdown became on, or
    the pack has recovered above SAFE_OFFER_MAX_PERCENT. An unreadable percent leaves the offer be."""
    if safe_on:
        return True
    if percent is None:
        return False
    return percent > SAFE_OFFER_MAX_PERCENT

