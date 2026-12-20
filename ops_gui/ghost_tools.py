"""
The Ghost hunt tools: which instruments there are, what each one reads, and which are switched on.

For fun only. Not one of these can detect a ghost or anything else. Each tool turns one real, passive
measurement the app already has into a playful instrument, and each reading carries, all the time, a caption
beginning "Really:" that says what was measured and gives the number.

Nothing here switches a radio on by itself. A tool that needs a radio the app is not already running (the
software radio, the Sense page, GPS, a Bluetooth scan) gives a calm prompt instead of a reading and waits. For
the SDR and GPS rails the app asks once, with its usual rail question, and switches the rail only on a yes. One tool, the
SPIRIT BOX, does sweep (tune) a software radio you have already started yourself, to catch a real FM station; it
never switches the radio on by itself, and it hands the radio back untouched when you leave. read_sources() only
looks at objects the app already holds; it never asks a radio anything, starts a scan or runs a command.

Nothing that could name a device or place a person is kept: no address, no name, no position. A satellite's
place in the sky is drawn on the screen but left out of a session, because the sky seen at a known time gives
away roughly where the device was.

All of this is plain Python, tested without a screen.
"""
import json
import math
import os
from collections import namedtuple

from .radio_snapshot import noise_floor

MOST_ACTIVE = 5                 # tools on at once: one main tile and four small ones is what fits 1280x720 legibly
STATE_FILE = "state.json"       # in the ghost folder: which tools are on, which is the main tile, explainer seen
LAYOUT_MODES = ("focus", "equal", "solo")   # how the active panels are arranged on the board, cycled with [L]:
#   focus  one big panel (the main tile) with the rest as small tiles down the right - today's look
#   equal  every active panel the same size, in a near-square grid (four make a 2x2)
#   solo   one big panel at a time, full-face; which one is the main tile, cycled forwards
VISITOR_WINDOW = 60.0           # VISITORS counts devices first heard within this many seconds
VISITOR_FULL = 6                # newcomers at which its scale is full
VISITOR_MOST = 2000             # first-heard times kept in memory (never written anywhere)
DISTURBANCE_FULL_DB = 20.0
STATIC_FULL_DB = 12.0
STATIC_FLOORS_MOST = 512        # frequencies STATIC remembers a quietest floor for
STATIC_SWEEP_NOTE = ("The SPIRIT BOX is sweeping, so each reading is compared with the quietest heard within "
                     "about 1 MHz of it.")
WEAK_DBHZ = 25.0                # a GPS satellite weaker than this counts as a "cold spot"
RECENT_WORDS = 5
HERO = ("This is theatre.", "The numbers are real.", "The ghosts are not.")    # the first screen, one beat each
EXPLAINER = " ".join(HERO)
INTRO_TITLE = "WHAT EACH INSTRUMENT REALLY READS"
INTRO_FOOT = "IT ONLY LISTENS. IT NEVER SWITCHES A RADIO ON WITHOUT ASKING. FOR FUN, NOT EVIDENCE."
INTRO_BUTTON = "Begin"
EXPLAINER_MORE = ("Every tool here shows a real, passive measurement the app's radios are already making, "
                  "dressed up. Under each one, always, is a line beginning 'Really:' that says what was "
                  "measured. None of it can detect a ghost or anything else, and a recording is entertainment, "
                  "not evidence of anything. Ghost hunt never switches a radio on by itself: it asks first. The one tool that sweeps a "
                  "radio tunes only once you have started it.")
NEVER_ON = "Ghost hunt never switches it on by itself."
# ---- the SPIRIT BOX sweep: a real ghost box. It sweeps (tunes) a software radio you started yourself across
# the FM broadcast band, and holds briefly on a landed frequency that carries a live station (a real signal,
# not dead air), playing that real audio fragment. No speech-to-text; it catches a station, never a voice. The
# decision logic below is pure and unit-tested; the ghost tab issues the engine's own public methods from it.
FM_LOW, FM_HIGH, FM_SPACING = 87.5, 108.0, 0.1   # the FM broadcast band, in MHz, and the channel raster
SWEEP_SAMPLE_RATE = 2_400_000       # the engine's sample rate: the audio-offset span is this wide around centre
SWEEP_MARGIN = 0.90                 # a cheap within-span hop stays inside this fraction of half the sample rate
SNR_HOLD = 8.0                     # dB: spectrum SNR a landed frequency must clear to count as a live station
CH_HOLD = 12.0                      # dB: demodulated-channel SNR it must clear once audio is on
HOLD_NEED = 2                       # consecutive qualifying reads before the box holds (N)
HOLD_SECONDS = 3.0                  # the longest it holds on one station before sweeping on
HOP_SECONDS = 0.3                   # the shortest gap between cheap within-span hops while sweeping
VU_FULL_DB = 40.0                   # the VU/level meter reads full at this spectrum SNR
# The sweep as a spirit box does it: a fixed time on each channel of the band's raster, up or down the dial,
# the sound left running so every step is a short fragment of whatever is there (a station or the hiss between
# stations), and at most a short linger where a real station was caught. All of it is chosen from the SPIRIT
# BOX tile's menu and kept with the other Ghost hunt choices.
SWEEP_RATES_MS = (100, 150, 200, 250, 300, 350)     # time on each channel while sweeping
SWEEP_RATE_DEFAULT_MS = 200
SWEEP_LINGERS_S = (0.0, 1.0, 3.0)                   # longest stay on a caught station; 0 never stops
SWEEP_LINGER_DEFAULT_S = 1.0
SWEEP_TICK_MS = 50                                  # how often the tab looks at the sweep; finer than any rate
SWEEP_EARLY_S = 0.005               # a look this close to a step's time takes it, rather than wait a whole tick
SWEEP_REACH_MHZ = 1.0              # a retune puts the hardware this far ahead, so the whole window is swept
SWEEP_STATION_EVERY_S = 0.3         # the STATIONS measurement is taken no more often than this
SWEEP_WAIT_SAYS = "waiting for the SDR"
KEEP_AUDIO_ON = True                # de-risk switch: keep audio ON throughout and gate by squelch, rather than
#                                     starting/stopping audio per hold (avoids paplay underruns). Flip to False
#                                     to toggle audio per hold. The PARENT tunes this live on the device.
PROMPTS = {
    "sdr": "Turn on the SDR to use this, or say yes if asked. " + NEVER_ON,
    "sense": "Open Sense and start watching to use this. " + NEVER_ON,
    "gps": "Turn on GPS to use this, or say yes if asked. " + NEVER_ON,
    "bt": "Open Bluetooth and start a scan to use this. " + NEVER_ON,
}
WAITING = "waiting"
NOTHING_SAYS = "silence"        # mirrors ghost._quiet: the four meters' word when nothing is being received
CALIBRATING_SAYS = "learning the room"   # DISTURBANCE's word while Sense is still learning the calm room
JUMP_THRESHOLD = 0.08           # a reading moving more than this share of its 0-to-1 scale is a jump (mirrors ghost.FLARE)
# The badge an instrument wears while a rail or source it needs is off (the same conditions its calm prompt uses).
BADGE_WAIT = {"sdr": "WAITING FOR SDR", "gps": "WAITING FOR GPS", "sense": "WAITING FOR SENSE",
              "bt": "WAITING FOR BT SCAN"}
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
    "spiritbox": "SWEEPING THE FM BAND: IT CATCHES A REAL STATION, NOT A VOICE. NOBODY IS SPEAKING TO YOU.",
    "sky": "SKY DOME: A BOXED SATELLITE IS A WEAK ONE",
    "stations": "FM CARRIERS: PEAK ABOVE NOISE AND SWEEP PASSES",
    "signals": "SIGNAL STRENGTH ONLY. HIGHLIGHTED BANDS HAVE CHANGED.",
    "sky-unplaced": "SKY DOME: PLACES IN THE SKY ARE NOT RECORDED, ORDER ONLY",
}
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
    The app holds those engines open while a Ghost tool needs them, rather than only while the SDR or GPS tab
    itself is showing. Tools in NO_AUTOSTART are left out: the SPIRIT BOX must never make the app start the SDR
    for it (it sweeps only a radio you started), so the SDR-off path stays the calm prompt with no auto-start."""
    return {BY_ID[i]["needs"] for i in active
            if i in BY_ID and BY_ID[i]["needs"] in ("sdr", "gps") and i not in NO_AUTOSTART}


def needs_running(active, rail_on):
    """Of the radios the active tools need (hardware_needs), keep only those whose rail is CURRENTLY ON.
    Ghost keeps a running rail alive across tabs but never has the app switch one on for it, so a rail that
    is off - or missing from `rail_on` - is dropped and the tool falls back to its own calm prompt. `rail_on`
    maps a needs name ("sdr"/"gps") to whether that rail is on right now."""
    return {r for r in hardware_needs(active) if rail_on.get(r)}


def offered_needs(active, rail_on, declined=()):
    """The radios an active tool needs whose rail is known to be OFF, for the app to ask about: "Ghost needs
    SDR - turn the SDR rail on?". Nothing is switched without that yes. Every tool counts here, the SPIRIT BOX
    included, because saying yes is you starting the radio. A rail missing from `rail_on` is unknown and is
    not offered; one in `declined` has been refused already and is not asked about again."""
    wanted = {BY_ID[i]["needs"] for i in active if i in BY_ID and BY_ID[i]["needs"] in ("sdr", "gps")}
    return {r for r in wanted if rail_on.get(r) is False and r not in declined}


# ---- which tools are on (kept in the ghost folder)
def default_state():
    return {"active": list(FIRST_FOUR), "main": FIRST_FOUR[0], "explained": False, "sound": False,
            "layout": LAYOUT_MODES[0], "sweep": sweep_config(None)}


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
    layout = state.get("layout")
    return {"active": active, "main": main if isinstance(main, str) and main in active else active[0],
            "explained": state.get("explained") is True, "sound": state.get("sound") is True,
            "layout": layout if layout in LAYOUT_MODES else LAYOUT_MODES[0],
            "sweep": sweep_config(state.get("sweep"))}


def sweep_config(value):
    """The SPIRIT BOX sweep settings, sound whatever a file held: `rate_ms` on each channel (one of
    SWEEP_RATES_MS), `direction` 1 up the dial or -1 down it, and `linger_s`, the longest stay on a caught
    station (one of SWEEP_LINGERS_S)."""
    value = value if isinstance(value, dict) else {}
    rate, linger = value.get("rate_ms"), value.get("linger_s")
    return {"rate_ms": rate if type(rate) is int and rate in SWEEP_RATES_MS else SWEEP_RATE_DEFAULT_MS,
            "direction": -1 if value.get("direction") == -1 else 1,
            "linger_s": float(linger) if type(linger) in (int, float) and linger in SWEEP_LINGERS_S
            else SWEEP_LINGER_DEFAULT_S}


def sweep_adjust(config, item_id):
    """The settings after one choice from the SPIRIT BOX menu: sweep_faster, sweep_slower (one step along
    SWEEP_RATES_MS, stopping at either end), sweep_reverse, or sweep_linger (on to the next linger, wrapping)."""
    c = sweep_config(config)
    at = SWEEP_RATES_MS.index(c["rate_ms"])
    if item_id == "sweep_faster":
        c["rate_ms"] = SWEEP_RATES_MS[max(0, at - 1)]
    elif item_id == "sweep_slower":
        c["rate_ms"] = SWEEP_RATES_MS[min(len(SWEEP_RATES_MS) - 1, at + 1)]
    elif item_id == "sweep_reverse":
        c["direction"] = -c["direction"]
    elif item_id == "sweep_linger":
        c["linger_s"] = SWEEP_LINGERS_S[(SWEEP_LINGERS_S.index(c["linger_s"]) + 1) % len(SWEEP_LINGERS_S)]
    return c


def linger_text(seconds):
    return "no linger" if seconds <= 0 else f"linger {seconds:g} s"


def sweep_menu(config):
    """The SPIRIT BOX tile's own menu lines, [(id, label)], each label saying what the choice would make it."""
    c = sweep_config(config)
    at = SWEEP_RATES_MS.index(c["rate_ms"])
    items = []
    if at > 0:
        items.append(("sweep_faster", f"Sweep faster ({SWEEP_RATES_MS[at - 1]} ms a channel)"))
    if at < len(SWEEP_RATES_MS) - 1:
        items.append(("sweep_slower", f"Sweep slower ({SWEEP_RATES_MS[at + 1]} ms a channel)"))
    items.append(("sweep_reverse", "Sweep down the dial" if c["direction"] > 0 else "Sweep up the dial"))
    nxt = sweep_adjust(c, "sweep_linger")["linger_s"]
    items.append(("sweep_linger", "On a station: " + linger_text(nxt)))
    return items


def sweep_text(config):
    """The settings in a few words for the instrument's face: '200 MS/CH  UP  LINGER 1 S'."""
    c = sweep_config(config)
    return f"{c['rate_ms']} MS/CH  {'UP' if c['direction'] > 0 else 'DOWN'}  {linger_text(c['linger_s']).upper()}"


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


def layout_of(state):
    """The layout mode a state is in, always one of LAYOUT_MODES (focus when a file held nothing sensible)."""
    mode = state.get("layout") if isinstance(state, dict) else None
    return mode if mode in LAYOUT_MODES else LAYOUT_MODES[0]


def next_layout(mode, direction=1):
    """The next layout mode on from `mode` (wrapping): focus -> equal -> solo -> focus for direction 1."""
    mode = mode if mode in LAYOUT_MODES else LAYOUT_MODES[0]
    return LAYOUT_MODES[(LAYOUT_MODES.index(mode) + int(direction)) % len(LAYOUT_MODES)]


def set_layout(state, mode):
    """A state in the given layout mode (an unknown mode is left as it is)."""
    state = normalise(state)
    return dict(state, layout=mode) if mode in LAYOUT_MODES else state


def cycle_layout(state, direction=1):
    """A state moved on to the next layout mode."""
    return set_layout(state, next_layout(layout_of(state), direction))


def cycle_main(state, direction=1):
    """Move the big/solo panel on to the next (direction 1) or previous (-1) active tool, wrapping. Unlike
    set_main it does not reorder the active tools, so repeated cycling walks the active set in a steady loop."""
    state = normalise(state)
    active = state["active"]
    if len(active) <= 1:
        return state
    return dict(state, main=active[(active.index(state["main"]) + int(direction)) % len(active)])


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


def read_sources(win):
    """Read the held radio data used by Ghost’s SDR, GPS and Sense tools."""
    from . import radio_snapshot
    return radio_snapshot.ghost_sources(radio_snapshot.capture(win, include=("sense", "sdr", "gps")))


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
        data = {"db": round(float(detail["db"]), 1), "full": round(float(detail.get("full", 6.0)), 1)}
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


def static(sdr, memory, sweeping=False):
    """STATIC: how far the SDR's noise floor stands above the quietest it has been at this frequency since the
    tab opened. Radio noise, not a magnetic field; only while the app already has the SDR running.

    Another frequency has another floor, so the quietest is remembered for each frequency (the most recent
    STATIC_FLOORS_MOST of them). It used to be forgotten whenever the frequency changed, which made STATIC
    start again at every hop of a SPIRIT BOX sweep and read +0.0 dB for as long as the sweep ran.

    `sweeping` says the SPIRIT BOX is moving the radio now. A sweep is on a different channel at every
    reading, so a floor for each exact frequency would take minutes to have anything to compare with. While it
    sweeps, the quietest is kept for each whole megahertz of the dial instead (the floor is measured across the
    whole captured spectrum, wider than that), and the caption says so plainly."""
    if not sdr:
        return prompt("static")
    key = _band(sdr["mhz"])
    near = int(float(sdr["mhz"]) + 0.5)
    where = f"near {near} MHz" if sweeping else f"at {key} MHz"
    slot = f"~{near}" if sweeping else key
    floors = memory["floor"] if isinstance(memory.get("floor"), dict) else {}
    low = min(floors.get(slot, sdr["floor"]), sdr["floor"])
    floors.pop(slot, None)
    floors[slot] = low                                  # newest last, so the oldest frequency is dropped first
    while len(floors) > STATIC_FLOORS_MOST:
        del floors[next(iter(floors))]
    memory["floor"] = floors
    rise = sdr["floor"] - low
    k = rise / STATIC_FULL_DB
    from .local_tx import SOURCES
    transmissions = [source for source in SOURCES if source in sdr.get("local_tx", ())]
    names = {"mesh": "LoRa", "wifi": "Wi-Fi"}
    context = " and ".join(names[source] for source in transmissions)
    local_note = f" This uConsole sent {context} traffic near this reading." if context else ""
    data = {"rise": round(rise, 1), "mhz": round(sdr["mhz"], 3), "full": STATIC_FULL_DB}
    if transmissions:
        data["local_tx"] = transmissions
    if context:
        short = f"Really: SDR noise +{rise:.1f} dB {where}. Local {context} traffic nearby."
    elif sweeping:
        short = (f"Really: SDR radio noise {where} in the sweep, {rise:.1f} dB above its quietest there "
                 f"since this tab opened. Uncalibrated; not magnetism.")
    else:
        short = (f"Really: SDR radio noise {where}, {rise:.1f} dB above its quietest since this tab opened. "
                 f"Uncalibrated; not magnetism.")
    sweep_note = (" " + STATIC_SWEEP_NOTE) if sweeping else ""
    return make("static", k, _says("static", k),
                f"Really: radio noise {where}, not a magnetic field. The noise floor is {rise:.1f} dB above "
                f"the quietest heard here since this tab opened (the scale is not calibrated). Chargers, "
                f"screens, motors and nearby transmitters can raise it." + local_note + sweep_note,
                short,
                f"+{rise:.1f} dB", data,
                why=(local_note + sweep_note).strip()
                or "Chargers, screens, motors and nearby transmitters can raise it.")


def sweep_moving(sweep):
    """Whether a SPIRIT BOX sweep is moving the radio now (hopping or holding), from the tab's sweep state."""
    return isinstance(sweep, dict) and sweep.get("phase") in ("hop", "hold")


def fm_channels(low=FM_LOW, high=FM_HIGH, spacing=FM_SPACING):
    """The FM broadcast channels to sweep, in MHz, low to high. A fixed raster; the box lands only on these."""
    low, high, spacing = float(low), float(high), max(1e-6, float(spacing))
    out, k = [], 0
    while True:
        f = round(low + k * spacing, 3)
        if f > high + 1e-9:
            break
        out.append(f)
        k += 1
    return out


def sweep_window(center_mhz, sample_rate_hz=SWEEP_SAMPLE_RATE, margin=SWEEP_MARGIN):
    """The band of frequencies reachable from `center_mhz` by a cheap audio-offset hop (no hardware retune):
    (low, high) in MHz, half the sample rate either side, scaled by `margin` (the engine's own 0.90 guard)."""
    half = (float(sample_rate_hz) / 2.0) * float(margin) / 1e6
    return (round(center_mhz - half, 6), round(center_mhz + half, 6))


def band_channels(profile):
    """The channels to sweep, from a band profile's own raster (the engine's "FM BC" profile carries
    `raster_mhz`), so the box lands where that band's stations sit. Without a usable raster it is the FM
    broadcast raster this module has always used."""
    p = profile if isinstance(profile, dict) else {}
    low, high, step = p.get("range_low_mhz"), p.get("range_high_mhz"), p.get("raster_mhz")
    if not (number(low) and number(high) and number(step) and step > 0 and high > low and (high - low) / step <= 4000):
        return fm_channels()
    return fm_channels(low, high, step)


def next_hop(freq_mhz, channels, window, direction=1):
    """The next channel to land on, sweeping up the dial (direction 1) or down it (-1) and wrapping at the end:
    (next_mhz, needs_hardware_retune). A hop inside `window` is cheap (audio-offset only); one outside it needs
    a hardware retune (recenter)."""
    low, high = window
    here = float(freq_mhz)
    if not channels:
        nxt = here
    elif direction < 0:
        nxt = next((c for c in reversed(channels) if c < here - 1e-9), channels[-1])
    else:
        nxt = next((c for c in channels if c > here + 1e-9), channels[0])
    needs_hw = not (low <= nxt <= high)
    return round(float(nxt), 3), bool(needs_hw)


def sweep_centre(next_mhz, channels, direction=1, reach=SWEEP_REACH_MHZ):
    """Where to put the hardware when a hop leaves the window: `reach` ahead of the channel being landed on,
    in the direction of travel, so the channels to come are all inside the new window and are reached without
    another retune. A retune is the only gap in the sound, so the fewer the better: this halves them compared
    with centring on the landed channel. Never beyond the end of the band."""
    nxt = float(next_mhz)
    if not channels:
        return round(nxt, 3)
    centre = nxt - reach if direction < 0 else nxt + reach
    return round(max(channels[0], min(channels[-1], centre)), 3)


def vu_level(snr_db, full_db=VU_FULL_DB):
    """The VU/level meter's reading, 0 to 1, from the spectrum SNR. A non-number reads as nothing."""
    if not number(snr_db) or full_db <= 0:
        return 0.0
    return max(0.0, min(1.0, float(snr_db) / float(full_db)))


def voice_held(snr_db, channel_snr_db, squelch_open, streak, snr_hold=SNR_HOLD, ch_hold=CH_HOLD, need=HOLD_NEED):
    """Whether the box should hold on the landed frequency now, and the new consecutive-qualifying-reads streak.
    A live station = spectrum SNR over `snr_hold` AND the squelch open AND, once audio is on (channel_snr_db is
    not None), the demodulated-channel SNR over `ch_hold`, for `need` reads in a row. It catches a real signal,
    never a voice; nobody is speaking. Pure: no DSP, only a comparison of levels the engine already measured."""
    ok = number(snr_db) and float(snr_db) >= snr_hold and bool(squelch_open)
    if ok and channel_snr_db is not None:
        ok = number(channel_snr_db) and float(channel_snr_db) >= ch_hold
    new_streak = (int(streak) + 1) if ok else 0
    return new_streak >= need, new_streak


def new_sweep(center_mhz=None, freq_mhz=None):
    """A fresh sweep state. `phase` hop|hold, `freq` the audio target now, `center` the hardware centre, the
    qualifying `streak`, `held_since`, the `recent` caught frequencies, the `vu` level, and the pacing clocks."""
    center = float(center_mhz) if number(center_mhz) else FM_LOW
    freq = float(freq_mhz) if number(freq_mhz) else center
    return {"phase": "hop", "freq": round(freq, 3), "center": round(center, 3), "streak": 0,
            "held_since": None, "recent": [], "vu": 0.0, "last_hop": None, "audio": False}


def _remember_mhz(recent, mhz, most=RECENT_WORDS):
    """The caught-frequency list with `mhz` added, newest last, no immediate repeat, cut to `most`."""
    out = [m for m in (recent or []) if number(m)]
    mhz = round(float(mhz), 3)
    if not out or out[-1] != mhz:
        out.append(mhz)
    return out[-most:]


def sweep_step(state, snr_db, channel_snr_db, squelch_open, now,
               channels=None, band=(FM_LOW, FM_HIGH), hop_s=HOP_SECONDS, hold_s=HOLD_SECONDS,
               keep_audio=KEEP_AUDIO_ON, direction=1, link_ok=True):
    """One tick of the sweep, cadence-agnostic through `now`: returns (new_state, command). `command` is None,
    or {"tune": mhz, "recenter": bool} for a hop (with "center", the new hardware centre, when it is a retune),
    or {"audio": True|False} to start/stop audio. Pure: it decides, the tab issues the engine's own methods.
    While hopping it stays `hop_s` on each channel, going up the dial or, with `direction` -1, down it; it
    holds when `voice_held` says a live station has landed, releasing after `hold_s` or once the station
    drops, and with `hold_s` 0 it notes the station and never stops. With `keep_audio` the audio is left on
    throughout and never toggled here (the de-risk path). While the receiver is away (`link_ok` false: a
    drop-out) it waits where it is, and carries on from the same channel when the receiver is back."""
    channels = channels or fm_channels(band[0], band[1])
    s = dict(state)
    if not link_ok:
        s.update(phase="wait", vu=0.0, streak=0, held_since=None)
        return s, None
    if s.get("phase") == "wait":
        s.update(phase="hop", last_hop=now)         # back: give this channel its full time, then move on
    s["vu"] = vu_level(snr_db)
    window = sweep_window(s["center"])

    def hop_on():
        nxt, hw = next_hop(s["freq"], channels, window, direction)
        s["freq"] = nxt
        # Keep to the timetable when this look came a little late, so a timer's jitter does not add up into
        # a slower sweep than the one chosen; after a hold or a pause the clock simply starts again.
        due = s["last_hop"] + hop_s if number(s.get("last_hop")) else now
        s["last_hop"] = due if 0 <= now - due < hop_s else now
        s["streak"] = 0
        if hw:
            s["center"] = sweep_centre(nxt, channels, direction)
            return {"tune": nxt, "recenter": True, "center": s["center"]}
        return {"tune": nxt, "recenter": False}

    if s.get("phase") == "hold":
        held, s["streak"] = voice_held(snr_db, channel_snr_db, squelch_open, s["streak"])
        timed_out = s.get("held_since") is not None and now - s["held_since"] >= hold_s
        if timed_out or not held:
            s["phase"] = "hop"
            s["held_since"] = None
            if not keep_audio and s.get("audio"):
                s["audio"] = False
                return s, {"audio": False}
            return s, hop_on()
        return s, None

    # phase "hop": a live station landing makes it hold; otherwise it paces on to the next channel.
    held, s["streak"] = voice_held(snr_db, channel_snr_db, squelch_open, s["streak"])
    if held and hold_s <= 0:
        s["recent"] = _remember_mhz(s.get("recent"), s["freq"])     # caught, and swept straight past
    elif held:
        s["phase"] = "hold"
        s["held_since"] = now
        s["recent"] = _remember_mhz(s.get("recent"), s["freq"])
        if not keep_audio and not s.get("audio"):
            s["audio"] = True
            return s, {"audio": True}
        return s, None
    if s.get("last_hop") is None or now - s["last_hop"] >= hop_s - SWEEP_EARLY_S:
        return s, hop_on()
    return s, None


STATION_MOST = int(round((FM_HIGH - FM_LOW) / FM_SPACING)) + 1
STATION_REALITY = "Really: FM carriers above the uncalibrated noise floor. Peak dB and distinct sweep passes."


def clean_stations(rows):
    """Only bounded, numeric station measurements may enter a recording or replay."""
    found = {}
    for row in (rows[:STATION_MOST] if isinstance(rows, (list, tuple)) else ()):
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            continue
        mhz, rise, passes = row
        if (type(mhz) in (int, float) and FM_LOW <= mhz <= FM_HIGH
                and type(rise) in (int, float) and 0.05 <= rise <= 200
                and type(passes) is int and 1 <= passes <= 1000000):
            found[round(mhz, 1)] = [round(mhz, 1), round(rise, 1), passes]
    return [found[mhz] for mhz in sorted(found)]


def capture_stations(engine, sweep, seen, pass_no, last_fft, now, remembered=None):
    """Accumulate stations from a fresh FFT in the sweep's current RF window, once per pass."""
    from .sdr_panel import group_stations, usable_half
    fft = getattr(engine, "last_fft_success_time", 0)
    center = getattr(engine, "spectrum_center_mhz", None)
    if (not fft or fft <= last_fft or not 0 <= now - fft <= 2 or not number(center)
            or not FM_LOW <= sweep["freq"] <= FM_HIGH or abs(center - sweep["center"]) > 0.001):
        return last_fft
    floor = noise_floor(engine.spectrum)
    profile = next((p for p in engine.BAND_PROFILES if p["name"] == "FM BC"), None)
    if floor is None or profile is None:
        return fft
    half = usable_half(engine.sample_rate)
    candidates = []
    for peak in engine.station_scan_candidates(limit=STATION_MOST, profile=profile, remember=False):
        mhz, db = peak["freq_mhz"], peak["db"]
        if (number(mhz) and number(db) and FM_LOW <= mhz <= FM_HIGH
                and abs(mhz - center) <= half and 0 < db - floor <= 200):
            candidates.append({"mhz": mhz, "rise": db - floor})
    for group in group_stations(candidates, engine.sample_rate):
        for peak in group:
            mhz = round(peak["mhz"], 1)
            old_rise, passes, previous = seen.get(mhz, (0, 0, -1))
            new_pass = previous != pass_no
            seen[mhz] = (max(old_rise, peak["rise"]), passes + new_pass, pass_no)
            if new_pass and remembered is not None:
                _heard, pending = remembered.get(mhz, (0, 0))
                remembered[mhz] = (fft, pending + 1)
    return fft


def sweep_snr(engine, mhz):
    """How far the channel the sweep is on stands over the noise, in dB, read from the captured spectrum at
    that channel. The engine's own meter reads the hardware centre, which a sweep that steps across the whole
    window is rarely on. Falls back to that meter when the spectrum cannot be read at `mhz`."""
    try:
        from .sdr_panel import signal_db
        snr = signal_db(engine.spectrum, engine.spectrum_center_mhz, engine.sample_rate, mhz, engine.if_bw_khz)
    except Exception:
        snr = None
    return engine.snr_db() if snr is None else snr


def station_rows(seen):
    return clean_stations([[mhz, rise, passes] for mhz, (rise, passes, _) in seen.items()])


def stations_reading(rows):
    rows = clean_stations(rows)
    count = len(rows)
    return make("stations", count / STATION_MOST, "FM carriers retained" if count else "waiting for a sweep",
                STATION_REALITY, STATION_REALITY, f"{count} carriers", {"stations": rows},
                why="Run SPIRIT BOX with the SDR already on to collect stations.")


SWEEP_AUDIO_PROMPT = ("Let SPIRIT BOX retune the SDR and interrupt the station you are listening to? "
                      "AIO restores your station when the sweep stops.")


def spiritbox_live(sdr, sweep, memory=None):
    """SPIRIT BOX: the live reading, from the sweep state the ghost tab keeps while it sweeps a software radio
    you started. `sdr` is read_sources()["sdr"] (None while the SDR is off -> the calm prompt, never a start).
    The readout is the caught frequency while holding (to the kilohertz), or the channel it is passing while
    sweeping ('98.4 MHz'); the dashes are kept for when no frequency is known. The data carries the frequency,
    the recently caught frequencies and the VU level. No word, no index, no transcript: it catches a real station,
    never a voice, and nobody is speaking to you. For fun; it cannot detect ghosts."""
    sweep = sweep if isinstance(sweep, dict) else {}
    # A sweep that was running and lost its radio says so: that is a drop-out, not a radio nobody switched on.
    if sweep.get("phase") == "wait":
        why = ("Really: the software radio dropped out (its power rail, its USB lead, or no samples). The sweep "
               "carries on by itself when the radio is back. Ghost hunt never switches it on by itself.")
        return make("spiritbox", 0.0, SWEEP_WAIT_SAYS, why, why, "WAITING", {}, why=why)
    if not sdr:
        return prompt("spiritbox")
    if sweep.get("phase") == "waiting_for_audio":
        why = "Your SDR audio is still playing. Switch SPIRIT BOX off and on to ask again."
        return make("spiritbox", 0.0, "waiting for SDR audio", why, why, "WAITING", {}, why=why)
    mhz = sweep.get("freq")
    if not number(mhz):
        mhz = sdr.get("mhz") if isinstance(sdr, dict) else None
    vu = sweep.get("vu", 0.0)
    vu = max(0.0, min(1.0, float(vu))) if number(vu) else 0.0
    recent = [round(float(m), 3) for m in (sweep.get("recent") or []) if number(m)][-RECENT_WORDS:]
    holding = sweep.get("phase") == "hold"
    key = _band(mhz) if number(mhz) else "--"
    readout = "-- -- --" if not number(mhz) else (f"{key} MHz" if holding else f"{float(mhz):.1f} MHz")
    says = "holding a live station" if holding else "sweeping the FM band"
    recent_words = (" caught " + ", ".join(f"{m:.1f}" for m in recent) + " MHz") if recent else ""
    really = (f"Really: a software radio you started, sweeping the FM broadcast band ({FM_LOW:g}-{FM_HIGH:g} MHz) "
              f"and playing a real station where it lands; it catches a station, never a voice, and nobody is "
              f"speaking to you. It tunes only while you have started the SDR, and never switches it on by itself."
              + recent_words + ".")
    short = ("Really: a real FM station caught at " + key + " MHz; a radio signal, not a voice. Nobody is "
             "speaking.") if holding else ("Really: sweeping the FM band for a real station; a radio signal, "
                                           "not a voice. Nobody is speaking.")
    data = {"mhz": round(float(mhz), 3) if number(mhz) else None, "recent": recent, "vu": round(vu, 3),
            "held": bool(holding)}
    if isinstance(sweep.get("config"), dict):
        data["sweep"] = sweep_text(sweep["config"])     # for the live face only; a session does not keep it
    return make("spiritbox", vu, says, really, short, readout, data,
                why="It catches a station, never a voice. For fun; it cannot detect ghosts.")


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


def _record_number(data, key, lo=-1e9, hi=1e9):
    value = data.get(key)
    return max(lo, min(hi, float(value))) if number(value) else None


def _record_numbers(values, most=64):
    return [round(float(v), 1) for v in (values if isinstance(values, (list, tuple)) else ()) if number(v)][:most]


def _keep_energy(data):
    out = {}
    if _record_number(data, "db") is not None:
        out["db"] = round(_record_number(data, "db", 0, 1e5), 1)
        out["full"] = round(_record_number(data, "full", 0.1, 1e5) or 6.0, 1)
    return out


def _keep_presences(data):
    out = {}
    heard = data.get("heard") if isinstance(data.get("heard"), dict) else {}
    out["heard"] = {k: [round(max(0.0, min(1.0, float(v))), 3) for v in heard[k] if number(v)][:12]
                    for k in ("wifi", "bt", "mesh", "gps") if isinstance(heard.get(k), (list, tuple))}
    return out


def _keep_arrivals(data):
    out = {}
    for key in ("came", "went"):
        if _record_number(data, key) is not None:
            out[key] = int(_record_number(data, key, 0, 100000))
    return out


def _keep_stillness(data):
    out = {}
    if _record_number(data, "seconds") is not None:
        out["seconds"] = round(_record_number(data, "seconds", 0, 1e7), 1)
    return out


def _keep_visitors(data):
    out = {}
    out["ages"] = _record_numbers(data.get("ages"), 12)
    out["window"] = _record_number(data, "window", 1, 3600) or VISITOR_WINDOW
    return out


def _keep_disturbance(data):
    out = {}
    if _record_number(data, "db") is not None:
        out["db"], out["links"] = round(_record_number(data, "db", 0, 200), 1), int(_record_number(data, "links", 0, 100) or 0)
    return out


def _keep_static(data):
    out = {}
    if _record_number(data, "rise") is not None and _record_number(data, "mhz") is not None:
        out["rise"], out["mhz"] = round(_record_number(data, "rise", 0, 200), 1), round(_record_number(data, "mhz", 0, 1e5), 3)
        out["full"] = round(_record_number(data, "full", 0.1, 1e5) or STATIC_FULL_DB, 1)
        from .local_tx import SOURCES
        observed = data.get("local_tx")
        if isinstance(observed, (tuple, list)):
            sources = [source for source in SOURCES if source in observed]
            if sources:
                out["local_tx"] = sources
    return out


def _keep_spiritbox(data):
    out = {}
    if _record_number(data, "mhz") is not None:
        out["mhz"] = round(_record_number(data, "mhz", 0, 1e5), 3)
    out["recent"] = [round(float(m), 3) for m in (data.get("recent") if isinstance(data.get("recent"), list)
                                                  else ()) if number(m) and 0 <= float(m) <= 1e5][-RECENT_WORDS:]
    out["vu"] = round(_record_number(data, "vu", 0, 1), 3) if _record_number(data, "vu") is not None else 0.0
    out["held"] = data.get("held") is True
    return out


def _keep_stations(data):
    out = {}
    out["stations"] = clean_stations(data.get("stations"))
    return out


def _read_signals(_entry, ctx):
    data = _keep_presences({"heard": ctx.heard})
    count = sum(len(values) for values in data["heard"].values())
    short = "Really: signal strengths from radios already listening."
    says = "signals received" if count else "nothing being received"
    return make("signals", min(count / 24, 1), says, short, short, str(count), data)


def _keep_coldspots(data):
    out = {}
    sats = data.get("sats") if isinstance(data.get("sats"), list) else []
    out["sats"] = [[None, None, round(float(s[2]), 1)] for s in sats
                   if isinstance(s, (list, tuple)) and len(s) == 3 and number(s[2])][:64]
    out["live"] = data.get("live") is True
    return out


_Readings = namedtuple("_Readings", "meters details heard bt_ids sources memory now sweep stations")


def _read_meter(entry, ctx):
    name = entry["name"]
    return ported(ctx.meters[name], ctx.details.get(name), ctx.heard)


# Each built-in selects its reader, recording filter, face and source requirements here.
TOOLS = (
    {"id": "energy", "reader": _read_meter, "record": _keep_energy,
     "name": "ENERGY", "kind": "flux", "needs": "", "reads": "signal strengths changing",
     "about": "How much the signal strengths already heard are changing."},
    {"id": "presences", "reader": _read_meter, "record": _keep_presences,
     "name": "PRESENCES", "kind": "radar", "needs": "", "reads": "how many things are heard",
     "about": "How many things the radios can hear right now."},
    {"id": "arrivals", "reader": _read_meter, "record": _keep_arrivals,
     "name": "ARRIVALS", "kind": "counters", "needs": "", "reads": "what came and what went",
     "about": "Things newly heard and no longer heard in the last minute."},
    {"id": "stillness", "reader": _read_meter, "record": _keep_stillness,
     "name": "STILLNESS", "kind": "clock", "needs": "", "reads": "time since anything changed",
     "about": "Time since any signal strength last changed."},
    {"id": "visitors", "reader": lambda _entry, ctx: visitors(ctx.bt_ids, ctx.memory, ctx.now), "record": _keep_visitors,
     "name": "VISITORS", "kind": "visitors", "needs": "bt",
     "reads": "Bluetooth heard for the first time",
     "about": "Bluetooth devices heard for the first time. Needs a Bluetooth scan."},
    {"id": "disturbance", "reader": lambda _entry, ctx: disturbance(ctx.sources.get("sense")), "record": _keep_disturbance,
     "name": "DISTURBANCE", "kind": "wobble", "needs": "sense", "reads": "a Wi-Fi link wobbling",
     "about": "How much a Wi-Fi link's strength is wobbling. Needs Sense watching."},
    {"id": "static", "reader": lambda _entry, ctx: static(ctx.sources.get("sdr"), ctx.memory, sweep_moving(ctx.sweep)),
     "record": _keep_static,
     "name": "STATIC", "kind": "needle", "needs": "sdr", "reads": "radio noise, not magnetism",
     "about": "Radio noise at the SDR's frequency, not a magnetic field. Needs the SDR on."},
    {"id": "spiritbox", "reader": lambda _entry, ctx: spiritbox_live(ctx.sources.get("sdr"), ctx.sweep, ctx.memory), "record": _keep_spiritbox,
     "name": "SPIRIT BOX", "kind": "spiritbox", "needs": "sdr", "needs_user_radio": True,
     "reads": "a live FM station, not a voice",
     "about": "Sweeps a software radio you started across the FM band and plays a real station it lands on; it "
              "catches a station, never a voice, and nobody is speaking to you. It tunes only while you have "
              "started the SDR. A sweep asks before interrupting your SDR audio."},
    {"id": "coldspots", "reader": lambda _entry, ctx: coldspots(ctx.sources.get("gps")), "record": _keep_coldspots,
     "name": "COLD SPOTS", "kind": "sky", "needs": "gps", "reads": "weak GPS satellites, not cold",
     "about": "GPS satellites with a weak signal, not temperature. Needs GPS."},
    {"id": "stations", "reader": lambda _entry, ctx: stations_reading(ctx.stations), "record": _keep_stations,
     "name": "STATIONS", "kind": "stations", "needs": "sdr", "needs_user_radio": True,
     "reads": "FM carriers from a sweep",
     "about": "Keeps FM carriers measured above the uncalibrated noise floor during SPIRIT BOX sweeps."},
    {"id": "signals", "reader": _read_signals, "record": _keep_presences,
     "name": "SIGNALS", "kind": "signals", "needs": "", "reads": "received signal strengths",
     "about": "The same signal bands as the Signals screensaver. Reads only sources already listening."},
)
IDS = tuple(t["id"] for t in TOOLS)
BY_ID = {t["id"]: t for t in TOOLS}
# The key that switches each tool on the TOOLS board, and the one its chip shows: 1-9 for the first nine, then
# a letter of the tool's own. `0` is taken (it closes the board), so there is no tenth digit to give out.
LETTER_KEYS = {"stations": "N", "signals": "S"}
TOOL_KEYS = {tool_id: (str(i + 1) if i < 9 else LETTER_KEYS[tool_id]) for i, tool_id in enumerate(IDS)}
# These tools wait for a radio the user has already started.
NO_AUTOSTART = {t["id"] for t in TOOLS if t.get("needs_user_radio")}
FIRST_FOUR = IDS[:4]            # the original meters; a version 1 session replays as exactly these


def readings(active, meters, details, heard, bt_ids, sources, memory, now, sweep=None, stations=None):
    """Read the active tools in order, using only the sources the app already holds."""
    ctx = _Readings({m["name"]: m for m in meters}, details or {}, heard, bt_ids, sources or {},
                    memory, now, sweep, stations)
    return [entry["reader"](entry, ctx) for tool_id in active if (entry := BY_ID.get(tool_id)) is not None]


def _safe_data(tool_id, data):
    """Keep only the format this tool permits in a session recording."""
    entry = BY_ID.get(tool_id)
    return entry["record"](data if isinstance(data, dict) else {}) if entry else {}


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
    if tool_id == "stations":
        return stations_reading(out["data"]["stations"])
    if tool_id == "spiritbox":
        if out["state"] != "ok":
            return out                                   # a stored prompt stays a prompt
        safe = out["data"]
        if "mhz" not in safe:
            return prompt(tool_id)                       # no caught frequency (e.g. an old word-only session)
        sweep = {"phase": "hold" if safe.get("held") else "hop", "freq": safe["mhz"],
                 "recent": safe.get("recent", []), "vu": safe.get("vu", 0.0)}
        return spiritbox_live({"mhz": safe["mhz"]}, sweep)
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
            "sound": state.get("sound", False), "layout": layout_of(state)}


def describe(state, ui, shown, recording, replaying):
    """Everything about the tab as plain data, for a driver script or a test: which tools are on, which is the
    main tile, what is open, and each tool's reading."""
    return {"active": list(state["active"]), "main": state["main"], "explained": state["explained"],
            "layout": layout_of(state),
            "drawer": bool(ui.get("drawer")), "explainer": bool(ui.get("explainer")),
            "expanded": bool(ui.get("expanded")), "sessions": bool(ui.get("sessions")),
            "recording": bool(recording), "replaying": bool(replaying), "sound": state.get("sound") is True,
            "tools": {r["id"]: {k: r[k] for k in ("name", "value", "says", "really", "short", "readout", "state",
                                                  "unsure")} for r in shown}}


CARD_NEEDS = {"": "ALWAYS READY", "bt": "NEEDS A BLUETOOTH SCAN", "sense": "NEEDS SENSE WATCHING",
              "sdr": "NEEDS THE SDR ON", "gps": "NEEDS GPS"}
# Tools whose face is the data itself and so fill a main tile's whole well, with no separate reading column.
FULL_FACE = ("disturbance", "visitors", "spiritbox", "stations", "signals")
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


# ---- the three-step onboarding (ITEM 5). The intro is three steps with pip indicators and Enter/Space to
# advance, Esc to skip to the board. The step state machine and the step-2 grouping are pure and tested here;
# the drawing (hero, cards, key guide, pips) is in build().
ONBOARDING_STEPS = 3
# Step 2 groups the instruments by what they need to say anything. A tool that needs nothing is always
# ready; the rest wait on a radio or sense the app may not be running.
GROUP_READY = "ALWAYS READY"
GROUP_SENSE = "NEEDS BLUETOOTH OR SENSE"
GROUP_RADIO = "NEEDS SDR OR GPS"
GROUP_ORDER = (GROUP_READY, GROUP_SENSE, GROUP_RADIO)
# Step 3's key guide: a few keys, honestly described. '?' replays this very guide; it never does anything else.
KEY_GUIDE = (("1-9", "switch to that instrument"),
             (" ".join(LETTER_KEYS.values()), "switch STATIONS and SIGNALS on the TOOLS board"),
             ("L", "change the panel layout"), ("0", "open TOOLS"), ("?", "replay this guide"))
# The idle/silence micro-state (ITEM 6): a face that is on but has nothing to show yet. Honest: it means the
# instrument is on and waiting, not that anything is happening. The drawing blinks a beat cursor after the word.
LISTENING = "LISTENING"
LISTENING_NOTE = "ON AND WAITING"


def group_of(needs):
    """Which availability group a tool with this `needs` belongs to on the step-2 cards."""
    if needs == "":
        return GROUP_READY
    if needs in ("bt", "sense"):
        return GROUP_SENSE
    return GROUP_RADIO                  # sdr, gps


def grouped_cards():
    """Step 2's cards, the instruments grouped by availability, in GROUP_ORDER:
    [(group_label, [instrument name, ...])]. The drawing looks each name's 'what it really reads' line up in
    cards(), so the two screens say the same words."""
    out = {g: [] for g in GROUP_ORDER}
    for t in TOOLS:
        out[group_of(t["needs"])].append(t["name"])
    return [(g, out[g]) for g in GROUP_ORDER]


def onboarding_step(step, action):
    """The three-step intro's state machine. `action` is "next" (Enter / Space, or the Begin button) or "skip"
    (Esc). Returns {"step": 0..2, "done": bool}: `done` means leave the intro for the board. Enter / Space move
    on and, past the last step, begin; Esc skips straight to the board from any step."""
    step = step if isinstance(step, int) and not isinstance(step, bool) and 0 <= step < ONBOARDING_STEPS else 0
    if action == "skip":
        return {"step": step, "done": True}
    if action == "next":
        if step >= ONBOARDING_STEPS - 1:
            return {"step": step, "done": True}
        return {"step": step + 1, "done": False}
    return {"step": step, "done": False}


def listening(reading):
    """Whether a reading is the idle 'LISTENING' micro-state: the instrument is on and working but has nothing
    to show yet (silence), as opposed to a radio that is off (that is the calm prompt, state 'prompt'). Honest:
    it means on and waiting, never activity."""
    return bool(reading) and reading.get("state") == "ok" and reading.get("says") == NOTHING_SAYS


NEEDS_WORDS = {"": "", "bt": "needs a Bluetooth scan", "sense": "needs Sense watching", "sdr": "needs the SDR on",
               "gps": "needs GPS"}


def drawer_label(tool_id, on):
    """A tool's line in the TOOLS drawer: whether it is on, its name, and what it needs that may not be running."""
    t = BY_ID[tool_id]
    needs = NEEDS_WORDS[t["needs"]]
    return f"{'[ON] ' if on else '[  ] '}{t['name']}" + (f"   ({needs})" if needs else "")



