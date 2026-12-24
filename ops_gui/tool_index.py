# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""The tool index (#482): every tool in the app by name, the names people know it by from other gadgets, the tab
it lives on, and the tools left out on purpose with the reason.

Taken from Spectral's Index screen (native/qml/index.json and Index.qml). His table was 7-field positional arrays
generated from a build397/entries.py that is not in his public checkout; here each entry is a named Entry, mapped
to our tabs and installer features, and rewritten for this app (receive only, UK and Europe first). The status of
an entry is worked out from the installer's features report, so it cannot go stale: pure data in, data out, no Qt.
"""
from collections import namedtuple

from ops_agent import proven

# Group key, title, what the group means. His "tx" group is gone: this app has one gated, audited transmit path,
# off by default and with no transmit-capable radio fitted, so unrestricted transmit is the one "left out" entry
# below. His "later" group is gone too: everything in it is here now.
GROUPS = (
    ("tab", "Tabs", "A tab of its own."),
    ("inside", "Inside a tab", "A row, a mode or an action in the tab that owns it."),
    ("no", "Not here", "Left out on purpose: the law, our own rules, or outside what this kit can tune."),
    ("pack", "PortaPack only", "Its own hardware, housekeeping or a game. The uConsole has a desktop for these."),
)
GROUP_KEYS = tuple(g[0] for g in GROUPS)

# Statuses, in the order a list is sorted by them.
STATUS_TEXT = {
    "installed": "Installed",
    "available": "Available: add it in Settings > Features",
    "builtin": "Part of the app",
    "incomplete": "Incomplete installation. Check Settings > Features.",
    "no": "Left out on purpose",
    "pack": "PortaPack only",
}

# key: unique id. name: what it is called here. aliases: other names, space separated, matched by the filter.
# group: one of GROUP_KEYS. tab: our tab name ('' for none). feature: the installer feature it needs ('' for
# none). text: what it does, where to find it, or why it is not here.
Entry = namedtuple("Entry", "key name aliases group tab feature text")


def _e(key, name, aliases, group, tab, feature, text):
    return Entry(key, name, aliases, group, tab, feature, text)


_CURATED = (
    _e("sdr", "Software radio", "listen audio radio receiver tuner spectrum analyser analyzer waterfall fm am nfm "
       "wfm ssb signal", "tab", "SDR", "sdr",
       "Any frequency in the tuner's range, any mode, with the spectrum and waterfall, favourites and stations."),
    _e("everything", "Everything", "recon scan all looking glass sweep readings watch", "tab", "Everything", "",
       "Readings from every active receiver in one list, recorded as they arrive."),
    _e("bluetooth", "Bluetooth", "ble radar bt detector beacons presence devices", "tab", "Bluetooth",
       "listening", "Bluetooth devices around you, heard passively."),
    _e("wifi", "Wi-Fi", "wifi wlan survey networks access points ssid monitor", "tab", "Wi-Fi", "listening",
       "Nearby wireless networks and the listen-only survey."),
    _e("network", "Network", "net lan ethernet nmap scan reachability speed", "tab", "Network", "",
       "The wired network the uConsole is on: what is on it and how it is doing."),
    _e("gps", "GPS", "gnss position fix track waypoints map sunrise sunset moon", "tab", "GPS", "gps",
       "Your position, recorded tracks and saved waypoints."),
    _e("lora", "LoRa mesh", "mesh meshtastic meshcore chat nodes off grid", "tab", "LoRa", "mesh",
       "Mesh messages and the nodes nearby."),
    _e("flipper", "Flipper", "flipper zero sub-ghz subghz companion", "tab", "Flipper", "flipper",
       "A Flipper Zero's live screen, plugged in over USB."),
    _e("marauder", "Marauder", "esp32 marauder companion", "tab", "Marauder", "flipper",
       "The ESP32 Marauder board, when it is plugged in."),
    _e("power", "Power", "battery rails charge draw", "tab", "Power", "",
       "Battery, power draw and the board's rail settings."),
    _e("settings", "Settings", "kit preferences options theme features", "tab", "Settings", "",
       "The app, accessibility, features and system settings."),
    _e("media", "Media", "music video player files recordings", "tab", "Media", "media",
       "Local music and videos."),
    _e("ghost", "Ghost hunt", "ghost paranormal changes sensors fun", "tab", "Ghost hunt", "ghost",
       "Changes across the sensors, recorded, for fun."),
    _e("radio", "Retro FM tuner", "radio fm tuner dial presets stations broadcast", "tab", "Radio", "sdr",
       "A retro FM tuner beside SDR, sharing the one dongle: a dial, presets and a signal meter. Receive only."),
    _e("decoders", "Decoders index", "decoders index ready installed receive only", "tab", "Decoders", "",
       "An index of the receive-only decoders, showing which are ready and which need a tool installed first."),
    _e("map", "Map", "map aircraft ships aprs positions plot chart overview", "tab", "Map", "",
       "Aircraft, ships and APRS stations plotted on one map, from whatever receivers are decoding."),
    _e("tx-builder", "Signal frame builder", "transmit tx builder preview frame aprs pocsag dtmf selcall rds "
       "remotes gated", "tab", "Transmit", "",
       "Present and gated, off by default. A screen over the gated builders where a frame is built and previewed only. No transmit-capable radio is "
       "fitted, so nothing is ever sent: every path runs through the one transmit guard. The aiov2_ctl command "
       "line has the same gated path for headless use."),
    _e("home", "Home", "home dashboard landing rails vitals", "tab", "Home", "",
       "The landing dashboard: what is switched on, the vitals, the radios and any warnings."),
    _e("kit-works", "What works on my kit", "ready hardware missing part proven tested check features list", "inside", "Help", "",
       "Each feature, whether its part and its programs are here, and whether it has been seen working on a real signal. "
       "It switches nothing on to look."),
    _e("shortcuts", "Shortcuts", "shortcuts favourites launcher grid tiles bookmarks quick open", "tab",
       "Shortcuts", "",
       "A grid of your favourite tabs. Choose Edit to assign, move or clear a tile, or to add a row."),
    _e("tools", "Tools", "tools toolbox utilities handy checks", "tab", "Tools", "",
       "Small tools you use rather than set: a stopwatch, an antenna length calculator, a password generator and the built-in checks."),
    _e("satellites", "Satellites", "satellite passes noaa meteor iss orbit tle pass downlink", "tab",
       "Satellites", "sdr",
       "Upcoming satellite passes for your position, with one tap to tune to a pass on the shared receiver."),
    _e("occupancy", "Occupancy", "spectrum occupancy rtl_power sweep heatmap busy channels waterfall survey",
       "tab", "Occupancy", "sdr",
       "Leave the receiver sweeping a band for hours and see a heatmap of what was busy, when and where."),
    _e("favourites", "Favourites", "favourites favorites saved frequencies channels places stars go", "tab",
       "Favourites", "",
       "Your saved frequencies, channels and places in one list, each with a Go that opens it where it belongs."),
    _e("files", "Files and notes", "files notes captures recordings browse folder note", "tab", "Files", "",
       "Browse your saved captures and keep short notes, all held on the uConsole."),
    _e("comms-plan", "Comms plan", "pace primary alternate contingency emergency check-in contacts repeaters pmr446 "
       "cb channel 16 calling frequencies", "tab", "Comms plan", "",
       "Your PACE plan, check-in times, contacts and repeaters in a private file, with a list of UK channels and "
       "who may transmit on each. It listens only."),
    _e("open-windows", "Windows", "open windows switch close task manager running programs memory processor", "tab",
       "Windows", "",
       "A card for each open window with its running time and cost, to switch to or close."),
    _e("offline-maps", "Offline maps", "offline map tiles cache save area download mbtiles", "inside",
       "Map", "",
       "Press Offline maps on the Map tab to save map tiles for an area to disk, so the map draws it with no signal."),
    _e("web-access", "Web access", "phone web access status page local network pairing read only", "tab",
       "Web access", "",
       "A paired phone status page. Read only unless you allow Reduce motion and Edge glow "
       "changes on the kit for this session."),
    _e("tool-index", "Tool index", "tool index catalogue list search reachable from help", "inside",
       "Tools", "",
       "Tools > Tool index: this searchable index of every tool in the app, enabled under Settings > Tabs."),
    _e("apps", "Apps", "apps programs launcher desktop grid tiles games", "tab", "Apps", "",
       "The programs installed on the uConsole as a grid of tiles. It only starts them."),
    _e("wiki", "Wiki", "wiki guides docs help offline manual", "tab", "Wiki", "wiki",
       "This wiki inside the app, read from the copy that came with the install. It works with no network."),
    _e("library", "Library", "library books reader pdf epub markdown text kiwix zim wikipedia offline ebook", "tab",
       "Library", "library",
       "Your own PDF, EPUB, text and Markdown files and Kiwix books, read with no network."),
    _e("iga", "IGA browser", "iga browser web internet surf pages", "tab", "IGA", "browser",
       "A web browser inside the app."),
    _e("terminal", "Terminal", "terminal shell console command line tty prompt", "tab", "Terminal", "terminal",
       "A real interactive terminal inside the app, running your own login shell."),
    _e("together", "Together", "together earth places weather moon time zones compare cities world moments kiwisdr "
       "internet radio stations", "tab", "Together", "together",
       "Places, weather and world moments from to.gether.earth, with radio stations and receivers near a place."),
    _e("wifi-plus", "Wi-Fi+", "wifi plus operator controls advanced listening monitor", "tab", "Wi-Fi+",
       "listening", "The opt-in, operator-only controls for Wi-Fi, beyond the passive survey."),
    _e("adsb", "Aircraft", "ads-b adsb planes 1090 dump1090 readsb tar1090 mode s", "inside", "Decoders", "adsb",
       "ADS-B aircraft positions, started from the Decoders tab and plotted on the Map tab."),
    _e("ais", "Ships", "ais vessels boats marine buoys", "inside", "Decoders", "sdr",
       "AIS ships and buoys, started from the Decoders tab (AIS-catcher) and plotted on the Map tab."),
    _e("aprs", "APRS", "aprs ham amateur position packet ax.25 direwolf", "inside", "Decoders", "sdr",
       "Amateur radio position reports through Direwolf, started from the Decoders tab and plotted on the Map tab."),
    _e("sensors", "433 MHz sensors", "433 868 rtl_433 ism weather station tyre tire tpms meters", "inside", "Decoders",
       "sdr", "Started from the Decoders tab: weather stations, tyre-pressure sensors and the rest of what "
       "rtl_433 knows, on 433 and 868 MHz."),
    _e("wmbus", "Wireless M-Bus", "wmbus m-bus utility meters gas water electricity", "inside", "SDR", "sdr",
       "European utility meters, read alongside the 433 and 868 MHz sensors."),
    _e("morse", "Morse decode", "cw morse code decoder", "inside", "SDR", "sdr",
       "Reads Morse from the receiver's own sound and shows the text and the speed."),
    _e("vor", "VOR bearing", "vor aviation navigation radial beacon", "inside", "SDR", "sdr",
       "The radial from a VOR station, worked out from the AM sound."),
    _e("rds", "RDS", "rds radio data system fm station name radiotext pi", "inside", "SDR", "sdr",
       "The station name and RadioText an FM broadcast station sends beside its sound."),
    _e("dab", "DAB radio", "dab dab+ digital radio welle", "inside", "Decoders", "",
       "Digital radio, the way the UK and Europe broadcast it, through welle-cli. Started from the Decoders tab, "
       "which shows whether its tool is installed."),
    _e("navtex", "NAVTEX", "navtex marine weather safety 518", "inside", "Decoders", "",
       "Marine safety and weather messages on 518 kHz. Started from the Decoders tab, which shows whether its "
       "tool is installed."),
    _e("pagers", "Pager decode", "pocsag flex pager multimon", "inside", "Decoders", "sdr",
       "POCSAG and FLEX pager messages, listed in the Decoders tab with the tool they need."),
    _e("acars", "ACARS", "acars aircraft messages vdl2", "inside", "Decoders", "sdr",
       "Short text messages between aircraft and the ground, ACARS and VDL Mode 2, listed in the Decoders tab."),
    _e("sat", "Weather satellites", "noaa meteor apt lrpt satellite pictures", "inside", "Decoders", "sdr",
       "Decode Meteor-M passes with SatDump here. Browse saved pictures and pass times in Satellites."),
    _e("record", "Record", "record recording capture iq raw audio", "inside", "SDR", "sdr",
       "Audio or raw samples, saved to a file."),
    _e("fox", "Fox hunt", "fox hunt direction finding df signal hunter hot cold", "inside", "SDR", "sdr",
       "Walks you towards a transmitter: the level over time, hot and cold."),
    _e("calibrate", "Calibrate (ppm)", "cal calibrate ppm oscillator crystal offset correction", "inside",
       "SDR", "sdr",
       "Measures how far the dongle's crystal is off against a strong FM carrier and sets the ppm correction."),
    _e("meshcore", "MeshCore engine", "meshcore mesh engine alternative off grid chat", "inside", "LoRa",
       "mesh",
       "MeshCore offered as a second mesh engine in the LoRa tab beside Meshtastic. Receive first, with sending "
       "gated and off by default."),
    _e("gpstime", "GPS time", "gps time chrony clock discipline pps sync", "inside", "GPS", "gps",
       "Lets the system clock take its time from the GPS once the fix is good. Off leaves the clock untouched."),
    _e("mqtt", "MQTT bridge", "mqtt home assistant bridge broker publish telemetry", "inside", "Settings", "",
       "Publishes battery, rails, GPS and sensor readings to an MQTT broker. It only sends to the broker you set."),
    _e("alert-tones", "Alert tones", "alert tones sound beep watch list flock hit chime", "inside", "Settings",
       "", "Plays a short tone when a watch-list or Flock hit comes in. Off stays silent."),
    _e("drones", "Drones nearby", "drone remote id uav opendroneid quadcopter", "inside", "Wi-Fi", "listening",
       "The Remote ID that drones broadcast over Wi-Fi, heard by the internal card: Survey, then Drones. The Bluetooth tab "
       "has a Drones list too."),
    _e("remoteid", "Drone Remote ID", "drone remote id uav opendroneid", "inside", "Marauder", "flipper",
       "The identity broadcasts drones send, heard passively by the ESP32 Marauder board. Headless, "
       "aiov2_ctl --remote-id does the same from the command line."),
    _e("trackers", "Tracker watch", "airtag find my tile smarttag tracker following stalker", "inside",
       "Bluetooth", "listening", "Press Trackers on the Bluetooth page: item trackers near you, whether they say they are "
       "away from their owner, how long each has stayed, and what to do. It never says for certain."),
    _e("flock", "Flock watch", "flock alpr anpr camera lpr", "inside", "Bluetooth", "listening",
       "Known licence-plate camera hardware, spotted by its radio signature."),
    _e("wardrive", "Survey walk", "wardrive wardriving wigle survey map walk", "inside", "Wi-Fi", "listening",
       "Walk a site and every network you pass is written down with the place it was heard."),
    _e("p25dmr", "P25 and DMR", "p25 dmr op25 trunking digital voice mototrbo police", "inside", "Decoders", "",
       "Built, receive and classify only: P25 runs through OP25 (ops_agent/police.py) and the DMR side is a "
       "clean-room classifier (ops_agent/dmrgate.py). Needs OP25 installed. Encrypted calls are skipped and "
       "labelled, never decoded. UK emergency services use encrypted TETRA (and are moving to ESN), so this is "
       "for clear business and amateur traffic only."),
    _e("ft8", "FT8, FT4 and WSPR", "ft8 ft4 wspr wsjt-x hf data amateur ham", "inside", "Settings", "hamradio",
       "WSJT-X, from the optional Amateur radio programs. To hear HF it also needs an upconverter such as a Ham It Up, or "
       "an HF receiver."),
    _e("sstv", "SSTV receive", "sstv slow scan television pictures qsstv iss amateur ham", "inside", "Settings", "hamradio",
       "QSSTV, from the optional Amateur radio programs, turns slow scan television sound into pictures. Play it the sound "
       "from the SDR tab or a recording."),
    _e("lorawan", "LoRaWAN listener", "lorawan ttn things network iot sensor devaddr", "inside", "LoRa", "mesh",
       "Lists the LoRaWAN devices heard nearby. What they send stays encrypted. Meshtastic is paused while it listens, "
       "after you agree."),
    _e("no-tx", "Unrestricted transmit", "tx transmit replay brute force ook jam rolling code keyfob rds tx "
       "pocsag tx sstv tx morse tx tone", "no", "", "",
       "The only transmit here is the one gated, audited builder path, locked to the radio and off by default; "
       "with no transmit-capable radio fitted it previews and logs rather than sends (see the Signal frame "
       "builder). Transmitting at will, and replaying someone else's codes, are left out on purpose: in the UK "
       "transmitting needs a licence under the Wireless Telegraphy Act 2006."),
    _e("no-jammer", "Jammer", "jammer jamming hopper", "no", "", "",
       "Not here, on purpose: using a jammer is a criminal offence in the UK and across Europe."),
    _e("no-spoof", "GPS, ADS-B and beacon spoofing", "gps sim spoof ads-b tx epirb tx", "no", "", "",
       "Not here, on purpose: each imitates a safety or navigation system."),
    _e("no-third", "Bluetooth spam", "blespam ble spam pairing popups", "no", "", "",
       "Not here, on purpose: it radiates at strangers' own devices."),
    _e("no-decrypt", "Breaking encrypted voice", "tetra decrypt encrypted airwave", "no", "", "",
       "Not here, on purpose: listening to encrypted public safety traffic is not ours to do."),
    _e("pack-games", "PortaPack games", "games battleship", "pack", "", "",
       "The PortaPack's own games. The uConsole runs desktop games instead."),
    _e("pack-utils", "Calculator, stopwatch and password generator",
       "calculator antenna length stopwatch laps password generator rand pwd", "inside", "Tools", "",
       "Open the stopwatch, antenna length calculator and password generator in Tools > Utilities."),
    _e("tools-selfcheck", "Decoder self-check", "self-check selfcheck self test fixtures decoders verify",
       "inside", "Tools", "",
       "Run the built-in self-check in Tools > Checks. It exercises the decoders against known fixtures."),
    _e("tools-models", "Local model check", "offline models transcription whisper chat gguf requirements",
       "inside", "Tools", "",
       "Check local models in Tools > Checks. Nothing is loaded or downloaded."),
    _e("tools-room", "Room check", "sweep room bug hidden camera counter surveillance tscm listening device airbnb hotel",
       "inside", "Tools", "",
       "Tools > Room check walks you through a room: camera makers on Wi-Fi, Bluetooth that stays put, trackers, steady "
       "carriers and the network. It lists things worth a look and why. It cannot show that a room is clear."),
    _e("pack-sd", "SD card and firmware tools", "sd over usb wipe sd flash utility hackrf mode", "pack", "", "",
       "Housekeeping for the PortaPack's own SD card and firmware."),
)


def registered_entries():
    """Keep familiar names and exclusion reasons, then fill gaps from the app's own catalogues."""
    from . import decoders_panel, helpview, settings_sections

    entries = {e.key: e for e in _CURATED}
    tabs = {e.tab for e in entries.values() if e.group == "tab"}
    for tab, purpose in helpview.TAB_PURPOSE.items():
        if tab not in tabs:
            key = "tab:" + tab
            entries[key] = _e(key, tab, "", "tab", tab, "", purpose)

    for spec in decoders_panel.DECODERS + decoders_panel.EXTRAS:
        key = {"wxsat": "sat", "pager": "pagers"}.get(spec.key, spec.key)
        original = entries.get(key)
        aliases = " ".join((spec.key, spec.title, *spec.tools))
        if original and original.tab == "Decoders":
            entries[key] = original._replace(aliases=original.aliases + " " + aliases)
        else:
            key = "decoder:" + spec.key
            entries[key] = _e(key, spec.title, aliases, "inside", "Decoders", "",
                              " ".join(filter(None, (spec.purpose, spec.note))))

    for flag, title, hint in settings_sections.PLATFORM_TOGGLES:
        key = "platform:" + flag
        where = "Settings > %s." % settings_sections.PAGE_OF_SWITCH[flag]
        existing = next((e for e in entries.values() if e.name == title), None)
        if existing:
            entries[existing.key] = existing._replace(text=existing.text + " Enable in " + where)
        else:
            entries[key] = _e(key, title, flag.replace("_", " "), "inside", "Settings", "",
                              where + " " + hint)
    return tuple(entries.values())


ENTRIES = registered_entries()


def _visible_features(report):
    from .features import QUIET_KEYS
    rows = report.get("features") if isinstance(report, dict) else report
    if not isinstance(rows, (list, tuple)):
        return {}
    return {r["key"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("key"), str)
            and r["key"] and not r.get("hidden") and r["key"] not in QUIET_KEYS}


def feature_map(report):
    """Installer status for visible features only."""
    return {key: bool(row.get("installed")) for key, row in _visible_features(report).items()}


def catalogue(report=None, tabs=()):
    """Merge the live installer registry and dynamically mounted tabs without losing curated names."""
    visible = _visible_features(report)
    entries = []
    covered = set()
    for entry in ENTRIES:
        if entry.feature in visible:
            covered.add(entry.feature)
            title = visible[entry.feature].get("title")
            if isinstance(title, str) and title and title != entry.name:
                entry = entry._replace(aliases=entry.aliases + " " + title)
        entries.append(entry)
    for key, row in visible.items():
        if key in covered:
            continue
        title = row.get("title")
        if not isinstance(title, str) or not title.strip():
            continue
        summary = row.get("summary")
        entries.append(_e("feature:" + key, title, key, "inside", "Settings", key,
                          "Settings > Features. " + (summary if isinstance(summary, str) else "")))
    known = {e.tab for e in entries if e.group == "tab"}
    for tab in tabs or ():
        if isinstance(tab, str) and tab and tab not in known:
            entries.append(_e("tab:" + tab, tab, "", "tab", tab, "", "Open the " + tab + " tab."))
            known.add(tab)
    return entries


def status(entry, features=None):
    """The status key for an entry, given feature_map() output (None when the report is not to hand)."""
    if entry.group in ("no", "pack"):
        return entry.group
    if not entry.feature or features is None or entry.feature not in features:
        return "builtin"
    return "installed" if features[entry.feature] else "available"


def _score(entry, terms):
    """0 for no match; higher ranks first. Every term must match somewhere (multi-word, casefold, like the
    Help filter); a term in the name counts most, then aliases, then the tab, then the text."""
    fields = ((entry.name.casefold(), 8), (entry.aliases.casefold(), 4), (entry.tab.casefold(), 2),
              (entry.text.casefold(), 1))
    total = 0
    for term in terms:
        best = max((w for text, w in fields if term in text), default=0)
        if not best:
            return 0
        total += best
    return total


def search(query="", group=None, entries=ENTRIES):
    """Entries matching every word of the query (and the group, if given), best matches first. An empty query
    keeps the table order."""
    terms = query.casefold().split()
    pool = [e for e in entries if group in (None, e.group)]
    if not terms:
        return pool
    scored = [(_score(e, terms), i, e) for i, e in enumerate(pool)]
    return [e for s, _, e in sorted((x for x in scored if x[0]), key=lambda x: (-x[0], x[1]))]


def group_counts(entries=ENTRIES):
    """[(group key, title, count)] for the group list, in GROUPS order."""
    return [(k, t, sum(1 for e in entries if e.group == k)) for k, t, _ in GROUPS]


def rows(query="", group=None, report=None, tabs=()):
    """Display rows for the GUI or CLI: dicts with the entry fields plus 'status' and 'status_text'."""
    features = None if report is None else feature_map(report)
    out = []
    visible = _visible_features(report)
    for e in search(query, group, catalogue(report, tabs)):
        st = status(e, features)
        source = visible.get(e.feature, {})
        if st == "installed" and (source.get("usable") is False or source.get("installation") == "partly"):
            st = "incomplete"
        out.append(dict(e._asdict(), status=st, status_text=STATUS_TEXT[st], mark=proven.mark(e.key)))
    return out
