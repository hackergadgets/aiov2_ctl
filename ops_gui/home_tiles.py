"""The Home feature view's extra tiles: next check-in, last book, unread mesh messages, sun, alerts and battery.

Each is (name, state, summary) like the radio tiles in home_panel, from what the app already holds. They start no
radio and use no network. A tile that belongs to an optional tab shows once that tab is on; the rest are off until
chosen in Settings, so an update never rearranges anyone's Home."""
import time

from . import data as appdata, sitrep_strip

SHOWN_KEY = "home_tiles_shown"                  # settings: the tiles here that were switched on
VIEW_KEY = "home_feature_view"                  # settings: Home was left on the feature view
# name -> the tab it opens, in display order after the radio tiles
TABS = {"Messages": "LoRa", "Check-in": "Comms plan", "Alerts": "Decoders", "Sun": "GPS", "Battery": "Power",
        "Library": "Library", "World": "Together"}
CHOSEN = ("Messages", "Alerts", "Sun", "Battery", "World")   # off until switched on
ACTIVE = ("Charging", "Plugged in", "Listening", "Unread", "Daylight")     # states drawn as on
URGENT = ("In force", "Low")                                 # states drawn as a warning
LOW_BATTERY = 20
FILE_SECONDS = 15


def tab_for(name):
    """The tab a tile opens. The radio tiles are named after theirs."""
    return TABS.get(name, name)


def shown(names, settings):
    """The extra tiles to show: their tab is open, they are not hidden, and the optional ones were chosen."""
    settings = settings if isinstance(settings, dict) else {}

    def held(key):
        value = settings.get(key)
        return set(value) if isinstance(value, (list, tuple)) else set()
    hidden, chosen = held("home_tiles_hidden"), held(SHOWN_KEY)
    return tuple(name for name, tab in TABS.items()
                 if tab in names and name not in hidden and (name not in CHOSEN or name in chosen))


def columns(count):
    """(columns, rows) of the grid: the six radio tiles keep their size until more are chosen."""
    return (3, 2) if count <= 6 else (3, 3) if count <= 9 else (4, 3) if count <= 12 else (5, 3)


def messages(connected, unread):
    if not connected:
        return "Off", "Mesh not connected"
    if unread is None:
        return "Idle", "Open LoRa to read"
    return ("Unread", f"{unread} unread") if unread else ("Idle", "All read")


def alerts(enabled, listening, headline):
    if headline:
        return "In force", headline
    if not enabled:
        return "Off", "Turn on in Settings"
    return ("Listening", "No alert in force") if listening else ("Idle", "Not listening")


def battery(facts):
    pct = facts.get("pct")
    if pct is None:
        return "Idle", "No battery reading"
    state = facts.get("state")
    source = facts.get("source")
    word = ("Charging" if state == "charging" else "Low" if pct <= LOW_BATTERY else "Plugged in" if source == "mains"
            else "On battery" if source == "battery" or state == "discharging" else "Idle")
    left = facts.get("time") or ""
    return word, f"{pct}%" + (f", {left} {'to full' if state == 'charging' else 'left'}" if left else "")


def sun(day, now):
    """What the sun does next today, from daylight.sun_day. `now` is an aware datetime."""
    if day is None:
        return "Idle", "Waiting for a GPS fix"
    if day["state"] != "normal":
        return ("Daylight", "The sun does not set") if day["state"] == "up" else ("Dark", "The sun does not rise")
    ahead = sorted([(t, "Sunrise") for t in day["rises"] if t > now] + [(t, "Sunset") for t in day["sets"] if t > now])
    if not ahead:
        return "Dark", "The sun has set"
    at, name = ahead[0]
    minutes = max(0, int((at - now).total_seconds() // 60))
    away = f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"
    return "Daylight" if name == "Sunset" else "Dark", f"{name} {at.astimezone():%H:%M}, in {away}"


class Extra:
    """Reads the window for the chosen tiles. The sun is worked out again only when the day or the place changes, and
    the two small files behind Check-in and Library are read at most every FILE_SECONDS: Home asks every second."""

    def __init__(self, clock=time.monotonic):
        self.key, self.day = None, None
        self.clock, self.held = clock, {}

    def from_file(self, name, read):
        at, value = self.held.get(name, (None, None))
        now = self.clock()
        if at is None or now - at >= FILE_SECONDS:
            value = read()
            self.held[name] = (now, value)
        return value

    def sun(self, radio):
        from . import daylight_view
        from ops_agent import daylight
        fix = ((radio.get("gps") or {}).get("data") or {}).get("fix") or {}
        lat, lon = fix.get("lat"), fix.get("lon")
        now = daylight_view.fix_time(fix)
        if fix.get("mode") not in (2, 3) or lat is None or lon is None:
            return sun(None, now)
        start, end = daylight_view.local_day(now)
        key = (start, end, round(lat, 2), round(lon, 2))
        if key != self.key:
            self.day, self.key = daylight.sun_day(lat, lon, start, end), key
        return sun(self.day, now)

    def read(self, name, win, radio, now):
        pages = getattr(win, "pages", None) or {}
        if name == "Messages":
            engine = getattr(getattr(win, "mesh_hub", None), "engine", None)
            connected = bool(getattr(engine, "active", False))
            return messages(connected, sitrep_strip.unread_messages(engine, pages.get("LoRa")) if connected else None)
        if name == "Alerts":
            watch = getattr(win, "alert_watch", None)
            if watch is None:
                return alerts(False, False, None)
            on = watch.enabled()
            held = watch.store.in_force() if on else ()
            return alerts(on, on and watch.state()[0], held[0].headline if held else None)
        if name == "Battery":
            return battery(sitrep_strip.power_facts(win, now))
        if name == "Sun":
            return self.sun(radio)
        if name == "Check-in":
            from . import comms_plan_page
            at = time.localtime(now)
            return comms_plan_page.checkin_tile(self.from_file(name, comms_plan_page.checkin_times),
                                                at.tm_hour * 60 + at.tm_min)
        if name == "World":
            # Only what the Together tab last fetched: Home itself never asks the network for anything.
            found = getattr(getattr(win, "together", None), "latest", None)
            return ("Moment", " ".join(x for x in found if x)) if found else ("Idle", "Open World in Together")
        from ops_agent import library
        return self.from_file(name, lambda: library.last_open(library.Store().read()["positions"]))

    def tiles(self, win, radio, names, now=None):
        out = []
        for name in shown(names, getattr(win, "settings", None)):
            try:
                state, summary = self.read(name, win, radio, time.time() if now is None else now)
            except Exception:                           # one tile must never stop Home drawing
                state, summary = "Idle", "No reading"
            out.append((name, state, summary))
        return tuple(out)


def remember_view(win, on):
    """Keep which view Home was left on, without disturbing any other setting."""
    settings = getattr(win, "settings", None)
    if isinstance(settings, dict):
        settings[VIEW_KEY] = bool(on)
        appdata.save_settings(dict(appdata.load_settings(), **{VIEW_KEY: bool(on)}))
