"""
The Ghost hunt tab: an optional add-on, for fun only.

It is there only when the installer's 'Ghost hunt (for fun)' feature is on (an empty file, enabled, in the
user's own folder below); otherwise nothing of it shows or runs. It cannot detect ghosts or anything else. It is
theatre played on real measurements: every playful instrument is a real, passive reading of something the app
is already receiving, and each one says underneath, all the time, in a line beginning "Really:", what it
really measures and its real value.

The tab is a dashboard of instruments ("tools") that can be switched on and off while it runs, from the TOOLS
drawer. One is the main tile and the others are small tiles; a tap on a small one swaps it in. Which tools
there are and what each reads is in ghost_tools; where everything is drawn, and in which colours, is in
ghost_draw. The colours follow the app's theme (dark, light, high contrast) and its feature colour.

It only reads what the pages already hold, the same way the Signals screensaver does (screensaver.read_heard):
Wi-Fi networks, Bluetooth devices, mesh nodes and GPS satellites. Three kinds of tool read a little more, again
only from objects the app already holds (ghost_tools.read_sources): the Sense page's wobble score while Sense
is watching, the GPS page's sky, and the software radio's noise. The software radio used to be left out
altogether; it is now read by the STATIC and SPIRIT BOX tools, and only while the app itself already has it
running. It is never one of the four bands above. The STATIC tool only reads its noise; the SPIRIT BOX sweeps
(tunes) it across the FM band to catch a real station and play it, but only a radio you have already started
yourself, handing it back untouched when you leave.

Ghost hunt never switches a rail, starts a scan, a service or a radio on by itself, and never runs a command. A
tool whose radio is not already running shows a calm prompt ("Turn on the SDR to use this") and waits; it never
switches the radio on to satisfy itself.

A session can be recorded: one line of JSON every two seconds, kept only on this device in the user's own folder
(the folder 0700, each file 0600). The app sends it nowhere by itself, and an assistant can read it only through
ops_agent.data_sources, once the person turns that on or says yes on the screen. A line holds the time, how many things each source
hears and their strengths (rounded), the four original meters, and (version 2) the reading of every tool that
is on. No device address, name or position is ever written, nor where a satellite was in the sky. Version 1
sessions still replay, as the four original meters.

Everything above build() is plain Python and is tested without a screen.
"""
import bisect
import json
import math
import os
import re
import time

from . import ghost_draw as gd
from . import ghost_tools as gt
from . import screensaver as ss

TAB = "Ghost hunt"
FOR_FUN = ("For fun. This cannot detect ghosts. Every reading here is a real radio or system measurement, "
           "named underneath.")
FORMAT, FORMAT_VERSION = "aiov2-ghost-session", 2
VERSIONS = (1, 2)               # 1: the four meters only. 2: also the reading of every tool that was on
ENTERTAINMENT = "entertainment: not evidence of anything"
SAMPLE_SECONDS = 1.0            # how often the tab reads what the pages hold
RECORD_SECONDS = 2.0            # one line in a session this often
ENERGY_WINDOW = 10.0            # seconds of history ENERGY looks over
ARRIVAL_WINDOW = 60.0           # ARRIVALS compares now with this many seconds ago
HISTORY_SECONDS = 70.0          # how much history is kept in memory
RECORD_MOST_SECONDS = 4 * 3600  # a recording stops by itself after this long
RECORD_MOST_BYTES = 20 * 1000 * 1000   # or once its file would grow past this (20 MB), whichever comes first
MOST_RECORDS = int(4 * 3600 / RECORD_SECONDS) + 60  # the most replay records read from one session (a touch over 4h)
STILL_DB = 3.0                  # a change bigger than this (dB), or in how many are heard, ends the stillness
FLARE = 0.08                    # a bar that moves more than this share of its scale flares for a moment
FLARE_HOLD = 1.5                # seconds a flare stays bright
ENERGY_FULL_DB, PRESENCE_FULL, ARRIVAL_FULL = 6.0, 40, 10        # where each needle reaches the top
STILL_FULL = gd.STILL_FULL_SECONDS     # 60 s: inside the 70 s history, so the ring can actually complete (was
#                                        120, which it never reached, leaving "sure" and a full ring impossible)
ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}")
SESSION_NAME = re.compile(r"^ghost-\d{8}-\d{6}\.jsonl$")
NOTHING_SAYS = "silence"
NOTHING_REALLY = "Really: nothing is being received by the radios the app is listening to, so there is nothing to measure."
NAMES = {"wifi": ("Wi-Fi network", "Wi-Fi networks"), "bt": ("Bluetooth device", "Bluetooth devices"),
         "mesh": ("mesh node", "mesh nodes"), "gps": ("GPS satellite", "GPS satellites")}
SAYS = {  # quietest first; chosen by which quarter of its scale the needle is in
    "ENERGY": ("the air is calm", "a faint stirring", "the air is restless", "the air is wild"),
    "PRESENCES": ("an empty-feeling ether", "a few voices in the ether", "a crowded ether", "the ether is packed"),
    "ARRIVALS": ("nothing comes or goes", "a little coming and going", "busy comings and goings",
                 "the ether is bustling"),
    "STILLNESS": ("restless", "settling", "hushed", "deathly still"),
}
INSTRUMENTS = ("ENERGY", "PRESENCES", "ARRIVALS", "STILLNESS")
FIELDS = {key: field for key, _t, _o, _m, field, _lo, _hi, _u in ss.SIGNAL_SOURCES}


# ---- switched on or not
def user_folder(home=None):
    """Where the installer keeps this user's Ghost hunt switch; sessions go in a folder inside it."""
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "ghost")


def sessions_folder(home=None):
    return os.path.join(user_folder(home), "sessions")


def enabled(user=None, isfile=os.path.isfile):
    """True when the installer's Ghost hunt feature is on for this user: its switch file is there."""
    from . import feature_switch

    return feature_switch.enabled(user or user_folder(), isfile)


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


def disable(user=None):
    """Turn the Ghost hunt feature off for this user by removing the per-user switch file the tab follows -
    the same switch the Features page's Remove takes away. Packages and saved sessions are left as they are;
    the feature comes back from Settings > Features. A switch that is already gone is already off, so a
    missing file is fine."""
    from . import feature_switch

    feature_switch.disable(user or user_folder())


# ---- readings
def real_values(band):
    """A band's bars back in its own unit (dBm, dB or dB-Hz), rounded to a tenth, strongest first."""
    lo, hi = band["lo"], band["hi"]
    return [round(lo + k * (hi - lo), 1) for k in band["bars"]]


def heard_ids(heard):
    """{source: set of ids} for the things in `heard` with a usable strength. Kept in memory only, to tell
    arrivals from departures; never shown and never written to a session."""
    out = {}
    for key, _t, _o, _m, field, lo, hi, _u in ss.SIGNAL_SOURCES:
        items = (heard or {}).get(key)
        if items is None:
            continue
        out[key] = {str(i.get("id", "")) for i in items
                    if isinstance(i, dict) and ss.strength(i.get(field), lo, hi) is not None}
    return out


def make_frame(heard, t):
    """One reading of what the app hears: the visualiser's bands, and the ids (memory only)."""
    return {"t": float(t), "bands": ss.signal_bands(heard), "ids": heard_ids(heard)}


def remember(history, frame, keep=HISTORY_SECONDS):
    """Add a frame, dropping those older than `keep` seconds before it."""
    history.append(frame)
    while history and history[0]["t"] < frame["t"] - keep:
        history.pop(0)
    return history


def counts(bands):
    """{source: how many heard} for the sources that are listening (not off)."""
    return {b["key"]: len(b["bars"]) for b in bands if b["state"] != "off"}


def _band(bands, key):
    for b in bands:
        if b["key"] == key:
            return b
    return None


def changes_db(before, after):
    """Every change in strength between two sets of bands, in dB, comparing each band's strongest with its
    strongest, second with second and so on (no device is followed by name)."""
    out = []
    for b in after:
        a = _band(before, b["key"])
        if a is None:
            continue
        out += [abs(x - y) for x, y in zip(real_values(a), real_values(b))]
    return out


def changed(before, after, threshold=STILL_DB):
    """Whether anything moved more than `threshold` dB, or a band hears a different number of things."""
    if counts(before) != counts(after):
        return True
    return any(d > threshold for d in changes_db(before, after))


def says(name, value):
    words = SAYS[name]
    return words[min(len(words) - 1, int(max(0.0, min(1.0, value)) * len(words)))]


def _instrument(name, value, really):
    value = max(0.0, min(1.0, value))
    return {"name": name, "value": round(value, 3), "says": says(name, value), "really": really}


def _quiet(name):
    return {"name": name, "value": 0.0, "says": NOTHING_SAYS, "really": NOTHING_REALLY}


def energy_db(history, window=ENERGY_WINDOW):
    """The mean change in strength, in dB, between each reading and the next over the last `window` seconds."""
    now = history[-1]
    recent = [f for f in history if f["t"] >= now["t"] - window]
    diffs = []
    for a, b in zip(recent, recent[1:]):
        diffs += changes_db(a["bands"], b["bands"])
    return sum(diffs) / len(diffs) if diffs else 0.0


def energy(history, window=ENERGY_WINDOW):
    db = energy_db(history, window)
    return _instrument("ENERGY", db / ENERGY_FULL_DB,
                       f"Really: how much the signal strengths it can already hear changed, on average, in the "
                       f"last {window:g} seconds ({db:.1f} dB). Interference, a transmitter changing power, or "
                       f"anything moving near a radio path all cause this.")


def breakdown(bands):
    """'14 Wi-Fi networks, 3 Bluetooth devices, 2 mesh nodes', for the sources that are listening."""
    parts = []
    for key, n in counts(bands).items():
        one, many = NAMES.get(key, (key, key))
        parts.append(f"{n} {one if n == 1 else many}")
    return ", ".join(parts) or "no radio listening"


def presences(history):
    bands = history[-1]["bands"]
    total = sum(counts(bands).values())
    return _instrument("PRESENCES", total / PRESENCE_FULL,
                       f"Really: how many things the radios can hear now ({total}): {breakdown(bands)}.")


def arrival_counts(history, window=ARRIVAL_WINDOW):
    """(came, went, seconds compared over): how many are heard now that were not then, and the other way."""
    now = history[-1]
    then = next((f for f in history if f["t"] >= now["t"] - window), now)
    came = went = 0
    for key in set(now.get("ids", {})) | set(then.get("ids", {})):
        a, b = then.get("ids", {}).get(key, set()), now.get("ids", {}).get(key, set())
        came, went = came + len(b - a), went + len(a - b)
    return came, went, now["t"] - then["t"]


def arrivals(history, window=ARRIVAL_WINDOW):
    came, went, span = arrival_counts(history, window)
    return _instrument("ARRIVALS", (came + went) / ARRIVAL_FULL,
                       f"Really: {came} heard now that were not heard {span:.0f} s ago, and {went} heard then but "
                       f"not now: devices coming into and going out of radio range, or switching on and off.")


def still_seconds(history, threshold=STILL_DB):
    """(seconds since anything changed, whether that is sure). Not sure when the history does not go back as
    far as a change: it has been still for at least that long."""
    now = history[-1]
    since, sure = history[0]["t"], False
    for a, b in zip(reversed(history[:-1]), reversed(history)):
        if changed(a["bands"], b["bands"], threshold):
            since, sure = b["t"], True
            break
    return now["t"] - since, sure


def stillness(history, threshold=STILL_DB):
    seconds, sure = still_seconds(history, threshold)
    words = f"{seconds:.0f} s" if sure else f"at least {seconds:.0f} s"
    return _instrument("STILLNESS", gd.still_value(seconds, STILL_FULL),
                       f"Really: {words} since any signal strength changed by more than {threshold:g} dB or the "
                       f"number of things heard changed.")


def details(history):
    """The four meters' real numbers, {NAME: {...}}, for the large readouts and the short captions; {} when
    nothing is being received."""
    if not history or ss.nothing_heard(history[-1]["bands"]):
        return {}
    came, went, span = arrival_counts(history)
    seconds, sure = still_seconds(history)
    band_counts = counts(history[-1]["bands"])
    return {"ENERGY": {"db": energy_db(history), "window": ENERGY_WINDOW, "full": ENERGY_FULL_DB},
            "PRESENCES": {"total": sum(band_counts.values()), "counts": dict(band_counts)},
            "ARRIVALS": {"came": came, "went": went, "span": span},
            "STILLNESS": {"seconds": seconds, "sure": sure, "threshold": STILL_DB}}


def heard_strengths(bands):
    """{source: [strength 0 to 1, strongest first]} for the sources that are listening: what the PRESENCES
    radar draws. Strengths only; no id is in it."""
    return {b["key"]: [round(k, 3) for k in b["bars"][:gd.RADAR_MOST]] for b in bands if b["state"] != "off"}


def instruments(history):
    """The four meters, from the history of frames (newest last). With nothing received, each says so."""
    if not history:
        return [_quiet(n) for n in INSTRUMENTS]
    if ss.nothing_heard(history[-1]["bands"]):
        return [_quiet(n) for n in INSTRUMENTS]
    return [energy(history), presences(history), arrivals(history), stillness(history)]


# ---- change flares
def flares(before, after, threshold=FLARE):
    """{source: [bar index]} for the bars that jumped by more than `threshold` of their scale since the last
    reading, or are new at that place, so the tab can brighten them for a moment."""
    out = {}
    for b in after or ():
        a = _band(before or (), b["key"])
        old = a["bars"] if a else []
        jumped = [i for i, k in enumerate(b["bars"]) if i >= len(old) or abs(k - old[i]) > threshold]
        if jumped and a is not None:
            out[b["key"]] = jumped
    return out


def keep_flares(lit, new, now, hold=FLARE_HOLD):
    """The flares still bright at `now`: {(source, index): until}, with the new ones added."""
    out = {k: until for k, until in (lit or {}).items() if until > now}
    for key, indices in (new or {}).items():
        for i in indices:
            out[(key, i)] = now + hold
    return out


# ---- sessions
def header_line(started, app="aiov2_ctl ops app"):
    return json.dumps({"format": FORMAT, "version": FORMAT_VERSION, "app": app, "started": round(float(started), 1),
                       "note": ENTERTAINMENT}, sort_keys=True)


def session_line(frame, meters, started, tools=None, main=None, stations=None):
    """One line of a session: the time, per source how many are heard and their strengths, the four meters,
    and (when given) the reading of every tool that is on and which was the main tile.
    Built only from numbers and this module's own words: no id, address or name can get in."""
    bands = [{"source": b["key"], "state": b["state"], "count": len(b["bars"]), "strengths": real_values(b)}
             for b in frame["bands"]]
    line = {"time": round(frame["t"], 1), "elapsed": round(frame["t"] - started, 1), "bands": bands,
            "instruments": [{"name": m["name"], "value": m["value"], "says": m["says"],
                             "really": m["really"]} for m in meters]}
    if tools is not None:
        line["tools"] = [t for t in (gt.for_session(r) for r in tools) if t is not None]
        line["main"] = main if main in gt.BY_ID else None
    if stations:
        line["stations"] = gt.clean_stations(stations)
    line = json.dumps(line, sort_keys=True)
    if ADDRESS.search(line):
        raise ValueError("a session line may not hold anything that looks like a device address")
    return line


def bands_from(saved):
    """The visualiser's bands again from a line's saved bands."""
    sources = {}
    for b in saved or ():
        key = b.get("source") if isinstance(b, dict) else None
        if key not in FIELDS:
            continue
        if b.get("state") == "off":
            sources[key] = None
        else:
            sources[key] = [{FIELDS[key]: v} for v in b.get("strengths") or () if isinstance(v, (int, float))]
    return ss.signal_bands(sources)


def _record_from_line(line):
    """One replay record from a session line, or None when it is not a whole, sensible record. The nested types
    are checked: an instrument whose name, or a tool whose id, is not a string is dropped, so nothing unhashable
    or of the wrong type can reach the replay and raise there instead of here."""
    try:
        r = json.loads(line)
        if not isinstance(r, dict):
            return None
        t, e = float(r["time"]), float(r["elapsed"])
        if not (math.isfinite(t) and math.isfinite(e)):
            return None
        time.localtime(t)                               # a time the replay line cannot show is not kept
        return {"time": t, "elapsed": e, "bands": bands_from(r.get("bands")),
                "instruments": [m for m in r.get("instruments") or () if isinstance(m, dict) and isinstance(m.get("name"), str)],
                "tools": [x for x in r.get("tools") or () if isinstance(x, dict) and isinstance(x.get("id"), str)],
                "main": r.get("main") if isinstance(r.get("main"), str) else None,
                "stations": gt.clean_stations(r.get("stations"))}
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return None


def load_session(text, max_bytes=RECORD_MOST_BYTES, max_records=MOST_RECORDS):
    """(header, [records], skipped) from a session file's text; each record {"time", "elapsed", "bands",
    "instruments", "tools", "main"}. Both versions are read: a version 1 line has no tools, so it replays as the
    four meters. The import is bounded, every record's nested types are validated so a crafted file cannot crash
    the replay, and `skipped` counts the damaged lines dropped, so the loader can say a session was partly or
    wholly unreadable while still replaying the good part. Raises ValueError when the first line is not this
    format's header."""
    if text and len(text) > max_bytes:
        text = text[:max_bytes]                         # bound a pathologically large import
    lines = (text or "").splitlines()
    try:
        head = json.loads(lines[0]) if lines else None
    except ValueError:
        head = None
    if not isinstance(head, dict) or head.get("format") != FORMAT or head.get("version") not in VERSIONS \
            or head.get("note") != ENTERTAINMENT:
        raise ValueError("this is not a Ghost hunt session")
    records, skipped = [], 0
    for line in lines[1:]:
        if not line.strip():
            continue                                    # a blank line is not a damaged record
        rec = _record_from_line(line)
        if rec is None:
            skipped += 1
            continue
        records.append(rec)
        if len(records) >= max_records:
            break
    records.sort(key=lambda r: r["elapsed"])
    return head, records, skipped


def load_note(records, skipped):
    """The dim note shown under the header after a session loads: that it has nothing to replay, or that some
    damaged lines were skipped while the rest will still play. Blank when every line read cleanly."""
    if not records:
        return "This saved session has nothing to replay"
    if skipped:
        return f"{skipped} damaged line{'' if skipped == 1 else 's'} skipped; the rest will replay"
    return ""


def parse_session(text):
    """(header, [records]) from a session file's text. Kept for callers that do not need the skipped count; see
    load_session() for the validation and bounds."""
    head, records, _skipped = load_session(text)
    return head, records


def frame_index(records, position):
    """Index of the last record at or before the selected time."""
    return max(0, bisect.bisect_right(records, position, key=lambda row: row["elapsed"]) - 1)


def frame_at(records, t):
    return records[frame_index(records, t)] if records else None


def replay_window(records, position):
    if not records:
        return []
    index = frame_index(records, position)
    cutoff = records[index]["elapsed"] - (TRACE - 1) * SAMPLE_SECONDS
    start = bisect.bisect_left(records, cutoff, hi=index + 1, key=lambda row: row["elapsed"])
    return records[max(start, index - TRACE + 1):index + 1]


def replay_length(records):
    return records[-1]["elapsed"] if records else 0.0


def step(records, t, direction):
    """The elapsed time of the next (direction 1) or previous (-1) record from t."""
    times = [r["elapsed"] for r in records]
    if not times:
        return 0.0
    if direction > 0:
        i = bisect.bisect_right(times, t)
        return times[min(i, len(times) - 1)]
    i = bisect.bisect_left(times, t) - 1
    return times[max(0, i)]


def due(last, now, every=RECORD_SECONDS):
    """Whether it is time for the next line of a recording."""
    return last is None or now - last >= every - 1e-6


def recording_limit(started, now, written, next_line=0, most_seconds=RECORD_MOST_SECONDS,
                    most_bytes=RECORD_MOST_BYTES):
    """Why a recording must stop by itself before writing a line of `next_line` bytes, as the words shown on the
    tab, or "" while it may go on: after four hours, or when the file would grow past 20 MB."""
    if now - started >= most_seconds:
        return "Recording stopped by itself after four hours, its longest"
    if written + next_line > most_bytes:
        return "Recording stopped by itself at 20 MB, its largest"
    return ""


def session_name(started):
    return time.strftime("ghost-%Y%m%d-%H%M%S.jsonl", time.localtime(started))


def session_title(name):
    """'28 Nov 2026 14:03:22' for a session's file name, or the name itself."""
    try:
        return time.strftime("%d %b %Y %H:%M:%S", time.strptime(name, "ghost-%Y%m%d-%H%M%S.jsonl"))
    except ValueError:
        return name


def list_sessions(folder, listdir=os.listdir):
    """The saved sessions' file names, newest first."""
    try:
        names = listdir(folder)
    except OSError:
        return []
    return sorted((n for n in names if SESSION_NAME.match(n)), reverse=True)


def open_session(folder, started):
    """A new session file, private to this user: the folders 0700, the file 0600. Returns (path, file)."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    parent = os.path.dirname(folder)
    if os.path.basename(parent) == "ghost":
        os.chmod(parent, 0o700)
    path = os.path.join(folder, session_name(started))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND, 0o600)
    os.chmod(path, 0o600)
    return path, os.fdopen(fd, "a", encoding="utf-8")


def replay_mark(head, record):
    """'REPLAY  28 Nov 2026 14:03:22  +00:42' for the record on screen."""
    if record is None:
        return "REPLAY  (empty session)"
    e = int(record["elapsed"])
    return f"REPLAY  {time.strftime('%d %b %Y %H:%M:%S', time.localtime(record['time']))}  +{e // 60:02d}:{e % 60:02d}"



# ---- when the one-second reading runs
def should_sample(visible, recording=False, playing=False):
    """Whether the Ghost tab's one-second reading should run now. Always while the tab is on screen; while it
    is hidden, only when a recording, or a playback that is running, still needs each reading. Hidden and idle,
    the reading stops, so a hidden tab reads nothing, rebuilds no frames and refreshes no widgets."""
    return bool(visible or recording or playing)


# ---- keyboard: the keys the Ghost page handles itself (StrongFocus + accepting ShortcutOverride for these
# while the tab is current, the way IGA does). Pure, so the mapping is tested without a screen; the Qt side
# only turns a key event into one of these tokens and does what comes back.
LEGEND = "1-5 SWITCH  L LAYOUT  ENTER GROW  0 TOOLS  ? HELP  M TICK"
PAGE_KEYS = ("1", "2", "3", "4", "5", "0", "?", "M", "L", "enter", "space", "[", "]", "esc")
# The key hints while the TOOLS board is open: there the keys are the cards' own (each chip shows its key).
TOOLS_LEGEND = ("1-9 " + " ".join(k for k in gt.TOOL_KEYS.values() if not k.isdigit())
                + " TOOL ON/OFF  0 OR ESC CLOSE")


def page_action(token, replaying=False):
    """What a key does on the Ghost page: (action, arg) or None when the key is not one of ours. `1`/Enter grow
    or shrink the main tile (or, away from the FOCUS layout, step the big panel on); `2`-`5` promote that mini
    to the main tile; `L` changes the panel layout; `0` opens TOOLS; `?` the explainer; M the tick sound. In a
    replay Space plays or pauses and `[`/`]` step; Esc always closes the innermost thing."""
    token = str(token)
    if token == "esc":
        return ("escape", None)
    if token in ("1", "enter"):
        return ("grow", None)
    if token in ("2", "3", "4", "5"):
        return ("promote", int(token) - 2)              # mini slot: 2 is the first mini
    if token == "L":
        return ("layout", 1)                            # step the panel layout on: FOCUS -> EQUAL -> SOLO -> ...
    if token == "0":
        return ("tools", None)
    if token == "?":
        return ("help", None)
    if token == "M":
        return ("tick", None)
    if replaying and token == "space":
        return ("play", None)
    if replaying and token in ("[", "]"):
        return ("step", -1 if token == "[" else 1)
    return None


def grid_toggle(token, count=len(gt.IDS)):
    """While the TOOLS board is open: a card's own key (gt.TOOL_KEYS: 1-9 for the first nine, then a letter
    each, the key its chip shows) toggles that tool, 0 (or Esc) closes. (action, arg) or None."""
    token = str(token)
    if token in ("0", "esc"):
        return ("close", None)
    for index, tool_id in enumerate(gt.IDS[:max(0, int(count))]):
        if gt.TOOL_KEYS[tool_id] == token:
            return ("toggle", index)
    return None


def strip_really(text):
    """A 'Really:' caption with its leading word stripped, for drawing only (the stored text is never changed):
    'Really: how much...' becomes 'how much...'. Anything else is returned as it is."""
    text = str(text)
    return text[len("Really:"):].lstrip() if text.startswith("Really:") else text


# ---- what the tab's words and buttons say
def button_labels(recording, replaying, playing):
    """The changing buttons' words."""
    record = "Stop recording" if recording else "Record"
    if replaying:
        record = "Stop live recording" if recording else "Record live inputs"
    return {"record": record,
            "play": "Pause" if playing else "Play",
            "live": "Back to live" if replaying else "Live"}


def status_text(recording, replay_text, nothing, error="", recorded_seconds=0):
    """The line under the visualiser: what is on screen, whether a session is being recorded, and any problem."""
    parts = ["Viewing saved session · " + replay_text] if replay_text else ["LIVE: only what the app's radios are already hearing"]
    if not replay_text and nothing:
        parts.append("nothing is being received")
    if recording:
        seconds = max(0, int(recorded_seconds))
        parts.append(f"Recording live inputs · {seconds // 60:02d}:{seconds % 60:02d}, on this device only")
    if error:
        parts.append(error)
    return ".  ".join(parts) + "."


def shown_meters(meters):
    """Four meters to draw, whatever a session file held: any missing one says nothing is being received."""
    by_name = {m.get("name"): m for m in meters or () if isinstance(m, dict)}
    out = []
    for name in INSTRUMENTS:
        m = by_name.get(name)
        if not m or not isinstance(m.get("value"), (int, float)) or isinstance(m.get("value"), bool):
            out.append(_quiet(name))
        else:
            out.append({"name": name, "value": max(0.0, min(1.0, float(m["value"]))),
                        "says": str(m.get("says", "")), "really": str(m.get("really", ""))})
    return out


def replay_readings(record):
    """The tool readings to draw for a replayed line: the recorded tools (version 2), or the four original
    meters (version 1, or a line with no usable tools). An empty session shows the four, saying nothing is
    being received."""
    if record is None:
        return [gt.ported(m) for m in shown_meters([])]
    shown = gt.from_record(record.get("tools"), shown_meters(record.get("instruments")))
    for r in shown:
        if r["id"] == "presences" and not r["data"].get("heard"):
            r["data"] = dict(r["data"], heard=heard_strengths(record.get("bands") or ()))
    return shown


def jumped(before, after, threshold=FLARE):
    """{tool id: "UP" | "DOWN"} for the tools whose reading moved by more than `threshold` of its scale since
    the last one, with the DIRECTION of the real change, so a tile can thicken its border and name which way it
    jumped. The SPIRIT BOX is left out: its number is noise and jumps every time."""
    old = {r["id"]: r["value"] for r in before or ()}
    out = {}
    for r in after or ():
        if r["id"] in old and r["id"] != "spiritbox":
            direction = gt.jump_dir(old[r["id"]], r["value"], threshold)
            if direction:
                out[r["id"]] = direction
    return out


def keep_jumps(lit, new, now, hold=FLARE_HOLD):
    """The tool JUMPED flares still bright at `now`: {("tool", id): (until, "UP" | "DOWN")}, with the new ones
    added or refreshed. Kept apart from `keep_flares`, which carries only an `until` for the radar's blips."""
    out = {k: v for k, v in (lit or {}).items() if v[0] > now}
    for tool_id, direction in (new or {}).items():
        out[("tool", tool_id)] = (now + hold, direction)
    return out


ANIMATE_MS = 200                # five pictures a second, and only for the radar's sweep or the first screen's beat
TRACE = gd.SLOTS                # readings of each tool kept for its trace: a minute


def build(win):
    """The Ghost hunt page. Qt is imported here; what to show is decided by the plain functions above and in
    ghost_tools and ghost_draw. It only reads what the app's pages already hold (screensaver.read_heard and
    ghost_tools.read_sources) and never starts or switches anything.

    Everything is redrawn on the one-second reading and not otherwise, with two small exceptions on a slower
    five-a-second timer that runs only while they are on screen: the radar's sweep (which repaints only the
    radar's own well, and only while there are blips), and the three seconds of the first screen's beat."""
    from PyQt6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygon
    from PyQt6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                                 QPushButton, QSizePolicy, QToolTip, QVBoxLayout, QWidget)
    from . import local_tx, pixel, style

    folder = sessions_folder()
    wifi_tx = local_tx.WifiTransmissions()
    st = {"history": [], "meters": instruments([]), "shown": [gt.ported(m) for m in instruments([])],
          "lit": {}, "radar_lit": {}, "radar_prev": None,
          "error": "", "note": "", "memory": gt.new_memory(), "trace": {}, "peak": {}, "pairs": [], "trace_times": {}, "pair_times": [],
          "beat": 0, "radar": None, "scan": None, "vignette": None, "face_cache": {}, "step": 0,
          "intro_t": time.monotonic(),
          "hover": None, "sources": {}, "ink": None, "ink_at": (0, 0), "ink_tile": None, "compact": {},
          "sweep": None, "sweep_snap": None, "sweep_prompt": False, "sweep_declined": None,
          "stations": {}, "station_pass": 0, "station_fft": 0, "station_pending": {},
          "state": gt.load_state(user_folder()), "view_main": None,
          "ui": {"drawer": False, "explainer": False, "expanded": False, "sessions": False},
          "rec": None, "rec_started": None, "rec_last": None, "rec_bytes": 0,
          "records": None, "head": None, "pos": 0.0, "playing": False, "record": None}
    st["ui"]["explainer"] = not st["state"]["explained"]        # shown once, then only from [?]

    def mode():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def theme():
        """The colours for the theme the app is in now: dark, light, or either in high contrast."""
        return gd.colours(pixel.palette(mode()), bool(getattr(pixel, "HIGH_CONTRAST", False)))

    def replaying():
        return st["records"] is not None

    def view():
        """Which tiles are on screen: the saved tools when live, the recorded ones in a replay."""
        if replaying():
            return gt.shown_state(dict(st["state"], main=st["view_main"] or st["state"]["main"]), st["shown"])
        return st["state"]

    def flared(r):
        return ("tool", r["id"]) in st["lit"]

    def jump_of(r):
        """The direction a tile jumped ("UP" / "DOWN") while its flare is still bright, else None."""
        v = st["lit"].get(("tool", r["id"]))
        return v[1] if v else None

    def tile_badge(r):
        """(text, is_jump) for a tile's badge slot: a direction-aware JUMPED chip while it is flaring, else the
        instrument's calm state badge (or (None, False) when there is nothing to flag)."""
        direction = jump_of(r)
        if direction:
            return "JUMPED " + direction, True
        return gt.badge(r, replaying()), False

    def peak_of(r):
        return max(r["value"], st["peak"].get(r["id"], (0.0, 0.0))[0])

    # ---- small drawing helpers: Spleen only, 16 for captions, 24 for heads, 32 and 64 for readouts
    def words(p, x, y, text, px, colour, align="left", width=0):
        p.setFont(style.pixel_font(px))
        p.setPen(QColor(colour))
        w = p.fontMetrics().horizontalAdvance(text)
        if align == "right":
            x = x + width - w
        elif align == "centre":
            x = x + (width - w) // 2
        if st["ink"] is not None:                           # a test or a driver script is asking what was written
            t, (ox, oy) = p.worldTransform(), st["ink_at"]
            st["ink"].append({"text": text, "x": int(x + t.dx() + ox), "y": int(y + t.dy() + oy), "w": int(w),
                              "px": int(px), "room": int(width), "tile": st["ink_tile"]})
        p.drawText(QPoint(int(x), int(y + px - max(2, px // 8))), text)

    def wrapped(p, text, px, width, first=None):
        """`text` word-wrapped (gd.flow: never cut, never ellipsised) into rows that really are no wider than
        `width` pixels in this pixel font, the first row no wider than `first` (it may sit beside a chip).
        Spleen is a fixed width, so the first try fits; a font chosen in Settings may not be, so the rows are
        measured and narrowed until every one of them fits."""
        first = width if first is None else first
        chars, first_chars = fits(p, px, width), fits(p, px, first)
        metrics = p.fontMetrics()
        while True:
            rows = gd.flow(text, first_chars, chars)
            wide = [i for i, row_text in enumerate(rows)
                    if metrics.horizontalAdvance(row_text) > (first if i == 0 else width)]
            if not wide or (chars <= 4 and first_chars <= 4):
                return rows
            if wide != [0]:
                chars = max(4, chars - 1)
            if 0 in wide or first_chars > chars:
                first_chars = max(4, min(first_chars - 1, chars))

    def cut_rows(p, rows, lines, px, width):
        """The first `lines` of `rows`, the last ended '...' inside `width`, for words that have to be cut."""
        if lines <= 0:
            return []
        kept = list(rows[:lines])
        last = kept[-1].rstrip(". ")
        metrics = p.fontMetrics() if p.font().pixelSize() == px else None
        if metrics is None:
            p.setFont(style.pixel_font(px))
            metrics = p.fontMetrics()
        while len(last) > 1 and metrics.horizontalAdvance(last + "...") > width:
            last = last[:-1].rstrip()
        kept[-1] = last + "..."
        return kept

    def note_rows(p, text, width, lines=None):
        """An instrument's note as rows of 16px words no wider than `width`: (rows, whether it was cut). All of
        it when `lines` is None; otherwise at most `lines` rows, the last ended '...' when the note is longer
        (the whole note is then in the tile's tooltip and accessible description)."""
        if not text:
            return [], False
        rows = wrapped(p, text, 16, width)
        if lines is None or len(rows) <= lines:
            return rows, False
        return cut_rows(p, rows, lines, 16, width), True

    def fitted(p, text, px, width):
        """`text`, or its start ended '...' when it is wider than `width` in this pixel font."""
        p.setFont(style.pixel_font(px))
        metrics = p.fontMetrics()
        if metrics.horizontalAdvance(text) <= width:
            return text
        while len(text) > 1 and metrics.horizontalAdvance(text + "...") > width:
            text = text[:-1]
        return text.rstrip() + "..."

    def fits(p, px, width):
        """How many characters of a pixel font fit across `width`."""
        p.setFont(style.pixel_font(px))
        return max(4, int(width) // max(1, p.fontMetrics().averageCharWidth()))

    def paragraph(p, x, y, w, text, px, colour, lines, align="left"):
        """Wrapped words; returns the y just under them."""
        pitch = px + 2
        chars = fits(p, px, w)
        rows = gd.wrap(text, chars, lines)
        metrics = p.fontMetrics()                           # a font that is not fixed width: narrow until it fits
        while chars > 8 and any(metrics.horizontalAdvance(r_) > w for r_ in rows):
            chars -= 2
            rows = gd.wrap(text, chars, lines)
        for i, row_text in enumerate(rows):
            words(p, x, y + i * pitch, row_text, px, colour, align, w)
        return y + pitch * len(rows)

    def stroke(p, colour, width=1):
        pen = QPen(QColor(colour))
        pen.setWidth(int(width))
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

    def line(p, x1, y1, x2, y2, colour, width=1):
        stroke(p, colour, width)
        p.drawLine(int(x1), int(y1), int(x2), int(y2))

    def ring(p, cx, cy, r, colour, width=1):
        stroke(p, colour, width)
        p.drawEllipse(QPoint(int(cx), int(cy)), int(r), int(r))

    def box(p, x, y, w, h, colour, width=2):
        """A hollow box, for a state that must read without colour."""
        x, y, w, h = int(x), int(y), int(w), int(h)
        for bx, by, bw, bh in ((x, y, w, width), (x, y + h - width, w, width), (x, y, width, h),
                               (x + w - width, y, width, h)):
            p.fillRect(bx, by, bw, bh, QColor(colour))

    def hatched(p, x, y, w, h, colour):
        for x1, y1, x2, y2 in gd.hatch(int(x), int(y), int(w), int(h), gd.HATCH_STEP if h > 60 else 8):
            line(p, x1, y1, x2, y2, colour)

    def scan(p, x, y, w, h, c):
        """Scanlines over a well, from one small picture made once. Left out in high contrast."""
        if c["solid"]:
            return
        if st["scan"] is None:
            tile = QPixmap(8, gd.SCAN_STEP)
            tile.fill(QColor(0, 0, 0, 0))
            tp = QPainter(tile)
            tp.fillRect(0, gd.SCAN_STEP - 1, 8, 1, QColor(0, 0, 0, 70))
            tp.end()
            st["scan"] = tile
        p.drawTiledPixmap(QRect(int(x), int(y), int(w), int(h)), st["scan"])

    def well(p, x, y, w, h, c):
        """The dark glass an instrument sits in, with a thin bezel; the same dark in every theme."""
        p.fillRect(int(x), int(y), int(w), int(h), QColor(c["well"]))
        box(p, x, y, w, h, c["grid"], 2)

    def blink():
        return st["beat"] % 2 == 0

    def listening_label(p, x, y, w, h, c):
        """The LISTENING idle micro-state (ITEM 6): a word and a blinking beat cursor over a face that is on but
        has nothing to show yet. Honest: it means on and waiting, never activity. Steady (no blink) in high
        contrast."""
        p.setFont(style.pixel_font(24))
        tw = p.fontMetrics().horizontalAdvance(gt.LISTENING)
        lx = int(x + (w - tw - 16) // 2)
        ly = int(y + h // 2 - 14)
        words(p, lx, ly, gt.LISTENING, 24, c["faint"])
        if c["solid"] or blink():
            p.fillRect(lx + tw + 4, ly + 3, 10, 20, QColor(c["faint"]))
        words(p, x, ly + 32, gt.LISTENING_NOTE, 16, c["dim"], "centre", w)

    def atmosphere_tile(p, x, y, w, h, c, screws=False):
        """The subtle tile atmosphere (ITEM 6), left out in high contrast: a one-pixel bevel just inside the
        bezel (dark top and left, light bottom and right) and, on the main tile, four little corner screws."""
        dark, light = gd.bevel_edges(x, y, w, h)
        for bx, by, bw, bh in dark:
            p.fillRect(int(bx), int(by), int(bw), int(bh), QColor(0, 0, 0, 70))
        for bx, by, bw, bh in light:
            p.fillRect(int(bx), int(by), int(bw), int(bh), QColor(255, 255, 255, 40))
        if screws:
            for cx, cy, rad in gd.screws(x, y, w, h):
                p.setBrush(QColor(c["line"]))
                stroke(p, c["dim"], 1)
                p.drawEllipse(QPoint(int(cx), int(cy)), int(rad), int(rad))
                line(p, cx - rad + 1, cy, cx + rad - 1, cy, c["panel"], 1)      # the slot
            p.setBrush(Qt.BrushStyle.NoBrush)

    def draw_vignette(p, w, h, c):
        """A stepped corner vignette darkening the board's four corners, pre-rendered once into a picture (not
        per frame) and laid over the board. Left out in high contrast."""
        if c["solid"] or w <= 0 or h <= 0:
            return
        cache = st["vignette"]
        if cache is None or cache[0] != w or cache[1] != h:
            pix = QPixmap(int(w), int(h))
            pix.fill(QColor(0, 0, 0, 0))
            vp = QPainter(pix)
            for bx, by, bw, bh, a in gd.vignette_steps(w, h):
                vp.fillRect(bx, by, bw, bh, QColor(0, 0, 0, a))
            vp.end()
            st["vignette"] = cache = (w, h, pix)
        p.drawPixmap(0, 0, cache[2])

    # ---- the instrument faces. Each draws inside the box it is given; `small` is the version on a small tile.
    def draw_flux(p, r, x, y, w, h, c, small):
        """Flux lamps: five lamps from the feature colour's partner up to the feature colour. The newest lamp
        snaps to white when the reading jumps; lamps it has just fallen back from linger dimly."""
        note = 20 if small else 0                           # the small face writes its lamp count under the lamps
        tall = int(min(h - note - 4, 150 if not small else 200))
        top = int(y + (h - note - tall) / 2)
        for i, ((bx, by, bw, bh), state) in enumerate(zip(gd.lamp_boxes(int(x), top, int(w), tall, gd.FLUX,
                                                                        3 if small else 14),
                                                          gd.flux_lamps(r["value"], peak_of(r), flared(r)))):
            own = gd.flux_colour(i, c["accent"], c["accent2"])
            if state == "white":
                p.fillRect(bx, by, bw, bh, QColor(c["ink"]))
            elif state == "on":
                p.fillRect(bx, by, bw, bh, QColor(own))
            elif state == "trail" and not c["solid"]:
                p.fillRect(bx, by, bw, bh, QColor(ss.mix(c["well"], own, 0.38)))
            else:                                           # unlit: hollow, so lit and unlit differ by more than colour
                p.fillRect(bx, by, bw, bh, QColor(c["unlit"]))
                box(p, bx, by, bw, bh, own if state == "trail" else c["grid"], 2 if state == "trail" else 1)
        text = gd.flux_text(r["value"])                      # the lamps as words, so they read without colour
        if small:
            words(p, x, y + h - 17, text, 16, c["ink"], "centre", w)
        # on a main tile the lamp count, the peak and the dB each lamp stands for are the tile's note (face_note)

    def draw_needle(p, r, x, y, w, h, c, small):
        """An arc needle with a peak mark that holds, then falls. The needle trembles by at most a degree, and
        only as much as the last few real readings were spread."""
        full = (r["data"] or {}).get("full") if isinstance(r["data"], dict) else None
        ends = ("QUIET 0 dB", f"LOUD +{full:g} dB" if full else "LOUD")
        p.setFont(style.pixel_font(16))
        labelled = not small and sum(p.fontMetrics().horizontalAdvance(t) for t in ends) + 16 <= w
        note = 20 if labelled else 0                        # a row under the arc for the words at its two ends
        radius = int(min(w / 2 - 4, (h - note - 6) / 1.5))
        if radius < 12:
            return
        cx, cy = int(x + w / 2), int(y + radius + 3)
        length = max(4, radius // 6)
        for x1, y1, x2, y2, k in gd.arc_ticks(cx, cy, radius, gd.LAMPS if small else 2 * gd.LAMPS, length):
            line(p, x1, y1, x2, y2, gd.heat(k, c["ramp"]) if k <= r["value"] + 1e-9 else c["grid"], 2 if small else 4)
        ghosts = gd.afterimage(st["trace"].get(r["id"]))     # the previous up-to-3 REAL readings, ghosted behind
        for i, past in enumerate(ghosts):                    # faintest for the oldest; no invented motion
            gt_ = gd.on_arc(cx, cy, radius - length - 6, past)
            line(p, cx, cy, gt_[0], gt_[1], ss.mix(c["well"], c["faint"], 0.55 - 0.15 * i), 1 if small else 2)
        peak = peak_of(r)
        if peak > r["value"] + 0.01:
            a, b = gd.on_arc(cx, cy, radius + 3, peak), gd.on_arc(cx, cy, radius - length - 5, peak)
            line(p, a[0], a[1], b[0], b[1], c["ink"], 2)
        tip = gd.on_arc(cx, cy, radius - length - 6, r["value"], gd.jitter(st["trace"].get(r["id"]), st["beat"]))
        line(p, cx, cy, tip[0], tip[1], c["ink"], 2 if small else 3)
        hub = 3 if small else 5
        p.fillRect(cx - hub, cy - hub, 2 * hub, 2 * hub, QColor(c["ink"]))
        if labelled:                                         # the ends of the arc, labelled honestly, each under
            lo = gd.on_arc(cx, cy, radius + 4, 0.0)          # its own end and always inside the face
            ly = int(min(y + h - 18, max(lo[1], cy + hub) + 6))
            words(p, x + 2, ly, ends[0], 16, c["faint"])
            words(p, x, ly, ends[1], 16, c["faint"], "right", w - 2)

    def blip_mark(p, shape, bx, by, size, colour):
        """One blip in its source's shape: a square, a diamond, a triangle or a plus."""
        s = max(2, size)
        if shape == "square":
            p.fillRect(bx - s // 2, by - s // 2, s, s, QColor(colour))
            return
        if shape == "plus":
            p.fillRect(bx - s // 2, by - s // 6, s, max(2, s // 3), QColor(colour))
            p.fillRect(bx - s // 6, by - s // 2, max(2, s // 3), s, QColor(colour))
            return
        if shape == "diamond":
            pts = [(bx, by - s // 2), (bx + s // 2, by), (bx, by + s // 2), (bx - s // 2, by)]
        else:                                                # triangle (mesh)
            pts = [(bx, by - s // 2), (bx + s // 2, by + s // 2), (bx - s // 2, by + s // 2)]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(colour))
        p.drawPolygon(QPolygon([QPoint(int(px), int(py)) for px, py in pts]))

    def radar_geom(x, y, w, h, small):
        radius = int(min(w, h) / 2 - 3)
        cx, cy = int(x + w / 2), int(y + h / 2)
        return radius, cx, cy

    def radar_static(p, x, y, w, h, c, small):
        """The radar's fixed artwork: its rings, its cross axes and (on a main tile) the source legend and the
        note. Drawn once into a cached picture; the sweep and the blips are the moving marks, drawn live over
        it, so a legend blip may sit under a live blip where the two meet."""
        radius, cx, cy = radar_geom(x, y, w, h, small)
        if radius < 12:
            return
        for k in (1.0, 0.66, 0.33):
            ring(p, cx, cy, radius * k, c["grid"])
        line(p, cx - radius, cy, cx + radius, cy, c["grid"])
        line(p, cx, cy - radius, cx, cy + radius, c["grid"])
        # The source legend, inside the radar well: at the top-left of a big face, and beside the rings (never
        # over them) on a short wide one. A face with room for neither goes without; the caption names the sources.
        legend_w, legend_h = 18 + 9 * 8 + 6, len(gd.SECTORS) * 18
        beside = x + 6 + legend_w <= cx - radius - 4
        if not small and h >= legend_h + 4 and (beside or radius >= 120):
            lx, ly = int(x + 6), int(y + 6 if not beside else y + max(2, (h - legend_h) // 2))
            for i, key in enumerate(gd.SECTORS):
                ey = ly + i * 18
                blip_mark(p, gd.blip_shape(key), lx + 6, ey + 7, 10, c["faint"])
                words(p, lx + 18, ey, {"wifi": "WI-FI", "bt": "BLUETOOTH", "mesh": "MESH", "gps": "GPS"}[key],
                      16, c["faint"], "left", 120)

    def draw_radar(p, r, x, y, w, h, c, small):
        """Sweep: rings, a sweep line with a short fading wedge behind it, and a blip for each thing heard. The
        sweep rests when there are no blips, and when a replay is paused. The fixed rings, axes and legend come
        from a cached picture (face_static); only the fading wedge, the sweep line and the blips are drawn live."""
        radius, cx, cy = radar_geom(x, y, w, h, small)
        if radius < 12:
            return
        found = gd.blips(r["data"].get("heard"), cx, cy, radius - 2)
        sweep = gd.step_angle(gd.sweep_angle(time.monotonic())) if found and (not replaying() or st["playing"]) else None
        if sweep is not None:
            p.setPen(Qt.PenStyle.NoPen)
            for start, span, k in gd.sweep_trail(sweep):
                p.setBrush(QColor(ss.mix(c["well"], c["accent"], 0.5 * k)))
                p.drawPie(QRect(cx - radius, cy - radius, 2 * radius, 2 * radius), *gd.pie(start, span))
        p.drawPixmap(int(x), int(y), face_static("radar", w, h, small, c, (x, y)))
        if sweep is not None:
            ex, ey = gd.sweep_end(cx, cy, radius, sweep)
            line(p, cx, cy, ex, ey, c["accent"], 2)
        seen = {}
        for bx, by, k, angle, key in found:
            j, seen[key] = seen.get(key, 0), seen.get(key, 0) + 1
            size = (4 if small else 8) + int((3 if small else 6) * k)
            ink = ss.mix(c["well"], gd.heat(0.4 + 0.6 * k, c["ramp"]), 1.0 if c["solid"] else gd.glow(angle, sweep))
            blip_mark(p, gd.blip_shape(key), bx, by, size, ink)   # a distinct shape per source
            if (key, j) in st["radar_lit"]:                 # this rank's strength just changed: outline it
                out = size + (4 if small else 6)
                box(p, bx - out // 2, by - out // 2, out, out, c["ink"], 2)
        return sweep is not None

    def draw_counters(p, r, x, y, w, h, c, small):
        """Paired counters, in and out, over a tick timeline of the last minute."""
        came, went = r["data"].get("came"), r["data"].get("went")
        if small:
            half = int(w / 2) - 2
            for i, n in enumerate((came, went)):
                tall = 0 if not n else max(3, int((h - 20) * min(1.0, n / ARRIVAL_FULL)))
                bx = int(x + i * (half + 4))
                p.fillRect(bx, int(y + h - 18 - tall), half, tall, QColor(c["accent2"] if i == 0 else c["faint"]))
                p.fillRect(bx, int(y + h - 18), half, 2, QColor(c["grid"]))
                words(p, bx, y + h - 16, ("IN", "OUT")[i], 16, c["faint"], "centre", half)
            return
        strip = 54 if h >= 140 else 0                        # the tick timeline, on any face that is not compact
        half = int(w / 2)
        px = 64 if h - strip - 24 >= 100 else 32

        def split_flap(text, fx, card_h):                    # the came / went figure as split-flap cards
            lit = text not in ("--", "0")
            for cardx, cardy, cw, ch, ch_char in gd.flap_cards(text, fx, y + 26, half, card_h):
                p.fillRect(cardx, cardy, cw, ch, QColor(ss.mix(c["well"], c["ink"], 0.12)))
                box(p, cardx, cardy, cw, ch, c["grid"], 1)
                line(p, cardx, cardy + ch // 2, cardx + cw, cardy + ch // 2, c["well"], 2)  # the flap hinge line
                words(p, cardx, cardy + (ch - px) // 2, ch_char, px, c["ink"] if lit else c["faint"], "centre", cw)

        card_h = min(h - strip - 30, px + 12)
        titles = ("IN: NEWLY HEARD", "OUT: NO LONGER HEARD")
        p.setFont(style.pixel_font(16))
        if max(p.fontMetrics().horizontalAdvance(t) for t in titles) > half - 8:
            titles = ("IN", "OUT")                           # the small face's words; the caption says the rest
        for i, (title, n) in enumerate(zip(titles, (came, went))):
            bx = int(x + i * half)
            words(p, bx, y + 6, title, 16, c["faint"], "centre", half)
            split_flap("--" if n is None else str(n), bx, card_h)
        line(p, x + half, y + 6, x + half, y + h - strip - 26, c["grid"])
        if strip:
            ty = int(y + h - strip - 20)
            line(p, x, ty + strip // 2, x + w, ty + strip // 2, c["grid"])
            for bx, by, bw, bh, way in gd.timeline(st["pairs"], int(x), ty, int(w), strip, ARRIVAL_FULL, times=st["pair_times"]):
                p.fillRect(bx, by, bw, bh, QColor(c["accent2"] if way == "in" else c["faint"]))

    def draw_clock(p, r, x, y, w, h, c, small):
        """A ring of twelve segments that light one by one while nothing changes, and empty when something does.
        Full within the remembered history now (see gd.STILL_FULL_SECONDS). When the elapsed time is capped by
        the history (unsure) the frontier segment is outlined and the time is shown as 'at least' (>=)."""
        radius = int(min(w, h) / 2 - (4 if small else 14))
        if radius < 10:
            return
        cx, cy = int(x + w / 2), int(y + h / 2)
        thick = 4 if small else 10
        rect = QRect(cx - radius, cy - radius, 2 * radius, 2 * radius)
        newest = gd.still_newest(r["value"])                 # the frontier segment, outlined when not yet sure
        for i, (start16, span16, lit) in enumerate(gd.ring_segments(r["value"])):
            stroke(p, gd.heat(r["value"], c["ramp"]) if lit else c["grid"], thick)
            p.drawArc(rect, int(start16), int(span16))
            if lit and i == newest and r["unsure"]:          # history-capped: ring the newest segment in ink
                stroke(p, c["ink"], max(2, thick // 3))
                p.drawArc(rect, int(start16), int(span16))
        if not small and radius >= 50:
            seconds = r["data"].get("seconds")
            geq = "≥ " if r["unsure"] else ""           # Spleen 16x32 carries U+2265; the readout is 32px
            inner = 2 * (radius - thick) - 8                 # the words stay inside the ring
            label = gt.FACE_NOTES["clock"] + ("  (AT LEAST)" if r["unsure"] else "")
            p.setFont(style.pixel_font(16))
            if p.fontMetrics().horizontalAdvance(label) > inner:
                label = gt.FACE_NOTES["clock"]               # the >= sign and the AT LEAST badge still say it
            if p.fontMetrics().horizontalAdvance(label) <= inner:
                words(p, cx - inner // 2, cy - 30, label, 16, c["faint"], "centre", inner)
            figure = "--" if seconds is None else geq + gd.clock_text(seconds)
            p.setFont(style.pixel_font(32))
            if p.fontMetrics().horizontalAdvance(figure) <= inner:   # else the tile's own readout carries it
                words(p, cx - inner // 2, cy - 10, figure, 32, c["ink"], "centre", inner)

    def draw_visitors(p, r, x, y, w, h, c, small):
        """A first-heard log: one line for each device first heard in the last minute. No device is named."""
        ages = r["data"].get("ages") or []
        if small:
            for i, (_text, fresh) in enumerate(gd.log_rows(ages, max(1, int(h // 12)))):
                if ages:
                    p.fillRect(int(x), int(y + i * 12), max(4, int(w * (0.25 + 0.75 * fresh))), 8,
                               QColor(gd.heat(0.3 + 0.7 * fresh, c["ramp"])))
            if not ages:
                p.fillRect(int(x), int(y + h / 2), int(w), 2, QColor(c["grid"]))
            return
        window = (r["data"] or {}).get("window") if isinstance(r["data"], dict) else None
        window = float(window) if isinstance(window, (int, float)) and window else float(gt.VISITOR_WINDOW)
        words(p, x + 6, y + 6, gt.FACE_NOTES["visitors"] + (" _" if blink() else ""), 16, c["faint"])
        room = int(h - 30 - 24)                              # between the heading and the axis words
        axis_h = min(80, max(40, (h - 40) // 3))             # the age axis fills the lower band of the face
        log_rows = (room - axis_h) // 20
        if log_rows < 2 and len(ages) > max(0, log_rows):    # a log too short to list them would say only
            log_rows, axis_h = 0, max(8, room)               # 'AND 5 MORE': the age axis has the room instead
        axis_y = int(y + h - 24 - axis_h)
        bar = max(0, min(160, int(w) - 16 - 22 * 8 - 12))    # the freshness bar never reaches back over the words
        for i, (text, fresh) in enumerate(gd.log_rows(ages, log_rows) if log_rows > 0 else ()):
            ry = y + 30 + i * 20
            words(p, x + 6, ry, ("+ " if ages else "") + text, 16, c["ink"] if fresh > 0.5 else c["faint"])
            if fresh > 0 and bar:
                p.fillRect(int(x + w - 8 - bar * fresh), int(ry + 4), int(bar * fresh), 8,
                           QColor(gd.heat(0.3 + 0.7 * fresh, c["ramp"])))
        base = axis_y + axis_h                               # plot each newcomer by how recently first heard
        line(p, x + 6, base, x + w - 6, base, c["grid"])
        for px_, top, fresh in gd.age_axis(ages, int(x + 6), axis_y, int(w - 12), axis_h, window):
            p.fillRect(px_ - 3, base - max(2, int((base - top))), 6, max(2, int(base - top)),
                       QColor(gd.heat(0.3 + 0.7 * fresh, c["ramp"])))
        words(p, x + 6, base + 4, f"{window:g} S AGO", 16, c["faint"], "left", 120)
        words(p, x, base + 4, "NOW", 16, c["faint"], "right", w - 6)

    def wobble_static(p, x, y, w, h, c, small):
        """The DISTURBANCE face's fixed artwork: the three gridlines and (on a main tile) the dB each one
        stands for over the calm level. Drawn once into a cached picture; the trace and its fill are the moving
        marks, drawn live over it, as is the calm baseline line and the note at the foot."""
        th = int(h - 4)
        full = gt.DISTURBANCE_FULL_DB
        for k in (0.0, 0.5, 1.0):
            gy = int(y + 2 + (th - 1) * (1 - k))
            line(p, x, gy, x + w, gy, c["grid"])
            if not small and (k != 0.5 or th >= 80):         # the dB each gridline stands for, over the calm level:
                # above its line, or just under it where 'above' would be outside the face (the top line)
                words(p, x + 2, gy - 16 if gy - 16 >= y else gy + 2, f"{k * full:g} dB", 16, c["faint"], "left", 80)

    def draw_wobble(p, r, x, y, w, h, c, small):
        """A trace of the last minute, filled down to the baseline (the learned calm level), with the dB scale
        labelled. Flat and empty while the room is calm; hatched (by draw_face) only while Sense is calibrating.
        The gridlines and their dB labels come from a cached picture (face_static)."""
        th = int(h - 4)
        baseline = int(y + 2 + (th - 1))                     # the calm level: value 0 along the bottom
        p.drawPixmap(int(x), int(y), face_static("wobble", w, h, small, c, (x, y)))
        points = gd.trace_points(st["trace"].get(r["id"]), int(x + 2), int(y + 2), int(w - 4), th,
                                 times=st["trace_times"].get(r["id"]))
        poly = gd.fill_to_baseline(points, baseline)
        if poly:                                             # fill the wobble down to the calm baseline
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ss.mix(c["well"], c["accent2"], 0.3)))
            p.drawPolygon(QPolygon([QPoint(int(px), int(py)) for px, py in poly]))
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            line(p, x1, y1, x2, y2, c["accent2"], 2)
        if points:
            px_, py_ = points[-1]
            p.fillRect(px_ - 3, py_ - 3, 6, 6, QColor(c["ink"]))
        if not small:
            line(p, x, baseline, x + w, baseline, c["faint"], 1)

    def draw_spiritbox(p, r, x, y, w, h, c, small):
        """The SPIRIT BOX face: the caught frequency large, a VU bar driven by the level, and a short list of
        the frequencies most recently caught. It sweeps a real software radio you started and plays a real
        station it lands on; it catches a station, never a voice, and nobody is speaking to you."""
        data = r["data"] if isinstance(r["data"], dict) else {}
        vu = data.get("vu")
        vu = r["value"] if not isinstance(vu, (int, float)) or isinstance(vu, bool) else vu
        recent = [m for m in (data.get("recent") or []) if isinstance(m, (int, float)) and not isinstance(m, bool)]
        if small:                                            # the tiny TOOLS-card face: a level bar and the readout
            for bx, by, bw, bh, k, lit in gd.vu_bar(vu, x, y + h - 10, w, 6, max(6, int(w // 10))):
                p.fillRect(bx, by, bw, bh, QColor(gd.heat(k, c["ramp"]) if lit else c["unlit"]))
            text = r["readout"]                              # the frequency; without its unit if the face is narrow
            p.setFont(style.pixel_font(16))
            if p.fontMetrics().horizontalAdvance(text) > w:
                text = text.replace(" MHz", "")
            words(p, x, y, fitted(p, text, 16, w), 16, c["ink"], "centre", w)
            return
        tight = h < 130                                      # a compact tile: the same parts, closer together
        big = 64 if (not tight and w >= 22 * 32 and "MHz" in r["readout"]) else 32
        top = int(y + (2 if tight else 8))
        words(p, x, top, r["readout"], big, c["ink"], "centre", w)
        bar_h = 12 if tight else 22
        bar_y = top + big + 4
        for bx, by, bw, bh, k, lit in gd.vu_bar(vu, x + 6, bar_y, w - 12, bar_h, 24):
            p.fillRect(bx, by, bw, bh, QColor(gd.heat(k, c["ramp"]) if lit else c["unlit"]))
        how = data.get("sweep") if isinstance(data.get("sweep"), str) else ""
        level_y = bar_y + bar_h + (2 if tight else 6)
        if level_y + 16 <= y + h:
            words(p, x + 6, level_y, fitted(p, f"LEVEL {int(round(max(0.0, min(1.0, vu)) * 100)):3d}%"
                                            + (f"   {how}" if how else ""), 16, w - 12), 16, c["faint"])
        cy = level_y + 26
        tops = gd.text_rows(cy + 22, y + h, 24)              # 24px rows with clear space between them
        if tops:
            words(p, x + 6, cy, "RECENTLY CAUGHT" + (" _" if blink() else ""), 16, c["faint"])
            for row_y, m in zip(tops, reversed(recent)):
                words(p, x + 6, row_y, f"{m:.3f} MHz", 24, c["accent2"])

    def draw_stations(p, r, x, y, w, h, c, small):
        rows = r["data"].get("stations", ())
        if small:                                            # a TOOLS card's face: the count alone, large
            words(p, x, y + max(0, (h - 44) // 2), str(len(rows)), 24, c["ink"], "centre", w)
            words(p, x, y + max(0, (h - 44) // 2) + 26, "FM", 16, c["faint"], "centre", w)
            return
        words(p, x, y, r["readout"], 16 if small else 24, c["ink"], "centre", w)
        if not small:
            for i, (mhz, rise, passes) in enumerate(rows[:max(0, int((h - 28) // 21))]):
                words(p, x + 6, y + 28 + i * 21, f"{mhz:.1f} MHz  +{rise:.1f} dB  {passes} passes",
                      16, c["accent2"], "left", w - 12)

    def strength_legend(p, c, lx, ly, lw):
        """A small heat-ramp swatch: a weak satellite is cold, a strong one hot, with the WEAK threshold."""
        cells = 10
        for i in range(cells):
            cw_ = max(2, lw // cells)
            p.fillRect(lx + i * cw_, ly, cw_, 8, QColor(gd.heat((i + 0.5) / cells, c["ramp"])))
        tick = lx + int(lw * gt.WEAK_DBHZ / 50.0)        # where "weak" ends on the 0..50 dB-Hz ramp
        line(p, tick, ly - 2, tick, ly + 10, c["ink"], 1)
        words(p, lx, ly + 10, f"WEAK <{gt.WEAK_DBHZ:g}", 16, c["faint"], "left", lw)
        words(p, lx, ly + 10, "STRONG", 16, c["faint"], "right", lw)

    def draw_sky(p, r, x, y, w, h, c, small):
        """A sky dome: straight up in the middle, the horizon on the rim. Each satellite is coloured by its
        strength on the heat ramp, so a weak one is drawn cold; a weak one is also boxed. A replayed session
        keeps no sky positions, so it falls back to plain per-satellite strength bars."""
        sats = r["data"].get("sats") if isinstance(r["data"], dict) else None
        legend_w, legend_h = 136, 28                    # the WEAK .. STRONG swatch and its two words
        # The legend has its own place: beside the dome on a short wide face, else in a band under it. It is
        # never laid over the dome, its rings or the note (the note is the tile's, under the well).
        beside = not small and w >= 2 * (legend_w + 12) + 60
        under = not small and not beside and w >= legend_w + 12 and h >= 140
        band = legend_h + 6 if under else 0
        if sats and not gd.sky_positions_known(sats):   # a replay (no positions): strength bars, not a dome
            bx0 = int(x + 6 + (legend_w + 12 if beside else 0))
            bars = gd.strength_bars(sats, bx0, int(y + 6), int(x + w - 6 - bx0), int(h - band - 12))
            for bx, by, bw, bh, k in bars:
                p.fillRect(bx, by, bw, bh, QColor(gd.heat(0.15 + 0.85 * k, c["ramp"])))
                if k * 50.0 < gt.WEAK_DBHZ and not small:
                    box(p, bx, by, bw, bh, c["ink"], 1)
            if beside:
                strength_legend(p, c, int(x + 6), int(y + (h - legend_h) // 2), legend_w)
            elif under:
                strength_legend(p, c, int(x + 6), int(y + h - legend_h), legend_w)
            return
        radius = int(min(w, h - band) / 2 - (3 if small else 12 if h - band >= 140 else 4))
        if radius < 12:
            return
        cx, cy = int(x + w / 2), int(y + (h - band) / 2)
        for k in (1.0, 0.66, 0.33):
            ring(p, cx, cy, radius * k, c["grid"])
        if not small and h - band >= 140:                # the compass letters, where there is room round the dome
            for text, dx, dy in (("N", -4, -radius - 14), ("S", -4, radius - 2), ("E", radius + 2, -8),
                                 ("W", -radius - 10, -8)):
                words(p, cx + dx, cy + dy, text, 16, c["faint"])
        size = 3 if small else 5
        for sx, sy, k, _known in gd.sky_points(sats, cx, cy, radius - size - 2):
            p.fillRect(sx - size, sy - size, 2 * size, 2 * size, QColor(gd.heat(0.15 + 0.85 * k, c["ramp"])))
            if k * 50.0 < gt.WEAK_DBHZ and not small:   # a weak one is boxed, so it reads without colour
                box(p, sx - size - 4, sy - size - 4, 2 * size + 8, 2 * size + 8, c["ink"])
        if beside:
            strength_legend(p, c, int(x + 6), int(y + (h - legend_h) // 2), legend_w)
        elif under:
            strength_legend(p, c, int(x + 6), int(y + h - legend_h), legend_w)

    def draw_signals(p, r, x, y, w, h, c, small):
        heard = r["data"].get("heard", {})
        sources = {}
        for key, _title, _one, _many, field, lo, hi, _unit in ss.SIGNAL_SOURCES:
            if key in heard:
                sources[key] = [{field: lo + strength * (hi - lo)} for strength in heard[key]]
        bands = ss.signal_bands(sources)
        layout = ss.signal_layout(bands, int(w), int(h), 0, margin=3, caption=16)
        flares = {band for band, _rank in st["radar_lit"]}
        if not layout:                                       # too short for the bars: a row for each source
            rows = [(b["key"], title, b["bars"]) for b in bands for key, title, *_rest in ss.SIGNAL_SOURCES
                    if key == b["key"] and b["state"] != "off"]
            if not rows or not any(bars for _k, _t, bars in rows):
                words(p, x, y, fitted(p, r["says"].upper(), 16, w), 16, c["faint"], "centre", w)
                return
            if small or h < len(rows) * 18:                  # no room for words either: the strengths alone
                each = max(4, int(h) // max(1, len(rows)))
                for i, (_key, _title, bars) in enumerate(rows):
                    cell = max(2, min(8, (int(w) - 2) // max(1, len(bars))))
                    for j, k in enumerate(bars[:max(1, int(w) // cell)]):
                        p.fillRect(int(x + j * cell), int(y + i * each + 1), cell - 1, max(2, each - 3),
                                   QColor(gd.heat(0.15 + 0.85 * k, c["ramp"])))
                return
            top = int(y + (h - len(rows) * 18) // 2)
            p.setFont(style.pixel_font(16))                  # measured, so a wider font keeps name and count apart
            metrics = p.fontMetrics()
            name_w = max([9 * 8] + [metrics.horizontalAdvance(title) for _k, title, _b in rows])
            count_w = max(3 * 8, metrics.horizontalAdvance("000"))
            label_w = name_w + 8 + count_w + 8               # the longest name, a gap, the count, a gap
            for i, (key, title, bars) in enumerate(rows):
                ry = top + i * 18
                words(p, x + 2, ry, title, 16, c["accent"] if key in flares else c["label"])
                words(p, x + 2 + name_w + 8, ry, str(len(bars)), 16, c["ink"], "right", count_w)
                room = int(w) - label_w - 4
                cell = max(3, min(12, room // max(1, len(bars))))
                for j, k in enumerate(bars[:max(0, room // cell)]):
                    p.fillRect(int(x + 2 + label_w + j * cell), ry + 3, cell - 1, 10,
                               QColor(gd.heat(0.15 + 0.85 * k, c["ramp"])))
            return
        palette = dict(bg=c["well"], dim=c["faint"], label=c["label"], off=c["unlit"],
                       line=c["grid"], accent2=c["accent2"], accent=c["accent"])
        p.save()
        p.translate(int(x), int(y))
        ss.paint_signal_layout(p, layout, words, palette, {}, title_px=16, flares=flares)
        p.restore()

    pictures = {"flux": draw_flux, "radar": draw_radar, "counters": draw_counters, "clock": draw_clock,
                "visitors": draw_visitors, "needle": draw_needle, "spiritbox": draw_spiritbox, "sky": draw_sky,
                "wobble": draw_wobble, "stations": draw_stations, "signals": draw_signals}
    statics = {"radar": radar_static, "wobble": wobble_static}   # a kind's fixed artwork, cached by size/theme

    def face_static(kind, w, h, small, c, at=(0, 0)):
        """A kind's fixed artwork as a transparent picture, kept by size, layout and theme (face_cache_key) so
        it is built once and reused. The caller blits it where the marks are then drawn live over it. The well
        and the scanlines stay with glass(); only the face's own fixed geometry is cached here. `at` is where
        the caller will blit it, used only to say where its words land when the page is asked (ghost_ink)."""
        w, h = max(1, int(w)), max(1, int(h))
        key = gd.face_cache_key(kind, w, h, small, gd.theme_token(c))
        cache = st["face_cache"]
        pix = cache.get(key)
        if pix is None:
            pix = QPixmap(w, h)
            pix.fill(QColor(0, 0, 0, 0))
            sp = QPainter(pix)
            st["ink_at"] = (int(at[0]), int(at[1]))
            try:
                statics[kind](sp, 0, 0, w, h, c, small)
            finally:
                st["ink_at"] = (0, 0)
            sp.end()
            cache[key] = pix
            gd.prune_cache(cache)
        return pix

    def draw_frame(p, x, y, w, h, flare, c):
        box(p, x, y, w, h, c["accent"] if flare else c["line"], gd.border(flare))

    def number_chip(p, x, y, slot, c, key=None):
        """A 24x24 number chip at a tile's top-left: the digit in `well` on a `label` fill, so each tile wears
        the key that switches to it."""
        p.fillRect(int(x), int(y), gd.CHIP, gd.CHIP, QColor(c["label"]))
        words(p, x, y + 3, key or gd.chip_digit(slot), 16, c["well"], "centre", gd.CHIP)

    def badge_width(p, text):
        """How wide a badge chip is for its 16px text."""
        p.setFont(style.pixel_font(16))
        return p.fontMetrics().horizontalAdvance(text) + 2 * gd.BADGE_PAD

    def badge_chip(p, x, y, text, c, jump, h=gd.BADGE_H):
        """A state badge chip: 16px `ink` text on the `well` fill with a 1px `faint` outline. A JUMPED chip
        instead fills `accent` with `well` text (the tile's own 4px accent flare border stays as it is)."""
        w = badge_width(p, text)
        ty = int(y) + (int(h) - 16) // 2
        if jump:
            p.fillRect(int(x), int(y), int(w), int(h), QColor(c["accent"]))
            words(p, x + gd.BADGE_PAD, ty, text, 16, c["well"])
        else:
            p.fillRect(int(x), int(y), int(w), int(h), QColor(c["well"]))
            box(p, x, y, w, h, c["faint"], 1)
            words(p, x + gd.BADGE_PAD, ty, text, 16, c["ink"])
        return w

    def caption_block(p, x, y, w, short, why, lines, c, key=None):
        """The 'Really:' caption as a designed block: a REALLY chip (panel text on a `label` fill) on the first
        line, the concise COMPLETE caption flowed beside and under it, and a 4px `accent` left bar. The sentence
        stays in the `text` colour. The leading 'Really:' is dropped from the drawn text only; the stored text
        is never changed, and nothing is ever ellipsised: `gd.flow` wraps without cutting, and when even the
        short caption will not fit the rows reserved, a pointer to the main tile is drawn instead of '...'.
        `why` (the main tile's optional extra sentence) is appended only when the whole block still fits.
        `key` is a small tile's own number: its pointer then says which key brings its full caption up."""
        x, y = int(x), int(y)
        if lines <= 0:
            return
        p.fillRect(x, y, 4, lines * 18, QColor(c["accent"]))
        tx = x + 12
        tw = max(4, x + w - tx)
        p.setFont(style.pixel_font(16))
        chip_w = p.fontMetrics().horizontalAdvance("REALLY") + 10
        p.fillRect(tx, y, chip_w, 18, QColor(c["label"]))
        words(p, tx + 5, y, "REALLY", 16, c["panel"])
        first_w = max(8, tw - chip_w - 8)
        sentence = strip_really(short)
        rows = wrapped(p, sentence, 16, tw, first_w)
        if why:                                             # the main tile appends 'why' only when it still fits
            full = wrapped(p, sentence + "  " + str(why), 16, tw, first_w)
            if len(full) <= lines:
                rows = full
        if len(rows) > lines and key:                       # it will not fit this small tile: say which key
            rows = wrapped(p, f"Press {key} for the full caption.", 16, tw, first_w)[:lines]   # brings it up
        elif len(rows) > lines:                             # a large tile has nowhere to point: its caption is cut
            rows = cut_rows(p, rows, lines, 16, tw if lines > 1 else first_w)   # '...', and is whole in its tooltip
        if rows:
            words(p, tx + chip_w + 8, y, rows[0], 16, c["text"])
        for i, row_text in enumerate(rows[1:]):
            words(p, tx, y + (i + 1) * 18, row_text, 16, c["text"])

    def draw_face(p, r, wx, wy, ww, wh, c):
        """The instrument inside a main tile's well. A radar that is sweeping leaves word of where it is, so
        the slower timer can repaint that well and nothing else."""
        kind = gt.BY_ID[r["id"]]["kind"]
        sweeping = pictures[kind](p, r, wx + 8, wy + 8, ww - 16, wh - 16, c, False)
        if r["unsure"]:                                     # not sure, or not live: a hatched band inside the top edge
            hatched(p, wx + 2, wy + 2, ww - 4, gd.HATCH_BAND, c["grid"])  # never across the plotted face / needle / radar
        st["radar"] = (wx, wy, ww, wh) if kind == "radar" and sweeping else None

    def glass(p, r, gx, gy, gw, gh, c):
        """The dark glass an instrument sits in and what is inside it: the calm prompt when its radio is not
        running, else its face. Used for a main tile's square face and for the radar's own partial repaint."""
        well(p, gx, gy, gw, gh, c)
        if r["state"] == "prompt":                          # calm: nothing drawn that looks like a reading
            text = gt.PROMPTS[gt.BY_ID[r["id"]]["needs"]]
            head_px, body_px, rows = 0, 0, []
            for hp, bp in ((24, 24), (24, 16), (16, 16)):    # the largest words in which the whole prompt fits
                tried = wrapped(p, text, bp, gw - 32)
                if hp + 12 + len(tried) * (bp + 2) <= gh - 12:
                    head_px, body_px, rows = hp, bp, tried
                    break
            p.setFont(style.pixel_font(24))
            if not rows and (gh < 32 or p.fontMetrics().horizontalAdvance("NOT RUNNING") > gw - 8):
                st["radar"] = None
                return                                      # no room in the glass: the caption under it says it all
            head_px = head_px or 24                         # (with no rows: NOT RUNNING alone; the caption has the rest)
            block = head_px + (12 + len(rows) * (body_px + 2) if rows else 0)
            top = gy + max(4, (gh - block) // 2)
            words(p, gx, top, "NOT RUNNING", head_px, c["faint"], "centre", gw)
            for i, row_text in enumerate(rows):
                words(p, gx + 16, top + head_px + 12 + i * (body_px + 2), row_text, body_px, c["ink"], "centre",
                      gw - 32)
            st["radar"] = None
        else:
            draw_face(p, r, gx, gy, gw, gh, c)
            scan(p, gx + 2, gy + 2, gw - 4, gh - 4, c)      # scanlines only over a live instrument face
            if gt.listening(r):                             # on but nothing to show yet: an honest idle state
                listening_label(p, gx, gy, gw, gh, c)

    def strip(p, r, cx, cy, cw, ch, c):
        """The ~60 s strip chart in a main tile's reading column: a 2px accent2 line, an ink now-marker, a
        dashed peak tick, and the axis words 60 S AGO / NOW."""
        if ch < 12:
            return
        for gy in (cy, cy + ch // 2, cy + ch - 1):
            line(p, cx, gy, cx + cw, gy, c["grid"])
        peak = peak_of(r)
        if peak > r["value"] + 0.01:                        # the peak tick, dashed so it is not a reading line
            py = gd.value_y(peak, cy, ch)
            for dx in range(0, int(cw), 10):
                line(p, cx + dx, py, cx + min(dx + 5, int(cw)), py, c["faint"], 1)
        points = gd.strip_chart(st["trace"].get(r["id"]), int(cx), int(cy), int(cw), int(ch),
                                times=st["trace_times"].get(r["id"]))
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            line(p, x1, y1, x2, y2, c["accent2"], 2)
        if points:
            nx, ny = points[-1]
            p.fillRect(nx - 3, ny - 3, 6, 6, QColor(c["ink"]))
        words(p, cx, cy + ch + 2, "60 S AGO", 16, c["faint"])
        words(p, cx, cy + ch + 2, "NOW", 16, c["faint"], "right", cw)

    def face_note(r, compact=False):
        """The note that goes with an instrument's face on a main tile: what the face shows and, where a face
        could mislead, that it does not. It is drawn under the well across the whole tile (never inside the
        face, where it used to be cut off or drawn over the scale), and is kept whole in the tile's tooltip.
        `compact` is the short-well form of the tile, whose face may leave a part out (ARRIVALS' timeline)."""
        if r["state"] == "prompt":
            return ""
        kind = gt.BY_ID[r["id"]]["kind"]
        data = r["data"] if isinstance(r["data"], dict) else {}
        if kind == "flux":
            text = f"{gt.FACE_NOTES['flux']} {gd.flux_text(r['value'])}   PEAK {gd.flux_text(peak_of(r))}"
            if data.get("db") is not None:                   # the real dB each lamp stands for, labelled honestly
                text += ".   " + gd.flux_db_label(data["db"], data.get("full") or ENERGY_FULL_DB)
            return text
        if kind == "counters":
            return "" if compact else gt.FACE_NOTES["counters"]
        if kind == "wobble":
            return "CALM BASELINE 0 dB.  " + gt.FACE_NOTES["wobble"]
        if kind == "sky":
            sats = data.get("sats")
            if sats and not gd.sky_positions_known(sats):
                return "STRENGTH BARS: A REPLAY KEEPS NO SKY POSITIONS. SHORT = WEAK."
            placed = all(known for _sx, _sy, _k, known in gd.sky_points(sats, 0, 0, 10))
            return gt.FACE_NOTES["sky" if placed else "sky-unplaced"]
        if kind in ("clock", "visitors"):                    # their words are part of the face itself
            return ""
        return gt.FACE_NOTES.get(kind, "")

    def main_parts(p, r, rect):
        """(layout, the note's rows, whether the note was cut) for a main tile. The note is given the lines it
        needs; only a tile too short to spare them (the EQUAL layout with five tools, or the 1280x480 screen)
        gets fewer, ended '...'."""
        x, y, w, h = rect
        full = gt.full_face(r["id"])
        lay, rows, cut = None, [], False
        for compact in (False, True):
            text = face_note(r, compact)
            want, _cut = note_rows(p, text, w - 2 * gd.NOTE_PAD)
            lay = gd.main_layout(x, y, w, h, len(r["readout"]), replaying(), full, note=len(want))
            rows, cut = note_rows(p, text, lay["note"][2], lay["note"][3])
            if lay["compact"] == compact:
                break
        return lay, rows, cut

    def tile_tip(r):
        """Everything a tile says, whole, for its tooltip and the board's accessible description: the name and
        the real number, the full 'Really:' caption with its extra sentence, and the instrument's note."""
        caption = strip_really(r["short"]) + (" " + str(r["why"]) if r.get("why") else "")
        lines = [f"{r['name']}: {r['readout']}", "Really: " + caption]
        note = face_note(r, st["compact"].get(r["id"], False))
        if note:
            lines.append(" ".join(note.split()))
        return "\n".join(lines)

    def draw_main(p, r, rect, c):
        x, y, w, h = rect
        p.fillRect(x, y, w, h, QColor(c["panel"]))
        draw_frame(p, x, y, w, h, flared(r), c)
        if not c["solid"]:
            atmosphere_tile(p, x, y, w, h, c, screws=True)
        lay, note, _cut = main_parts(p, r, rect)
        st["compact"][r["id"]] = lay["compact"]             # so the tile's tooltip gives the note of this form
        full = lay["full_face"]                             # the face is the data, or the tile is compact
        hx, hy, hw = lay["head"]
        nhx = hx + gd.CHIP + 8                               # the name sits past the tile's number chip
        words(p, nhx, hy, r["name"], 24, c["label"])
        name_end = nhx + p.fontMetrics().horizontalAdvance(r["name"])
        btext, bjump = tile_badge(r)                         # the state / JUMPED badge sits at the right of the head
        bw = badge_width(p, btext) if btext else 0
        recording = st["rec"] is not None and not replaying()
        p.setFont(style.pixel_font(16))
        readout_w = p.fontMetrics().horizontalAdvance(r["readout"]) if full else 0
        rec_w = 18 + p.fontMetrics().horizontalAdvance("REC") if recording else 0

        def head_needs():
            return (name_end + (16 + rec_w if rec_w else 0) + (8 + readout_w if readout_w else 0)
                    + (8 + bw if bw else 0))
        # A narrow head keeps, in order: the name, the real number, the REC mark (its dot alone if it must),
        # then the badge. Nothing is ever drawn over anything else.
        if head_needs() > hx + hw and recording:
            rec_w = 12
        if head_needs() > hx + hw:
            bw = 0
        if bw:
            badge_chip(p, hx + hw - bw, hy, btext, c, bjump)
        if full:                                            # the readout rides the head (left of any badge)
            room = hx + hw - (bw + 8 if bw else 0) - (name_end + (16 + rec_w if rec_w else 0) + 8)
            if room > 0:
                words(p, hx + hw - (bw + 8 if bw else 0) - room, hy + 4, fitted(p, r["readout"], 16, room), 16,
                      c["ink"], "right", room)
        if recording:                                       # the one place the theme's hot colour is used
            nx = name_end + 16
            if blink():
                p.fillRect(int(nx), int(hy + 6), 12, 12, QColor(c["hot"]))
            if rec_w > 12:
                words(p, nx + 18, hy + 4, "REC", 16, c["hot"])
        if replaying():
            words(p, lay["mark"][0], lay["mark"][1], fitted(p, replay_mark(st["head"], st["record"]), 16, hw), 16,
                  c["accent"])
        wx, wy, ww, wh = lay["well"]
        caption_block(p, lay["caption"][0], lay["caption"][1], lay["caption"][2], r["short"], r.get("why", ""),
                      lay["caption"][3], c)
        nx, ny, nw, _lines = lay["note"]
        for i, row_text in enumerate(note):                 # the instrument's note, under the well
            words(p, nx, ny + i * gd.NOTE_PITCH, row_text, 16, c["faint"], "centre", nw)
        if full:
            if wh >= 40:
                glass(p, r, wx, wy, ww, wh, c)
            return
        fx, fy, fw, fh = lay["face"]
        if fh >= 40:
            glass(p, r, fx, fy, fw, fh, c)
        col = lay["column"]
        rx, ry, rw, big = col["readout"]
        words(p, rx, ry, fitted(p, r["readout"], big, rw), big, c["ink"], "right", rw)
        sx, sy, sw, _sh = col["says"]
        words(p, sx, sy, fitted(p, r["says"].upper(), 16, sw), 16, c["faint"], "right", sw)
        strip(p, r, *col["chart"][:4], c)

    def draw_mini(p, r, rect, c, key=None):
        x, y, w, h = rect
        p.fillRect(x, y, w, h, QColor(c["panel"]))
        draw_frame(p, x, y, w, h, flared(r), c)
        if not c["solid"]:
            atmosphere_tile(p, x, y, w, h, c)
        lay = gd.mini_layout(x, y, w, h)                    # the number chip is drawn over the tile by the Board
        nx, ny, nw = lay["name"]
        words(p, nx, ny, r["name"], 24, c["label"])
        name_end = nx + p.fontMetrics().horizontalAdvance(r["name"])
        rx, ry, rw = lay["readout"]
        big = lay["readout_px"]
        prompting = r["state"] == "prompt"                  # a waiting readout is '--' (the badge says what it waits for)
        p.setFont(style.pixel_font(big))
        readout_w = p.fontMetrics().horizontalAdvance(r["readout"])
        words(p, rx, ry, r["readout"], big, c["faint"] if prompting else c["text"], "right", nw)
        cap = lay["caption"]
        caption_block(p, cap[0], cap[1], cap[2], r["short"], "", cap[3], c, key)
        sx, sy, sw, sh = lay["strip"]                       # the grown bottom row: a badge chip on the left, the strip filling the rest
        btext, bjump = tile_badge(r)
        # The badge sits after the name, in the top row, clear of the caption. (It used to sit in the bottom row,
        # over the caption's last line whenever the tile was a few pixels shorter.) Only a top row too full for
        # it sends it back to the bottom row, and a tight tile, which has no bottom row, then goes without.
        if btext and name_end + 10 + badge_width(p, btext) + 10 <= rx + nw - readout_w:
            badge_chip(p, name_end + 10, lay["chip"][1] + 2, btext, c, bjump)
        elif btext and not lay["tight"]:
            bw = badge_chip(p, sx, sy + gd.HEAT_STRIP - gd.BADGE_ROW, btext, c, bjump, gd.BADGE_ROW)
            sx, sw = sx + bw + 8, max(0, sw - bw - 8)
        for hx, hy, hw2, hh, colour in gd.heat_cells(st["trace"].get(r["id"]), sx, sy, sw, sh, c["ramp"],
                                                      c["unlit"]):
            p.fillRect(hx, hy, hw2, hh, QColor(colour))
        if r["unsure"]:                                     # not sure, or not live: hatched, only behind the strip
            hatched(p, sx, sy - 2, sw, sh + 4, c["grid"])

    class Board(QWidget):
        """The dashboard: one main tile and the other tools as small tiles. A tap on a small tile makes it the
        main one; a tap on the main tile grows it to fill the dashboard, and again (or Esc) shrinks it back."""
        def __init__(self):
            super().__init__()
            self.setMinimumSize(420, 200)                   # the 1280x480 screen leaves the board about 250
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setMouseTracking(True)                     # so the corner-bracket cursor follows the pointer

        def event(self, e):
            """A tile's tooltip: everything it says, whole (tile_tip), so words a short tile had to cut or
            point elsewhere for can always be read."""
            if e.type() == QEvent.Type.ToolTip:
                tool_id = gd.placed_at(self.placements(), e.pos().x(), e.pos().y())
                r = next((s for s in st["shown"] if s["id"] == tool_id), None)
                if r is None:
                    QToolTip.hideText()
                else:
                    QToolTip.showText(e.globalPos(), tile_tip(r), self)
                return True
            return super().event(e)

        def placements(self):
            """[(tool id, rect, big)] for the panels on screen now, in slot order (the main / big panel first).
            FOCUS keeps today's one-big-plus-minis look (and the temporary grow); EQUAL and SOLO come from
            gd.panel_layout. `big` is True for a panel drawn large (as a main tile), False for a small one."""
            state = view()
            mode = gt.layout_of(state)
            w, h = self.width(), self.height()
            if mode == "focus":
                lay = gd.tiles(len(gt.minis(state)), w, h, st["ui"]["expanded"])
                out = [(state["main"], lay["main"], True)]
                out += [(mid, lay["minis"][i], False) for i, mid in enumerate(gt.minis(state))
                        if i < len(lay["minis"])]
                return out
            return gd.panel_layout(mode, state["active"], w, h, state["main"])["placed"]

        def paintEvent(self, _event):
            p = QPainter(self)
            c = theme()
            state = view()
            placed = self.placements()
            by_id = {r["id"]: r for r in st["shown"]}
            main = by_id.get(state["main"])
            ur = _event.rect()                               # only the region asked for: a hover touches two tiles
            if st["radar"] is not None and main is not None and QRect(*st["radar"]).contains(ur):
                glass(p, main, *st["radar"], c)             # the sweep's own repaint: the radar's face only
                p.end()
                return
            p.fillRect(ur, QColor(c["bg"]))
            main_rect = next((rect for tid, rect, _b in placed if tid == state["main"]), None)
            if main_rect is None or QRect(*main_rect).intersects(ur):
                st["radar"] = None                           # the main tile is being redrawn: it will re-set this
            for slot, (tool_id, rect, big) in enumerate(placed):
                if not QRect(*rect).intersects(ur):          # skip a tile wholly outside the region asked for
                    continue
                r = by_id.get(tool_id)
                if r is None:
                    continue
                st["ink_tile"] = tool_id
                if big:
                    draw_main(p, r, rect, c)
                else:
                    draw_mini(p, r, rect, c, gd.chip_digit(slot))
            for slot, (tool_id, rect, big) in enumerate(placed):
                if QRect(*rect).intersects(ur):
                    st["ink_tile"] = tool_id
                    cx, cy = (rect[0] + 12, rect[1] + 12) if big else gd.mini_layout(*rect)["chip"][:2]
                    number_chip(p, cx, cy, slot, c)
            st["ink_tile"] = None
            hov = st["hover"]
            for tool_id, rect, _big in placed:
                if tool_id == hov and QRect(*rect).intersects(ur):
                    for x1, y1, x2, y2, bw in gd.cursor_brackets(*rect):
                        line(p, x1, y1, x2, y2, c["ink"], bw)
                    break
            draw_vignette(p, self.width(), self.height(), c)
            p.end()

        def hovered(self, event):
            pos = event.position() if hasattr(event, "position") else event.pos()
            return gd.placed_at(self.placements(), int(pos.x()), int(pos.y()))

        def tile_rect(self, tool_id):
            """The rect of the tile showing `tool_id` now, or None."""
            for tid, rect, _big in self.placements():
                if tid == tool_id:
                    return rect
            return None

        def repaint_tile(self, tool_id):
            """Ask for a repaint of just one tile's rect, so a hover change does not redraw the whole board."""
            rect = self.tile_rect(tool_id) if tool_id is not None else None
            if rect is not None:
                self.update(QRect(*rect))

        def mouseMoveEvent(self, event):
            where = self.hovered(event)
            if where != st["hover"]:
                was, st["hover"] = st["hover"], where         # only the tile losing and the tile gaining the cursor
                self.repaint_tile(was)
                self.repaint_tile(where)

        def leaveEvent(self, _event):
            if st["hover"] is not None:
                was, st["hover"] = st["hover"], None
                self.repaint_tile(was)

        def mousePressEvent(self, event):
            """A tap on the board. FOCUS: a small tile becomes the main one, a tap on the main tile grows or
            shrinks it (unchanged). EQUAL: a tap makes that panel the main one (which SOLO / FOCUS then grow).
            SOLO: a tap steps on to the next panel, since only the one big panel is on screen."""
            if event.button() != Qt.MouseButton.LeftButton:
                return
            tool_id = self.hovered(event)
            mode = gt.layout_of(view())
            if mode == "solo":
                cycle_focus(1)
            elif tool_id is None:
                return
            elif mode == "equal":
                make_main(tool_id)
            elif tool_id == view()["main"]:
                tap("main")
            else:
                make_main(tool_id)

        def menu_target_at(self, pos):
            """Right-click a tile for its tool's menu: stop the tool (every shown tile is on) and, when it is not
            already the big one, make it the main one. The tool under the cursor is remembered for menu_do; empty
            space on the board offers nothing."""
            tool_id = gd.placed_at(self.placements(), int(pos.x()), int(pos.y()))
            if not tool_id:
                return None
            self._menu_tool = tool_id
            extra = gt.sweep_menu(st["state"]["sweep"]) if tool_id == "spiritbox" and not replaying() else ()
            return ("ghost_tool", {"is_main": tool_id == view()["main"], "extra": extra})

        def menu_do(self, item_id):
            tool_id = getattr(self, "_menu_tool", None)
            if not tool_id:
                return
            if item_id == "stop":
                set_tool(tool_id, False)
            elif item_id == "main":
                make_main(tool_id)
            elif str(item_id).startswith("sweep_") and tool_id == "spiritbox":
                st["state"] = dict(st["state"], sweep=gt.sweep_adjust(st["state"]["sweep"], item_id))
                keep()                                   # takes effect on the sweep's next look, no restart
                self.update()

    class Intro(QWidget):
        """The first screen: the three sentences arriving one beat at a time in a dark well, then a card for
        each tool saying in a few words what it really reads."""
        def __init__(self):
            super().__init__()
            self.setMinimumSize(420, 200)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        def paintEvent(self, _event):
            p = QPainter(self)
            c = theme()
            w, h = self.width(), self.height()
            p.fillRect(self.rect(), QColor(c["bg"]))
            total = gt.ONBOARDING_STEPS
            pip_w = (total - 1) * 20
            for px, py, size, on in gd.step_pips(st["step"], total, (w - pip_w) // 2, 6):
                if on:
                    p.fillRect(px, py, size, size, QColor(c["accent"]))
                else:
                    box(p, px, py, size, size, c["grid"], 1)
            top = 30
            if st["step"] == 0:
                self.paint_hero(p, c, w, h, top)
            elif st["step"] == 1:
                self.paint_groups(p, c, w, h, top)
            else:
                self.paint_keys(p, c, w, h, top)
            p.end()

        def paint_hero(self, p, c, w, h, top):
            """Step 1: the hero at FULL brightness immediately (no slow fade-in), the title and the one honest
            promise."""
            lay = gd.intro_layout(w, max(1, h - top - 40), len(gt.cards()))
            words(p, 0, top, "GHOST HUNT", 32, c["label"], "centre", w)
            base = top + 48
            wx, wy, ww, wh = lay["well"]
            well(p, wx, base + wy, ww, wh, c)               # no scanlines on the intro hero
            for i, (x, y, lw, px) in enumerate(lay["hero"]):
                words(p, x, base + y, gt.HERO[i].upper(), px, c["accent2"] if i == 2 else c["ink"], "centre", lw)
            words(p, 0, base + wy + wh + 22, gt.INTRO_FOOT, 16, c["dim"], "centre", w)

        def paint_groups(self, p, c, w, h, top):
            """Step 2: every instrument as a card, grouped by availability, one column a group. Each card is a
            name and the one-line 'what it really reads'."""
            short = h < gd.INTRO_SHORT                       # the 1280x480 screen: one row a card, all in view
            title_y = gd.intro_title_y(h, top)
            words(p, 0, title_y, gt.INTRO_TITLE, 24, c["label"], "centre", w)
            k = gd.intro_stage(time.monotonic() - st["intro_t"], c["solid"])["cards"]   # a one-off entrance
            if k <= 0:
                return
            def shade(colour):
                return ss.mix(c["bg"], colour, k)
            reads = {name: line for name, line, _needs in gt.cards()}
            groups = gt.grouped_cards()
            if short:
                base = title_y + 28
                cols = gd.group_rows(w, max(1, h - base), [len(names) for _g, names in groups])
                p.setFont(style.pixel_font(16))
                name_w = max(p.fontMetrics().horizontalAdvance(name) for _g, names in groups for name in names)
                for (head, rects), (label, names) in zip(cols, groups):
                    hx, hy, hw, hh = head
                    p.fillRect(hx, base + hy, hw, hh, QColor(shade(c["panel"])))
                    p.fillRect(hx, base + hy, 4, hh, QColor(shade(c["accent"])))
                    words(p, hx + 10, base + hy + (hh - 16) // 2, fitted(p, label, 16, hw - 16), 16,
                          shade(c["label"]), "left", hw - 16)
                    for (rx, ry, rw, rh), name in zip(rects, names):
                        p.fillRect(rx, base + ry, rw, rh, QColor(shade(c["panel"])))
                        box(p, rx, base + ry, rw, rh, shade(c["line"]), 1)
                        ty = base + ry + (rh - 16) // 2
                        words(p, rx + 8, ty, name, 16, shade(c["label"]), "left", name_w)
                        room = rw - name_w - 28
                        words(p, rx + name_w + 20, ty, fitted(p, reads.get(name, ""), 16, room), 16,
                              shade(c["text"]), "left", room)
                return
            base = top + 40
            cols = gd.group_layout(w, max(1, h - base), [len(names) for _g, names in groups])
            for (head, rects), (label, names) in zip(cols, groups):
                hx, hy, hw, hh = head
                p.fillRect(hx, base + hy, hw, hh, QColor(shade(c["panel"])))
                p.fillRect(hx, base + hy, 4, hh, QColor(shade(c["accent"])))
                words(p, hx + 10, base + hy + 5, label, 16, shade(c["label"]), "left", hw - 16)
                for (rx, ry, rw, rh), name in zip(rects, names):
                    p.fillRect(rx, base + ry, rw, rh, QColor(shade(c["panel"])))
                    box(p, rx, base + ry, rw, rh, shade(c["line"]), 1)
                    words(p, rx + 12, base + ry + 6, name, 24, shade(c["label"]))
                    words(p, rx + 12, base + ry + 34, reads.get(name, ""), 16, shade(c["text"]), "left", rw - 24)

        def paint_keys(self, p, c, w, h, top):
            """Step 3: the key guide and, below this widget, the Begin button."""
            lay = gd.keys_layout(h, len(gt.KEY_GUIDE), top)  # closes its rows up on the 1280x480 screen
            words(p, 0, lay["title"], "KEYS", 24, c["label"], "centre", w)
            bx = w // 2 - 210
            chip = lay["chip"]
            for y, (key, what) in zip(lay["rows"], gt.KEY_GUIDE):
                p.fillRect(bx, y, 64, chip, QColor(c["label"]))
                words(p, bx, y + (chip - 16) // 2 - 2, key, 16, c["well"], "centre", 64)
                words(p, bx + 80, y + (chip - 16) // 2 - 2, what.upper(), 16, c["text"])
            words(p, 0, lay["foot"], "PRESS " + gt.INTRO_BUTTON.upper() + " TO START.", 16, c["dim"], "centre", w)

    class Tools(QWidget):
        """The TOOLS board: a full-board grid, one card for each tool, replacing the old side drawer. Each card
        has a number chip, the name, a pixel on/off switch, a live (or hatched) small face, the honest reads
        line and a read-only needs chip. The reads line and the needs chip are wrapped to the card's own text
        column, so neither runs to the card's edge. The header shows TOOLS and a pip for each tool that is on."""
        def __init__(self):
            super().__init__()
            self.setMinimumSize(420, 200)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        def grid(self):
            if self.height() < gd.TOOLS_SHORT:              # the 1280x480 screen: a slim header and short cards
                return gd.tools_grid(self.width(), self.height(), len(gt.TOOLS), cols=4, gap=4, pad=4, header=26,
                                     least=64)
            return gd.tools_grid(self.width(), self.height(), len(gt.TOOLS), cols=4)

        def card_text(self, p, tool_id, card):
            """(rows, cut) for a card's text column: [(words, "reads" | "needs")] wrapped to the column."""
            _tx, _ty, tw, lines = card["text"]
            chip_text, _ready = gt.needs_chip(tool_id, st["sources"])
            reads, needs = wrapped(p, gt.BY_ID[tool_id]["reads"].upper(), 16, tw), wrapped(p, chip_text, 16, tw)
            rows, cut = gd.card_rows(reads, needs, lines)
            if cut:                                         # measured, so '...' never pushes a row past the column
                rows = [(cut_rows(p, [t[:-3]], 1, 16, tw)[0] if t.endswith("...") else t, what) for t, what in rows]
            return rows, cut

        def tip(self, tool_id):
            """A card's tooltip: all of what the tool reads and needs, whole."""
            t = gt.BY_ID[tool_id]
            return "\n".join([t["name"] + ": " + t["reads"], t["about"], gt.needs_chip(tool_id, st["sources"])[0]])

        def event(self, e):
            if e.type() == QEvent.Type.ToolTip:
                x, y = e.pos().x(), e.pos().y()
                for t, (rx, ry, rw, rh) in zip(gt.TOOLS, self.grid()["cards"]):
                    if rx <= x < rx + rw and ry <= y < ry + rh:
                        QToolTip.showText(e.globalPos(), self.tip(t["id"]), self)
                        return True
                QToolTip.hideText()
                return True
            return super().event(e)

        def paintEvent(self, _event):
            p = QPainter(self)
            c = theme()
            p.fillRect(self.rect(), QColor(c["bg"]))
            lay = self.grid()
            hx, hy, hw, hh = lay["header"]
            big = 32 if hh >= 40 else 24
            words(p, hx, hy, "TOOLS", big, c["label"])
            count = len(st["state"]["active"])
            pip_x = hx + 6 * (big // 2) + 16
            for px, py, size, filled in gd.pips(count, gt.MOST_ACTIVE, pip_x, hy + (big - 10) // 2):
                if filled:
                    p.fillRect(px, py, size, size, QColor(c["accent"]))
                else:
                    box(p, px, py, size, size, c["grid"], 1)
            full = count >= gt.MOST_ACTIVE
            if st["note"]:                                  # why a tap changed nothing: beside the pips, off the cards
                note_x = pip_x + gt.MOST_ACTIVE * 16 + 16
                words(p, note_x, hy + (big - 16) // 2, fitted(p, st["note"], 16, hx + hw - note_x), 16, c["dim"])
            by_id = {r["id"]: r for r in st["shown"]}
            for i, (t, rect) in enumerate(zip(gt.TOOLS, lay["cards"])):
                tool_id, on = t["id"], t["id"] in st["state"]["active"]
                st["ink_tile"] = tool_id
                rx, ry, rw, rh = rect
                p.fillRect(rx, ry, rw, rh, QColor(c["panel"]))
                box(p, rx, ry, rw, rh, c["accent"] if on else c["line"], 2 if on else 1)
                card = gd.tool_card(rx, ry, rw, rh)
                number_chip(p, card["chip"][0], card["chip"][1], i, c, gt.TOOL_KEYS[tool_id])   # its real key
                words(p, card["name"][0], card["name"][1], fitted(p, t["name"], 24, card["name"][2]), 24, c["label"])
                fx, fy, fw, fh = card["face"]
                if fw > 20:
                    well(p, fx, fy, fw, fh, c)
                    r = by_id.get(tool_id)
                    if on and r is not None and r["state"] != "prompt":
                        pictures[t["kind"]](p, r, fx + 4, fy + 4, fw - 8, fh - 8, c, True)
                    else:
                        hatched(p, fx + 2, fy + 2, fw - 4, fh - 4, c["grid"])
                tx, ty, tw, _lines = card["text"]
                rows, _cut = self.card_text(p, tool_id, card)
                _chip, ready = gt.needs_chip(tool_id, st["sources"])
                for j, (row_text, what) in enumerate(rows):
                    colour = c["text"] if what == "reads" else (c["faint"] if ready else c["dim"])
                    words(p, tx, ty + j * 18, row_text, 16, colour, "left", tw)
                sx, sy, sw, sh = card["switch"]
                box(p, sx, sy, sw, sh, c["grid"], 2)
                kx, ky, kw, kh = gd.switch_knob(sx, sy, sw, sh, on)
                p.fillRect(kx, ky, kw, kh, QColor(c["accent"] if on else c["unlit"]))
                if full and not on:                         # the five are full: the rest are hatched out
                    hatched(p, rx + 2, ry + 2, rw - 4, rh - 4, c["grid"])
            st["ink_tile"] = None
            p.end()

        def mousePressEvent(self, event):
            if event.button() != Qt.MouseButton.LeftButton:
                return
            pos = event.position() if hasattr(event, "position") else event.pos()
            x, y = int(pos.x()), int(pos.y())
            for t, (rx, ry, rw, rh) in zip(gt.TOOLS, self.grid()["cards"]):
                if rx <= x < rx + rw and ry <= y < ry + rh:
                    set_tool(t["id"], None)
                    return

    TOOL_LETTER_KEYS = {getattr(Qt.Key, "Key_" + key).value: key for key in gt.TOOL_KEYS.values()
                        if not key.isdigit()}

    class Page(QWidget):
        def token_for(self, event):
            k, Key = event.key(), Qt.Key
            if k == Key.Key_Escape:
                return "esc"
            if k in (Key.Key_Return, Key.Key_Enter):
                return "enter"
            if k == Key.Key_Space:
                return "space"
            if k == Key.Key_M:
                return "M"
            if k == Key.Key_L:
                return "L"
            if st["ui"]["drawer"] and k in TOOL_LETTER_KEYS:   # a card's own letter, only while TOOLS is open
                return TOOL_LETTER_KEYS[k]
            if k == Key.Key_BracketLeft:
                return "["
            if k == Key.Key_BracketRight:
                return "]"
            text = event.text()
            if text == "?" or (len(text) == 1 and text.isdigit()):
                return text
            return None

        def dispatch(self, event):
            token = self.token_for(event)
            if token is None:
                return False
            if st["ui"]["explainer"]:                       # the intro is up: its own navigation
                return onboarding_key(token)
            if st["ui"]["drawer"]:                          # the TOOLS board is open: digits toggle, 0/Esc close
                act = grid_toggle(token)
                if act is None:
                    return token == "esc"
                name, arg = act
                if name == "close":
                    open_part("drawer", False)
                else:
                    set_tool(gt.IDS[arg], None)
                return True
            act = page_action(token, replaying())
            if act is None:
                return False
            name, arg = act
            if name == "escape":
                return collapse()
            if name == "grow":
                if gt.layout_of(view()) == "focus":
                    tap("main")                             # FOCUS: grow / shrink the main tile, as before
                else:
                    cycle_focus(1)                          # EQUAL / SOLO: step the big panel on
            elif name == "promote":
                if gt.layout_of(view()) == "focus":
                    tap(arg)                                # FOCUS: 2-5 promote that mini to the main tile
                else:
                    pick_active(arg + 1)                    # EQUAL / SOLO: 2-5 make that active panel the big one
            elif name == "layout":
                cycle_layout(arg)
            elif name == "tools":
                open_part("drawer", not st["ui"]["drawer"])
            elif name == "help":
                open_part("explainer", not st["ui"]["explainer"])
            elif name == "tick":
                set_sound(not st["state"]["sound"])
            elif name == "play":
                play()
            elif name == "step":
                stepped(arg)
            return True

        def event(self, e):
            # Claim the keys we handle while the tab is current and focused, so the app's 1-9 tab shortcuts and
            # the like do not steal them: an accepted ShortcutOverride arrives as an ordinary key press, the way
            # IGA does it. If the global digit shortcuts still win on the device, that part needs app.py.
            if e.type() == QEvent.Type.ShortcutOverride and self.isVisible() and self.token_for(e) is not None:
                e.accept()
                return True
            return super().event(e)

        def keyPressEvent(self, event):
            if self.dispatch(event):
                event.accept()
                return
            super().keyPressEvent(event)

        def showEvent(self, event):
            self.setFocus(Qt.FocusReason.OtherFocusReason)
            super().showEvent(event)
            resume_sampling()                                # read again on return, from a fresh baseline

        def hideEvent(self, event):
            super().hideEvent(event)
            pause_sampling()                                 # stop reading while hidden, unless a job still needs it

    page = Page()
    page.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    root = QVBoxLayout(page)
    root.setContentsMargins(8, 6, 8, 6)
    root.setSpacing(6)
    top = QHBoxLayout()
    # Always there, whatever else is on screen, and always readable in full: it wraps onto a second line beside
    # the buttons (two 16px lines sit inside their 44px row) instead of being cut off by them.
    fun = QLabel(FOR_FUN)
    fun.setWordWrap(True)
    fun.setFont(style.pixel_font(16))
    fun.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    fun.setAccessibleName(FOR_FUN)
    top.addWidget(fun, 1)
    layout_b = QPushButton("LAYOUT")                       # the dedicated tap-through affordance; also the [L] key
    tools_b = QPushButton("TOOLS")
    stations_b = QPushButton("Stations list")
    help_b = QPushButton("?")
    off_b = QPushButton("Turn off")                        # turn the whole Ghost hunt feature off from here
    off_b.setToolTip("Turn Ghost hunt off. You can switch it back on in Settings > Features.")
    for b in (layout_b, tools_b, stations_b, help_b, off_b):
        b.setMinimumHeight(44)
        top.addWidget(b)
    root.addLayout(top)

    middle = QHBoxLayout()
    board = Board()
    middle.addWidget(board, 1)

    tools_overlay = Tools()                                 # the full-board TOOLS grid, shown in place of the board
    middle.addWidget(tools_overlay, 1)

    sessions = QListWidget()
    sessions.setFixedWidth(360)
    middle.addWidget(sessions)

    explainer = QWidget()
    el = QVBoxLayout(explainer)
    el.setContentsMargins(0, 0, 0, 0)
    el.setSpacing(6)
    intro = Intro()
    el.addWidget(intro, 1)
    got_it = QPushButton(gt.INTRO_BUTTON)
    got_it.setMinimumHeight(40)
    el.addWidget(got_it)
    middle.addWidget(explainer, 1)
    root.addLayout(middle, 1)

    # The status line has a row of its own, the whole width of the page, and wraps if it must: beside the six
    # session buttons and the key hints it had room for about forty characters and was cut off mid-word.
    status = QLabel("")
    status.setWordWrap(True)
    status.setFont(style.pixel_font(16))
    status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    root.addWidget(status)
    row = QHBoxLayout()                                     # one 44px bottom row: the session buttons, legend right
    buttons = {}
    for key, text in (("record", "Record"), ("open", "Open session"), ("play", "Play"), ("back", "Step back"),
                      ("next", "Step on"), ("live", "Live")):
        b = QPushButton(text)
        b.setMinimumHeight(44)
        row.addWidget(b)
        buttons[key] = b
    row.addStretch(1)
    legend = QLabel(LEGEND)
    legend.setFont(style.pixel_font(16))
    legend.setStyleSheet("color: palette(mid);")
    row.addWidget(legend)
    root.addLayout(row)

    def moving():
        """What the slower timer has to redraw now: 'intro' during the first screen's beat, 'radar' while a
        radar with blips is the main tile, else nothing at all."""
        if not page.isVisible():
            return ""
        if st["ui"]["explainer"]:
            if st["step"] != 1:                             # only step 2's cards have a one-off entrance
                return ""
            done = gd.intro_stage(time.monotonic() - st["intro_t"], theme()["solid"])["done"]
            return "" if done else "intro"
        return "radar" if st["radar"] is not None else ""

    def animate_step():
        what = moving()
        if what == "intro":
            intro.update()
        elif what == "radar":
            board.update(QRect(*st["radar"]))               # only the radar's own well
        else:
            if st["ui"]["explainer"]:
                intro.update()                              # the last frame of the beat, with everything steady
            animate.stop()

    def visible_stations():
        if replaying():
            return (st["record"] or {}).get("stations", [])
        return gt.station_rows(st["stations"])

    def open_stations():
        dialog = QDialog(page)
        dialog.setWindowTitle("Ghost sweep stations")
        layout = QVBoxLayout(dialog)
        caption = QLabel(gt.STATION_REALITY)
        caption.setWordWrap(True)
        layout.addWidget(caption)
        rows = QListWidget()
        rows.setAccessibleName("Detected FM carriers. Select a station to tune it in SDR.")
        for mhz, rise, passes in visible_stations():
            item = QListWidgetItem(
                f"{mhz:.1f} MHz · +{rise:.1f} dB peak · {passes} sweep {'pass' if passes == 1 else 'passes'}")
            item.setData(Qt.ItemDataRole.UserRole, mhz)
            rows.addItem(item)
        if not rows.count():
            rows.addItem("No carriers recorded at this point." if replaying() else
                         "No carriers retained yet. Run SPIRIT BOX with the SDR already on.")
        layout.addWidget(rows)

        def tune(item):
            mhz = item.data(Qt.ItemDataRole.UserRole)
            if mhz is not None and win.tune_ghost_station(mhz):
                dialog.accept()

        rows.itemClicked.connect(tune)
        rows.itemActivated.connect(tune)
        close = QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.resize(520, 360)
        dialog.exec()

    def refresh():
        ui = st["ui"]
        showing_tools = ui["drawer"] and not ui["explainer"]
        explainer.setVisible(ui["explainer"])
        got_it.setText(gt.INTRO_BUTTON if st["step"] >= gt.ONBOARDING_STEPS - 1 else "Next")
        tools_overlay.setVisible(showing_tools)
        board.setVisible(not ui["explainer"] and not showing_tools)
        sessions.setVisible(ui["sessions"] and not ui["explainer"])
        if showing_tools:
            tools_overlay.update()
        tools_b.setText("Close TOOLS" if ui["drawer"] else "TOOLS")
        legend.setText(TOOLS_LEGEND if showing_tools else LEGEND)   # the hints are for the keys that work now
        stations_b.setVisible(not ui["explainer"])
        layout_b.setText("Layout: " + gt.layout_of(view()).upper())
        layout_b.setEnabled(not ui["explainer"] and not (ui["drawer"] and not ui["explainer"]))
        labels = button_labels(st["rec"] is not None, replaying(), st["playing"])
        for key in ("record", "play", "live"):
            buttons[key].setText(labels[key])
        for key in ("play", "back", "next", "live"):
            buttons[key].setEnabled(replaying())
        quiet = all(r["state"] != "ok" or r["says"] == NOTHING_SAYS for r in st["shown"])
        status.setText(status_text(st["rec"] is not None, replay_mark(st["head"], st["record"]) if replaying() else "",
                                   quiet, st["error"], time.time() - st["rec_started"] if st["rec"] else 0))
        said = "\n\n".join(tile_tip(r) for r in st["shown"])   # every tile's words, whole, for a screen reader
        if board.accessibleDescription() != said:
            board.setAccessibleDescription(said)
        if ui["explainer"]:
            intro.update()
        else:
            board.update()
        if not animate.isActive() and page.isVisible() and (moving() or view()["main"] == "presences"):
            animate.start(ANIMATE_MS)                       # it stops itself as soon as nothing needs it

    def show(readings, now):
        before, st["shown"] = st["shown"], readings
        new = jumped(before, readings)
        st["lit"] = keep_jumps(st["lit"], new, now)
        for r in readings:
            st["trace"][r["id"]] = (st["trace"].get(r["id"], []) + [r["value"]])[-TRACE:]
            st["peak"][r["id"]] = gd.peak_step(st["peak"].get(r["id"]), r["value"], now)
            if r["id"] == "arrivals":
                st["pairs"] = (st["pairs"] + [(r["data"].get("came") or 0, r["data"].get("went") or 0)])[-TRACE:]
        return new

    def show_replay():
        record = frame_at(st["records"], st["pos"])
        if record is st["record"] and record is not None:
            return
        st["record"] = record
        st["shown"], st["trace"], st["peak"], st["pairs"], st["lit"] = [], {}, {}, [], {}
        st["trace_times"], st["pair_times"], st["radar_lit"] = {}, [], {}
        previous = None
        for saved in replay_window(st["records"], st["pos"]):
            elapsed = saved["elapsed"]
            readings = replay_readings(saved)
            show(readings, elapsed)
            for reading in readings:
                timestamps = st["trace_times"].setdefault(reading["id"], [])
                timestamps.append(elapsed - record["elapsed"])
                if reading["id"] == "arrivals":
                    st["pair_times"].append(elapsed - record["elapsed"])
            st["radar_lit"] = keep_flares(st["radar_lit"], flares(previous, saved["bands"]), elapsed)
            previous = saved["bands"]
        if record is None:
            show(replay_readings(None), 0)

    def stop_recording():
        save_heard_stations()
        if st["rec"] is not None:
            try:
                st["rec"].close()
            except OSError:
                pass
        st["rec"], st["rec_last"] = None, None

    def tick():
        now = time.time()
        st["beat"] += 1                                     # the REC dot and the cursors blink on the reading
        ensure_sweep()                                      # start/stop the SPIRIT BOX sweep as the tab/SDR come and go
        save_heard_stations()
        from . import radio_snapshot
        active = st["state"]["active"]
        extra = gt.needs_sources(active)
        keys = radio_snapshot.RADIOS if extra else ("wifi", "bt", "mesh", "gps")
        interval = wifi_tx.observe(now, local_tx.wifi_packets()) if "static" in active and not replaying() else None
        snapshot = radio_snapshot.capture(win, wall_now=now, include=keys, wifi_tx_interval=interval)
        frame = make_frame(radio_snapshot.heard(snapshot), now)
        remember(st["history"], frame)
        st["meters"] = instruments(st["history"])
        sources = radio_snapshot.ghost_sources(snapshot) if extra else {}
        st["sources"] = sources                             # the TOOLS board's needs chips read this, read-only
        stations = gt.station_rows(st["stations"])
        sweep = st["sweep"]
        if sweep is None and st["sweep_declined"] is not None and st["sweep_declined"] is sdr_engine():
            sweep = {"phase": "waiting_for_audio"}
        reads = gt.readings(active, st["meters"], details(st["history"]), heard_strengths(frame["bands"]),
                            frame["ids"].get("bt"), sources, st["memory"], now, sweep, stations)
        if not replaying():                                 # the radar outlines the ranks whose strength just changed
            st["radar_lit"] = keep_flares(st["radar_lit"], flares(st["radar_prev"], frame["bands"]), now)
            st["radar_prev"] = frame["bands"]
        if st["rec"] is not None and due(st["rec_last"], now):
            try:
                text = session_line(frame, st["meters"], st["rec_started"], reads, st["state"]["main"], stations) + "\n"
                size = len(text.encode("utf-8"))
                why = recording_limit(st["rec_started"], now, st["rec_bytes"], size)
                if why:
                    stop_recording()
                    st["error"] = why
                else:
                    st["rec"].write(text)
                    st["rec"].flush()
                    st["rec_bytes"] += size
                    st["rec_last"] = now
            except (OSError, ValueError) as e:
                stop_recording()
                st["error"] = f"Recording stopped: {e}"
        if replaying():
            if st["playing"]:
                st["pos"] += SAMPLE_SECONDS
                if st["pos"] >= replay_length(st["records"]):
                    st["pos"], st["playing"] = replay_length(st["records"]), False
            show_replay()
        elif gt.wants_tick(st["state"], show(reads, now)) and page.isVisible():
            QApplication.beep()                             # one soft tick; off unless switched on
        refresh()
        pause_sampling()                                    # a job (a recording or a playback) may have ended while hidden

    def clear_motion():
        st["view_main"], st["trace"], st["peak"], st["pairs"], st["lit"] = None, {}, {}, [], {}
        st["radar_lit"], st["radar_prev"] = {}, None
        st["trace_times"], st["pair_times"] = {}, []

    # ---- the SPIRIT BOX sweep: a real ghost box. The one shared SDR engine is owned by the SDR panel, whose
    # heartbeat keeps running while its tab is hidden. Reading its spectrum shares the engine. A sweep drives
    # the same engine and needs consent to interrupt listening. It never starts the SDR rail.
    def sdr_engine():
        panel = (getattr(win, "pages", None) or {}).get("SDR")
        return getattr(panel, "sdr", None)

    def want_sweep():
        return (not replaying() and page.isVisible() and "spiritbox" in st["state"]["active"]
                and sdr_engine() is not None)

    def start_sweep(engine):
        try:
            if getattr(engine, "seek_active", False):
                engine.stop_seek()                      # a seek stops on the first hit; our sweep is a manual loop
            st["sweep_snap"] = {"engine": engine, "freq": float(getattr(engine, "freq_mhz", gt.FM_LOW)),
                                "mod": getattr(engine, "modulation", "WFM"),
                                "audio": bool(getattr(engine, "audio_enabled", False)),
                                "squelch": getattr(engine, "squelch_level", None)}
            engine.set_modulation("WFM")
            if st["sweep_snap"]["squelch"]:
                engine.squelch_level = 0                # a spirit box plays the hiss between stations: a shut
                #                                         squelch would make every empty channel a silence
            st["sweep_channels"] = gt.band_channels(next(
                (p for p in getattr(engine, "BAND_PROFILES", ()) if p.get("name") == "FM BC"), None))
            st["station_at"] = 0.0
            st["station_pass"] += 1
            st["station_fft"] = getattr(engine, "last_fft_success_time", 0)
            st["sweep"] = gt.new_sweep(getattr(engine, "center_mhz", None) or getattr(engine, "freq_mhz", None),
                                       getattr(engine, "freq_mhz", None))
            if gt.KEEP_AUDIO_ON and not getattr(engine, "audio_enabled", False):
                engine.start_audio()                    # keep audio on throughout, gate by squelch (de-risk path)
                st["sweep"]["audio"] = True
        except Exception as e:
            st["sweep"], st["error"] = None, f"SPIRIT BOX could not start the sweep: {e}"[:80]

    def save_heard_stations():
        pending = st["station_pending"]
        if not pending:
            return
        panel = (getattr(win, "pages", None) or {}).get("SDR")
        save = getattr(panel, "remember_ghost_stations", None)
        error = "Could not save heard stations. AIO will retry."
        if callable(save) and save(pending):
            pending.clear()
            if st["error"] == error:
                st["error"] = ""
        elif not st["error"]:
            st["error"] = error

    def stop_sweep():
        save_heard_stations()
        engine, snap = sdr_engine(), st.get("sweep_snap")
        if snap is not None and engine is snap["engine"]:  # restore only the receiver the sweep actually drove
            try:
                if (st.get("sweep") or {}).get("audio") and not snap["audio"]:
                    engine.stop_audio()
                elif snap["audio"] and not getattr(engine, "audio_enabled", False):
                    engine.start_audio(snap["freq"])
                engine.set_modulation(snap["mod"])
                if snap.get("squelch"):
                    engine.squelch_level = snap["squelch"]
                engine.request_tune(snap["freq"], recenter=True)
            except Exception:
                pass
        st["sweep"], st["sweep_snap"] = None, None

    def release_sweep():
        sweeper.stop()
        stop_sweep()

    def ensure_sweep():
        if st["sweep_snap"] is not None and st["sweep_snap"]["engine"] is not sdr_engine():
            stop_sweep()
        if not want_sweep():
            st["sweep_declined"] = None
            if st["sweep_snap"] is not None:
                stop_sweep()
        elif st["sweep"] is None and not st["sweep_prompt"]:
            engine = sdr_engine()
            if getattr(engine, "audio_enabled", False):
                if st["sweep_declined"] is engine:
                    return
                confirm = getattr(win, "ask", None)
                st["sweep_prompt"] = True
                try:
                    agreed = callable(confirm) and confirm(gt.SWEEP_AUDIO_PROMPT)
                finally:
                    st["sweep_prompt"] = False
                if not want_sweep() or engine is not sdr_engine():
                    return
                if not agreed:
                    st["sweep_declined"] = engine
                    return
            st["sweep_declined"] = None
            start_sweep(engine)
        if st["sweep"] is not None and not sweeper.isActive():
            sweeper.start(gt.SWEEP_TICK_MS)
        elif st["sweep"] is None and sweeper.isActive():
            sweeper.stop()

    def sweep_tick():
        ensure_sweep()
        engine = sdr_engine()
        if st["sweep"] is None or engine is None:
            return
        before = st["sweep"]
        config = st["state"]["sweep"]
        link_ok = getattr(engine, "link_state", "ok") == "ok"      # away in a drop-out: wait, do not tune
        try:
            snr = gt.sweep_snr(engine, before["freq"]) if link_ok else None
            ch = getattr(engine, "audio_channel_snr", None) if getattr(engine, "audio_enabled", False) else None
            sq = bool(getattr(engine, "squelch_open", True))
        except Exception:
            return
        wall = time.time()
        if link_ok and wall - st.get("station_at", 0.0) >= gt.SWEEP_STATION_EVERY_S:
            st["station_at"] = wall
            st["station_fft"] = gt.capture_stations(engine, before, st["stations"], st["station_pass"],
                                                     st["station_fft"], wall, st["station_pending"])
        after, cmd = gt.sweep_step(before, snr, ch, sq, time.monotonic(), channels=st.get("sweep_channels"),
                                   hop_s=config["rate_ms"] / 1000.0, hold_s=config["linger_s"],
                                   direction=config["direction"], link_ok=link_ok)
        after["config"] = config
        try:
            if cmd and "tune" in cmd:
                step = getattr(engine, "sweep_tune", None)
                if callable(step):
                    if not step(cmd["tune"], cmd.get("center")):
                        return                                  # the receiver would not move: try again next tick
                else:
                    engine.request_tune(cmd["tune"], recenter=cmd["recenter"])
                wrapped = cmd["tune"] < before["freq"] if config["direction"] > 0 else cmd["tune"] > before["freq"]
                if wrapped:
                    st["station_pass"] += 1
            elif cmd and "audio" in cmd:
                engine.start_audio() if cmd["audio"] else engine.stop_audio()
        except Exception:
            return
        st["sweep"] = after

    def record():
        st["error"] = ""
        if st["rec"] is not None:
            st["rec_last"] = None                         # keep detections since the previous timed sample
            tick()
            stop_recording()
        else:
            started = time.time()
            try:
                _path, f = open_session(folder, started)
                head = header_line(started) + "\n"
                f.write(head)
                f.flush()
                st["rec"], st["rec_started"], st["rec_last"] = f, started, None
                st["rec_bytes"] = len(head.encode("utf-8"))
                st["stations"].clear()                    # counts in a recording begin at its start
                engine = sdr_engine()
                st["station_fft"] = getattr(engine, "last_fft_success_time", 0)
            except OSError as e:
                st["error"] = f"Could not start a recording: {e.strerror or e}"
        refresh()

    def open_list():
        st["error"] = ""
        if st["ui"]["sessions"]:
            st["ui"]["sessions"] = False
            refresh()
            buttons["open"].setFocus()
            return
        sessions.clear()
        for name in list_sessions(folder):
            item = QListWidgetItem(session_title(name))
            item.setData(Qt.ItemDataRole.UserRole, name)
            sessions.addItem(item)
        if not sessions.count():
            st["error"] = "No saved sessions yet"
            refresh()
            return
        st["ui"]["sessions"], st["ui"]["drawer"] = True, False
        refresh()
        sessions.setCurrentRow(0)
        sessions.setFocus()

    def load(item):
        name = item.data(Qt.ItemDataRole.UserRole)
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                head, records, skipped = load_session(f.read(RECORD_MOST_BYTES + 1))
        except (OSError, ValueError) as e:
            st["error"] = f"Could not open that session: {e}"
            refresh()
            return
        st["head"], st["records"], st["pos"], st["playing"], st["record"] = head, records, 0.0, False, None
        st["error"], st["note"] = "", load_note(records, skipped)
        clear_motion()
        st["ui"]["sessions"] = False
        show_replay()
        refresh()
        buttons["play"].setFocus()

    def play():
        if replaying():
            if not st["playing"] and st["pos"] >= replay_length(st["records"]):
                st["pos"] = 0.0
            st["playing"] = not st["playing"]
            refresh()

    def stepped(direction):
        if replaying():
            st["playing"] = False
            st["pos"] = step(st["records"], st["pos"], direction)
            show_replay()
            refresh()

    def live():
        st["records"], st["head"], st["playing"], st["record"] = None, None, False, None
        st["note"] = ""
        clear_motion()
        buttons["record"].setFocus()
        tick()

    # ---- the tools: switched live, no restart; the choice is kept in the ghost folder
    def keep():
        gt.save_state(user_folder(), st["state"])

    def _resync():
        """Nudge the app to match the live radios to the tools now on (STATIC keeps the SDR the app has;
        the SPIRIT BOX never asks the app to start it - it sweeps only a radio you started), so a reading is
        never refused for a radio the app can have."""
        fn = getattr(win, "sdr_sync", None)
        if callable(fn):
            try:
                fn()
            except Exception:
                pass

    def set_tool(tool_id, on=None):
        """Switch a tool on or off (on=None flips it). Returns the words saying why nothing changed, or ''."""
        if on is not None and (tool_id in st["state"]["active"]) == bool(on):
            return ""
        st["state"], st["note"] = gt.toggle(st["state"], tool_id)
        if not st["note"]:
            keep()
            declined = getattr(win, "ghost_declined", None)
            if isinstance(declined, set):
                declined.clear()            # a changed set of tools may ask about a rail again
            _resync()                       # the active set changed: let the app start or stop the radios it needs
            if not replaying():
                tick()
                return ""
        refresh()
        return st["note"]

    def set_sound(on):
        """The tick sound, off unless switched on here or with M."""
        st["state"] = dict(st["state"], sound=bool(on))
        keep()
        refresh()

    def make_main(tool_id):
        if replaying():
            if tool_id in view()["active"]:
                st["view_main"] = tool_id
        else:
            st["state"] = gt.set_main(st["state"], tool_id)
            keep()
        refresh()

    def tap(what):
        state, ui = gt.tapped(view(), st["ui"], what)
        st["ui"] = ui
        if state["main"] != view()["main"]:
            make_main(state["main"])
        else:
            refresh()

    def cycle_focus(direction=1):
        """Step the big / solo panel on to the next (or previous) active tool, wrapping. In a replay it only
        moves the view's main tile; live it walks the saved active set without reordering it."""
        v = view()
        if len(v["active"]) <= 1:
            return
        if replaying():
            active = v["active"]
            st["view_main"] = active[(active.index(v["main"]) + int(direction)) % len(active)]
            refresh()
        else:
            st["state"] = gt.cycle_main(st["state"], direction)
            keep()
            refresh()

    def pick_active(index):
        """Make the active panel at `index` the big / solo one (a digit key away from the FOCUS layout)."""
        v = view()
        if 0 <= index < len(v["active"]):
            make_main(v["active"][index])

    def cycle_layout(direction=1):
        """Step the panel layout on: FOCUS -> EQUAL -> SOLO -> FOCUS. The temporary grow (expand) is dropped, so
        the mode alone decides the arrangement. The choice is kept, like which tool is the main tile."""
        st["state"] = gt.cycle_layout(st["state"], direction)
        st["ui"]["expanded"] = False
        keep()
        refresh()

    def advance_onboarding(action):
        """Move the three-step intro on ("next": Enter / Space / Begin) or skip it ("skip": Esc)."""
        res = gt.onboarding_step(st["step"], action)
        if res["done"]:
            st["step"] = 0
            open_part("explainer", False)
        else:
            st["step"] = res["step"]
            st["intro_t"] = time.monotonic()                # step 2's cards come up fresh when it is reached
            refresh()
            got_it.setFocus()

    def onboarding_key(token):
        """Keys while the intro is up: Enter / Space advance, Esc skips to the board, ? replays from step one;
        every other key is swallowed so the board beneath does not act on it."""
        if token == "esc":
            advance_onboarding("skip")
        elif token in ("enter", "space"):
            advance_onboarding("next")
        elif token == "?":
            st["step"] = 0
            st["intro_t"] = time.monotonic()
            refresh()
        return True

    def open_part(part, on=True):
        """Open or close 'drawer', 'explainer' or 'expanded'."""
        if part not in ("drawer", "explainer", "expanded"):
            return
        st["ui"][part] = bool(on)
        if part == "drawer" and on:
            st["ui"]["sessions"], st["note"] = False, ""
        if part == "explainer" and on:
            st["intro_t"] = time.monotonic()                # the beat plays again each time it is opened
            st["step"] = 0                                  # a reopened intro starts at step one
        if part == "explainer" and not on and not st["state"]["explained"]:
            st["state"] = dict(st["state"], explained=True)
            keep()
        refresh()
        if part == "drawer":
            page.setFocus(Qt.FocusReason.OtherFocusReason)   # the TOOLS board's digit keys are the page's
        elif part == "explainer" and on:
            got_it.setFocus()

    def collapse():
        """Esc: close the innermost open thing. True when something was closed."""
        was = st["ui"]
        st["ui"], done = gt.escape(st["ui"])
        if done:
            if was["explainer"] and not st["ui"]["explainer"] and not st["state"]["explained"]:
                st["state"] = dict(st["state"], explained=True)
                keep()
            refresh()
            page.setFocus(Qt.FocusReason.OtherFocusReason)
        return done

    def described():
        return gt.describe(view(), st["ui"], st["shown"], st["rec"] is not None, replaying())

    buttons["record"].clicked.connect(record)
    buttons["open"].clicked.connect(open_list)
    buttons["play"].clicked.connect(play)
    buttons["back"].clicked.connect(lambda: stepped(-1))
    buttons["next"].clicked.connect(lambda: stepped(1))
    buttons["live"].clicked.connect(live)
    sessions.itemActivated.connect(load)
    layout_b.clicked.connect(lambda: cycle_layout(1))
    stations_b.clicked.connect(open_stations)
    tools_b.clicked.connect(lambda: open_part("drawer", not st["ui"]["drawer"]))
    help_b.clicked.connect(lambda: open_part("explainer", not st["ui"]["explainer"]))

    def turn_off_feature():
        fn = getattr(win, "disable_ghost", None)
        if fn:                                             # the confirm (win.ask) and tab reconcile live in the app
            fn()
    off_b.clicked.connect(turn_off_feature)
    got_it.clicked.connect(lambda: advance_onboarding("next"))

    animate = QTimer(page)                                  # the sweep and the first screen's beat; stops itself
    animate.timeout.connect(animate_step)
    sweeper = QTimer(page)                                  # the SPIRIT BOX hop timer; ensure_sweep starts/stops it
    sweeper.timeout.connect(sweep_tick)
    timer = QTimer(page)
    timer.timeout.connect(tick)

    def sampling_wanted():
        """Whether the one-second reading must run now: always while the tab is shown, and while hidden only
        when a recording, or a playback that is running, still needs each reading (should_sample)."""
        return should_sample(page.isVisible(), st["rec"] is not None, replaying() and st["playing"])

    def pause_sampling():
        """Stop the one-second reading while nothing needs it (the tab is hidden and idle), and let the SPIRIT
        BOX sweep stop too. Never stops it while a recording or a running playback still needs it."""
        if timer.isActive() and not sampling_wanted():
            timer.stop()
            ensure_sweep()                                   # hands the radio back; stops the hop timer

    def resume_sampling():
        """Start the reading again when the tab returns, from a fresh baseline: the history is cleared so the
        hidden gap is not read as an arrival or a stillness result, then one reading is taken at once."""
        if not timer.isActive():
            st["history"], st["radar_prev"] = [], None
            timer.start(int(SAMPLE_SECONDS * 1000))
            tick()

    timer.start(int(SAMPLE_SECONDS * 1000))
    page.ghost_timer = timer
    page.stop_recording = stop_recording
    page.stop = stop_recording              # the window's closeEvent stops the pages it lists (app.closing_listeners)
    # For a driver script or a test on the device: everything as plain data, and the same switches the buttons use.
    page.ghost_state = described            # () -> {"active", "main", "drawer", ..., "tools": {id: reading}}
    page.ghost_set_tool = set_tool          # (tool id, True/False) -> "" or why not
    page.ghost_set_main = make_main         # (tool id)
    page.ghost_layout = cycle_layout        # (direction): step the panel layout FOCUS -> EQUAL -> SOLO -> ...
    page.ghost_cycle = cycle_focus          # (direction): step the big / solo panel on to the next active tool
    page.ghost_open = open_part             # ("drawer" | "explainer" | "expanded", True/False)
    page.ghost_escape = collapse            # what Esc does
    page.ghost_sweeping = lambda: st["sweep"] is not None
    page.ghost_release_sweep = release_sweep
    page.ghost_tick = tick                  # take a reading now
    page.ghost_sound = set_sound            # (True/False): the tick sound, off by default

    def inked(which="board"):
        """Every string one part of the page draws, with where it lands: [{"text", "x", "y", "w", "px", "room",
        "tile"}] in that part's own pixels, for "board", "tools" or "intro". `room` is the width its place
        allows (0 when the place sets none) and `tile` the tool it belongs to. The part is drawn once, off
        screen, to find out; nothing on screen changes."""
        widget = page.ghost_parts[which]
        st["face_cache"].clear()                # so the cached faces' own words are written again, and seen
        st["ink"] = []
        try:
            widget.grab()
        finally:
            out, st["ink"], st["ink_tile"] = st["ink"], None, None
        return out

    def tips(which="board"):
        """{tool id: its tooltip, everything it says whole} for the board's tiles or the TOOLS cards."""
        if which == "tools":
            return {t["id"]: tools_overlay.tip(t["id"]) for t in gt.TOOLS}
        return {r["id"]: tile_tip(r) for r in st["shown"]}

    page.ghost_parts = {"board": board, "tools": tools_overlay, "intro": intro}
    page.ghost_ink = inked                  # ("board" | "tools" | "intro") -> every string drawn and where
    page.ghost_tips = tips                  # ("board" | "tools") -> {tool id: the tooltip's whole text}
    page.ghost_placed = lambda: [(tid, tuple(rect), big) for tid, rect, big in board.placements()]
    page.ghost_cards = lambda: [(t["id"], tuple(rect)) for t, rect in zip(gt.TOOLS, tools_overlay.grid()["cards"])]
    page.ghost_internal = st                # the page's own state, for a driver script or a test to look at
    tick()
    return page



