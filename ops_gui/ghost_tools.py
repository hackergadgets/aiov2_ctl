"""
The Ghost hunt tools: which instruments there are, what each one reads, and which are switched on.

For fun only. Not one of these can detect a ghost or anything else. Each tool turns one real, passive
measurement the app already has into a playful instrument, and each reading carries, all the time, a caption
beginning "Really:" that says what was measured and gives the number.

Nothing here switches anything on. A tool that needs a radio the app is not already running (the software
radio, the Sense page, GPS, a Bluetooth scan) gives a calm prompt instead of a reading and waits. read_sources()
only looks at objects the app already holds; it never asks a radio anything, starts a scan or runs a command.

Nothing that could name a device or place a person is kept: no address, no name, no position. A satellite's
place in the sky is drawn on the screen but left out of a session, because the sky seen at a known time gives
away roughly where the device was.

All of this is plain Python, tested without a screen.
"""
import json
import math
import os

MOST_ACTIVE = 5                 # tools on at once: one main tile and four small ones is what fits 1280x720 legibly
STATE_FILE = "state.json"       # in the ghost folder: which tools are on, which is the main tile, explainer seen
VISITOR_WINDOW = 60.0           # VISITORS counts devices first heard within this many seconds
VISITOR_FULL = 6                # newcomers at which its scale is full
VISITOR_MOST = 2000             # first-heard times kept in memory (never written anywhere)
DISTURBANCE_FULL_DB = 20.0
STATIC_FULL_DB = 12.0
WEAK_DBHZ = 25.0                # a GPS satellite weaker than this counts as a "cold spot"
RECENT_WORDS = 5
HERO = ("This is theatre.", "The numbers are real.", "The ghosts are not.")    # the first screen, one beat each
EXPLAINER = " ".join(HERO)
INTRO_TITLE = "WHAT EACH INSTRUMENT REALLY READS"
INTRO_FOOT = "IT ONLY LISTENS. IT NEVER SWITCHES A RADIO ON. FOR FUN, NOT EVIDENCE."
INTRO_BUTTON = "Begin"
EXPLAINER_MORE = ("Every tool here shows a real, passive measurement the app's radios are already making, "
                  "dressed up. Under each one, always, is a line beginning 'Really:' that says what was "
                  "measured. None of it can detect a ghost or anything else, and a recording is entertainment, "
                  "not evidence of anything. Ghost hunt never switches a radio on by itself.")
# The SPIRIT BOX picks from this list and from nowhere else. It is shown on the tab and in the wiki. The words
# are plain household nouns chosen to mean nothing: no names, no feelings, no answers to a question.
WORDS = ("LAMP", "RIVER", "PAPER", "STONE", "GARDEN", "CLOCK", "BREAD", "TABLE", "CLOUD", "APPLE", "KETTLE",
         "PENCIL", "CARPET", "BUTTON", "LADDER", "MARBLE", "SAUCER", "TURNIP", "BISCUIT", "GRAVEL", "TEAPOT",
         "BUCKET", "PILLOW", "RIBBON", "WALNUT", "SPONGE", "THIMBLE", "BARLEY", "PEBBLE", "SADDLE", "MUFFIN",
         "LENTIL")
NEVER_ON = "Ghost hunt never switches it on by itself."
PROMPTS = {
    "sdr": "Turn on the SDR to use this. " + NEVER_ON,
    "sense": "Open Sense and start watching to use this. " + NEVER_ON,
    "gps": "Turn on GPS and open its tab to use this. " + NEVER_ON,
    "bt": "Open Bluetooth and start a scan to use this. " + NEVER_ON,
}
WAITING = "waiting"
NOTHING_SAYS = "silence"        # mirrors ghost._quiet: the four meters' word when nothing is being received
CALIBRATING_SAYS = "learning the room"   # DISTURBANCE's word while Sense is still learning the calm room
JUMP_THRESHOLD = 0.08           # a reading moving more than this share of its 0-to-1 scale is a jump (mirrors ghost.FLARE)
# The badge an instrument wears while a rail or source it needs is off (the same conditions its calm prompt uses).
BADGE_WAIT = {"sdr": "WAITING FOR SDR", "gps": "WAITING FOR GPS", "sense": "WAITING FOR SENSE",
              "bt": "WAITING FOR BT SCAN"}
# id, name, the face it is drawn with, what it needs that may not be running, a few words for its card on the
# first screen (what it really reads), and one honest sentence
TOOLS = (
    {"id": "energy", "name": "ENERGY", "kind": "flux", "needs": "", "reads": "signal strengths changing",
     "about": "How much the signal strengths already heard are changing."},
    {"id": "presences", "name": "PRESENCES", "kind": "radar", "needs": "", "reads": "how many things are heard",
     "about": "How many things the radios can hear right now."},
    {"id": "arrivals", "name": "ARRIVALS", "kind": "counters", "needs": "", "reads": "what came and what went",
     "about": "Things newly heard and no longer heard in the last minute."},
    {"id": "stillness", "name": "STILLNESS", "kind": "clock", "needs": "", "reads": "time since anything changed",
     "about": "Time since any signal strength last changed."},
    {"id": "visitors", "name": "VISITORS", "kind": "visitors", "needs": "bt",
     "reads": "Bluetooth heard for the first time",
     "about": "Bluetooth devices heard for the first time. Needs a Bluetooth scan."},
    {"id": "disturbance", "name": "DISTURBANCE", "kind": "wobble", "needs": "sense", "reads": "a Wi-Fi link wobbling",
     "about": "How much a Wi-Fi link's strength is wobbling. Needs Sense watching."},
    {"id": "static", "name": "STATIC", "kind": "needle", "needs": "sdr", "reads": "radio noise, not magnetism",
     "about": "Radio noise at the SDR's frequency, not a magnetic field. Needs the SDR on."},
    {"id": "spiritbox", "name": "SPIRIT BOX", "kind": "ticker", "needs": "sdr",
     "reads": "noise picking words off a list",
     "about": "Radio noise picking words from a fixed list; nobody is speaking. Needs the SDR on."},
    {"id": "coldspots", "name": "COLD SPOTS", "kind": "sky", "needs": "gps", "reads": "weak GPS satellites, not cold",
     "about": "GPS satellites with a weak signal, not temperature. Needs GPS."},
)
# What is written inside each instrument's glass. Our own names for the parts; each note says what the face
# shows and, where a face could mislead, that it does not.
FACE_NOTES = {
    "flux": "FLUX LAMPS",
    "radar": "SWEEP: A BLIP'S BEARING IS ARBITRARY. NEAR CENTRE = STRONGER. OUTLINED = STRENGTH JUST CHANGED.",
    "counters": "ONE TICK A SECOND. UP = NEWLY HEARD, DOWN = NO LONGER HEARD.",
    "clock": "STILL FOR",
    "visitors": "FIRST-HEARD LOG",
    "wobble": "WOBBLE OVER THE LAST MINUTE. A FLAT LINE IS A CALM ROOM.",
    "needle": "NOISE NEEDLE: RADIO NOISE, NOT A MAGNETIC FIELD.",
    "ticker": "LIST DIAL: THE NOISE POINTS AT ONE OF THESE WORDS",
    "sky": "SKY DOME: A BOXED SATELLITE IS A WEAK ONE",
    "sky-unplaced": "SKY DOME: PLACES IN THE SKY ARE NOT RECORDED, ORDER ONLY",
}
IDS = tuple(t["id"] for t in TOOLS)
BY_ID = {t["id"]: t for t in TOOLS}
FIRST_FOUR = IDS[:4]            # the original meters; a version 1 session replays as exactly these
SAYS = {
    "visitors": ("no new callers", "a new caller", "several new callers", "a rush of new callers"),
    "disturbance": ("the air is steady", "a ripple", "a disturbance", "a strong disturbance"),
    "static": ("quiet static", "a little hiss", "rising static", "loud static"),
    "coldspots": ("a clear sky", "a cool patch", "cold patches", "a cold sky"),
}


def tool(tool_id):
    return BY_ID.get(tool_id)


def needs_sources(active):
    """Whether any tool that is on needs read_sources() at all (the Sense page, the SDR or GPS)."""
    return any(BY_ID[i]["needs"] in ("sense", "sdr", "gps") for i in active if i in BY_ID)


def hardware_needs(active):
    """The exclusive radios the active tools need kept running, as a set, subset of {"sdr", "gps"}.
    The app holds those engines open while a Ghost tool needs them, rather than only while the SDR
    or GPS tab itself is showing."""
    return {BY_ID[i]["needs"] for i in active if i in BY_ID and BY_ID[i]["needs"] in ("sdr", "gps")}


# ---- which tools are on (kept in the ghost folder)
def default_state():
    return {"active": list(FIRST_FOUR), "main": FIRST_FOUR[0], "explained": False, "sound": False}


def normalise(state):
    """A sound state whatever a file held: known tools only, each once, at most MOST_ACTIVE, at least one, and
    a main tile that is one of them."""
    state = state if isinstance(state, dict) else {}
    active = []
    for i in state.get("active") if isinstance(state.get("active"), list) else list(FIRST_FOUR):
        if isinstance(i, str) and i in BY_ID and i not in active:
            active.append(i)
    active = active[:MOST_ACTIVE] or [FIRST_FOUR[0]]
    main = state.get("main")
    return {"active": active, "main": main if isinstance(main, str) and main in active else active[0],
            "explained": state.get("explained") is True, "sound": state.get("sound") is True}


def wants_tick(state, jumped_ids, replaying=False):
    """Whether to sound one soft tick now: only when the tick sound has been switched on (it is off unless
    asked for), a live reading has just jumped, and this is not a replay. Never more than one a reading."""
    return bool(state.get("sound") is True and jumped_ids and not replaying)


def sound_label(state):
    return f"Tick sound: {'on' if state.get('sound') is True else 'off'}  (M)"


def toggle(state, tool_id):
    """Switch a tool on or off. Returns (state, words): the words say why nothing changed, or are empty."""
    state = normalise(state)
    if tool_id not in BY_ID:
        return state, "There is no such tool."
    active = list(state["active"])
    if tool_id in active:
        if len(active) == 1:
            return state, "One tool always stays on."
        active.remove(tool_id)
    else:
        if len(active) >= MOST_ACTIVE:
            return state, f"{MOST_ACTIVE} tools at once is the most that fits. Switch one off first."
        active.append(tool_id)
    return normalise(dict(state, active=active)), ""


def set_main(state, tool_id):
    """Make a tool that is on the main tile; the old main tile becomes a small one in its place."""
    state = normalise(state)
    if tool_id in state["active"] and tool_id != state["main"]:
        active = list(state["active"])
        a, b = active.index(tool_id), active.index(state["main"])
        active[a], active[b] = active[b], active[a]
        return dict(state, active=active, main=tool_id)
    return state


def minis(state):
    """The tools on the small tiles, in order."""
    return [i for i in state["active"] if i != state["main"]]


def tapped(state, ui, what):
    """A tap on the dashboard: a small tile (its number) becomes the main one; the main tile grows to fill the
    dashboard, or shrinks back. Returns (state, ui)."""
    small = minis(state)
    if what == "main":
        return state, dict(ui, expanded=not ui.get("expanded") and bool(small))
    if isinstance(what, int) and not isinstance(what, bool) and 0 <= what < len(small) and not ui.get("expanded"):
        return set_main(state, small[what]), ui
    return state, ui


def escape(ui):
    """What Esc closes, innermost first: the explainer, the session list, the TOOLS drawer, then an expanded
    main tile. Returns (ui, whether anything was closed)."""
    for key in ("explainer", "sessions", "drawer", "expanded"):
        if ui.get(key):
            return dict(ui, **{key: False}), True
    return ui, False


def load_state(folder, read=None):
    """The saved state from the ghost folder, or the default when there is none or it cannot be read."""
    try:
        if read is not None:
            text = read(os.path.join(folder, STATE_FILE))
        else:
            with open(os.path.join(folder, STATE_FILE), encoding="utf-8") as f:
                text = f.read(65536)
        return normalise(json.loads(text))
    except (OSError, ValueError, TypeError):
        return default_state()


def save_state(folder, state):
    """Write the state, readable only by this user (0600). True when it was written; a failure is not an error
    worth stopping for."""
    path = os.path.join(folder, STATE_FILE)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(normalise(state), sort_keys=True) + "\n")
        os.chmod(path + ".new", 0o600)
        os.replace(path + ".new", path)
        return True
    except OSError:
        return False


# ---- reading what the app already holds (read only)
def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def noise_floor(spectrum):
    """The noise floor of a spectrum in its own (uncalibrated) dB: the level a fifth of its bins are under.
    None when there is nothing to measure."""
    levels = sorted(float(v) for v in spectrum or () if number(v))
    return levels[int(len(levels) * 0.2)] if levels else None


def noise_seed(spectrum):
    """A whole number made from every bin of a spectrum's noise, in hundredths of a dB. The same spectrum always
    gives the same number; the next one, being noise, gives another. This and nothing else picks the SPIRIT
    BOX's word."""
    return sum(int(round(abs(float(v)) * 100)) for v in spectrum or () if number(v))


def read_sources(win):
    """What the extra tools need, from objects the app already holds: {"sense", "sdr", "gps"}, each None when
    that thing is not running. Read only, the way screensaver.read_heard reaches the other pages: nothing is
    started, switched, tuned or asked of a radio. The SDR's spectrum is only there while the app itself has the
    SDR running, and only its noise floor and a number made from its noise are taken from it."""
    out = {"sense": None, "sdr": None, "gps": None}
    try:
        page = getattr(getattr(win, "wifi_panel", None), "sense", None)
        timer = getattr(page, "timer", None)
        engine = getattr(page, "engine", None)
        if engine is not None and timer is not None and timer.isActive():
            db = float(getattr(engine, "db", 0.0) or 0.0)
            out["sense"] = {"db": db if math.isfinite(db) else 0.0, "state": str(getattr(engine, "state", "")),
                            "links": len(getattr(engine, "links", None) or ())}
    except Exception:
        pass
    try:
        panel = (getattr(win, "pages", None) or {}).get("SDR")
        engine = getattr(panel, "sdr", None)                # the engine the SDR page holds; None while it is off
        spectrum = getattr(engine, "spectrum", None) if engine is not None else None
        floor = noise_floor(spectrum)
        mhz = getattr(engine, "freq_mhz", None)
        if floor is not None and number(mhz):
            out["sdr"] = {"floor": floor, "seed": noise_seed(spectrum), "mhz": float(mhz)}
    except Exception:
        pass
    try:
        gps = getattr(win, "gps_widget", None)
        live = getattr(gps, "live", None)
        sky = getattr(live, "sky", None) or getattr(gps, "sky", None)
        sats = [[s.get("az") if number(s.get("az")) else None, s.get("el") if number(s.get("el")) else None,
                 float(s["ss"])]
                for s in getattr(sky, "sats", None) or ()
                if isinstance(s, dict) and number(s.get("ss")) and s["ss"] > 0]
        if sats:
            out["gps"] = {"sats": sats, "live": getattr(live, "gps", None) is not None}
    except Exception:
        pass
    return out


# ---- readings
def _says(tool_id, value):
    words = SAYS[tool_id]
    return words[min(len(words) - 1, int(max(0.0, min(1.0, value)) * len(words)))]


def make(tool_id, value, says, really, short, readout, data=None, unsure=False, state="ok", why=""):
    """One tool's reading, as the dashboard draws it and a session keeps it. `short` is the concise, COMPLETE
    honest caption shown on both the mini and the main tile; `why` is an optional extra sentence the main tile
    may append when there is room; `really` is the long caption kept for the explainer and for a session."""
    value = 0.0 if not number(value) else max(0.0, min(1.0, float(value)))
    return {"id": tool_id, "name": BY_ID[tool_id]["name"], "value": round(value, 3), "says": says,
            "really": really, "short": short, "why": why, "readout": readout, "state": state,
            "unsure": bool(unsure), "data": data or {}}


def prompt(tool_id):
    """The calm prompt a tool shows while what it needs is not running. It still says what is really going on.
    The full prompt now fits a tile, so the short caption is the whole honest line (no trimmed variant)."""
    words = PROMPTS[BY_ID[tool_id]["needs"]]
    really = "Really: nothing is being measured. " + words
    return make(tool_id, 0.0, WAITING, really, really, "--", state="prompt")


def ported(meter, detail=None, blips=None):
    """One of the four original meters as a tool reading. `detail` holds its real numbers for the big readout
    and the short caption; without it (an old session) the meter's own words are used."""
    tool_id = str(meter.get("name", "")).lower()
    detail = detail or {}
    really = str(meter.get("really", ""))
    quiet = not detail or not really.startswith("Really: ") or meter.get("says") == "silence"
    readout, short, why, data, unsure = str(meter.get("says", "")), really, "", {}, False
    if quiet:                                           # nothing is being received: one honest concise line
        short = "Really: nothing is being received by the app's radios, so there is nothing to measure."
    if tool_id == "presences":
        data = {"heard": blips or {}}
    if not quiet and tool_id == "energy":
        readout = f"{detail['db']:.1f} dB"
        short = (f"Really: signal strengths changed {detail['db']:.1f} dB on average over the last "
                 f"{detail['window']:g} s. Ordinary radio fading and interference.")
        why = "A transmitter changing power, or anything moving near a radio path, causes this."
    elif not quiet and tool_id == "presences":
        counts = detail.get("counts") or {}
        readout = str(detail["total"])
        short = (f"Really: {detail['total']} things heard now: {counts.get('wifi', 0)} Wi-Fi, "
                 f"{counts.get('bt', 0)} Bluetooth, {counts.get('mesh', 0)} mesh, {counts.get('gps', 0)} GPS. "
                 f"Radio devices, not people.")
        why = "The radar draws at most 12 per source. A blip's bearing is arbitrary."
    elif not quiet and tool_id == "arrivals":
        readout = f"+{detail['came']} -{detail['went']}"
        short = (f"Really: {detail['came']} newly heard, {detail['went']} no longer heard, compared with "
                 f"{detail['span']:.0f} s ago. Devices in and out of range.")
        why = "Also devices switching on and off. Each second compares now with then."
        data = {"came": detail["came"], "went": detail["went"]}
    elif not quiet and tool_id == "stillness":
        unsure = not detail["sure"]
        readout = ("" if detail["sure"] else ">") + _clock(detail["seconds"])
        if detail["sure"]:
            short = (f"Really: {detail['seconds']:.0f} s since any signal changed by more than "
                     f"{detail['threshold']:g} dB or the number heard changed.")
            why = "Radio signals rarely stay this steady for long."
        else:
            short = (f"Really: at least {detail['seconds']:.0f} s since any signal changed by more than "
                     f"{detail['threshold']:g} dB or the number heard changed. History starts there.")
            why = "Only the last 70 s are remembered."
        data = {"seconds": round(detail["seconds"], 1)}
    return make(tool_id, meter.get("value", 0.0), str(meter.get("says", "")), really, short, readout, data,
                unsure, why=why)


def _clock(seconds):
    s = max(0, int(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def new_memory():
    """What the tools remember between readings. In memory only; never written anywhere."""
    return {"first": {}, "seen_once": False, "floor": {}, "words": [], "seed": None}


def visitors(bt_ids, memory, now, window=VISITOR_WINDOW):
    """VISITORS: Bluetooth devices heard for the first time. `bt_ids` is the set of Bluetooth ids heard now
    (None when the Bluetooth page is not there). The ids stay in memory to tell a newcomer from one already
    known; they are never shown or written. What was already there at the first reading is not a newcomer."""
    if bt_ids is None:
        return prompt("visitors")
    first = memory["first"]
    for i in bt_ids:
        if i not in first:
            first[i] = now if memory["seen_once"] else None
    memory["seen_once"] = True
    while len(first) > VISITOR_MOST:
        del first[next(iter(first))]
    ages = sorted(now - t for t in first.values() if t is not None and 0 <= now - t <= window)
    total = sum(1 for t in first.values() if t is not None)
    n = len(ages)
    return make("visitors", n / VISITOR_FULL, _says("visitors", n / VISITOR_FULL),
                f"Really: {n} Bluetooth {'device' if n == 1 else 'devices'} heard for the first time in the last "
                f"{window:g} s ({total} since this tab opened). A phone or earphones switching on or coming into "
                f"range does this, and so does a device changing its random address, which many do every few "
                f"minutes. It only counts while the Bluetooth page is scanning.",
                f"Really: {n} Bluetooth {'device' if n == 1 else 'devices'} first heard in the last {window:g} s. "
                f"Often a known device with a new random address.",
                f"{n} new", {"ages": [round(a, 1) for a in ages[:12]], "window": window},
                why=f"{total} since this tab opened. It only counts while Bluetooth is scanning.")


def disturbance(sense):
    """DISTURBANCE: how much the Wi-Fi link the Sense page is watching wobbles, only while Sense is running."""
    if not sense:
        return prompt("disturbance")
    if sense.get("state") == "calibrating":
        really = ("Really: the Sense page is still learning how steady the Wi-Fi signal is when the room is "
                  "calm, so there is no reading yet.")
        short = "Really: no reading yet. Sense is still learning how steady the Wi-Fi signal is in a calm room."
        return make("disturbance", 0.0, CALIBRATING_SAYS, really, short, "--", unsure=True)
    db, links = max(0.0, float(sense.get("db") or 0.0)), int(sense.get("links") or 0)
    k = db / DISTURBANCE_FULL_DB
    return make("disturbance", k, _says("disturbance", k),
                f"Really: the Wi-Fi signal strength the Sense page is watching is wobbling {db:.1f} dB over its "
                f"learned calm level ({links} {'link' if links == 1 else 'links'}). Anything moving near the "
                f"radio path, a microwave oven, or the router changing power all do this.",
                f"Really: Wi-Fi signal wobble on {links} watched {'link' if links == 1 else 'links'}, {db:.1f} dB "
                f"above the learned calm level. Not a movement reading.",
                f"{db:.1f} dB", {"db": round(db, 1), "links": links},
                why="Movement near the radio path, a microwave oven or the router changing power all do this.")


def _band(mhz):
    return f"{mhz:.3f}"


def static(sdr, memory):
    """STATIC: how far the SDR's noise floor stands above the quietest it has been at this frequency since the
    tab opened. Radio noise, not a magnetic field; only while the app already has the SDR running."""
    if not sdr:
        return prompt("static")
    key = _band(sdr["mhz"])
    low = min(memory["floor"].get(key, sdr["floor"]), sdr["floor"])
    memory["floor"] = {key: low}                        # another frequency has another floor: start again there
    rise = sdr["floor"] - low
    k = rise / STATIC_FULL_DB
    return make("static", k, _says("static", k),
                f"Really: radio noise at {key} MHz, not a magnetic field. The noise floor is {rise:.1f} dB above "
                f"the quietest heard here since this tab opened (the scale is not calibrated). Chargers, "
                f"screens, motors and nearby transmitters all raise it.",
                f"Really: SDR radio noise at {key} MHz, {rise:.1f} dB above its quietest since this tab opened. "
                f"Uncalibrated; not magnetism.",
                f"+{rise:.1f} dB", {"rise": round(rise, 1), "mhz": round(sdr["mhz"], 3)},
                why="Chargers, screens, motors and nearby transmitters all raise it.")


def pick(seed, words=WORDS):
    """(word, number 0 to 99) for a noise number: the list is fixed and visible, the noise only points into it."""
    return words[seed % len(words)], (seed // len(words)) % 100


def spiritbox(sdr, memory):
    """SPIRIT BOX: the SDR's noise picking a word from WORDS and a number, only while the app already has the
    SDR running. Random noise pointing into a list; nobody is speaking."""
    if not sdr:
        return prompt("spiritbox")
    word, n = pick(sdr["seed"])
    if sdr["seed"] != memory["seed"]:                   # a new spectrum: a new pick
        memory["seed"] = sdr["seed"]
        memory["words"] = (memory["words"] + [word])[-RECENT_WORDS:]
    key = _band(sdr["mhz"])
    return make("spiritbox", 0.0, "the noise landed on " + word.lower(),      # no needle: there is no level to show
                f"Really: random radio noise at {key} MHz picking from a list of {len(WORDS)} words; nobody is "
                f"speaking. The word and the number ({n}) are whatever the noise happened to point at, so they "
                f"mean nothing.",
                f"Really: radio noise picked {word} and {n:02d} from a fixed list of {len(WORDS)} words. "
                f"Random; nobody is speaking.",
                f"{word} {n:02d}", {"word": word, "number": n, "index": WORDS.index(word),
                                    "recent": list(memory["words"]),
                                    "mhz": round(sdr["mhz"], 3)},
                why="The word and number are whatever the noise pointed at, so they mean nothing.")


def coldspots(gps):
    """COLD SPOTS: the GPS satellites with a weak signal, on a map of the sky. Cold means weak, not temperature.
    When the GPS page is not receiving now, the sky it last held is shown, marked as not live."""
    if not gps or not gps.get("sats"):
        return prompt("coldspots")
    sats = gps["sats"]
    weak = sum(1 for s in sats if s[2] < WEAK_DBHZ)
    live = bool(gps.get("live"))
    k = weak / len(sats)
    stale = "" if live else " This is the sky as the GPS tab last saw it, not live."
    if live:
        short = (f"Really: weak GPS satellites, {weak} of {len(sats)} heard (under {WEAK_DBHZ:g} dB-Hz). "
                 f"'Cold' means a weak signal, not temperature.")
    else:
        short = (f"Really: weak GPS satellites, {weak} of {len(sats)} when GPS last reported (under "
                 f"{WEAK_DBHZ:g} dB-Hz). Not live; not temperature.")
    return make("coldspots", k, _says("coldspots", k),
                f"Really: {len(sats)} GPS {'satellite' if len(sats) == 1 else 'satellites'} heard; {weak} "
                f"{'is' if weak == 1 else 'are'} weak (under {WEAK_DBHZ:g} dB-Hz). A weak one usually has a "
                f"building, a tree, a wall or you between it and the aerial. Cold here means a weak satellite "
                f"signal, not temperature.{stale}",
                short,
                f"{weak} of {len(sats)}", {"sats": [[s[0], s[1], round(s[2], 1)] for s in sats], "live": live},
                unsure=not live, why="A weak one usually has a building, a tree, a wall or you in the way.")


def readings(active, meters, details, heard, bt_ids, sources, memory, now):
    """The readings of the tools that are on, in order. `meters` are the four original meters and `details`
    their real numbers ({NAME: {...}}), `heard` is {source: [strength 0 to 1]} for the radar, `bt_ids` the
    Bluetooth ids heard now (memory only), and `sources` is read_sources()."""
    by_name = {m["name"]: m for m in meters}
    sources = sources or {}
    out = []
    for tool_id in active:
        if tool_id in FIRST_FOUR:
            name = BY_ID[tool_id]["name"]
            out.append(ported(by_name[name], (details or {}).get(name), heard))
        elif tool_id == "visitors":
            out.append(visitors(bt_ids, memory, now))
        elif tool_id == "disturbance":
            out.append(disturbance(sources.get("sense")))
        elif tool_id == "static":
            out.append(static(sources.get("sdr"), memory))
        elif tool_id == "spiritbox":
            out.append(spiritbox(sources.get("sdr"), memory))
        elif tool_id == "coldspots":
            out.append(coldspots(sources.get("gps")))
    return out


# ---- what a session keeps of a reading, and what comes back from one
def _safe_data(tool_id, data):
    """Only the plain numbers each tool's picture needs, whatever was handed in or found in a file. Satellites
    keep their strength but not their place in the sky. The SPIRIT BOX keeps a word only if it is on the list."""
    data = data if isinstance(data, dict) else {}

    def num(key, lo=-1e9, hi=1e9):
        v = data.get(key)
        return max(lo, min(hi, float(v))) if number(v) else None

    def nums(values, most=64):
        return [round(float(v), 1) for v in (values if isinstance(values, (list, tuple)) else ()) if number(v)][:most]

    out = {}
    if tool_id == "presences":
        heard = data.get("heard") if isinstance(data.get("heard"), dict) else {}
        out["heard"] = {k: [round(max(0.0, min(1.0, float(v))), 3) for v in heard[k] if number(v)][:12]
                        for k in ("wifi", "bt", "mesh", "gps") if isinstance(heard.get(k), (list, tuple))}
    elif tool_id == "arrivals":
        for key in ("came", "went"):
            if num(key) is not None:
                out[key] = int(num(key, 0, 100000))
    elif tool_id == "stillness":
        if num("seconds") is not None:
            out["seconds"] = round(num("seconds", 0, 1e7), 1)
    elif tool_id == "visitors":
        out["ages"] = nums(data.get("ages"), 12)
        out["window"] = num("window", 1, 3600) or VISITOR_WINDOW
    elif tool_id == "disturbance":
        if num("db") is not None:
            out["db"], out["links"] = round(num("db", 0, 200), 1), int(num("links", 0, 100) or 0)
    elif tool_id == "static":
        if num("rise") is not None and num("mhz") is not None:
            out["rise"], out["mhz"] = round(num("rise", 0, 200), 1), round(num("mhz", 0, 1e5), 3)
    elif tool_id == "spiritbox":
        if data.get("word") in WORDS and num("number") is not None:
            out["word"], out["number"] = data["word"], int(num("number", 0, 99))
            out["index"] = WORDS.index(data["word"])          # worked out from the word, never taken from a file
            out["recent"] = [w for w in (data.get("recent") if isinstance(data.get("recent"), list) else ())
                             if w in WORDS][-RECENT_WORDS:]
            if num("mhz") is not None:
                out["mhz"] = round(num("mhz", 0, 1e5), 3)
    elif tool_id == "coldspots":
        sats = data.get("sats") if isinstance(data.get("sats"), list) else []
        out["sats"] = [[None, None, round(float(s[2]), 1)] for s in sats
                       if isinstance(s, (list, tuple)) and len(s) == 3 and number(s[2])][:64]
        out["live"] = data.get("live") is True
    return out


def for_session(reading):
    """A reading as a session line keeps it: its words and numbers, and only the safe part of its picture."""
    return clean(reading)


def clean(reading):
    """A sound reading from whatever a session file held, or None for one that is no tool at all. The words are
    kept as the file has them (they are the app's own, written with the reading), cut to a sensible length."""
    if not isinstance(reading, dict) or reading.get("id") not in BY_ID:
        return None
    tool_id = reading["id"]

    def words(key, most):
        return str(reading.get(key, ""))[:most] if isinstance(reading.get(key, ""), str) else ""
    really = words("really", 600)
    out = make(tool_id, reading.get("value"), words("says", 80), really, words("short", 200) or really,
               words("readout", 24), _safe_data(tool_id, reading.get("data")), reading.get("unsure") is True,
               "prompt" if reading.get("state") == "prompt" else "ok", why=words("why", 200))
    if tool_id == "spiritbox" and out["state"] == "ok" and "word" not in out["data"]:
        return prompt(tool_id)                           # a word that is not on the list is never shown
    return out


def from_record(tools, meters):
    """The tool readings a replayed line shows. A version 2 line holds them; a version 1 line holds only the
    four original meters, so it replays as exactly those four."""
    found = [r for r in (clean(t) for t in tools or ()) if r is not None]
    seen, out = set(), []
    for r in found:
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(r)
    if out:
        return out[:MOST_ACTIVE]
    return [ported(m) for m in meters]


def shown_state(state, shown):
    """The tiles for a set of readings: the saved main tile when it is among them, else the first."""
    ids = [r["id"] for r in shown]
    main = state["main"] if state["main"] in ids else (ids[0] if ids else state["main"])
    return {"active": ids, "main": main, "explained": state.get("explained", False),
            "sound": state.get("sound", False)}


def describe(state, ui, shown, recording, replaying):
    """Everything about the tab as plain data, for a driver script or a test: which tools are on, which is the
    main tile, what is open, and each tool's reading."""
    return {"active": list(state["active"]), "main": state["main"], "explained": state["explained"],
            "drawer": bool(ui.get("drawer")), "explainer": bool(ui.get("explainer")),
            "expanded": bool(ui.get("expanded")), "sessions": bool(ui.get("sessions")),
            "recording": bool(recording), "replaying": bool(replaying), "sound": state.get("sound") is True,
            "tools": {r["id"]: {k: r[k] for k in ("name", "value", "says", "really", "short", "readout", "state",
                                                  "unsure")} for r in shown}}


CARD_NEEDS = {"": "ALWAYS READY", "bt": "NEEDS A BLUETOOTH SCAN", "sense": "NEEDS SENSE WATCHING",
              "sdr": "NEEDS THE SDR ON", "gps": "NEEDS GPS"}
# Tools whose face is the data itself and so fill a main tile's whole well, with no separate reading column.
FULL_FACE = ("disturbance", "visitors", "spiritbox")
# Which read_sources() key tells whether what a tool needs is running. Bluetooth is not one of them (a scan is
# not held in read_sources), so VISITORS can only say what it needs, not whether it is running.
NEED_SOURCE = {"sdr": "sdr", "gps": "gps", "sense": "sense", "bt": None}


def full_face(tool_id):
    """Whether a tool's main tile fills its well with one face (no left-face / right-reading-column split)."""
    return tool_id in FULL_FACE


# ---- state badges and the direction of a jump (pure decisions; the tab only draws what these return)
def badge(reading, replaying=False):
    """The badge label for an instrument's CURRENT state, or None when there is nothing to flag. It reads only
    the reading's own real state, never a jump (the JUMPED chip is a separate, direction-aware thing). Honest:
    every label names something true of this reading. In a replay the 'LAST KNOWN GPS' flag is dropped, since
    the REPLAY mark already says nothing on screen is live."""
    if not isinstance(reading, dict):
        return None
    tool_id = reading.get("id")
    if tool_id not in BY_ID:
        return None
    if reading.get("state") == "prompt":            # a rail or source it needs is off: it is waiting for that
        return BADGE_WAIT.get(BY_ID[tool_id]["needs"])
    said = reading.get("says")
    data = reading.get("data") if isinstance(reading.get("data"), dict) else {}
    if tool_id == "disturbance" and said == CALIBRATING_SAYS:
        return "CALIBRATING"
    if tool_id == "coldspots" and not replaying and data.get("live") is False:
        return "LAST KNOWN GPS"
    if tool_id == "stillness" and reading.get("unsure") is True:
        return "AT LEAST"
    if tool_id in FIRST_FOUR and said == NOTHING_SAYS:
        return "NOTHING HEARD"
    return None


def jump_dir(old, new, thr=JUMP_THRESHOLD):
    """"UP" / "DOWN" / None for a reading that moved more than `thr` of its 0-to-1 scale since the last one.
    Pure: the direction of a REAL change only, never invented; a non-number either side gives None."""
    if not number(old) or not number(new):
        return None
    diff = float(new) - float(old)
    if diff > thr:
        return "UP"
    if diff < -thr:
        return "DOWN"
    return None


def running(needs, sources):
    """Whether what a tool needs is running now, from read_sources() only (read-only). True for a tool that
    needs nothing; None when it cannot be told (a Bluetooth scan is not in read_sources)."""
    if needs == "":
        return True
    key = NEED_SOURCE.get(needs)
    if key is None:
        return None
    return (sources or {}).get(key) is not None


def needs_chip(tool_id, sources):
    """The read-only needs chip on a TOOLS card: (words, ready). 'ALWAYS READY' for a tool that needs nothing,
    else what it needs and, where read_sources can tell, whether that is RUNNING or NOT RUNNING."""
    needs = BY_ID[tool_id]["needs"]
    base = CARD_NEEDS[needs]
    run = running(needs, sources)
    if needs == "":
        return base, True
    if run is None:
        return base, False
    return f"{base}  {'RUNNING' if run else 'NOT RUNNING'}", bool(run)


def cards():
    """The first screen's cards, one for each tool: (NAME, what it really reads, what it needs). A few words
    each, not sentences."""
    return [(t["name"], t["reads"].upper(), CARD_NEEDS[t["needs"]]) for t in TOOLS]


NEEDS_WORDS = {"": "", "bt": "needs a Bluetooth scan", "sense": "needs Sense watching", "sdr": "needs the SDR on",
               "gps": "needs GPS"}


def drawer_label(tool_id, on):
    """A tool's line in the TOOLS drawer: whether it is on, its name, and what it needs that may not be running."""
    t = BY_ID[tool_id]
    needs = NEEDS_WORDS[t["needs"]]
    return f"{'[ON] ' if on else '[  ] '}{t['name']}" + (f"   ({needs})" if needs else "")



