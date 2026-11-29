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
running. It is never one of the four bands above, and nothing is ever tuned or asked of it.

Ghost hunt never switches a rail, starts a scan, a service or a radio, and never runs a command. A tool whose
radio is not already running shows a calm prompt ("Turn on the SDR to use this") and waits.

A session can be recorded: one line of JSON every two seconds, kept only on this device in the user's own folder
(the folder 0700, each file 0600) and never sent anywhere. A line holds the time, how many things each source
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
STILL_DB = 3.0                  # a change bigger than this (dB), or in how many are heard, ends the stillness
FLARE = 0.08                    # a bar that moves more than this share of its scale flares for a moment
FLARE_HOLD = 1.5                # seconds a flare stays bright
ENERGY_FULL_DB, PRESENCE_FULL, ARRIVAL_FULL, STILL_FULL = 6.0, 40, 10, 120.0   # where each needle reaches the top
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
    return isfile(os.path.join(user or user_folder(), "enabled"))


def wanted(user=None, isfile=os.path.isfile):
    """Whether the app should add the tab at all. Only when the feature is installed; never otherwise."""
    return enabled(user, isfile)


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
    return _instrument("STILLNESS", seconds / STILL_FULL,
                       f"Really: {words} since any signal strength changed by more than {threshold:g} dB or the "
                       f"number of things heard changed.")


def details(history):
    """The four meters' real numbers, {NAME: {...}}, for the large readouts and the short captions; {} when
    nothing is being received."""
    if not history or ss.nothing_heard(history[-1]["bands"]):
        return {}
    came, went, span = arrival_counts(history)
    seconds, sure = still_seconds(history)
    return {"ENERGY": {"db": energy_db(history), "window": ENERGY_WINDOW},
            "PRESENCES": {"total": sum(counts(history[-1]["bands"]).values())},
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


def session_line(frame, meters, started, tools=None, main=None):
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


def parse_session(text):
    """(header, [records]) from a session file's text; each record {"time", "elapsed", "bands", "instruments",
    "tools", "main"}. Both versions are read: a version 1 line has no tools, so it replays as the four meters.
    Raises ValueError when the first line is not this format's header. A broken line (the last one, cut off when
    the app stopped) is left out."""
    lines = (text or "").splitlines()
    try:
        head = json.loads(lines[0]) if lines else None
    except ValueError:
        head = None
    if not isinstance(head, dict) or head.get("format") != FORMAT or head.get("version") not in VERSIONS \
            or head.get("note") != ENTERTAINMENT:
        raise ValueError("this is not a Ghost hunt session")
    records = []
    for line in lines[1:]:
        try:
            r = json.loads(line)
            if not (math.isfinite(float(r["time"])) and math.isfinite(float(r["elapsed"]))):
                continue
            time.localtime(float(r["time"]))            # a time the replay line cannot show is not kept
            records.append({"time": float(r["time"]), "elapsed": float(r["elapsed"]), "bands": bands_from(r["bands"]),
                            "instruments": [m for m in r.get("instruments") or () if isinstance(m, dict)],
                            "tools": [t for t in r.get("tools") or () if isinstance(t, dict)],
                            "main": r.get("main") if isinstance(r.get("main"), str) else None})
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            continue
    records.sort(key=lambda r: r["elapsed"])
    return head, records


def frame_at(records, t):
    """The record showing at `t` seconds into a replay: the last one at or before t (the first before it
    starts), or None for an empty session."""
    if not records:
        return None
    i = bisect.bisect_right([r["elapsed"] for r in records], t) - 1
    return records[max(0, i)]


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



# ---- what the tab's words and buttons say
def button_labels(recording, replaying, playing):
    """The changing buttons' words."""
    return {"record": "Stop recording" if recording else "Record",
            "play": "Pause" if playing else "Play",
            "live": "Back to live" if replaying else "Live"}


def status_text(recording, replay_text, nothing, error=""):
    """The line under the visualiser: what is on screen, whether a session is being recorded, and any problem."""
    parts = [replay_text] if replay_text else ["LIVE: only what the app's radios are already hearing"]
    if not replay_text and nothing:
        parts.append("nothing is being received")
    if recording:
        parts.append("recording, on this device only")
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
    """The ids of the tools whose reading moved by more than `threshold` of its scale since the last one, so
    their tiles' borders can thicken for a moment. The SPIRIT BOX is left out: its number is noise and jumps
    every time."""
    old = {r["id"]: r["value"] for r in before or ()}
    return [r["id"] for r in after or ()
            if r["id"] in old and r["id"] != "spiritbox" and abs(r["value"] - old[r["id"]]) > threshold]


ANIMATE_MS = 200                # how often the radar's sweep is redrawn, and only while it is the main tile on screen
TRACE = 60                      # readings of each tool kept for the little history under some pictures


def build(win):
    """The Ghost hunt page. Qt is imported here; what to show is decided by the plain functions above and in
    ghost_tools and ghost_draw. It only reads what the app's pages already hold (screensaver.read_heard and
    ghost_tools.read_sources) and never starts or switches anything."""
    from PyQt6.QtCore import QPoint, QRect, Qt, QTimer
    from PyQt6.QtGui import QColor, QPainter, QPen
    from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                                 QVBoxLayout, QWidget)
    from . import pixel, style

    folder = sessions_folder()
    st = {"history": [], "meters": instruments([]), "shown": [gt.ported(m) for m in instruments([])],
          "lit": {}, "error": "", "note": "", "memory": gt.new_memory(), "trace": {},
          "state": gt.load_state(user_folder()), "view_main": None,
          "ui": {"drawer": False, "explainer": False, "expanded": False, "sessions": False},
          "rec": None, "rec_started": None, "rec_last": None, "rec_bytes": 0,
          "records": None, "head": None, "pos": 0.0, "playing": False, "record": None}
    st["ui"]["explainer"] = not st["state"]["explained"]        # shown once, then only from [?]

    def mode():
        return "light" if getattr(win, "theme", "dark") == "light" else "dark"

    def theme():
        """The colours for the theme the app is in now: dark, light, or either in high contrast."""
        return gd.colours(pixel.palette(mode()), mode() == "light")

    def replaying():
        return st["records"] is not None

    def view():
        """Which tiles are on screen: the saved tools when live, the recorded ones in a replay."""
        if replaying():
            return gt.shown_state(dict(st["state"], main=st["view_main"] or st["state"]["main"]), st["shown"])
        return st["state"]

    def words(p, x, y, text, px, colour, align="left", width=0):
        p.setFont(style.pixel_font(px))
        p.setPen(QColor(colour))
        w = p.fontMetrics().horizontalAdvance(text)
        if align == "right":
            x = x + width - w
        elif align == "centre":
            x = x + (width - w) // 2
        p.drawText(QPoint(int(x), int(y + px - max(2, px // 8))), text)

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

    def line(p, x1, y1, x2, y2, colour, width=1):
        pen = QPen(QColor(colour))
        pen.setWidth(int(width))
        p.setPen(pen)
        p.drawLine(int(x1), int(y1), int(x2), int(y2))

    def ring(p, cx, cy, r, colour, width=1):
        pen = QPen(QColor(colour))
        pen.setWidth(int(width))
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPoint(int(cx), int(cy)), int(r), int(r))

    def hatched(p, x, y, w, h, colour):
        for x1, y1, x2, y2 in gd.hatch(int(x), int(y), int(w), int(h), gd.HATCH_STEP if h > 40 else 6):
            line(p, x1, y1, x2, y2, colour)

    def lamp_row(p, x, y, w, h, value, c, count=gd.LAMPS):
        lit = gd.lamps(value, count)
        for i, (bx, by, bw, bh) in enumerate(gd.lamp_boxes(int(x), int(y), int(w), int(h), count)):
            p.fillRect(bx, by, bw, bh, QColor(gd.heat((i + 0.5) / count, c["ramp"]) if i < lit else c["off"]))

    def trace(p, x, y, w, h, tool_id, c):
        """The last minute of a tool's readings as thin columns, newest at the right."""
        values = st["trace"].get(tool_id, [])
        step = max(2, int(w) // TRACE)
        line(p, x, y + h, x + w, y + h, c["line"])
        for i, v in enumerate(values[-TRACE:]):
            bh = int(v * (h - 2))
            if bh > 0:
                p.fillRect(int(x + w - (len(values[-TRACE:]) - i) * step), int(y + h - bh), step - 1, bh,
                           QColor(gd.heat(v, c["ramp"])))

    # ---- one picture for each kind of tool; each draws inside the box it is given
    def draw_needle(p, r, x, y, w, h, c):
        radius = int(min(w / 2 - 16, (h - 12) / 1.5))
        if radius < 20:
            return
        cx, cy = int(x + w / 2), int(y + radius + 6)
        for x1, y1, x2, y2, k in gd.arc_ticks(cx, cy, radius, 2 * gd.LAMPS, max(8, radius // 6)):
            line(p, x1, y1, x2, y2, gd.heat(k, c["ramp"]) if k <= r["value"] + 1e-9 else c["off"], 4)
        tip = gd.on_arc(cx, cy, radius - max(8, radius // 6) - 6, r["value"])
        line(p, cx, cy, tip[0], tip[1], c["text"], 3)
        p.fillRect(cx - 5, cy - 5, 10, 10, QColor(c["text"]))

    def draw_radar(p, r, x, y, w, h, c):
        radius = int(min(w, h - 20) / 2 - 4)
        if radius < 20:
            return
        cx, cy = int(x + w / 2), int(y + (h - 20) / 2)
        for k in (1.0, 0.66, 0.33):
            ring(p, cx, cy, radius * k, c["line"])
        line(p, cx - radius, cy, cx + radius, cy, c["line"])
        line(p, cx, cy - radius, cx, cy + radius, c["line"])
        for text, dx, dy, align in (("WI-FI", 6, -radius, "left"), ("BLUETOOTH", 6, radius - 18, "left"),
                                    ("MESH", -126, radius - 18, "right"), ("GPS", -126, -radius, "right")):
            words(p, cx + dx, cy + dy, text, 16, c["dim"], align, 120)
        sweep = gd.sweep_angle(time.monotonic()) if not replaying() or st["playing"] else 0.0
        ex, ey = gd.sweep_end(cx, cy, radius, sweep)
        line(p, cx, cy, ex, ey, c["accent"], 2)
        for bx, by, k, angle, _key in gd.blips(r["data"].get("heard"), cx, cy, radius):
            size = 6 + int(6 * k)
            ink = ss.mix(c["panel"], gd.heat(0.35 + 0.65 * k, c["ramp"]), gd.glow(angle, sweep))
            p.fillRect(bx - size // 2, by - size // 2, size, size, QColor(ink))
        words(p, x, y + h - 18, "NOT A MAP: WHERE A BLIP SITS MEANS NOTHING. NEARER THE MIDDLE = STRONGER.", 16,
              c["dim"], "centre", w)

    def draw_counters(p, r, x, y, w, h, c):
        half = int(w / 2) - 8
        px = 64 if h >= 120 else 32
        for i, (title, key) in enumerate((("NEWLY HEARD", "came"), ("NO LONGER HEARD", "went"))):
            bx = int(x + i * (half + 16))
            p.fillRect(bx, int(y), half, int(h), QColor(c["bg"]))
            words(p, bx, y + 8, title, 16, c["label"], "centre", half)
            n = r["data"].get(key)
            words(p, bx, y + max(30, (h - px) // 2), "--" if n is None else str(n), px, c["text"], "centre", half)
            if n:
                lamp_row(p, bx + 12, y + h - 18, half - 24, 10, min(1.0, n / ARRIVAL_FULL), c)

    def draw_clock(p, r, x, y, w, h, c):
        radius = int(min(w, h) / 2 - 10)
        if radius < 20:
            return
        cx, cy = int(x + w / 2), int(y + h / 2)
        ring(p, cx, cy, radius, c["off"], 8)
        pen = QPen(QColor(gd.heat(r["value"], c["ramp"])))
        pen.setWidth(8)
        p.setPen(pen)
        p.drawArc(QRect(cx - radius, cy - radius, 2 * radius, 2 * radius), 90 * 16, -int(gd.dial_span(r["value"]) * 16))
        words(p, cx - radius, cy - 28, "STILL FOR", 16, c["dim"], "centre", 2 * radius)
        seconds = r["data"].get("seconds")
        words(p, cx - radius, cy - 8, "--" if seconds is None else gd.clock_text(seconds), 32, c["text"], "centre",
              2 * radius)

    def draw_visitors(p, r, x, y, w, h, c):
        ages, window = r["data"].get("ages") or [], r["data"].get("window") or gt.VISITOR_WINDOW
        boxes = gd.lamp_boxes(int(x), int(y + h * 0.2), int(w), int(h * 0.5), 12, 8)
        for i, (bx, by, bw, bh) in enumerate(boxes):
            if i < len(ages):
                fresh = max(0.0, 1.0 - ages[i] / window)
                tall = max(6, int(bh * (0.25 + 0.75 * fresh)))
                p.fillRect(bx, by + bh - tall, bw, tall, QColor(gd.heat(fresh, c["ramp"])))
            else:
                p.fillRect(bx, by + bh - 4, bw, 4, QColor(c["off"]))
        words(p, x, y + h - 18, "ONE BLOCK FOR EACH DEVICE FIRST HEARD IN THE LAST MINUTE; IT SHRINKS AS IT AGES", 16,
              c["dim"], "centre", w)

    def draw_lamps(p, r, x, y, w, h, c):
        lamp_h = int(min(72, h * 0.4))
        lamp_row(p, x, y + 4, w, lamp_h, r["value"], c)
        trace(p, x, y + lamp_h + 16, w, h - lamp_h - 20, r["id"], c)

    def draw_ticker(p, r, x, y, w, h, c):
        recent = r["data"].get("recent") or []
        words(p, x, y + 4, "EARLIER: " + "  ".join(recent[:-1] or ["(NOTHING YET)"]), 16, c["dim"])
        words(p, x, y + 30, f"THE WHOLE LIST THE NOISE POINTS INTO ({len(gt.WORDS)} WORDS):", 16, c["label"])
        paragraph(p, x, y + 50, w, "  ".join(gt.WORDS), 16, c["dim"], max(1, int((h - 54) // 18)))

    def draw_sky(p, r, x, y, w, h, c):
        radius = int(min(w, h - 20) / 2 - 4)
        if radius < 20:
            return
        cx, cy = int(x + w / 2), int(y + (h - 20) / 2)
        ring(p, cx, cy, radius, c["line"])
        ring(p, cx, cy, radius / 2, c["line"])
        words(p, cx - 20, cy - radius + 2, "N", 16, c["dim"], "centre", 40)
        placed = True
        for sx, sy, k, known in gd.sky_points(r["data"].get("sats"), cx, cy, radius - 8):
            placed = placed and known
            p.fillRect(sx - 5, sy - 5, 10, 10, QColor(gd.heat(k, c["ramp"])))
            if k * 50.0 < gt.WEAK_DBHZ:                 # a weak one is boxed, so it reads without colour
                for bx, by, bw, bh in ((sx - 9, sy - 9, 18, 2), (sx - 9, sy + 7, 18, 2), (sx - 9, sy - 9, 2, 18),
                                       (sx + 7, sy - 9, 2, 18)):
                    p.fillRect(bx, by, bw, bh, QColor(c["text"]))
        note = "A BOXED SATELLITE IS A WEAK ONE" if placed else "PLACES IN THE SKY ARE NOT RECORDED: ORDER ONLY"
        words(p, x, y + h - 18, note, 16, c["dim"], "centre", w)

    def draw_wobble(p, r, x, y, w, h, c):
        lamp_row(p, x, y + 4, w, 24, r["value"], c, 2 * gd.LAMPS)
        trace(p, x, y + 44, w, h - 48, r["id"], c)

    pictures = {"needle": draw_needle, "radar": draw_radar, "counters": draw_counters, "clock": draw_clock,
                "visitors": draw_visitors, "lamps": draw_lamps, "ticker": draw_ticker, "sky": draw_sky,
                "wobble": draw_wobble}

    def draw_frame(p, x, y, w, h, flared, c):
        b = gd.border(flared)
        ink = QColor(c["accent"] if flared else c["line"])
        for bx, by, bw, bh in ((x, y, w, b), (x, y + h - b, w, b), (x, y, b, h), (x + w - b, y, b, h)):
            p.fillRect(bx, by, bw, bh, ink)

    def draw_main(p, r, rect, c):
        x, y, w, h = rect
        pad = 12
        p.fillRect(x, y, w, h, QColor(c["panel"]))
        draw_frame(p, x, y, w, h, ("tool", r["id"]) in st["lit"], c)
        words(p, x + pad, y + pad, r["name"], 24, c["label"])
        words(p, x + pad, y + pad + 4, r["says"].upper(), 16, c["dim"], "right", w - 2 * pad)
        iw = w - 2 * pad
        lines = 5 if h >= 380 else 3
        cap_y = y + h - pad - lines * 18
        paragraph(p, x + pad, cap_y, iw, r["really"], 16, c["text"], lines)        # always there, in full
        big = 64 if h >= 340 and len(r["readout"]) * 32 <= iw else 32
        read_y = cap_y - 8 - big
        top = y + pad + 32
        if replaying():
            words(p, x + pad, top, replay_mark(st["head"], st["record"]), 16, c["accent"])
            top += 20
        elif st["rec"] is not None:
            words(p, x + pad, top, "REC", 16, c["warn"])
            top += 20
        if r["state"] == "prompt":
            words(p, x + pad, top + 8, "NOT RUNNING", 24, c["dim"], "centre", iw)
            paragraph(p, x + pad, top + 44, iw, gt.PROMPTS[gt.BY_ID[r["id"]]["needs"]], 24, c["text"], 4, "centre")
            return
        words(p, x + pad, read_y, r["readout"], big, c["text"], "centre", iw)
        box_h = read_y - 8 - top
        if box_h >= 40:
            pictures[gt.BY_ID[r["id"]]["kind"]](p, r, x + pad, top, iw, box_h, c)
            if r["unsure"]:                               # not sure, or not live: hatched, in every theme
                hatched(p, x + pad, top, iw, box_h, c["off"])

    def draw_mini(p, r, rect, c):
        x, y, w, h = rect
        pad = 8
        p.fillRect(x, y, w, h, QColor(c["panel"]))
        draw_frame(p, x, y, w, h, ("tool", r["id"]) in st["lit"], c)
        words(p, x + pad, y + 10, r["name"], 16, c["label"])
        words(p, x + pad, y + 6, r["readout"], 24, c["text"], "right", w - 2 * pad)
        lamp_row(p, x + pad, y + 34, w - 2 * pad, 10, r["value"], c, 2 * gd.LAMPS)
        if r["unsure"] or r["state"] == "prompt":
            hatched(p, x + pad, y + 34, w - 2 * pad, 10, c["dim"])
        lines = max(1, (h - 50 - 4) // 18)
        paragraph(p, x + pad, y + 48, w - 2 * pad, r["short"], 16, c["text"], lines)

    class Board(QWidget):
        """The dashboard: one main tile and the other tools as small tiles. A tap on a small tile makes it the
        main one; a tap on the main tile grows it to fill the dashboard, and again (or Esc) shrinks it back."""
        def __init__(self):
            super().__init__()
            self.setMinimumSize(420, 300)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        def layout_now(self):
            return gd.tiles(len(gt.minis(view())), self.width(), self.height(), st["ui"]["expanded"])

        def paintEvent(self, _event):
            p = QPainter(self)
            c = theme()
            p.fillRect(self.rect(), QColor(c["bg"]))
            lay, state = self.layout_now(), view()
            by_id = {r["id"]: r for r in st["shown"]}
            if state["main"] in by_id:
                draw_main(p, by_id[state["main"]], lay["main"], c)
            for tool_id, rect in zip(gt.minis(state), lay["minis"]):
                if tool_id in by_id:
                    draw_mini(p, by_id[tool_id], rect, c)
            p.end()

        def mousePressEvent(self, event):
            pos = event.position() if hasattr(event, "position") else event.pos()
            tap(gd.tile_at(self.layout_now(), int(pos.x()), int(pos.y())))

    class Page(QWidget):
        def keyPressEvent(self, event):
            if event.key() == Qt.Key.Key_Escape and collapse():
                event.accept()
                return
            super().keyPressEvent(event)

    page = Page()
    root = QVBoxLayout(page)
    root.setContentsMargins(8, 6, 8, 6)
    root.setSpacing(6)
    top = QHBoxLayout()
    fun = QLabel(FOR_FUN)                                   # always there, whatever else is on screen
    fun.setWordWrap(True)
    fun.setFont(style.pixel_font(16))
    top.addWidget(fun, 1)
    tools_b = QPushButton("TOOLS")
    help_b = QPushButton("?")
    for b in (tools_b, help_b):
        b.setMinimumHeight(40)
        top.addWidget(b)
    root.addLayout(top)

    middle = QHBoxLayout()
    board = Board()
    middle.addWidget(board, 1)

    drawer = QFrame()
    drawer.setObjectName("card")
    drawer.setFixedWidth(430)
    dl = QVBoxLayout(drawer)
    dl.setSpacing(2)
    drawer_title = QLabel(f"TOOLS: up to {gt.MOST_ACTIVE} on at once")
    drawer_title.setWordWrap(True)
    dl.addWidget(drawer_title)
    tool_buttons = {}
    for t in gt.TOOLS:
        b = QPushButton(gt.drawer_label(t["id"], False))
        b.setMinimumHeight(32)
        b.setToolTip(t["about"])
        b.setStyleSheet("text-align: left; padding-left: 8px;")
        b.clicked.connect(lambda _=False, tool_id=t["id"]: set_tool(tool_id, None))
        dl.addWidget(b)
        tool_buttons[t["id"]] = b
    drawer_note = QLabel("")
    drawer_note.setWordWrap(True)
    dl.addWidget(drawer_note)
    dl.addStretch(1)
    drawer_close = QPushButton("Close")
    drawer_close.setMinimumHeight(36)
    dl.addWidget(drawer_close)
    middle.addWidget(drawer)

    sessions = QListWidget()
    sessions.setFixedWidth(360)
    middle.addWidget(sessions)

    explainer = QFrame()
    explainer.setObjectName("card")
    el = QVBoxLayout(explainer)
    big = QLabel(gt.EXPLAINER)
    big.setWordWrap(True)
    big.setFont(style.pixel_font(32))
    el.addWidget(big)
    more = QLabel(gt.EXPLAINER_MORE)
    more.setWordWrap(True)
    el.addWidget(more)
    listed = QLabel("\n".join(f"{t['name']}: {t['about']}" for t in gt.TOOLS))
    listed.setWordWrap(True)
    listed.setFont(style.pixel_font(16))
    el.addWidget(listed)
    el.addStretch(1)
    got_it = QPushButton("Got it")
    got_it.setMinimumHeight(40)
    el.addWidget(got_it)
    middle.addWidget(explainer, 1)
    root.addLayout(middle, 1)

    status = QLabel("")
    status.setWordWrap(True)
    root.addWidget(status)
    row = QHBoxLayout()
    buttons = {}
    for key, text in (("record", "Record"), ("open", "Open session"), ("play", "Play"), ("back", "Step back"),
                      ("next", "Step on"), ("live", "Live")):
        b = QPushButton(text)
        b.setMinimumHeight(40)
        row.addWidget(b)
        buttons[key] = b
    row.addStretch(1)
    root.addLayout(row)

    def refresh():
        ui, state = st["ui"], view()
        explainer.setVisible(ui["explainer"])
        board.setVisible(not ui["explainer"])
        drawer.setVisible(ui["drawer"] and not ui["explainer"])
        sessions.setVisible(ui["sessions"] and not ui["explainer"])
        for tool_id, b in tool_buttons.items():
            b.setText(gt.drawer_label(tool_id, tool_id in st["state"]["active"]))
        drawer_note.setText(st["note"] or ("A replay shows the tools that were recorded; changes here apply when "
                                           "you go back to live." if replaying() else ""))
        tools_b.setText("Close TOOLS" if ui["drawer"] else "TOOLS")
        labels = button_labels(st["rec"] is not None, replaying(), st["playing"])
        for key in ("record", "play", "live"):
            buttons[key].setText(labels[key])
        for key in ("play", "back", "next", "live"):
            buttons[key].setEnabled(replaying())
        quiet = all(r["state"] != "ok" or r["says"] == NOTHING_SAYS for r in st["shown"])
        status.setText(status_text(st["rec"] is not None, replay_mark(st["head"], st["record"]) if replaying() else "",
                                   quiet, st["error"]))
        moving = (page.isVisible() and not ui["explainer"]
                  and gt.BY_ID.get(state["main"], {}).get("kind") == "radar" and (not replaying() or st["playing"]))
        if moving and not animate.isActive():
            animate.start(ANIMATE_MS)
        elif not moving and animate.isActive():
            animate.stop()
        board.update()

    def show(readings, now):
        before, st["shown"] = st["shown"], readings
        st["lit"] = keep_flares(st["lit"], {"tool": jumped(before, readings)}, now)
        for r in readings:
            st["trace"][r["id"]] = (st["trace"].get(r["id"], []) + [r["value"]])[-TRACE:]

    def show_replay(now):
        record = frame_at(st["records"], st["pos"])
        if record is not st["record"] or record is None:
            st["record"] = record
            show(replay_readings(record), now)

    def stop_recording():
        if st["rec"] is not None:
            try:
                st["rec"].close()
            except OSError:
                pass
        st["rec"], st["rec_last"] = None, None

    def tick():
        now = time.time()
        frame = make_frame(ss.read_heard(win), now)        # read only: what the pages already hold
        remember(st["history"], frame)
        st["meters"] = instruments(st["history"])
        active = st["state"]["active"]
        sources = gt.read_sources(win) if gt.needs_sources(active) else {}      # read only, and only when asked for
        reads = gt.readings(active, st["meters"], details(st["history"]), heard_strengths(frame["bands"]),
                            frame["ids"].get("bt"), sources, st["memory"], now)
        if st["rec"] is not None and due(st["rec_last"], now):
            try:
                text = session_line(frame, st["meters"], st["rec_started"], reads, st["state"]["main"]) + "\n"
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
            show_replay(now)
        else:
            show(reads, now)
        refresh()

    def record():
        st["error"] = ""
        if st["rec"] is not None:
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
                head, records = parse_session(f.read())
        except (OSError, ValueError) as e:
            st["error"] = f"Could not open that session: {e}"
            refresh()
            return
        st["head"], st["records"], st["pos"], st["playing"], st["record"] = head, records, 0.0, False, None
        st["view_main"], st["trace"], st["ui"]["sessions"] = None, {}, False
        show_replay(time.time())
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
            show_replay(time.time())
            refresh()

    def live():
        st["records"], st["head"], st["playing"], st["record"] = None, None, False, None
        st["view_main"], st["trace"] = None, {}
        buttons["record"].setFocus()
        tick()

    # ---- the tools: switched live, no restart; the choice is kept in the ghost folder
    def keep():
        gt.save_state(user_folder(), st["state"])

    def set_tool(tool_id, on=None):
        """Switch a tool on or off (on=None flips it). Returns the words saying why nothing changed, or ''."""
        if on is not None and (tool_id in st["state"]["active"]) == bool(on):
            return ""
        st["state"], st["note"] = gt.toggle(st["state"], tool_id)
        if not st["note"]:
            keep()
            if not replaying():
                tick()
                return ""
        refresh()
        return st["note"]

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

    def open_part(part, on=True):
        """Open or close 'drawer', 'explainer' or 'expanded'."""
        if part not in ("drawer", "explainer", "expanded"):
            return
        st["ui"][part] = bool(on)
        if part == "drawer" and on:
            st["ui"]["sessions"], st["note"] = False, ""
        if part == "explainer" and not on and not st["state"]["explained"]:
            st["state"] = dict(st["state"], explained=True)
            keep()
        refresh()
        if part == "drawer" and on:
            tool_buttons[gt.IDS[0]].setFocus()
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
            tools_b.setFocus()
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
    tools_b.clicked.connect(lambda: open_part("drawer", not st["ui"]["drawer"]))
    help_b.clicked.connect(lambda: open_part("explainer", not st["ui"]["explainer"]))
    drawer_close.clicked.connect(lambda: open_part("drawer", False))
    got_it.clicked.connect(lambda: open_part("explainer", False))

    animate = QTimer(page)                                  # only runs while a radar is the main tile on screen
    animate.timeout.connect(board.update)
    timer = QTimer(page)
    timer.timeout.connect(tick)
    timer.start(int(SAMPLE_SECONDS * 1000))
    page.ghost_timer = timer
    page.stop_recording = stop_recording
    page.stop = stop_recording              # the window's closeEvent stops the pages it lists (app.closing_listeners)
    # For a driver script or a test on the device: everything as plain data, and the same switches the buttons use.
    page.ghost_state = described            # () -> {"active", "main", "drawer", ..., "tools": {id: reading}}
    page.ghost_set_tool = set_tool          # (tool id, True/False) -> "" or why not
    page.ghost_set_main = make_main         # (tool id)
    page.ghost_open = open_part             # ("drawer" | "explainer" | "expanded", True/False)
    page.ghost_escape = collapse            # what Esc does
    page.ghost_tick = tick                  # take a reading now
    tick()
    return page

