"""The five lines of the Home SITREP strip: power, comms, weather, position and what is around.

Each line is a pure function from a plain snapshot dict to (light, text). The light is one of four words:

    ok      fine
    look    wants a look
    now     wants attention now
    off     nothing is watching, or there is nothing recent enough to stand behind

A missing part of the snapshot always gives "off", never "ok": a green light must rest on a reading. Nothing here
reads hardware, opens a file or knows about Qt. ops_gui/sitrep_strip.py gathers the snapshot from what the app
already holds. The shape, every part optional:

    {"power":    {"pct", "estimated", "state" (discharging, charging, idle), "hours",
                  "time" (the hours in words)},
     "comms":    {"board" (whether it answered), "rail" (on, off), "silent", "installed",
                  "mesh" (Meshtastic, MeshCore), "connected", "running", "unread"},
     "weather":  {"alert" (None when there is none), "severity", "age"},
     "position": {"board", "rail", "installed", "fix" (2, 3), "grid"},
     "around":   {"available", "scanning", "away", "following", "age"}}
"""
import math

LIGHTS = ("ok", "look", "now", "off")
LIGHT_WORDS = {"ok": "fine", "look": "wants a look", "now": "wants you now", "off": "nothing watching"}

BATTERY_LOOK, BATTERY_NOW = 30, 15          # percent, the same steps as the Home battery's colours
HOURS_LOOK, HOURS_NOW = 1.0, 0.5            # time left on battery
WEATHER_MAX_AGE = 2 * 3600                  # an alert watch that has not reported for this long is not watching
AROUND_MAX_AGE = 15 * 60                    # after this the last Bluetooth look no longer says what is around
SEVERE = ("severe", "extreme")              # the severity words of the Common Alerting Protocol


def _number(value):
    """A plain finite number, or None. A bool is not a reading."""
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return value


def _part(snapshot, key):
    part = (snapshot or {}).get(key)
    return part if isinstance(part, dict) else {}


def age_words(seconds):
    """'just now', '12 min ago', '3 h ago', '2 days ago'."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} days ago"


def power_line(snapshot):
    power = _part(snapshot, "power")
    pct = _number(power.get("pct"))
    if pct is None:
        return "off", "No battery reading"
    shown = f"{'~' if power.get('estimated') else ''}{pct:.0f}%"
    state, hours, words = power.get("state"), _number(power.get("hours")), str(power.get("time") or "")
    if state == "charging":
        return "ok", f"{shown}, " + (f"full in {words}" if words else "charging")
    if state == "discharging" and hours is not None:
        text = f"{shown}, {'' if words.startswith(('under', 'over')) else 'about '}{words} left"
    elif state == "discharging":
        text = f"{shown}, working out time left"
    else:
        hours, text = None, shown
    if pct < BATTERY_NOW or (hours is not None and hours < HOURS_NOW):
        return "now", text
    if pct < BATTERY_LOOK or (hours is not None and hours < HOURS_LOOK):
        return "look", text
    return "ok", text


def comms_line(snapshot):
    comms = _part(snapshot, "comms")
    rail = comms.get("rail")
    if comms.get("silent"):
        return "off", "Radio silence is on"
    if not comms.get("board"):
        return "off", "No board reading"
    if rail not in ("on", "off"):
        return "off", "No LoRa radio found"
    if rail == "off":
        return "off", "LoRa power is off"
    if comms.get("connected"):
        name, unread = comms.get("mesh") or "Mesh", _number(comms.get("unread"))
        if unread is None:
            return "ok", f"{name} on air"
        if unread > 99:
            return "look", f"{name}, 99+ unread"
        return "look" if unread > 0 else "ok", f"{name} on air, {unread:.0f} unread"
    if comms.get("mesh"):                                   # the app wants the mesh and has not got it
        return "look", f"{comms['mesh']} not connected"
    if comms.get("running"):                                # on the air, but nobody here would notice a message
        return "off", "On air, app not connected"
    if comms.get("installed") is False:
        return "off", "Mesh is not installed"
    return "off", "Not listening"


def weather_line(snapshot):
    """Fed by whatever watches for weather alerts. With nothing feeding it, it says so."""
    weather = _part(snapshot, "weather")
    if "alert" not in weather:
        return "off", "Not watching"
    age = _number(weather.get("age"))
    if age is None or not 0 <= age <= WEATHER_MAX_AGE:
        return "off", "No recent check"
    alert = str(weather["alert"] or "").strip()
    if not alert:
        return "ok", "No alert in force"
    return "now" if str(weather.get("severity") or "").lower() in SEVERE else "look", alert


def position_line(snapshot):
    where = _part(snapshot, "position")
    rail = where.get("rail")
    if not where.get("board"):
        return "off", "No board reading"
    if rail not in ("on", "off"):
        return "off", "No GPS found"
    if rail == "off":
        return "off", "GPS power is off"
    if where.get("fix") in (2, 3):
        grid = where.get("grid")
        return "ok", f"{where['fix']}D fix" + (f", {grid}" if grid else "")
    if where.get("installed") is False:
        return "off", "gpsd is not installed"
    return "look", "No fix yet"


def around_line(snapshot):
    """Trackers whose own advertisement says they are away from their owner, and any the travel rule flagged.
    Marked-as-mine trackers are left out before this is called."""
    around = _part(snapshot, "around")
    if not around.get("available"):
        return "off", "No Bluetooth scanner"
    age = _number(around.get("age"))
    if age is None or age < 0:
        return "off", "Listening" if around.get("scanning") else "Not looked yet"
    if age > AROUND_MAX_AGE:
        return "off", f"Last look {age_words(age)}"
    away, following = around.get("away") or 0, around.get("following") or 0
    when = "" if around.get("scanning") else f", {age_words(age)}"
    if following:
        return "now", f"{following} moving with you{when}"
    if away:
        return "look", f"{away} away from owner{when}"
    return "ok", f"No stray trackers{when}"


LINES = (("Power", power_line), ("Comms", comms_line), ("Weather", weather_line),
         ("Position", position_line), ("Around", around_line))


def report(snapshot):
    """((name, light, text), ...) for the whole strip, top line first."""
    return tuple((name, *line(snapshot)) for name, line in LINES)


def spoken(rows):
    """The strip in one plain sentence per line, for a screen reader: the lights must not be colour alone."""
    return " ".join(f"{name}: {text} ({LIGHT_WORDS[light]})." for name, light, text in rows)
