"""What Squelch may do for you, and nothing else: read status, open a tab, play a station, tune the receiver, read the
data sources that are switched on, and ask to switch a rail. An assistant in the app calls run() or run_async(); one
outside it uses the app's private socket.

It only receives. Nothing here can send or open a shell, and the tabs that can are not in TABS. Saved data is read only
through ops_agent.data_sources, which has a switch for each source: one for Local AI, one for Claude and Codex. A caller on the
socket is always taken to be Claude or Codex. The only settings changed here are those switches, off at once or on
after a yes, and his voice, among those already on the device. A rail is switched only after a yes, on the screen or spoken in a conversation. The LoRa rail is never switched
on here, because its service starts sending by itself. The tools and their rules are in ops_agent.toolbox, and every caller ends up in run()
or run_async(), which check them. Importing this needs no Qt, NumPy or app: tools/aio-mcp.py uses send()."""
import json
import sys
import threading
import time

from ops_agent import data_sources as ds, toolbox
from ops_agent.data_sources import LOCAL, OUTSIDE
from ops_agent.toolbox import problem

REQUEST = "squelch"
MAX_REQUEST = 4096
HISS = .03                                  # the SDR's level in a conversation when no station is coming in
MEDIA_LOUDNESS = .15                        # how loud music and speech are at full volume, 0 to 1. Only their volume is known
WAKE_S = 4                                  # from the SDR's power coming on until its receiver answers
ANSWER_S = 150                              # how long a caller outside waits: a question may be on the screen

TABS = ("Home", "Shortcuts", "Wi-Fi", "Bluetooth", "Network", "Power", "Marauder", "GPS", "LoRa", "SDR", "Radio",
        "Decoders", "Satellites", "Occupancy", "Favourites", "Files", "Flipper", "Map",
        "Apps", "Windows", "Tools", "Comms plan", "Everything", "Credits", "Help", "Wiki", "Library", "Ghost hunt",
        "IGA", "Media", "Together", "Local AI")
BROWSER = "https://all.api.radio-browser.info"              # public domain, kept by its community
TAB_RAIL = {"GPS": "GPS", "LoRa": "LORA", "SDR": "SDR", "Radio": "SDR", "Bluetooth": "USB"}
TAB_PORT = {"GPS": "gps", "LoRa": "lora", "SDR": "sdr", "Radio": "sdr", "Wi-Fi": "wifi", "Bluetooth": "bt",
            "Media": "audio"}
RAIL_PORT = {"GPS": "gps", "LORA": "lora", "SDR": "sdr", "USB": "usb-c"}
CB = {"uk": ("uk", "UK"), "eu": ("cept", "EU")}             # band -> its plan in ops_agent.sdr, its name here


ACTIONS = toolbox.offered(toolbox.APP, outside=False)
READS = tuple(name for name, tool in ACTIONS.items() if not tool.changes)
NETWORK = tuple(name for name, tool in ACTIONS.items() if tool.network)


# ---- answers and checks: no Qt

def result(ok, text, kind="", title="", detail="", port=None):
    card = {"kind": kind, "title": title, "detail": detail, "port": port} if kind else None
    return {"ok": bool(ok), "text": text, "card": card}


def refused(text):
    return result(False, text)


def shown(mhz):
    return f"{mhz:.5f}".rstrip("0").rstrip(".") + " MHz"


def label(rail):
    return "LoRa" if rail == "LORA" else rail


# ---- what the app is doing

def rails(win):
    return (getattr(win, "snap", None) or {}).get("rails") or {}


def held_up(win, name):
    """Why the app cannot take an action just now, or ''."""
    from . import kit_test
    if win is None or getattr(win, "_closing", False):
        return "The app is still opening or closing."
    if name in READS and name not in NETWORK:
        return ""
    if getattr(win, "_squelch_busy", False):
        return "Squelch is still doing the last thing you asked."
    if name == "find_stations":
        return ""
    if getattr(win, "_handoff_pending", False):
        return "The app is handing the radios to the console."
    if getattr(win, "tour_overlay", None) is not None and kit_test.in_the_way(win):
        return "A guide or a test is running. Try again when it ends."
    from PyQt6.QtWidgets import QApplication
    if QApplication.instance() is not None and QApplication.activeModalWidget() is not None:
        return "A question is open on the screen. Answer it first."
    return ""


def open_tabs(win):
    return [name for name in win.names if name in TABS]


def sdr_engine(win):
    return getattr(win.pages.get("SDR"), "sdr", None)


def sdr_words(engine):
    mhz = engine.pending_freq if engine.pending_freq is not None else engine.freq_mhz
    return f"{shown(mhz)} {engine.modulation}"


def station_playing(win):
    """The player's state and what may be said about it: a station's name, never a file's."""
    page = win.pages.get("Media")
    state = getattr(page, "now_playing_state", lambda: None)()
    if not state:
        return None, ""
    if str(state["path"]).startswith(("http://", "https://")):
        return state, (state["tags"] or {}).get("title") or "a station"
    return state, "a file"


def battery_words(win):
    """The battery in a few words, or "" when it has not been read."""
    from . import pixel
    percent, state, _watts = pixel.battery_summary(getattr(win, "snap", None))
    if not isinstance(percent, (int, float)):
        return ""
    return f"The battery is at {percent:.0f} percent{' and charging' if state == 'CHARGING' else ''}."


def off_words(source, who):
    """What an assistant is told in place of a reading whose switch is off."""
    return f"{ds.SOURCES[source].title} is switched off for {READER[who]}. Ask for it with read_source {source}."


def do_status(win, who=LOCAL):
    """What is open and playing, and what the switches of the matching sources let this asker have."""
    saved = settings_of(win)
    battery, radios = (ds.allowed(saved, key, who) for key in ("battery", "radios"))
    parts = [f"The {win.current_name()} tab is open."]
    if battery or radios:                                   # both sources say which radios have power
        on = [label(name) for name, state in rails(win).items() if state == "on"]
        parts.append((f"Rails on: {', '.join(on)}." if on else "All the rails are off.") if rails(win) else
                     "The rails have not been read yet.")
    engine = sdr_engine(win)
    parts.append(off_words("radios", who) if not radios else
                 f"The SDR is on {sdr_words(engine)} with its sound {'on' if engine.audio_enabled else 'off'}."
                 if engine else "The SDR is not running.")
    charge = battery_words(win) if battery else off_words("battery", who)
    if charge:
        parts.insert(0 if battery else len(parts), charge)
    state, what = station_playing(win)
    parts.append(f"The player is playing {what}." if state and state["playing"] else "The player is not playing.")
    return result(True, " ".join(parts))


def do_list_tabs(win):
    return result(True, "Tabs: " + ", ".join(open_tabs(win)) + ".")


def do_open_tab(win, tab):
    from . import data, rail_links
    name = next((known for known in (*TABS, *data.MERGED_TABS) if known.casefold() == tab.strip().casefold()), None)
    if name is None:
        return refused("Squelch cannot open that tab.")
    if name in data.MERGED_TABS:                                # once a tab, now part of another
        place = data.MERGED_TABS[name]
        if not rail_links.section_here(win, name):
            return refused(f"{name} is not here. It is part of the {place} tab and may be switched off in Settings.")
        if not win.open_tab(name) or win.current_name() != place:
            return refused(f"{name} did not open.")
        return result(True, f"{name} is open, in the {place} tab.", "tab", name, "", TAB_PORT.get(place))
    if name not in win.names:
        rail = TAB_RAIL.get(name)
        if rails(win).get(rail) == "off":
            return refused(f"The {label(rail)} rail is off, so there is no {name} tab. Switch it on first.")
        return refused(f"The {name} tab is not here. It may be switched off in Settings.")
    if not win.open_tab(name) or win.current_name() != name:
        return refused(f"The {name} tab did not open.")
    return result(True, f"The {name} tab is open.", "tab", name, "", TAB_PORT.get(name))


# ---- what the radios have heard

def ago(row):
    return "" if row["age"] is None else f", {row['age']:.0f} seconds ago"


def do_radios(win):
    """Counts and states from the app's shared snapshot. It starts and polls nothing."""
    from . import radio_snapshot as shared
    held = shared.capture(win, summary=True)
    heard = shared.heard(held)
    parts = []
    for key, name, things in (("wifi", "Wi-Fi", "networks"), ("bt", "Bluetooth", "devices")):
        row, rows = held[key], heard[key]
        parts.append(f"{name}: {len(rows)} {things} heard{ago(row)}." if rows else
                     f"{name}: {'nothing heard yet' if row['state'] == 'active' else 'not scanning'}.")
    parts.append(f"Mesh: {'connected' if held['mesh']['state'] == 'active' else 'not connected'}.")
    gps = held["gps"]["data"]
    used = gps.get("used")
    parts.append("GPS: " + ("it has a fix" if gps.get("fix") else "no fix") +
                 (f", with {used} satellites in use." if type(used) is int else "."))
    sdr = held["sdr"]
    mhz = sdr["data"].get("mhz")
    parts.append(f"SDR: on {shown(mhz)}." if sdr["state"] == "active" and mhz else "SDR: not running.")
    return result(True, " ".join(parts))


def do_nearby(win, what):
    """Names already heard, strongest first. Addresses are left out."""
    from . import radio_snapshot as shared
    if what == "bluetooth":
        held = shared.capture(win, include=("bt",))["bt"]
        rows, key, things, tab = held["data"].get("devices", ()), "name", "Bluetooth devices", "Bluetooth"
    else:
        held = shared.capture(win, include=("wifi",))["wifi"]
        rows, key, things, tab = held["data"].get("survey_aps") or held["data"].get("networks", ()), "ssid", "Wi-Fi networks", "Wi-Fi"
    if not rows:
        return refused(f"No {things} have been heard yet. Start a scan on the {tab} tab first.")
    names = {}
    for row in sorted(rows, key=lambda r: -strength(r)):
        name = toolbox.plain(row.get(key) or "", 32)
        if name and not name.startswith(("<hidden", "(hidden")):
            names[name] = True
    text = f"{len(rows)} {things} heard{ago(held)}. "
    text += f"Names: {'; '.join(list(names)[:12])}." if names else "None of them gives a name."
    return result(True, text)


def strength(row):
    from .radio_snapshot import dbm_of
    for key in ("rssi", "signal_dbm", "signal"):
        level = dbm_of(row.get(key))
        if level is not None:
            return level
    return -999.0


# ---- sound

def recording(engine):
    return getattr(engine, "iq_recorder", None) is not None or getattr(engine, "audio_recorder", None) is not None


RECORDING = "The SDR is recording. Stop that on the SDR tab first."


def hush_sdr(win):
    """Turn the SDR's sound off, through the Radio tab when that is what is listening."""
    engine, radio = sdr_engine(win), win.pages.get("Radio")
    if engine is None or not engine.audio_enabled:
        return False
    if getattr(radio, "now_playing_state", lambda: None)() is not None:
        radio.stop_playback()
    if engine.audio_enabled:
        engine.stop_audio()
    engine.dirty = True
    return True


def duck(win, part):
    """Turn the kit's own sound down to this part of its level, or back up with 1. Nothing is saved."""
    engine = sdr_engine(win)
    if engine is not None:                                  # hiss is as loud as a voice and worth nothing, so it goes lower
        hiss = part < 1 and getattr(engine, "heard_level", lambda: 1)() == 0
        engine.duck = min(part, HISS) if hiss else part
    change = getattr(win.pages.get("Media"), "duck", None)
    if change is not None:
        change(part)


def sounding(win):
    """How loud the kit is playing at this moment, 0 to 1 of full scale, once it is turned down. His own voice is not in it."""
    engine, level = sdr_engine(win), 0.0
    if engine is not None:
        heard = float(getattr(engine, "heard_level", lambda: 0)())
        level = heard ** (1 / .6) / 5 * float(getattr(engine, "duck", 1.0))      # sdr._note_heard, the other way round
    volume = getattr(win.pages.get("Media"), "heard_volume", lambda: 0.0)()
    return min(1.0, level + volume * MEDIA_LOUDNESS)


def hush_player(win):
    state, _ = station_playing(win)
    if not state or not state["playing"]:
        return False
    page = win.pages["Media"]
    page.stop_playback()
    getattr(page, "pip_stop", lambda: None)()               # a film's own frame goes with it
    return True


def still_on(win, kind):
    """Whether what a card is about is still playing."""
    if kind == "sdr":
        engine = sdr_engine(win)
        return engine is not None and bool(engine.audio_enabled)
    state, _ = station_playing(win)
    return bool(state and state["playing"])


def do_stop_audio(win):
    player = hush_player(win)
    engine = sdr_engine(win)
    if engine is not None and engine.audio_enabled and recording(engine):
        return refused(("The player has stopped. " if player else "") + RECORDING)
    sdr = hush_sdr(win)
    return result(True, "The sound has stopped." if player or sdr else "Nothing was playing.")


def later_play_media(win, finish, what="play"):
    """The person's own music. What is playing is never named, because an outside assistant may have asked."""
    if not getattr(win, "media_on", False):
        return finish(refused("Playing music needs the Media tab. Add it in Settings > Features."))
    engine = sdr_engine(win)
    state, _ = station_playing(win)
    playing = bool(state and state["playing"])
    if what == "pause":
        if playing:
            win.pages["Media"].toggle()
        return finish(result(True, "Paused." if playing else "The player was not playing."))
    if engine is not None and engine.audio_enabled and recording(engine):
        return finish(refused(RECORDING))
    was, view = win.current_name(), opened(win)
    if "Media" in win.names:
        win.goto(win.names.index("Media"))
    page = win.pages.get("Media")
    if not hasattr(page, "play_next"):
        return finish(refused("The Media tab cannot play here."))
    if what == "video":
        return play_video(win, finish, page, was, view)
    own = bool(state) and not str(state["path"]).startswith(("http://", "https://"))
    if own and playing and what == "play":
        return finish(result(True, "Your music is already playing."))
    hush_sdr(win)
    if own and what == "play":
        page.toggle()
    else:
        page.play_next()
    if view is not None:
        win.goto(win.names.index(was) if was in win.names else 0)
    player = page.player

    def told():
        if station_playing(win)[0] is None:
            return finish(refused("There is no music in the Media tab yet."))
        if player.error() != player.Error.NoError:
            return finish(refused("That track could not be played."))
        finish(result(True, "Playing the next track." if what == "next" else "Playing your music.", "radio", "Media", "Your music", "audio"))
    wait(win, lambda: station_playing(win)[0] is None or player.error() != player.Error.NoError or player.position() > 0, told, 6)


def opened(win):
    from . import squelch_view
    return squelch_view.opened(win)


def play_video(win, finish, page, was, view):
    """In Squelch's view the film pops out over him, so that he still listens. Otherwise it plays in the Media tab."""
    hush_sdr(win)
    if not page.play_video():
        return finish(refused("There are no videos in your Videos or Downloads folders."))
    if view is not None:
        page.pip_use(lambda: view.film_room() if view.isVisible() else None)
        win.goto(next((win.names.index(name) for name in (was, "Home") if name in win.names and name != "Media"), 0))
        page.pip_start()
        view.stay_on_top(force=True)
    player = page.player

    def told():
        if player.error() != player.Error.NoError:
            page.pip_stop()
            return finish(refused("That video could not be played."))
        finish(result(True, "Playing your video.", "radio", "Media", "Your video", "audio"))
    wait(win, lambda: player.error() != player.Error.NoError or player.position() > 0, told, 8)


# ---- stations: the lookup and the checks are Together's

def matches(found, wanted):
    """The rows that hold every word, the closest name first."""
    want = " ".join(wanted).casefold()
    out = [row for row in found if all(w.casefold() in f"{row['name']} {row['about']}".casefold() for w in wanted)]
    return sorted(out, key=lambda row: (row["name"].casefold() != want, not row["name"].casefold().startswith(want)))


def radio_browser(query):
    """Stations by name from Radio Browser, which also has the many that give no place. Worker thread."""
    from urllib.parse import urlencode

    from ops_agent import together
    ask = urlencode({"name": together.words(query, 60), "hidebroken": "true", "order": "votes", "reverse": "true", "limit": 50})
    try:
        status, _, raw = together.fetch("GET", f"{BROWSER}/json/stations/search?{ask}",
                                        {"User-Agent": together.AGENT, "Accept": "application/json"}, site=BROWSER)
        data = json.loads(raw) if status == 200 and len(raw) <= together.MAX_BYTES else None
    except Exception:                                       # no answer, or not one this app can read
        data = None
    out = []
    for item in data if isinstance(data, list) else ():
        if not isinstance(item, dict):
            continue
        name = together.words(item.get("name"), 160)
        url = together.web_address(item.get("url_resolved") or item.get("url"))
        if name and url:
            out.append({"name": name, "about": together.words(item.get("country"), 80), "url": url, "km": None})
    return matches(out, query.split())


def look_up(client, query):
    """(rows, credit, note). By name in Together's list, then near the town the words name, then by name in Radio
    Browser. Worker thread."""
    from ops_agent import together
    words = query.split()

    def ask(wanted, lat=None, lon=None):
        answer = client.listing("radio", lat, lon)
        found = matches(together.listed("radio", answer.data, lat, lon, limit=5000), wanted)
        return found, "; ".join(together.list_credits(answer.data)[:1]), answer.note

    found, credit, note = ask(words)
    for town, name in ((query, ()), (words[-1], words[:-1])):
        if found or note == together.UNREACHABLE:
            break
        if len(town) < 2 or (town != query and not name):
            continue
        answer = client.search(town)
        place = next((p for p in together.places_of(answer.data) if p["lat"] is not None), None)
        if place is None:
            note = answer.note or note
            continue
        found, credit, note = ask(name, place["lat"], place["lon"])
    if not found:
        more = radio_browser(query)
        if more:
            return more, "Radio Browser", ""
    return found, credit, note


def no_stations(win):
    from . import together_check
    return "" if together_check.is_on(win) else f"{together_check.OFF} to look up stations."


def later_find_stations(win, finish, query):
    from . import media, together_panel
    client = together_panel.shared(win).client

    def show(got):
        if isinstance(got, Exception) or got is None:
            return finish(refused("The stations could not be looked up."))
        found, credit, note = got
        if not found:
            return finish(refused(note or "No station matches that."))
        names = "; ".join(row["name"] + (f" ({row['about']})" if row["about"] else "") for row in found[:8])
        finish(result(True, f"Found {len(found)}: {names}." + (f" List: {credit}." if credit else "")))
    off = no_stations(win)
    if off:
        return finish(refused(off))
    media.in_background(lambda: look_up(client, query), guarded(win, show))


def later_play_station(win, finish, query):
    from ops_agent import together
    from . import media, together_panel
    if not getattr(win, "media_on", False):
        return finish(refused("Playing a station needs the Media tab. Add it in Settings > Features."))
    off = no_stations(win)
    if off:
        return finish(refused(off))
    engine = sdr_engine(win)
    if engine is not None and engine.audio_enabled and recording(engine):
        return finish(refused(RECORDING))
    client = together_panel.shared(win).client

    def work():
        found, _, note = look_up(client, query)
        if not found:
            return None, note or "No station matches that."
        return found[0], together.reaches_public(found[0]["url"])

    def play(got):
        if isinstance(got, Exception) or got is None:
            return finish(refused("The station could not be looked up."))
        row, why = got
        if why:
            return finish(refused(why))
        if getattr(win, "_closing", False):
            return finish(refused("The app is closing."))
        if "Media" in win.names:
            win.goto(win.names.index("Media"))
        page = win.pages.get("Media")
        if not hasattr(page, "play_stream"):
            return finish(refused("The Media tab cannot play here."))
        hush_sdr(win)
        page.play_stream(row["url"], row["name"])
        player = page.player

        def told():
            if player.error() != player.Error.NoError:
                return finish(refused(f"{row['name']} could not be played."))
            sounding = player.position() > 0
            finish(result(True, f"Playing {row['name']}." if sounding else
                          f"{row['name']} was asked to play, but no sound has arrived yet.",
                          "radio", row["name"], row["about"], "audio"))
        wait(win, lambda: player.error() != player.Error.NoError or player.position() > 0, told, 10)
    media.in_background(work, guarded(win, play))


# ---- the receiver

def in_use(win, panel):
    """Who else is using the receiver, in a sentence, or ''. Listening and scanning give way, as they do by hand."""
    if panel.bias_busy:
        return "The SDR's antenna power is changing. Try again in a moment."
    if panel.capture_runner.meteor:
        return "The SDR is busy with a scheduled capture."
    if panel.sdr is not None and recording(panel.sdr):
        return RECORDING
    if panel.band_test.active or panel.hunt.active:
        return "The SDR is in the middle of a test or a hunt."
    if getattr(win.pages.get("Satellites"), "_follow", None) is not None:
        return "The SDR is following a satellite."
    ghost = win.pages.get("Ghost hunt")
    if ghost is not None and (ghost.ghost_sweeping() or (win.current_name() == "Ghost hunt" and panel.sdr)):
        return "The Ghost hunt is using the SDR."
    return ""


def start_sdr(win):
    """(panel, why not). The panel may still be starting: the caller looks at panel.sdr."""
    if "SDR" not in win.names:
        return None, ("The SDR rail is off. Switch it on first." if win.radio_rails().get("SDR") != "on" else
                      "The SDR tab is not here.")
    panel = win.pages["SDR"]
    why = in_use(win, panel)
    if why or panel.sdr is not None:
        return panel, why
    if win.current_name() == "SDR":
        panel.activate()                    # it is showing but not running: the same as Retry
    else:
        win.open_tab("SDR")
    if panel.sdr is None and not panel.starting:
        return panel, no_receiver(panel)
    return panel, ""


def no_receiver(panel):
    said = (panel.view.message or "").split("\n")[0].strip()
    return "The SDR did not start. " + (said if said.endswith(".") else said + "." if said else "It may be in use.")


def set_frequency(win, panel, mhz, mode):
    engine = panel.sdr
    low, high = engine.tune_limits()
    if not low <= mhz <= high:
        return refused(f"The SDR can only tune from {low:g} to {high:g} MHz.")
    if mode is None:
        from ops_agent.favourites import guess_mode
        mode = guess_mode(mhz).upper()
    panel.halt()
    engine.stop_seek()
    panel.set_mode(mode)
    engine.preset_name = None
    engine.request_tune(mhz, recenter=True)
    return listen(win, engine, mhz, "")


def set_channel(win, panel, channel, band):
    from ops_agent.sdr import CB_PLAN_PROFILE
    plan, name = CB[band]
    panel.halt()
    panel.sdr.stop_seek()
    got = panel.sdr.tune_cb_plan(CB_PLAN_PROFILE[plan], channel)
    if not got:
        return refused("The SDR could not tune to that channel.")
    return listen(win, panel.sdr, got["freq_mhz"], f"{name} CB channel {channel}")


def listen(win, engine, mhz, name):
    hush_player(win)
    if not engine.audio_enabled:
        engine.start_audio(mhz)
    engine.dirty = True
    where = f"{shown(mhz)} {engine.modulation}"
    text = f"Tuned to {name or where}."
    if not engine.audio_enabled:
        text += " The sound did not start."
    return result(True, text, "sdr", name or shown(mhz), where if name else engine.modulation, "sdr")


def tuned_with(name, args):
    if name == "cb":
        return lambda win, panel: set_channel(win, panel, args["channel"], args.get("band", "uk"))
    return lambda win, panel: set_frequency(win, panel, args["mhz"], args.get("mode"))


def do_receive(win, act):
    panel, why = start_sdr(win)
    if why:
        return refused(why)
    if panel.sdr is None:
        return refused("The SDR is starting. Try again in a few seconds.")
    return act(win, panel)


def later_receive(win, finish, act):
    if "SDR" not in win.names and rails(win).get("SDR") == "off" and aloud(win) is not None:
        def switched(got):
            if not got["ok"]:
                return finish(got)
            # The tab comes with the rail, and the receiver takes a few seconds to wake.
            wait(win, lambda: "SDR" in win.names, lambda: wait(win, lambda: False, lambda: tune_in(win, finish, act), WAKE_S), 25)
        return later_rail(win, switched, "SDR", True)
    tune_in(win, finish, act)


def tune_in(win, finish, act):
    panel, why = start_sdr(win)
    if why:
        return finish(refused(why))

    def ready():
        if panel.sdr is None:
            return finish(refused("The SDR is taking too long to start." if panel.starting else no_receiver(panel)))
        why = in_use(win, panel)
        if why:
            return finish(refused(why))
        got, engine = act(win, panel), panel.sdr
        if not got["ok"]:
            return finish(got)

        def landed():
            if panel.sdr is not engine:
                return finish(refused("The SDR stopped before it was tuned."))
            if engine.pending_freq is not None:
                got["text"] += " The receiver has not confirmed it yet."
            finish(got)
        wait(win, lambda: engine.pending_freq is None or panel.sdr is not engine, landed, 8)
    wait(win, lambda: panel.sdr is not None or not panel.starting, ready, 25)


def do_stop_sdr(win):
    panel = win.pages.get("SDR")
    if panel is None or (panel.sdr is None and not panel.starting):
        return result(True, "The SDR was not running.")
    why = in_use(win, panel)
    if why:
        return refused(why)
    if panel.sdr is not None:
        panel.halt()
        panel.sdr.stop_seek()
        hush_sdr(win)
    if win.current_name() in ("SDR", "Radio", "Satellites"):
        return result(True, "The SDR has stopped listening. Its tab is open, so it is still on.", "sdr", "SDR",
                      "Sound off", "sdr")
    if getattr(win, "_radio_active", False):
        win._radio_active = False
        win.radio_off()
    win.res_held.pop("sdr", None)
    win.sdr_off()
    return result(True, "The SDR has stopped.", "sdr", "SDR", "Stopped", "sdr")


# ---- rails

def ask_rail(win, name, on):
    """Why not, or that nothing is needed, or else (question, what a no means, what a yes does)."""
    from . import data, kit_test, rail_links
    word = "on" if on else "off"
    state = rails(win).get(name)
    if state not in ("on", "off"):
        return refused(f"This uConsole has no {label(name)} rail, or it has not been read yet.")
    if state == word:
        return result(True, f"The {label(name)} rail is already {word}.", "rail", label(name), word.title(),
                      RAIL_PORT[name])
    if win.rail_busy:
        return refused("Another rail is changing. Try again in a moment.")
    if on and name == "LORA":
        return refused("Turning the LoRa rail on starts the mesh, which sends by itself. Do that yourself on Home.")
    if on:
        why = kit_test.cannot_run(kit_test.Check("rail", "", "", rail=name), rails(win), win.snap.get("power"),
                                  data.usb_guard.is_affected())
        if why:
            return refused(why + ".")
    panel = win.pages.get("SDR")
    if name == "SDR" and not on and panel is not None and panel.sdr is not None and recording(panel.sdr):
        return refused(RECORDING)
    notes = filter(None, [data.rail_warning(name, on, win.snap, getattr(win, "radio_result", None),
                                            getattr(win, "flip_shown", False)),
                          rail_links.USB_DROPS if name == "USB" else ""])

    def switch():
        if win.rail_busy or rails(win).get(name) != state:      # the question runs a nested event loop
            return refused(f"The {label(name)} rail changed while the question was open. Try again.")
        win.toggle_rail(name, agreed=True)
        return result(True, f"Turning the {label(name)} rail {word}.", "rail", label(name), word.title(), RAIL_PORT[name])
    return (" ".join([f"Squelch wants to turn the {label(name)} rail {word}.", *notes, "Allow it?"]),
            f"You said no, so the {label(name)} rail is still {state}.", switch)


def ask_link(win, server, tool, sends):
    return (f"An assistant wants to use {server}, which may change something there.\n\nTool: {tool}\nIt will send: {sends}\n\n"
            "Allow it once?", "The person at the uConsole said no.",
            lambda: result(True, "Allowed once."))


def aloud(win):
    """Squelch's view while its microphone is open, so that a question can be asked and answered by voice, else None."""
    from . import squelch_view
    view = squelch_view.opened(win)
    return view if view is not None and view.ears is not None else None


# ---- data sources: what an assistant may read

ASKER = {LOCAL: "Local AI", OUTSIDE: "Claude or Codex"}
READER = {LOCAL: "Local AI", OUTSIDE: "Claude and Codex"}
SLOW = "Knowledge"                                          # the group of sources that never need the window
EXACT_KEY = ds.EXACT_KEY                                    # the switch for ds.EXACT, beside the sources' own
NO_SOURCE = "There is no such source. The sources tool lists them."


def settings_of(win):
    return getattr(win, "settings", None) or {}


def keep(win, key, value):
    from . import squelch_view
    squelch_view.save(win, key, value)


def do_voices(win):
    from ops_agent import voices
    return result(True, voices.listing(settings_of(win)))


def do_voice(win, voice):
    """Only among the voices already on the device: adding one, or one that sends words away, is for the person."""
    from ops_agent import voices
    found = voices.switchable(settings_of(win), voice)
    if found is None:
        return refused("That voice is not on this uConsole. Voices are added, and online ones picked, in Settings, Accessibility, Squelch.")
    if voices.saved_id(settings_of(win)) != found.id:
        keep(win, voices.SETTING, found.id)
        voices.KEEPER.end()
    return result(True, f"Squelch now speaks with {found.name[0].lower() + found.name[1:] if found.id == voices.USUAL else found.name}.")


# ---- the sound devices, and how the microphone listens

NO_SERVER = "No sound server is answering on this uConsole."


def ways():
    from . import push_to_talk as ptt
    return dict(zip(toolbox.LISTENING, (ptt.HOLD, ptt.PRESS, ptt.FREE)))


def do_audio(win, who):
    """What is here now. An outside assistant is not told the name of a Bluetooth device, which is often a person's."""
    from ops_agent import sound_devices as sound
    from . import audio_devices, push_to_talk
    devices = audio_devices.shared()
    if not devices.ready:
        return refused(NO_SERVER)
    lines = []
    for kind, title in ((sound.OUTPUT, "Outputs"), (sound.INPUT, "Microphones")):
        names = [(sound.public_label(devices.found, kind, d) if who == OUTSIDE else d.label) + (", in use" if d.default else "")
                 for d in devices.of(kind)]
        lines.append(f"{title}: {'; '.join(names) or 'none'}.")
    gain, loud = devices.current(sound.INPUT), audio_devices.how_loud()
    if loud:
        lines.append(f"Volume: {loud}.")
    if gain is not None:
        lines.append(f"Microphone gain: {'muted' if gain.muted else f'{gain.level}%'}.")
    now = push_to_talk.saved_mode(settings_of(win))
    lines.append(f"The microphone listens: {next(word for word, way in ways().items() if way == now)}.")
    return result(True, "\n".join(lines))


def ask_audio(win, output=None, microphone=None, listening=None):
    """Another output, or a way of listening that hears less, is done at once. Another microphone or hands free is a question."""
    from ops_agent import sound_devices as sound
    from . import audio_devices, push_to_talk
    devices, chosen, words, open_up = audio_devices.shared(), [], [], []
    if output is None and microphone is None and listening is None:
        return refused("Say which output, which microphone or which way of listening.")
    for kind, wanted, what in ((sound.OUTPUT, output, "output"), (sound.INPUT, microphone, "microphone")):
        if wanted is None:
            continue
        if not devices.ready:
            return refused(NO_SERVER)
        device = sound.matching(devices.found, kind, wanted)
        if device is None:
            return refused(f"There is no such {what} here now. The audio_devices tool lists them.")
        name = sound.public_label(devices.found, kind, device)
        if not device.default:
            chosen.append((kind, device.name))
            open_up += [f"use {name} as the microphone"] if kind == sound.INPUT else []
        words.append(f"The {what} is {name}.")
    way = ways().get(listening)
    if way is not None:
        if way == push_to_talk.FREE != push_to_talk.saved_mode(settings_of(win)):
            open_up.append("let the microphone listen hands free in a Conversation")
        words.append(f"The microphone listens: {listening}.")

    def switch():
        for kind, name in chosen:
            if not audio_devices.keeper(win).choose(kind, name):
                return refused("That device was unplugged.")
        if way is not None and way != push_to_talk.saved_mode(settings_of(win)):
            push_to_talk.choose(win, push_to_talk.MODE, way)
        return result(True, " ".join(words))
    if not open_up:
        return switch()
    return f"An assistant asks to {' and to '.join(open_up)}. Allow it?", "The person at the uConsole said no, so nothing changed.", switch


def with_devices(win, then):
    """Read the sound devices off the Qt thread, then carry on."""
    from . import audio_devices
    devices = audio_devices.shared()
    before = devices.reads
    devices.refresh()
    wait(win, lambda: devices.reads > before, then, 6, 50)


def do_sources(win, who):
    return result(True, ds.listing(settings_of(win)))


def source_question(win, source, who):
    """What the screen asks when an assistant wants a source whose switch is off."""
    parts = [f"{ASKER[who]} wants to read {source.title}. {source.about}".rstrip(".") + "."]
    if who == OUTSIDE:
        parts.append("What it reads leaves the uConsole and goes to the company behind that assistant.")
        if source.positions:
            parts.append("Exact positions are included." if settings_of(win).get(ds.EXACT) is True else
                         "Positions are given as the nearest town.")
    else:
        parts.append("It stays on this uConsole.")
    return " ".join(parts) + "\n\nOnce allows this one time. Always switches it on."


def not_allowed(win, who, source):
    """Why this caller may not read this source now, after asking the person when its switch is off, or None."""
    known = ds.SOURCES.get(source)
    if known is None:
        return refused(NO_SOURCE)
    if not ds.allowed(settings_of(win), source, who):
        why = held_up(win, "source_switch")                 # one question at a time
        if why:
            return refused(why)
        win._squelch_busy = True
        try:
            answer = win.ask_which(source_question(win, known, who), "Let an assistant read this?",
                                   (("Once", "once"), ("Always", "always")))
        finally:
            win._squelch_busy = False
        if getattr(win, "_closing", False):
            return refused("The app is closing.")
        if not take_answer(win, who, source, answer):
            return refused(f"The person at the uConsole said no, so {known.title} was not read.")
    return None


def take_answer(win, who, source, answer):
    """Act on "once" or "always". False for anything else."""
    if answer == "always":
        keep(win, ds.SETTING, ds.switched(settings_of(win), source, who, True))
    elif answer == "once":
        ds.once(source, who)
    return answer in ("once", "always")


def to_ask_about(win, question):
    """The switched-off source that best fits a question for Local AI, when the person can be asked about it now, else ''."""
    from ops_agent import squelch_agent
    saved = settings_of(win)
    key = next((key for key in ds.wanted(question, saved, LOCAL, len(ds.SOURCES)) if not ds.allowed(saved, key, LOCAL)), "")
    if not key or ds.said_no(key, LOCAL) or squelch_agent.silenced() or held_up(win, "source_switch"):
        return ""
    return key if squelch_agent.local_model() else ""       # with no model here, nobody would read it


def ask_to_read(win, source, then):
    """Ask whether Local AI may read a switched-off source for the question being asked. then(True) after a yes. In a
    conversation it is asked and answered by voice. A no is remembered until the app is started again."""
    view = aloud(win)
    if view is None:
        why = not_allowed(win, LOCAL, source)
        if why and not getattr(win, "_closing", False):
            ds.say_no(source, LOCAL)
        return then(why is None)
    known = ds.SOURCES[source]

    def answered(answer):
        win._squelch_busy = False
        if answer == "no":                                  # silence is not a no, only not a yes
            ds.say_no(source, LOCAL)
        then(take_answer(win, LOCAL, source, answer))
    win._squelch_busy = True                                # one question at a time
    about = f"{ASKER[LOCAL]} wants to read {known.title}. It stays on this uConsole."
    view.ask_aloud(f"{about} Once, always or no?", answered, view.once_always_no, "Was that once, always or no?")


def read_from(win, saved, who, source, query):
    from types import SimpleNamespace
    return result(*ds.gather(SimpleNamespace(win=win, settings=saved), saved, source, who, query))


def do_read_source(win, who, source, query=""):
    return not_allowed(win, who, source) or read_from(win, settings_of(win), who, source, query)


def later_read_source(win, done, who, source, query=""):
    """As do_read_source, with the slow ones, which are only books and saved files, read off the Qt thread. One whose
    switch went off in the meantime is not handed over."""
    why, saved = not_allowed(win, who, source), dict(settings_of(win))
    if why or ds.SOURCES[source].group != SLOW:
        return done(why or read_from(win, saved, who, source, query))
    from . import media

    def over(got):
        if isinstance(got, Exception):
            return done(failed(got))
        if ds.taken_back(saved, settings_of(win), source, who):
            return done(refused(f"{ds.SOURCES[source].title} was switched off while it was being read, so it was not passed on."))
        done(got)
    media.in_background(lambda: read_from(None, saved, who, source, query), over)


def ask_source(win, source, who, on):
    """Off is done at once. On is a question, whoever asked."""
    exact = source == EXACT_KEY
    if not exact and source not in ds.SOURCES:
        return refused(NO_SOURCE)
    if exact and who != OUTSIDE:
        return refused("Exact positions have a switch only for Claude and Codex. Local AI stays on this uConsole.")
    title = "exact positions" if exact else ds.SOURCES[source].title
    now = settings_of(win).get(ds.EXACT) is True if exact else ds.allowed(settings_of(win), source, who)

    def switch():
        if exact:
            keep(win, ds.EXACT, on)
        else:
            keep(win, ds.SETTING, ds.switched(settings_of(win), source, who, on))
        return result(True, f"{READER[who]} can now have {title}." if on else f"{READER[who]} can no longer have {title}.")
    if not on:
        ds.spend(source, who)                               # a yes that was not used yet goes too
    if now == on:
        return result(True, f"{READER[who]} {'can already' if on else 'already cannot'} have {title}.")
    if not on:
        return switch()
    leaves = " What is read leaves the uConsole and goes to the company behind that assistant." if who == OUTSIDE else ""
    return (f"An assistant asks to let {READER[who]} have {title} from now on.{leaves} Allow it?",
            f"The person at the uConsole said no, so {READER[who]} still cannot have {title}.", switch)


ASKS = {"rail": ask_rail, "link": ask_link, "source_switch": ask_source, "audio_switch": ask_audio}      # every tool of kind "ask", and the only way to do one


def do_ask(win, tool, args):
    got = ASKS[tool](win, **args)
    if isinstance(got, dict):
        return got
    question, no, act = got
    return act() if agreed(win, question) else refused(no)


def agreed(win, question):
    return win.ask(question)


def later_rail(win, finish, name, on):
    from . import data
    word = "on" if on else "off"
    view, asked = aloud(win), ask_rail(win, name, on)
    if isinstance(asked, dict):
        return finish(asked)
    if view is None:
        got = asked[2]() if agreed(win, asked[0]) else refused(asked[1])
        return settle_rail(win, finish, name, word, got)

    def answered(yes):
        if not yes:
            return finish(refused(asked[1] if yes is False else f"There was no answer, so the {label(name)} rail was left alone."))
        now = ask_rail(win, name, on)                       # things may have changed while he waited
        if isinstance(now, dict):
            return finish(now)
        settle_rail(win, finish, name, word, now[2]())
    notes = asked[0] if name != "SDR" else asked[0].replace(data.rail_warning(name, on, win.snap), "")     # he knows what the SDR is
    question = notes.replace(f"Squelch wants to turn the {label(name)} rail {word}.", "").replace("Allow it?", "").strip()
    view.ask_aloud(f"{question} Shall I turn the {label(name)} rail {word}?".strip(), guarded(win, answered))


def settle_rail(win, finish, name, word, got):
    if not got["ok"]:
        return finish(got)
    idle = [None]

    def settled():
        if win.rail_busy:
            idle[0] = None
            return False
        idle[0] = idle[0] or time.monotonic()               # the board is read again just after the switch
        return rails(win).get(name) == word or time.monotonic() - idle[0] > 12

    def told():
        if rails(win).get(name) != word:
            return finish(refused(f"The {label(name)} rail did not turn {word}."))
        got["text"] = f"The {label(name)} rail is {word}."
        finish(got)
    wait(win, settled, told, 70)


# ---- running them

def wait(win, ready, then, seconds, step=200):
    """Call then() once ready() holds or the time is up. Nothing blocks."""
    from PyQt6.QtCore import QTimer
    end = time.monotonic() + seconds

    def look():
        if ready() or time.monotonic() >= end or getattr(win, "_closing", False):
            then()
        else:
            QTimer.singleShot(step, guarded(win, look))
    look()


def guarded(win, call):
    """A step that fails later still ends the action, so nobody waits for an answer that never comes."""
    finish = getattr(win, "_squelch_finish", None)

    def go(*args):
        try:
            return call(*args)
        except Exception as exc:
            if finish is None:
                raise
            finish(failed(exc))
    return go


def failed(exc):
    print(f"squelch: {type(exc).__name__}: {exc}", file=sys.stderr)
    return refused("That did not work.")


def told(name, got):
    """Every result passes here once: noted by name only, and kept to a sensible length."""
    threading.Thread(target=toolbox.note, args=(name, got["ok"]), name="squelch-note", daemon=True).start()
    return dict(got, text=toolbox.fitted(name, got["text"]))


def run(win, name, args, who=LOCAL):
    return told(name, run_now(win, name, args, who))


def run_now(win, name, args, who=LOCAL):
    """Do one action now. `who` is the caller by its route, never by its word: OUTSIDE for the socket. One that must wait
    for the receiver says so; the network ones need run_async()."""
    try:
        why = problem(name, args) or held_up(win, name)
        if why:
            return refused(why)
        if name in NETWORK:
            return refused("Looking up a station takes a moment, so it cannot be answered at once.")
        if name in ("tune", "cb"):
            return do_receive(win, tuned_with(name, args))
        if name in ("status", "sources", "read_source", "audio_devices"):
            return {"status": do_status, "sources": do_sources, "read_source": do_read_source, "audio_devices": do_audio}[name](win, who, **args)
        if name in READS:
            return {"list_tabs": do_list_tabs, "radios": do_radios, "nearby": do_nearby, "voices": do_voices}[name](win, **args)
        win._squelch_busy = True                            # a question on the screen lets other requests in
        try:
            if toolbox.TOOLS[name].kind == toolbox.ASK:
                return do_ask(win, name, args)
            return {"open_tab": do_open_tab, "stop_audio": do_stop_audio, "stop_sdr": do_stop_sdr, "voice": do_voice}[name](win, **args)
        finally:
            win._squelch_busy = False
    except Exception as exc:
        return failed(exc)


def run_async(win, name, args, done, who=LOCAL):
    """Do one action and give done(result) once, on the Qt thread, when it has really happened."""
    slow = {"find_stations": later_find_stations, "play_station": later_play_station, "play_media": later_play_media, "rail": later_rail}
    if name == "read_source" and not problem(name, args) and not held_up(win, name):
        try:
            return later_read_source(win, lambda got: done(told(name, got)), who, **args)
        except Exception as exc:
            return done(told(name, failed(exc)))
    if name in ("audio_devices", "audio_switch") and not problem(name, args) and not held_up(win, name):
        return with_devices(win, lambda: done(run(win, name, args, who)))
    if problem(name, args) or name not in ("tune", "cb", *slow):
        return done(run(win, name, args, who))
    try:
        why = held_up(win, name)
    except Exception as exc:
        return done(told(name, failed(exc)))
    if why:
        return done(told(name, refused(why)))
    over = []

    def finish(got):
        if not over:
            over.append(True)
            win._squelch_busy, win._squelch_finish = False, None
            done(told(name, got))
    win._squelch_busy, win._squelch_finish = True, finish
    try:
        if name in slow:
            slow[name](win, finish, **args)
        else:
            later_receive(win, finish, tuned_with(name, args))
    except Exception as exc:
        finish(failed(exc))


# ---- the app's private socket

def show_off(win, name, card):
    """The little card for what an assistant just did, with the full view out of the way when it opened a tab."""
    from . import squelch_cards, squelch_view
    try:
        if name == "open_tab":
            squelch_view.close(win)
        squelch_cards.show(win, card)
    except Exception as exc:                                    # the action worked, and its answer still has to go back
        print(f"squelch: no card ({type(exc).__name__})", file=sys.stderr)


def request(win, message):
    """A message on the app's private socket: `squelch {"action": ..., "args": {...}}`. None when it is not for us,
    otherwise a reply that comes when the action is over. The window is left where it is."""
    word, _, body = message.partition(" ")
    if word != REQUEST:
        return None
    from . import single_instance
    later = single_instance.Later()
    try:
        asked = json.loads(body) if len(body) <= MAX_REQUEST else None
    except (ValueError, RecursionError):
        asked = None
    if not isinstance(asked, dict) or set(asked) != {"action", "args"}:
        later.send(json.dumps(refused("That request could not be read.")))
        return later
    if toolbox.find(asked["action"]) and toolbox.find(asked["action"]).local:       # this caller may be an outside assistant
        later.send(json.dumps(told(asked["action"], refused(toolbox.PRIVATE))))
        return later

    def tell(got):
        if got["ok"] and asked["action"] not in (*READS, "link"):
            win.say(f"Squelch: {got['text']}")
            show_off(win, asked["action"], got["card"])
        later.send(json.dumps(got))
    from PyQt6.QtCore import QTimer
    QTimer.singleShot(0, lambda: run_async(win, asked["action"], asked["args"], tell, OUTSIDE))
    return later


def send(name, args, server=None, wait_s=ANSWER_S):
    """Ask the running app from another program, with no Qt. Always a result."""
    from . import kit_test
    why = problem(name, args, outside=True)
    if why:
        toolbox.note(name, False)
        return refused(why)
    reply = kit_test.send(f"{REQUEST} {json.dumps({'action': name, 'args': args})}", server, wait_s, most=65536)
    if reply is None:
        toolbox.note(name, False)                           # otherwise the app notes it
        return refused("The Ops app is not running. Open it on the uConsole first.")
    try:
        got = json.loads(reply)
    except ValueError:
        got = None
    if not isinstance(got, dict) or not isinstance(got.get("text"), str) or type(got.get("ok")) is not bool:
        return refused("The Ops app gave no answer. A question may be open on its screen, or it may need updating.")
    return got