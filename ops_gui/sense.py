# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""
Wi-Fi sensing: noticing movement near the uConsole from how Wi-Fi signals wobble.

Passive. It reads the signal strength the Wi-Fi driver already reports and never sends or scans anything. The maths
is in sense_dsp.py (a motion score in dB over a self measured noise floor, gates with minimum on and off times, a
multi-link shared-wobble measure and a note of a sharp change followed by stillness), borrowed from the ideas in wifisense-pi
and WiFi-Sense. This module is the glue: reading sources, the state machine, and the page.

It is a coarse sensor of how much the signal varies, not a camera. Movement is one cause of that variation;
interference and a transmitter changing power are others. It cannot see who or what or where, and signal strength
alone cannot do pose or heart rate (the pose and heart rate claims of RuView are not used).
The helpers at the top are pure so they can be tested without a radio.
"""
import json
import math
import os
import queue
import re
import subprocess
import threading
import time

from . import presence_scope, radar, room3d, sense_extra, style
from . import sense_dsp as dsp

SAMPLE_MS = 200                         # five readings a second from the connected link
CALIBRATE_SECONDS = 30
CHART_SECONDS = 60
WATERFALL_COLUMNS = 120                 # one column a second, two minutes
SENSITIVITY = {"Low": 2.0, "Medium": 0.0, "High": -2.0}       # dB added to the on and off lines
# sense_extra owns the three-step sensitivity vocabulary (Spectral's high/normal/low). Mapping our display names
# onto its keys means the level-shift test (sense_extra.link_shift) and this page share one set of names instead
# of each keeping its own copy. ENGINE_NAME is {"high": "High", ...}, so this is its inverse.
SENS_KEY = {display: key for key, display in sense_extra.ENGINE_NAME.items()}
STATE_WORDS = {"calibrating": "LEARNING THE ROOM", "quiet": "ALL QUIET", "recent": "RECENTLY VARIED",
               "movement": "SIGNAL VARYING"}
STATE_LEVEL = {"quiet": "good", "recent": "warn", "movement": "hot", "calibrating": "dim"}
WATERFALL_SECONDS = 120.0
ENVELOPE_TOP_DB = 24.0                  # the fixed top of the variation axis, so the picture never rescales itself
HEAT_STEPS = 24                         # colours in the waterfall's ramp
CONTRAST_EDGES = (dsp.QUIET_DB, dsp.MOTION_ON_DB, 12.0)       # high contrast: four flat steps, split here
FRAME_MS = 80                           # the page slides its pictures about 12 times a second while it is shown
ATTACK_S, DECAY_S = 0.12, 1.5           # the level bar and pulse rise at once and settle over a second and a half
PEAK_HOLD_S = 3.0                       # how long the thin peak line stays where the highest reading put it
PEAK_SECONDS = 10.0                     # the chart's peak mark looks this far back
NOW_TICK_S = 0.5                        # how long the mark for a newly arrived reading stays lit
MAX_GAP_S = 1.6                         # readings further apart than this are not joined by a line
LEVEL_SPAN = 1.6                        # the level bar is this many times as long as the way to the gate line
ENVELOPE_CAPTION = "signal variation over its quiet baseline, not who or what is there"
SHARED_CAPTION = "thin line: variation shared across {n} links. Agreement between links, not a location."
RAW_CAPTION = "signal {lo:.0f} to {hi:.0f} dBm"
RAMP_WORDS = {"dark": "brighter = more variation", "light": "darker = more variation"}
WATERFALL_CAPTION = "{ramp}, hatched = too few readings, dotted = none heard"
LEVEL_TIP = ("Fills toward the line where the signal counts as varying. The notch is where it counts as steady "
             "again. It shows how much the signal varies, nothing else.")
STRIP_SECONDS = 180.0                   # how far back each link's history strip goes
STRIP_COLUMNS = 60                      # so one cell is three seconds
UNSURE = -1                             # a strip cell with readings too sparse to call quiet or not
RELIABLE = 0.4                          # below this share of the expected readings a link's score is not trusted
ACTIVITY_WORDS = ("quiet", "subtle", "strong")
STRIP_CAPTION = ("Each link over the last 3 minutes, newest last: green quiet, orange subtle, red strong, "
                 "hatched not sure.")
LINK_CAPTION = "A lit line or arc means that link's signal is disturbed. It does not show a place in the room."
# Under the two flat views. Where a sender is drawn is only a tidy slot, and the picture has to say so.
RADAR_CAPTION = ("not a map: position on screen means nothing", "each arc is one link, nearer the centre = stronger signal")
ABOVE_CAPTION = ("not a map: position on screen means nothing", "nearer the centre = stronger signal")
SCOPE_CAPTION = ("Signal strength only", "Direction unknown")
PULSE_TIP = ("Pulses with how strongly the signal is being disturbed. It is not a picture of anything in the room.")


def parse_proc_wireless(text):
    """{interface: signal level in dBm} for every connected wireless interface in /proc/net/wireless."""
    out = {}
    for line in (text or "").splitlines()[2:]:
        parts = line.replace(":", " ", 1).split()
        if len(parts) < 5:
            continue
        try:
            level = float(parts[3].rstrip("."))
        except ValueError:
            continue
        if -120 <= level <= 0:
            out[parts[0]] = level
    return out


def read_levels(path="/proc/net/wireless"):
    try:
        with open(path) as f:
            return parse_proc_wireless(f.read())
    except OSError:
        return {}


def source_options(levels):
    """The interfaces that can be sensed through right now, strongest first, as [(name, text)]."""
    return [(name, f"{name}  {lvl:.0f} dBm") for name, lvl in sorted((levels or {}).items(), key=lambda kv: -kv[1])]


# ---- the air source: every sender heard by the internal MT7921 in monitor mode ----------------------------
# aiov2_ctl --wifi-listen does the radio work (root, passive, always restores the radio) and prints one JSON
# record a second. We pick the few steadiest senders and treat each as a link.
AIR_PREFIX = "air:"
AIR_IFACE = "wlan1"
AIR_CHANNELS = tuple(range(1, 14)) + (36, 40, 44, 48, 149, 153, 157, 161, 165)    # the ones the sudoers rules allow
AIR_LINKS = 3                 # how many senders to follow
AIR_SETTLE = 10               # seconds spent choosing them
AIR_MIN_SCORE = 5.0           # a steady sender is heard at least a few times a second


def air_args(channel):
    return ["sudo", "-n", "aiov2_ctl", "--wifi-listen", "--iface", AIR_IFACE, "--channel", str(channel),
            "--seconds", "3600", "--json"]


AIR_RESTORE = ["sudo", "-n", "aiov2_ctl", "--wifi-listen", "--restore", "--iface", AIR_IFACE]


def air_available(sys_net="/sys/class/net"):
    return os.path.isdir(os.path.join(sys_net, AIR_IFACE, "wireless"))


def air_channel(iw_text, default=6):
    """The channel the connected Wi-Fi uses (its access point is the best thing to listen to), or a default."""
    m = re.search(r"channel\s+(\d+)", iw_text or "")
    return int(m.group(1)) if m and int(m.group(1)) in AIR_CHANNELS else default


MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")


def air_target(bssid, channel):
    """(bssid, channel) for one access point the air source can be pointed at, or None when it cannot: no proper
    address, no channel known yet, or a channel the listener is not allowed to sit on."""
    mac = str(bssid or "").strip().lower()
    try:
        ch = int(channel)
    except (TypeError, ValueError):
        return None
    return (mac, ch) if MAC_RE.match(mac) and ch in AIR_CHANNELS else None


def air_source(channel, bssid=None):
    """The name of an air source in the source list: 'air:6' is every sender on channel 6, 'air:6:aa:bb:...' is
    just that one sender on it."""
    return f"{AIR_PREFIX}{channel}" + (f":{bssid}" if bssid else "")


def parse_air_source(source):
    """(channel, bssid or None) from an air source's name. ValueError for anything that is not one."""
    if not str(source or "").startswith(AIR_PREFIX):
        raise ValueError(f"not an air source: {source}")
    channel, _, bssid = source[len(AIR_PREFIX):].partition(":")
    return int(channel), (bssid.lower() or None)


def air_blocker(available, levels):
    """Why the air source cannot run right now, as (what is wrong, what to do), or None when it can. Survey and
    Sense share this so they say the same thing. The rail is never switched on here: the user is told to."""
    if not available:
        return ("The internal Wi-Fi radio is not there.", "Switch the USB rail on, wait a few seconds, then try again.")
    if AIR_IFACE in (levels or {}):
        return (f"{AIR_IFACE} is connected to a network.", "Disconnect it first: monitor mode would drop that connection.")
    return None


def source_title(source, label_for=None):
    """How a source is named in a notice or the activity list: a single followed sender by its name and channel,
    anything else as it is."""
    try:
        channel, bssid = parse_air_source(source)
    except ValueError:
        return source
    return f"{(label_for or mac_name)(bssid)} (channel {channel})" if bssid else source


def waiting_text(name, channel):
    """What the page says while one chosen sender has not been heard yet. It may never be: say why, plainly."""
    return (f"Nothing heard from {name} on channel {channel} yet. It may have moved to another channel or be out "
            "of range. Nothing is sent.")


def parse_air_line(line):
    """One JSON record from the listener, or None for anything else."""
    try:
        rec = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(rec, dict) or not isinstance(rec.get("links"), dict) or not isinstance(rec.get("t"), (int, float)):
        return None
    return rec


def mac_name(mac):
    return "ap " + mac[-8:]


class AirLinks:
    """Chooses the steadiest senders in the first few seconds, then reports just those, second by second.

    `label_for` names a sender: given the BSSID registry's own label() it shows a real SSID once one is known
    (from Survey or an ordinary Wi-Fi scan), instead of always just the last few characters of the address.

    `only` is one sender's address, picked by the user (in Survey): then there is nothing to choose, and just that
    sender is followed from the first record, whether or not it turns out to be a steady one."""

    def __init__(self, keep=AIR_LINKS, settle=AIR_SETTLE, label_for=None, only=None):
        self.keep, self.settle, self.label_for = keep, settle, label_for or mac_name
        self.only = (only or "").lower() or None
        self.score, self.seen, self.pinned = {}, 0, ([self.only] if self.only else None)
        self.last = {}                # the latest signal strength of each followed sender
        self.frames = {}              # frames heard from each followed sender in the newest record

    def _links(self, rec):
        """The record's senders. A chosen sender is matched in lower case, however the listener wrote it."""
        links = rec.get("links", {})
        return {str(m).lower(): v for m, v in links.items()} if self.only else links

    def feed(self, rec):
        """{link name: dBm} for the chosen senders in this record (empty while choosing)."""
        links = self._links(rec)
        if self.pinned is None:
            self.seen += 1
            for mac in set(self.score) | set(links):
                n = links.get(mac, [0, 0])[0]
                self.score[mac] = self.score.get(mac, 0.0) * 0.9 + n
            if self.seen < self.settle:
                return {}
            best = sorted((m for m, s in self.score.items() if s >= AIR_MIN_SCORE), key=lambda m: -self.score[m])
            if not best:
                return {}
            self.pinned = best[:self.keep]
        return {self.label_for(m): links[m][1] for m in self.pinned if m in links}

    def readings(self, rec):
        """{link name: [(time, dBm), ...]} for the chosen senders: every reading when the listener sent them,
        otherwise just the average for the second. Call after feed()."""
        out, links = {}, self._links(rec)
        self.frames = {}
        for m in self.pinned or []:
            entry = links.get(m)
            if not entry:
                continue
            pts = entry[2] if len(entry) > 2 and entry[2] else None
            name = self.label_for(m)
            if pts:
                out[name] = sorted((rec["t"] + float(off), float(dbm)) for off, dbm in pts)
            else:
                out[name] = [(rec["t"], float(entry[1]))]
            self.last[name] = out[name][-1][1]
            try:
                self.frames[name] = int(entry[0])
            except (TypeError, ValueError):
                self.frames[name] = len(out[name])
        return out


class AirFeed:
    """Runs the listener and hands its records over without blocking the page."""

    def __init__(self, channel=None, runner=subprocess.Popen, args=None, parse=None):
        self.channel, self.queue, self.error = channel, queue.Queue(), ""
        self.parse = parse or parse_air_line
        self.proc = runner(args or air_args(channel), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.exited_at = None
        self.readers = [threading.Thread(target=self._read, daemon=True),
                        threading.Thread(target=self._errors, daemon=True)]
        for reader in self.readers:
            reader.start()

    def _read(self):
        for line in self.proc.stdout:
            rec = self.parse(line)
            if rec:
                self.queue.put(rec)

    def _errors(self):
        self.error = (self.proc.stderr.read() or "").strip()

    def records(self):
        out = []
        while True:
            try:
                out.append(self.queue.get_nowait())
            except queue.Empty:
                return out

    def alive(self):
        return self.proc.poll() is None

    READERS_GRACE = 5.0          # seconds to wait for the last output after the process has gone

    def finished(self, clock=time.monotonic):
        """True once the process has ended AND everything it printed has been taken in. The process ending is
        noticed a moment before its last records are queued and its error text is stored, so asking alive()
        alone could make a scan that failed look like one that simply finished. Ask this first, then records().
        (If something else keeps the pipes open, the wait is given up after a few seconds.)"""
        if self.proc.poll() is None:
            return False
        if self.exited_at is None:
            self.exited_at = clock()
        return not any(r.is_alive() for r in self.readers) or clock() - self.exited_at > self.READERS_GRACE

    def exit_code(self):
        """What the process ended with (0 is a clean end), or None while it is still running."""
        return self.proc.poll()

    def problem(self):
        """Why it ended, in one line, or '' when it ended cleanly. Only meaningful once finished(). A process
        that ended with a failure code but said nothing still counts as a failure."""
        lines = (self.error or "").strip().splitlines()
        if lines:
            return lines[-1]
        code = self.exit_code()
        return f"It ended with an error (code {code}) and gave no reason." if code else ""

    def stop(self, runner=subprocess.run):
        """Ask it to stop (it puts the radio back itself), then make sure, whatever happened."""
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(2)
                except subprocess.TimeoutExpired:
                    return False
        try:
            restored = runner(AIR_RESTORE, capture_output=True, timeout=20)
            return getattr(restored, "returncode", None) == 0
        except (OSError, subprocess.SubprocessError):
            return False


CSI_PREFIX = "csi:"              # one link per subcarrier group the firmware reports
CSI_SOURCE = "csi"               # the single dropdown entry that turns CSI sensing on


def csi_args():
    """The command that streams CSI records as JSON lines (ops_agent.csi through the sudoers rule, listen only)."""
    return ["sudo", "-n", "aiov2_ctl", "--csi", "run"]


def parse_csi_line(line):
    """One CSI record ({'k': 'csi', 't', 'g', 'c', 's', 'r'}) from a JSON line, or None for anything else."""
    try:
        d = json.loads(line)
    except (ValueError, TypeError):
        return None
    return d if isinstance(d, dict) and d.get("k") == "csi" else None


def csi_blocker():
    """Why the CSI source cannot run now, as (what is wrong, what to do), or None when it can. It asks
    ops_agent.csi's own read-only support check, so the page greys out for exactly the reason the CLI would refuse
    (wrong board, firmware not built, nexutil or makecsiparams missing)."""
    try:
        from ops_agent import csi
        ok, why = csi.support()
    except Exception as exc:                           # a backend that will not even import must not break the page
        return ("CSI could not be checked.", str(exc))
    return None if ok else ("CSI cannot run on this board.", why)


def csi_option():
    """The CSI dropdown entry as (name, text, why): why is None when CSI can run, otherwise the reason it cannot,
    so the entry is always listed and a blocked one says what is wrong instead of silently vanishing."""
    blocked = csi_blocker()
    if blocked is None:
        return (CSI_SOURCE, "CSI on wlan0 (channel state, needs CM4)", None)
    what, why = blocked
    return (CSI_SOURCE, f"CSI on wlan0 - unavailable: {what}", why or what)


def fill_sources(combo, options, csi=None):
    """Refill the source dropdown with [(name, text)] and then the CSI entry. A blocked CSI entry is disabled in the
    combo model, so arrow keys and the trackball skip it, and carries its reason as tooltip and status text."""
    combo.clear()
    for name, text in options:
        combo.addItem(text, name)
    if csi is not None:
        name, text, why = csi
        combo.addItem(text, name)
        if why:
            item = combo.model().item(combo.count() - 1)
            item.setEnabled(False)
            item.setToolTip(why)
            item.setStatusTip(why)
    if not options and (csi is None or csi[2]):   # nothing usable at all
        combo.insertItem(0, "no connected Wi-Fi", None)
        combo.setCurrentIndex(0)


class CsiFeed(AirFeed):
    """Runs the CSI listener (ops_agent.csi via 'aiov2_ctl --csi run') and hands its JSON records over without
    blocking the page, like AirFeed. The CSI session restores the Wi-Fi firmware itself when it ends, so stopping
    only has to end the process; there is no separate radio-restore step."""

    def __init__(self, runner=subprocess.Popen, args=None, parse=None):
        super().__init__(channel=None, runner=runner, args=args or csi_args(), parse=parse or parse_csi_line)

    def stop(self, runner=subprocess.run):
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(2)
                except subprocess.TimeoutExpired:
                    return False
        return True


def lightness(colour):
    """How light a '#rrggbb' colour looks, from 0 (black) to 1 (white)."""
    def lin(c):
        c /= 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(colour[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def heat_ramp(mode="dark", contrast=None, steps=HEAT_STEPS, tokens=None):
    """The waterfall's colours for this theme, from "no more than the baseline" to "a lot more".

    One family of colour whose lightness only ever goes one way: from the card's own colour through the theme's
    two feature colours to a pale tip on dark, or to a deep one on light, so a stronger mark always means more
    variation and nothing else. It is the screensaver's ramp, cut where that one turns back. High contrast gets
    four flat steps."""
    from . import screensaver
    light = mode == "light"
    tok = tokens or style.TOKENS["light" if light else "dark"]
    contrast = style.HIGH_CONTRAST if contrast is None else contrast
    end = "#000000" if light else "#ffffff"
    near, far = sorted((tok["accent"], tok["accent2"]), key=lightness, reverse=light)
    if contrast:
        out = [tok["card"], near, far, end]
    else:
        per = max(2, steps // 3)
        tip = screensaver.mix(far, end, 0.6)
        out = screensaver.ramp(tok["card"], near, far, 6 * per)[:1 + 2 * per]
        out += [screensaver.mix(far, tip, i / per) for i in range(per + 1)]
    return sorted(out, key=lightness, reverse=light)         # whatever the feature colour, never out of order


def heat_at(ramp, db):
    """The ramp's colour for a score in dB over the baseline. More dB never gives an earlier colour."""
    db = db or 0.0
    if len(ramp) <= len(CONTRAST_EDGES) + 1:
        return ramp[min(len(ramp) - 1, sum(1 for edge in CONTRAST_EDGES if db >= edge))]
    k = max(0.0, min(1.0, db / ENVELOPE_TOP_DB))
    return ramp[int(round(k * (len(ramp) - 1)))]


def heat(db, mode="dark", contrast=None):
    """A colour for a motion score, in the theme's own colours."""
    return heat_at(heat_ramp(mode, contrast), db)


def ramp_caption(mode="dark"):
    return WATERFALL_CAPTION.format(ramp=RAMP_WORDS["light" if mode == "light" else "dark"])


# ---- what the signal views draw, worked out here so it can be tested without a screen ---------------------
# The rule for all of it: a mark on the screen is a reading that arrived. Nothing is drawn where none did, a
# score that cannot be trusted is drawn dashed or hatched, and the sliding between readings moves marks that are
# already there without making new ones.
def second_summary(scores, rels, arrived, calibrating=False):
    """What one second may honestly be drawn as: ((dB or None, sure), {link: (dB or None, sure)}).

    scores is {link: dB, or None before it has one}, rels {link: 0 to 1}, arrived {link: readings that came in
    this second}. A link with no new reading has no value this second: its last score is not held as if it were
    data. The first pair is the strongest link that was heard, and whether that link can be trusted."""
    links = {}
    for name, db in scores.items():
        heard = (arrived or {}).get(name, 0) > 0
        sure = not calibrating and link_sure((rels or {}).get(name))
        links[name] = (db if heard else None, sure)
    live = [(db, str(name), sure) for name, (db, sure) in links.items() if db is not None]
    if not live:
        return (None, False), links
    db, _name, sure = max(live, key=lambda item: item[:2])
    return (db, sure), links


def keep_recent(samples, now, seconds):
    """The (time, ...) samples no older than `seconds`."""
    return [s for s in samples if s[0] > now - seconds]


class Trace:
    """The last two minutes of what was measured, one record for each second that was worked out, for the chart
    and the waterfall. It only stores; None stays None."""

    def __init__(self, keep=WATERFALL_SECONDS):
        self.keep, self.rows = keep, []

    def push(self, t, hero, dbm=None, shared=None, links=None, learned=True):
        """hero is (dB or None, sure); links {name: (dB or None, sure, dBm or None, readings this second)};
        shared the dB the links vary together over their baseline, or None; learned whether the baseline is."""
        self.rows.append({"t": t, "db": hero[0], "sure": bool(hero[1]), "dbm": dbm, "shared": shared,
                          "links": dict(links or {}), "learned": bool(learned)})
        while self.rows and self.rows[0]["t"] <= t - self.keep:
            self.rows.pop(0)

    def hero(self):
        return [(r["t"], r["db"], r["sure"]) for r in self.rows]

    def shared(self):
        return [(r["t"], r["shared"], r["learned"]) for r in self.rows]

    def names(self):
        seen = []
        for r in self.rows:
            seen += [n for n in r["links"] if n not in seen]
        return seen

    def link(self, name):
        """[(time, dB or None, sure)] for one link; a second it was not in is a second with no value."""
        return [(r["t"],) + tuple(r["links"].get(name, (None, False))[:2]) for r in self.rows]

    def link_dbm(self, name):
        return [(r["t"], r["links"].get(name, (None, False, None))[2], True) for r in self.rows]

    def rate(self, name):
        """Readings that came in for this link in the newest second."""
        return self.rows[-1]["links"].get(name, (None, False, None, 0))[3] if self.rows else 0


def trace_segments(samples, rect, now, seconds, lo, hi, max_gap=MAX_GAP_S):
    """A line through the readings, as [(sure, [(x, y), ...])] in the (x, y, width, height) rect.

    samples are (time, value or None, sure), oldest first. Time runs across the rect with `now` on its far edge
    and `seconds` ago on its near one, so the newest reading is always at the edge and older ones only slide. The
    line is cut wherever a value is missing or two readings are too far apart, and again wherever trust changes,
    with the joining stroke given to the unsure piece. One reading alone is a piece of one point."""
    x0, y0, w, h = rect
    span, out, piece, last_t = (hi - lo) or 1.0, [], None, None
    for t, value, sure in samples:
        if value is None:
            piece, last_t = None, None
            continue
        x = x0 + (w - 1) - (now - t) / seconds * (w - 1)
        if x < x0:
            continue
        k = max(0.0, min(1.0, (value - lo) / span))
        pt = (int(round(min(x, x0 + w - 1))), int(round(y0 + (h - 1) - k * (h - 1))))
        sure = bool(sure)
        if piece is None or last_t is None or t - last_t > max_gap:
            piece = (sure, [pt])
            out.append(piece)
        elif sure == piece[0]:
            piece[1].append(pt)
        elif piece[0]:                                   # sure, then not: the unsure piece starts at the last point
            piece = (False, [piece[1][-1], pt])
            out.append(piece)
        else:                                            # not sure, then sure: the unsure piece runs up to this one
            piece[1].append(pt)
            piece = (True, [pt])
            out.append(piece)
        last_t = t
    return out


def db_y(db, rect, top=ENVELOPE_TOP_DB):
    """The y of a score on the fixed 0 to `top` dB axis of a rect, never outside it."""
    _x, y0, _w, h = rect
    k = max(0.0, min(1.0, (db or 0.0) / top))
    return int(round(y0 + (h - 1) - k * (h - 1)))


def band_rows(band, rect, top=ENVELOPE_TOP_DB):
    """(top y, height) of the shaded "normal quiet range" for a (low dB, high dB) band, or None without one."""
    if not band:
        return None
    hi_y, lo_y = db_y(max(band), rect, top), db_y(min(band), rect, top)
    return hi_y, max(1, lo_y - hi_y + 1)


def recent_peak(samples, now, seconds=PEAK_SECONDS):
    """The highest reading in the last few seconds, or None: where the chart's thin peak mark sits."""
    vals = [v for t, v, _sure in samples if v is not None and t > now - seconds]
    return max(vals) if vals else None


def envelope_layout(w, h):
    """Where the chart's parts go: the variation plot, the small signal strength strip under it (None when
    there is no room) and the baselines of the caption lines."""
    gutter, lines = 26, 2 if h >= 150 else 1
    foot = 12 * lines + 6
    raw_h = 22 if h >= 140 else 0
    plot_h = max(8, h - 6 - foot - (raw_h + 6 if raw_h else 0))
    plot_w = max(8, w - gutter - 6)
    raw = (gutter, 6 + plot_h + 6, plot_w, raw_h) if raw_h else None
    return {"plot": (gutter, 6, plot_w, plot_h), "raw": raw,
            "lines": [h - 4 - 12 * (lines - 1 - i) for i in range(lines)]}


def waterfall_layout(w, h, rows):
    """Where each link's row goes: its name, its cells, a small signal strength line and a readings tick. The
    extras are dropped, never squeezed, when the widget is narrow. Each part is (x, width); rows are their tops;
    words are the baselines of the two lines of words straight under the rows."""
    label = 92 if w >= 360 else 56 if w >= 220 else 0
    spark = 54 if w >= 420 else 0
    rate = 36 if w >= 300 else 0
    cells_x = 2 + (label + 4 if label else 0)
    cells_w = max(8, w - cells_x - (spark + 4 if spark else 0) - (rate + 4 if rate else 0) - 2)
    foot = 26
    row_h = max(6, min(22, (h - foot - 2) // max(1, rows) - 2))
    spark_x = cells_x + cells_w + 4
    rate_x = spark_x + (spark + 4 if spark else 0)
    return {"label": (2, label) if label else None, "cells": (cells_x, cells_w),
            "spark": (spark_x, spark) if spark else None, "rate": (rate_x, rate) if rate else None,
            "row_h": row_h, "rows": [2 + r * (row_h + 2) for r in range(rows)], "foot": foot,
            "words": [2 + rows * (row_h + 2) + 10, 2 + rows * (row_h + 2) + 22]}


def waterfall_cells(samples, x0, width, now, seconds=WATERFALL_SECONDS, step=1.0):
    """One row's cells as [(x, width, dB, sure)]: each reading covers the second that led up to it, with `now`
    on the far edge. Seconds with no value give no cell, so the gap shows. Cells tile without overlapping."""
    out, per = [], width / seconds
    for t, value, sure in samples:
        if value is None:
            continue
        far = x0 + width - (now - t) * per
        a, b = int(round(far - step * per)), int(round(far))
        a, b = max(x0, a), min(x0 + width, b)
        if b > a:
            out.append((a, b - a, value, bool(sure)))
    return out


def steady_order(rels):
    """Link names with the steadiest first. Steadiness is taken in coarse steps so rows do not swap places on
    every small change; links as steady as each other go by name."""
    return sorted(rels, key=lambda n: (-int(max(0.0, min(1.0, rels[n] or 0.0)) * 4), str(n)))


def rate_tick(rate, expected):
    """(how full the tick is, 0 to 1, its words) for the readings a link delivered this second."""
    rate = max(0, int(rate or 0))
    return (min(1.0, rate / expected) if expected else 0.0), f"{rate}/s"


def level_bar(db, on_db, off_db):
    """The calm level bar: how far the score is toward the line where it counts as varying. Fractions of the
    bar's length for the fill, the gate line and the notch where it counts as steady again."""
    top = max(1.0, on_db * LEVEL_SPAN)
    def frac(v):
        return max(0.0, min(1.0, (v or 0.0) / top))
    return {"fill": frac(db), "on": frac(on_db), "off": frac(off_db), "active": (db or 0.0) >= on_db}


def ease(shown, target, dt, attack=ATTACK_S, decay=DECAY_S):
    """Where a shown level is `dt` seconds later on its way to the reading: quickly up, slowly down, never past
    it. This is how a meter needle moves. It changes how a reading is arrived at, not what the reading is."""
    if dt <= 0 or shown == target:
        return shown
    k = 1.0 - math.exp(-dt / (attack if target > shown else decay))
    nxt = shown + (target - shown) * k
    return target if abs(target - nxt) < 0.002 else nxt


def peak_hold(peak, age, value, dt, hold=PEAK_HOLD_S):
    """(peak, how long it has stood): the highest reading of the last `hold` seconds. Fed readings, never the
    eased level, so the thin line only ever sits where a reading really was."""
    if value >= peak:
        return value, 0.0
    age += dt
    return (value, 0.0) if age >= hold else (peak, age)


def now_tick(age, life=NOW_TICK_S):
    """1 down to 0: how lit the "new reading" mark is `age` seconds after one arrived."""
    return 0.0 if age is None or age < 0 else max(0.0, 1.0 - age / life)


def display_now(data_t, age):
    """The time at the far edge of the scrolling pictures: the newest reading's own time plus how long ago it
    arrived. Marks slide by that much and no reading is given a new value."""
    return data_t + max(0.0, age or 0.0)


def scroll_px(age, seconds, width):
    """Whole pixels the picture has slid since the newest reading: it is only repainted when this changes."""
    return int(max(0.0, age or 0.0) / seconds * width)


def should_animate(watching, visible):
    """The sliding and easing only run while the page is watching and on screen."""
    return bool(watching and visible)


class PaintCache:
    """Keeps the per-reading drawing work from running on every repaint.

    A view works out its series, ranges, colours and cells only when `rebuild_for` returns true, which
    happens when a new reading arrives or the widget changes size or theme. Between readings the key is
    the same, so the view reuses what it has and only slides it by `shift`, the whole pixels the cached
    plot has moved since it was built. A mark that is drawn is still a reading that arrived: the cache
    only saves the work of laying the same readings out again."""

    def __init__(self):
        self.key, self.at = None, 0.0

    def rebuild_for(self, key, now):
        """True when the cache is stale for this (reading, width, height, theme) key. On a rebuild it
        anchors to `now`, so later shifts are measured from the moment the fresh cache was built."""
        if key == self.key:
            return False
        self.key, self.at = key, now
        return True

    def shift(self, now, seconds, width):
        """Whole pixels the cached plot has slid left since it was built, for `now` on a `seconds` window
        across `width`: the same step the view would have repainted at had it rebuilt every frame."""
        return scroll_px(now - self.at, seconds, width)


def pulse_eased(level, beat=0.0):
    """The header mark's ring sizes (0 to 1) for an eased level: up to three, each growing out of the one
    inside it. `beat` (1 fading to 0 after a reading arrives) swells them a little, so it beats on real
    readings and not on a clock."""
    level = max(0.0, min(1.0, level or 0.0))
    out, inner = [], 0.0
    for i in range(3):
        grow = min(1.0, level * 3 - i)
        if grow <= 0.05:
            break
        inner = inner + ((i + 1) / 3.0 * 0.88 - inner) * grow
        out.append(min(1.0, inner + 0.12 * max(0.0, min(1.0, beat))))
    return out


def shared_text(db, links):
    """The meter's words for the shared measure, or '' when there is nothing to compare."""
    return "" if db is None or links < 2 else f"Shared across {links} links {max(0.0, db):+.1f} dB"


def visual_snapshot(trace, mode="dark", contrast=None, gates=(dsp.MOTION_ON_DB, dsp.MOTION_OFF_DB), band=None,
                    shared_links=0, shown=0.0, peak=0.0, animating=False, age=None, order=(),
                    reliability=None, links=0):
    """Everything the signal views are drawing, as plain values, for a script that checks the page."""
    hero = trace.hero()
    newest = trace.rows[-1] if trace.rows else None
    return {
        "theme": mode, "ramp": heat_ramp(mode, contrast), "caption": [ENVELOPE_CAPTION, ramp_caption(mode)],
        "samples": len(hero), "gaps": sum(1 for _t, v, _s in hero if v is None),
        "unsure": sum(1 for _t, v, s in hero if v is not None and not s),
        "newest": None if newest is None else {k: newest[k] for k in ("t", "db", "sure", "dbm", "shared")},
        "gates": tuple(gates), "quiet_band": band, "shared_links": shared_links,
        "level": level_bar(newest["db"] if newest else 0.0, *gates), "shown_level": shown, "peak_level": peak,
        "animating": bool(animating), "frame_ms": FRAME_MS, "data_age": age, "rows": list(order),
        "confidence": None if reliability is None else confidence_word(reliability, links)}


def chart_range(values):
    """A steady (low, high) for the signal chart: the data with a little room, never narrower than 8 dB."""
    vals = [v for v in values if v is not None]
    if not vals:
        return -90.0, -40.0
    lo, hi = min(vals) - 2, max(vals) + 2
    if hi - lo < 8:
        mid = (hi + lo) / 2
        lo, hi = mid - 4, mid + 4
    return lo, hi


def q_trail(heights):
    """A few earlier heights of a post, oldest first, spaced a few seconds apart, excluding the newest."""
    return [h for h in heights[:-1][::-4]][:3]


def activity_level(db):
    """0 quiet, 1 subtle, 2 strong: the three steps a link's history strip is drawn in."""
    db = db or 0.0
    return 0 if db < dsp.QUIET_DB else 1 if db < 10.0 else 2


def link_sure(reliability):
    """Whether enough readings are arriving from a link for its score to mean anything."""
    return (reliability or 0.0) >= RELIABLE



# How far a motion reading can be trusted: steps from the share of expected readings that arrived.
CONFIDENCE_WORDS = ((0.7, "firm"), (0.4, "tentative"))


def confidence(reliability, links=1):
    """How far a motion reading can be trusted, 0 to 1, from the share of expected readings that arrived and
    whether more than one link agrees. It is never certainty: this is signal variation, not a measurement of
    the room, so even a full reading only says the signal was steady enough to believe the number, not what
    moved. Below the trust line it stays low; a second agreeing link lifts it a little."""
    rel = max(0.0, min(1.0, reliability or 0.0))
    if rel < RELIABLE:
        return rel / RELIABLE * 0.4
    span = 0.4 + 0.6 * (rel - RELIABLE) / (1.0 - RELIABLE)
    if (links or 0) >= 2:
        span += 0.1
    return min(1.0, span)


def confidence_word(reliability, links=1):
    """'firm', 'tentative' or 'too few readings' for how steadily the readings behind a score are arriving."""
    c = confidence(reliability, links)
    for edge, word in CONFIDENCE_WORDS:
        if c >= edge:
            return word
    return "too few readings"


def confidence_alpha(reliability, links=1, floor=0.35):
    """An opacity 0.35..1.0 for drawing a reading, so a reading backed by few samples is drawn fainter and never
    looks more certain than it is."""
    return floor + (1.0 - floor) * confidence(reliability, links)


def trust_note(state, reliability, links=1):
    """A short honest tag for the status line: how steadily the readings behind the current state are arriving.
    Empty while learning the room or when nothing is being heard, so it never puts a number on an empty page."""
    if state in (None, "calibrating") or not links:
        return ""
    return confidence_word(reliability, links)



def state_colour(state, mode="dark"):
    """The colour of the state word and the pulse, readable on this theme's card (yellow on white is not)."""
    from . import pixel
    m = "light" if mode == "light" else "dark"
    level = STATE_LEVEL.get(state, "dim")
    if level == "good":
        return style.good_colour(m)
    return pixel.palette(m)[level] if level in ("warn", "hot") else style.MUTED[m]


def pulse_rings(level, tick):
    """The header's activity mark: sizes (0 to 1) of the rings round its dot. None when still, up to three as the
    motion level (0 to 1) rises, and they swell on every other reading so it beats while something is going on.
    It is driven by readings, not a clock, and it sits in the header: it is not a picture of anything in the room."""
    n = int(round(max(0.0, min(1.0, level or 0.0)) * 3))
    swell = 0.12 if tick % 2 else 0.0
    return [min(1.0, (i + 1) / 3.0 * 0.88 + swell) for i in range(n)]


def join_names(names):
    names = [str(n) for n in names]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def paths_to(labels):
    """'the path to A' or 'the paths to A, B and C'. A path, between the uConsole and a sender, is the only kind of
    'where' signal strength can give."""
    labels = list(labels)
    return ("the path to " if len(labels) == 1 else "the paths to ") + join_names(labels)


def span_text(seconds):
    s = max(0, int(seconds or 0))
    return f"{s} s" if s < 90 else f"{s // 60} min"


def room_line(state, dbs, labels=None, on_db=dsp.PRESENCE_ON_DB, moving_for=None, still_for=None, unsure=()):
    """The one plain sentence over the room, built only from counts of links and seconds.

    dbs is {link: motion dB}, labels {link: how to name its sender}, on_db the score at which a link counts as
    disturbed, unsure the links with too few readings. It says which links are disturbed and for how long. It
    never says what is moving, how many, or where in the room: the radio cannot know."""
    labels = labels or {}

    def lab(name):
        return labels.get(name, name)
    if state == "calibrating" or not dbs:
        return "Learning the room. Nothing can be said about the signal yet."
    doubt = sorted((n for n in unsure if n in dbs), key=str)
    tail = ""
    if doubt:
        tail = (f" Too few readings on {paths_to(lab(n) for n in doubt)} to say whether "
                f"{'it is' if len(doubt) == 1 else 'they are'} quiet.")
    if state == "movement":
        trusted = {n: d for n, d in dbs.items() if n not in doubt} or dbs
        ranked = sorted(trusted, key=lambda n: (-(trusted[n] or 0.0), str(n)))
        hot = [n for n in ranked if (trusted[n] or 0.0) >= on_db] or ranked[:1]
        span = f", for {span_text(moving_for)}" if moving_for is not None else ""
        near = f"The signal on {paths_to(lab(n) for n in sorted(hot, key=str))} is varying more than its baseline"
        cause = " Movement near a path is one cause; interference and the transmitter changing power are others."
        if len(dbs) == 1:
            return f"{near}{span}.{cause}{tail}"
        if len(hot) == 1:
            return f"Varying on 1 of {len(dbs)} links{span}. {near}.{cause}{tail}"
        return (f"Varying on {len(hot)} of {len(dbs)} links, strongest on {paths_to([lab(hot[0])])}{span}. "
                f"{near}.{cause}{tail}")
    if len(doubt) == len(dbs):
        return "Too few readings to say whether the signal is varying."
    if state == "recent":
        ago = f" The signal last varied above its baseline {span_text(still_for)} ago." if still_for is not None else ""
        return f"Steady now.{ago}{tail}"
    still = f"Steady for {span_text(still_for)}." if still_for is not None else "Steady since the room was learned."
    return still + tail


class LinkHistory:
    """The last few minutes of every link's motion score, a reading a second, for the fading colour on its line in
    the room and the strip under it. It keeps scores only: what the signal did, not what caused it."""

    def __init__(self, keep=STRIP_SECONDS):
        self.keep, self.rows = keep, {}

    def push(self, now, dbs, sure=None):
        """Add this second's {link: dB}. `sure` is {link: False} for the ones whose score cannot be trusted."""
        for name, db in dbs.items():
            row = self.rows.setdefault(name, [])
            row.append((now, max(0.0, db or 0.0), bool((sure or {}).get(name, True))))
            while row and row[0][0] <= now - self.keep:
                row.pop(0)

    def trail(self, name, now):
        """What is left of the link's disturbance over the last minute. Untrusted scores leave no trail."""
        return room3d.trail_db([(t, db) for t, db, ok in self.rows.get(name, []) if ok], now)

    def strip(self, name, now, columns=STRIP_COLUMNS):
        """`columns` cells, oldest first: None for no reading, UNSURE, or the strongest activity level in that
        cell. A cell is only UNSURE when nothing in it could be trusted."""
        out, width = [None] * columns, self.keep / columns
        for t, db, ok in self.rows.get(name, []):
            k = columns - 1 - int((now - t) / width)
            if not 0 <= k < columns:
                continue
            code = activity_level(db) if ok else UNSURE
            out[k] = code if out[k] is None else max(out[k], code)
        return out


def event_text(kind, when=None):
    stamp = time.strftime("%H:%M:%S", time.localtime(when))
    words = {"movement_start": "signal started varying", "movement_end": "signal steady again",
             "presence_start": "signal disturbed", "presence_end": "signal settled",
             "learned": "room learned, now watching",
             "sharp_then_still": "a sharp change, then still",
             "kit_moving": "kit moving, room view paused",
             "kit_still": "kit still again",
             "kit_moved": "kit moved: every signal settled somewhere new",
             "relearn": "relearning the room"}
    return f"{stamp}  {words.get(kind, kind)}"


def kit_fix(tpv):
    """(mode, speed m/s, speed error or None) from a fresh gpsd TPV report for the kit-moved state, or None when
    there is no report or it carries no speed (a receiver without a fix yet)."""
    if not isinstance(tpv, dict):
        return None
    speed, eps = tpv.get("speed"), tpv.get("eps")
    mode = tpv.get("mode")
    if mode not in (2, 3) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or speed < 0:
        return None
    if eps is not None and (not isinstance(eps, (int, float)) or not math.isfinite(eps) or eps < 0):
        return None
    return int(mode), float(speed), eps


class KitFeed:
    """Feeds the engine's kit-moved state from what the uConsole can sense about itself: gpsd's speed (through
    the window's shared background reader, so gpsd is never asked on the screen's thread) about once a second
    while a fresh report is held, and the accelerometer on every tick when one is fitted. A board without an
    accelerometer is found out once and not asked again, so the kit state stays as it was with neither."""

    def __init__(self, tpv=None, accel=None, period=1.0):
        self.tpv, self.accel, self.period = tpv, accel or sense_extra.read_accel, period
        self.gps_at, self.has_accel, self.last_fix = None, True, None

    def feed(self, engine, now):
        if self.has_accel:
            g = self.accel()
            if g is None:
                self.has_accel = False
            else:
                engine.accel(g, now)
        if self.tpv is None or (self.gps_at is not None and 0 <= now - self.gps_at < self.period):
            return
        self.gps_at = now
        report = self.tpv()
        fix = kit_fix(report)
        if fix:
            stamp = report.get("time")
            if stamp is not None and stamp == self.last_fix:
                return                 # a held TPV is still just one fix
            self.last_fix = stamp
            engine.gps_fix(*fix, t=now)


def varying_action(kind, warned):
    """Decide what the "Signal varying" notice should do for one engine event on an interface, given whether a
    notice is already showing. Returns (action, warned-now): 'notify' once when it starts varying, 'withdraw'
    when it is steady again, or None while nothing changes, so the same warning is not repeated."""
    if kind == "movement_start" and not warned:
        return "notify", True
    if kind in ("movement_end", "kit_moving", "relearn") and warned:
        return "withdraw", False
    return None, warned


def csv_line(now, state, db, levels):
    """One row for the recording: time, state, motion dB, then each link's signal."""
    return ",".join([f"{now:.2f}", state, f"{db:.2f}"] + [f"{levels[k]:.1f}" if levels[k] is not None else "" for k in sorted(levels)])


def sense_record_line(now, state, db, levels, events, fix):
    """Carry event positions in private recordings, leaving both fields blank without a fix."""
    return csv_line(now, state, db, levels) + "," + "|".join(events) + "," + ",".join(
        str(fix[key]) if key in fix else "" for key in ("lat", "lon"))


class ActivityLog:
    """What has been going on, from the engine's states: how long since anything moved, how much movement in the
    last ten minutes, and which link is being disturbed most. Everything here is a count of what the signal did,
    nothing about who or what caused it."""

    WINDOW = 600.0

    def __init__(self):
        self.last_state, self.last_t = None, None
        self.moving_since, self.last_moved = None, None
        self.episodes = []            # (start, end) of each stretch of movement

    def update(self, state, now):
        if state == "movement" and self.moving_since is None:
            self.moving_since = now
        if state == "movement":
            self.last_moved = now
        elif self.moving_since is not None:
            self.episodes.append((self.moving_since, now))
            self.moving_since, self.last_moved = None, now
        self.episodes = [(a, b) for a, b in self.episodes if now - b < self.WINDOW]
        self.last_state, self.last_t = state, now

    def moved_seconds(self, now):
        total = sum(b - max(a, now - self.WINDOW) for a, b in self.episodes)
        if self.moving_since is not None:
            total += now - self.moving_since
        return max(0.0, total)

    def text(self, now, link_dbs=None):
        if self.last_state in (None, "calibrating"):
            return "Still learning the room."
        if self.last_state == "movement":
            first = "Varying now."
        elif self.last_moved is None:
            first = "No variation above the baseline since the room was learned."
        else:
            gap = int(now - self.last_moved)
            first = f"Steady for {gap}s." if gap < 90 else f"Steady for {gap // 60} min."
        second = self.history_text(now)
        hot = max((link_dbs or {}).items(), key=lambda kv: kv[1], default=None)
        third = f"Most disturbed: {hot[0]} ({hot[1]:+.0f} dB)." if hot and len(link_dbs) > 1 and hot[1] > 3 else ""
        return " ".join(x for x in (first, second, third) if x)

    def history_text(self, now):
        """Just the count for the last ten minutes, for under the room, where the line above it already says
        whether anything is moving now."""
        if self.last_state in (None, "calibrating"):
            return ""
        n = len(self.episodes) + (1 if self.moving_since is not None else 0)
        return (f"Last 10 minutes: {n} stretch{'es' if n != 1 else ''} of variation, "
                f"{int(self.moved_seconds(now))}s in all.")


class Engine:
    """The sensing state machine. Feed it readings and call step(); it says what changed.

    States: calibrating (learning what a still room looks like), quiet, recent (activity in the last while, but
    nothing moving now) and movement."""

    def __init__(self, sensitivity="Medium"):
        self._sens_name = sensitivity if sensitivity in SENSITIVITY else "Medium"
        self.offset = SENSITIVITY.get(sensitivity, 0.0)
        self.reset()

    def reset(self):
        self.links, self.started = {}, None
        self.state, self.db, self.fusion = "calibrating", 0.0, None
        self.shared = dsp.SharedSense()
        self.arrived, self.counted = {}, {}
        self.motion = self.presence = None
        self.sharp = dsp.SharpChange()
        self.last_step = None
        self.activity = ActivityLog()
        # The newer sensing sources, folded in from sense_extra so there is one engine, not a second one: steady
        # Bluetooth beacons join as extra links, the kit-moved state relearns the room when carried, and a step in
        # one link's level (someone stopping in a path) is measured for the views. All inert until fed.
        self.ble = sense_extra.BleLinks()
        self.kit = sense_extra.KitMotion()
        # On whenever sensing runs: with no gps or accelerometer KitMotion stays 'unknown' and only the settle test
        # (every steady signal settling somewhere new after a movement) can relearn the room.
        self.track_kit = True
        self.shifts = {}                # link -> level-shift z score, a person who stopped in a path

    def set_sensitivity(self, name):
        self._sens_name = name if name in SENSITIVITY else "Medium"
        self.offset = SENSITIVITY.get(name, 0.0)
        if self.motion:
            self._gates()

    def beacon(self, addr, rssi, t=None):
        """Feed one Bluetooth beacon reading. Steady devices become 'ble:' links at the next step (sense_extra
        decides which count), so the shared-wobble measure covers Bluetooth as well as Wi-Fi."""
        self.ble.beacon(addr, rssi, t)

    def gps_fix(self, mode, speed, eps=None, t=None):
        """Feed a gpsd fix for the kit-moved state; the first one wired turns the kit-moved relearn on."""
        self.track_kit = True
        self.kit.gps_fix(mode, speed, eps, t)

    def accel(self, g, t=None):
        """Feed an accelerometer magnitude in g for the kit-moved state; the first one wired turns it on."""
        if g is not None:
            self.track_kit = True
        self.kit.accel(g, t)

    def kit_label(self):
        """'kit moving' while the kit is being carried (so the views do not read the wobble as a room), else None."""
        return self.kit.label()

    def _gates(self):
        o = self.offset
        self.motion = dsp.Gate(dsp.MOTION_ON_DB + o, dsp.MOTION_OFF_DB + o, dsp.MOTION_MIN_ON, dsp.MOTION_MIN_OFF)
        self.presence = dsp.Gate(dsp.PRESENCE_ON_DB + o, dsp.PRESENCE_OFF_DB + o, dsp.PRESENCE_MIN_ON, dsp.PRESENCE_MIN_OFF)

    def add(self, name, t, value, native=5.0):
        link = self.links.get(name)
        if link is None:
            link = self.links[name] = dsp.LinkSense(name, native)
        if self.started is None:
            self.started = t
        link.add(t, value)

    @property
    def calibrate_s(self):
        """Learning takes longer for slow sources, whose score needs a long window to settle."""
        extra = max([l.window - 6.0 for l in self.links.values()] or [0.0])
        return CALIBRATE_SECONDS + 2.0 * max(0.0, extra)

    @property
    def progress(self):
        return 0.0 if self.started is None or not self.last_step else min(1.0, (self.last_step - self.started) / self.calibrate_s)

    def link_dbs(self):
        return {name: link.db for name, link in self.links.items()}

    def link_scores(self):
        """{link: dB}, with None for a link that has not had enough readings to be given a score yet."""
        return {name: (link.db if link.smooth is not None else None) for name, link in self.links.items()}

    def gate_lines(self):
        """(on, off) in dB: where the signal counts as varying, and where it counts as steady again."""
        return dsp.MOTION_ON_DB + self.offset, dsp.MOTION_OFF_DB + self.offset

    def quiet_band(self):
        """(low, high) in dB, never below 0: where the scores normally sit while the room is quiet, from the
        links' own quiet history. None until there is some."""
        got = [r for r in (link.quiet_range() for link in self.links.values()) if r]
        if not got:
            return None
        return max(0.0, min(lo for lo, _hi in got)), max(0.0, max(hi for _lo, hi in got))

    def step(self, now):
        """Recompute scores and the state. Returns a list of event kinds that happened ('movement_start' ...)."""
        events = []
        dt = 0.0 if self.last_step is None else max(0.0, now - self.last_step)
        self.last_step = now
        self.ble.feed(self, now)        # steady Bluetooth beacons join as extra links before this step counts them
        self.arrived = {name: link.total - self.counted.get(name, 0) for name, link in self.links.items()}
        self.counted = {name: link.total for name, link in self.links.items()}
        if self.track_kit and self.started is not None:
            events += self.kit.observe(self, now)
            if self.kit_label() or "relearn" in events:
                # Retain each link's samples but never score a moving receiver as room activity.
                self.state, self.db, self.fusion = "calibrating", 0.0, None
                self.activity.update(self.state, now)
                for link in self.links.values():
                    link.db = 0.0
                return events
        for link in self.links.values():
            link.update()
        self._measure_shifts(now)
        dbs = [link.db for link in self.links.values()]
        self.db = max(dbs) if dbs else 0.0
        if self.started is None:
            return events
        # how much the links vary together, over what they do in a quiet room: agreement, never a location
        self.fusion = self.shared.update(self.links.values(), now, quiet=self.db < dsp.QUIET_DB)
        if self.state == "calibrating":
            if now - self.started >= self.calibrate_s:
                for link in self.links.values():
                    link.freeze()
                self.shared.freeze()
                self._gates()
                self.state = "quiet"
                events.append("learned")
            return events
        was_move, was_pres = self.motion.state, self.presence.state
        move = self.motion.update(self.db, dt)
        # A sustained step can indicate presence without any movement-band energy.
        # Keep the measured dB, motion gate and sharp-event detector independent.
        shifted = any(z >= 1.0 for z in self.shifts.values())
        presence_db = max(self.db, self.presence.on_db) if shifted else self.db
        pres = self.presence.update(presence_db, dt) or move
        if move and not was_move:
            events.append("movement_start")
        if was_move and not move:
            events.append("movement_end")
        if pres and not was_pres:
            events.append("presence_start")
        if was_pres and not pres:
            events.append("presence_end")
        self.state = "movement" if move else "recent" if pres else "quiet"
        if self.sharp.update(self.db, now):
            events.append("sharp_then_still")
        self.activity.update(self.state, now)
        if self.track_kit:
            # The kit-moved state (sense_extra.KitMotion) relearns the room when the kit itself is carried, so a
            # move of the hardware is not read as a room full of movement. Fed by the Page's KitFeed.
            events += self.kit.settle(self, now, events)
        return events

    def _measure_shifts(self, now):
        """A step in one link's level (sense_extra.level_shift): someone who stopped in a signal path, which band
        power alone misses. Feed the presence gate only after calibration."""
        self.shifts = {}
        sens = SENS_KEY.get(self._sens_name, "normal")
        for name, link in self.links.items():
            if len(link.values) >= 10:
                _shift, z = sense_extra.link_shift(link, now, sens)
                if z > 0:
                    self.shifts[name] = z

    def reliability(self):
        rels = [l.reliability() for l in self.links.values()]
        return min(rels) if rels else 0.0

    def link_reliability(self):
        """{link: 0 to 1} measured up to the last step, not up to each link's own last reading, so a link that
        has gone silent reads as unreliable instead of as steady as when it was last heard."""
        return {name: link.reliability(now=self.last_step) for name, link in self.links.items()}

    def level(self):
        """0 to 1 for the meter: how far the score is toward the movement line."""
        top = dsp.MOTION_ON_DB + self.offset
        return max(0.0, min(1.0, self.db / (top * 1.6))) if self.state != "calibrating" else 0.0


BLE_HEARD_S = 30.0          # a beacon this recent means the Bluetooth page's scan is feeding us


class BeaconTap:
    """Takes beacon readings from the Bluetooth page's scan (bt_panel.BEACON_LISTENERS, so no second listener) and
    hands them to whichever Engine engine_of() returns, only while attached. The same reading repeated in a later
    snapshot is passed on once."""

    def __init__(self, engine_of):
        self.engine_of = engine_of
        self.on = False
        self.last = {}           # addr -> time of the last reading passed on
        self.heard_at = None

    def __call__(self, addr, rssi, t=None):
        if not self.on:
            return
        t = time.time() if t is None else t
        if addr in self.last and self.last[addr] >= t:
            return
        engine = self.engine_of()
        if engine is None:
            return
        if len(self.last) >= sense_extra.BLE_MAX_DEVICES:
            self.last = {a: stamp for a, stamp in self.last.items() if t - stamp <= sense_extra.BLE_QUIET_S}
            if addr not in self.last and len(self.last) >= sense_extra.BLE_MAX_DEVICES:
                return
        self.last[addr] = t
        self.heard_at = time.time()
        engine.beacon(addr, rssi, t)

    def attach(self):
        from . import bt_panel          # here, not at the top: bt_panel imports this module
        self.on, self.last, self.heard_at = True, {}, None
        bt_panel.add_beacon_listener(self)

    def detach(self):
        from . import bt_panel
        self.on, self.last, self.heard_at = False, {}, None
        bt_panel.remove_beacon_listener(self)


def ble_note(engine, heard_at, now=None):
    """The short line saying whether Bluetooth beacons are counted as links."""
    now = time.time() if now is None else now
    if heard_at is None or now - heard_at > BLE_HEARD_S:
        return "No recent Bluetooth readings"
    n = sum(1 for name in (engine.links if engine else {}) if name.startswith(sense_extra.BleLinks.PREFIX))
    return f"{n} Bluetooth link" + ("" if n == 1 else "s")


def build_page(win):
    """The Sense page for the Wi-Fi tab."""
    from .panel_widgets import compact_card as card
    from PyQt6.QtCore import QPoint, QPointF, QRect, Qt, QTimer
    from PyQt6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap, QPolygon
    from PyQt6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSplitter,
                                 QStackedWidget, QVBoxLayout, QWidget)
    from . import pixel

    def muted_colour():
        return QColor(style.MUTED["light" if theme() == "light" else "dark"])

    def text_colour():
        return QColor(style.TOKENS["light" if theme() == "light" else "dark"]["text"])

    def draw_pieces(p, pieces, colour, width=2):
        """Draw trace_segments(): a solid line where the score can be trusted, a thin dashed one where it
        cannot, a dot for a reading with no neighbour. Nothing is drawn across a gap."""
        for sure, pts in pieces:
            if len(pts) == 1:
                x, y = pts[0]
                p.fillRect(x - 1, y - 1, 3, 3, colour)
                continue
            p.setPen(QPen(colour, width) if sure else QPen(colour, 1, Qt.PenStyle.DashLine))
            p.drawPolyline(QPolygon([QPoint(x, y) for x, y in pts]))

    class Chart(QWidget):
        """The hero trace: how much the signal varies, in dB over its learned quiet level, on a fixed axis, with
        the two gate lines and the shaded range it normally keeps to while quiet. A thin second line shows how
        much the links vary together. The raw signal strength is the small strip underneath."""

        def __init__(self):
            super().__init__()
            self.setMinimumHeight(150)
            self.trace, self.raw, self.colour = Trace(), [], "#3fe0d0"
            self.gates, self.band, self.shared_n = (dsp.MOTION_ON_DB, dsp.MOTION_OFF_DB), None, 0
            self.now, self.age, self.key = 0.0, None, None
            self.cache, self.serial, self.prep = PaintCache(), 0, None

        def show_data(self, trace, raw, colour, gates, band, shared_n, now):
            """New readings, once a second."""
            self.trace, self.raw, self.colour = trace, raw, colour
            self.gates, self.band, self.shared_n = gates, band, shared_n
            self.now, self.age, self.key = now, 0.0, None
            self.serial += 1                                           # a new reading: the caches may rebuild
            self.update()

        def advance(self, now, age):
            """Between readings: slide what is there. Repaints only when it has moved a whole pixel."""
            self.now, self.age = now, age
            key = (scroll_px(age, CHART_SECONDS, self.width()), int(now_tick(age) * 4))
            if key != self.key:
                self.key = key
                self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            text = text_colour()
            muted = muted_colour()
            w, h = self.width(), self.height()
            hero = self.trace.hero()
            if not self.raw and not any(v is not None for _t, v, _s in hero):
                p.setPen(text)
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No signal yet")
                p.end()
                return
            fm = flat_font(p)
            if self.cache.rebuild_for((self.serial, w, h, theme()), self.now):
                # once a reading (and on a size or theme change): lay out the plot and build the polygons
                lay = envelope_layout(w, h)
                plot = lay["plot"]
                c = QColor(self.colour)
                fill = QColor(c)
                fill.setAlpha(45)
                pieces = trace_segments(hero, plot, self.now, CHART_SECONDS, 0.0, ENVELOPE_TOP_DB)
                shared = (trace_segments(self.trace.shared(), plot, self.now, CHART_SECONDS, 0.0, ENVELOPE_TOP_DB)
                          if self.shared_n >= 2 else [])
                if lay["raw"]:
                    lo, hi = chart_range([v for _t, v, _s in self.raw])
                    raw_pieces, raw_range = trace_segments(self.raw, lay["raw"], self.now, CHART_SECONDS, lo, hi), (lo, hi)
                else:
                    raw_pieces, raw_range = [], None
                self.prep = {"lay": lay, "plot": plot, "quiet": band_rows(self.band, plot), "c": c, "fill": fill,
                             "pieces": pieces, "shared": shared, "raw_pieces": raw_pieces, "raw_range": raw_range}
            prep = self.prep
            lay, plot = prep["lay"], prep["plot"]
            px, py, pw, ph = plot
            if prep["quiet"]:                                          # where it normally sits while quiet
                shade = QColor(muted)
                shade.setAlpha(60)
                p.fillRect(px, prep["quiet"][0], pw, prep["quiet"][1], shade)
            p.setPen(QPen(muted, 1))
            p.drawLine(px, py, px, py + ph - 1)
            p.drawLine(px, py + ph - 1, px + pw - 1, py + ph - 1)
            p.drawText(QPoint(2, py + 9), f"{ENVELOPE_TOP_DB:.0f}")
            p.drawText(QPoint(2, py + ph // 2 + 4), "dB")
            p.drawText(QPoint(2, py + ph - 1), "0")
            for db, word, dash in ((self.gates[0], "on", Qt.PenStyle.DashLine), (self.gates[1], "off", Qt.PenStyle.DotLine)):
                y = db_y(db, plot)
                p.setPen(QPen(muted, 1, dash))
                p.drawLine(px + 1, y, px + pw - 1, y)
                p.drawText(QPoint(px + 4, y - 2), word)
            base = py + ph - 1
            shift = self.cache.shift(self.now, CHART_SECONDS, pw)       # between readings: slide the cached plot
            p.save()
            p.setClipRect(px, py, pw, ph)
            p.translate(-shift, 0)
            for sure, pts in prep["pieces"]:                           # a soft fill, only under what is trusted
                if sure and len(pts) > 1:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(prep["fill"])
                    p.drawPolygon(QPolygon([QPoint(x, y) for x, y in pts] + [QPoint(pts[-1][0], base), QPoint(pts[0][0], base)]))
            p.setBrush(Qt.BrushStyle.NoBrush)
            if prep["shared"]:                                         # agreement between links, never a location
                draw_pieces(p, prep["shared"], text, 1)
            draw_pieces(p, prep["pieces"], prep["c"])
            p.restore()
            peak = recent_peak(hero, self.now)
            if peak is not None:                                       # the highest reading of the last few seconds
                y = db_y(peak, plot)
                p.fillRect(px + pw - 9, y, 9, 1, text)
            lit = now_tick(self.age)
            if lit > 0:                                                # a reading has just arrived
                mark = QColor(text)
                mark.setAlpha(int(255 * lit))
                p.fillRect(px + pw - 2, py, 2, 7, mark)
            if lay["raw"]:
                rx, ry, rw, rh = lay["raw"]
                lo, hi = prep["raw_range"]
                p.save()
                p.setClipRect(rx, ry, rw, rh)
                p.translate(-shift, 0)
                draw_pieces(p, prep["raw_pieces"], muted, 1)
                p.restore()
                p.setPen(muted)
                p.drawText(QPoint(2, ry + 10), "dBm")
                words = RAW_CAPTION.format(lo=lo, hi=hi) + f", last {CHART_SECONDS} seconds"
            else:
                words = f"last {CHART_SECONDS} seconds"
            lines = [ENVELOPE_CAPTION]
            if len(lay["lines"]) > 1:
                lines.append(SHARED_CAPTION.format(n=self.shared_n) if self.shared_n >= 2 else words)
            p.setPen(text)
            for y, line in zip(lay["lines"], lines):
                p.drawText(QPoint(4, y), fm.elidedText(line, Qt.TextElideMode.ElideRight, w - 8))
            p.end()

    class Waterfall(QWidget):
        """Variation over the last two minutes, one named row for each link, steadiest first. A stronger colour
        means more variation and nothing else. Cells are hatched where too few readings came in to trust, and the
        dotted ground shows through where none came in at all. Each row ends with a small line of its signal
        strength and a tick for the readings it delivered this second."""

        def __init__(self):
            super().__init__()
            self.setMinimumHeight(70)
            self.trace, self.order, self.expected = Trace(), [], {}
            self.now, self.key = 0.0, None
            self.cache, self.serial, self.prep = PaintCache(), 0, None

        def show_data(self, trace, order, expected, now):
            self.trace, self.order, self.expected = trace, list(order), dict(expected)
            self.now, self.key = now, None
            self.serial += 1                                               # a new reading: the caches may rebuild
            self.setMaximumHeight(max(70, len(self.order) * 24 + 30))      # no taller than its rows need
            self.update()

        def advance(self, now, age):
            self.now = now
            key = scroll_px(age, WATERFALL_SECONDS, self.width())
            if key != self.key:
                self.key = key
                self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            w, h = self.width(), self.height()
            if not self.order:
                p.end()
                return
            mode = theme()
            text = text_colour()
            muted = muted_colour()
            fm = flat_font(p)
            if self.cache.rebuild_for((self.serial, w, h, mode), self.now):
                # once a reading (and on a size or theme change): build the colour ramp, the layout and each
                # row's cells and spark, rather than sorting the ramp and the cells on every frame
                ramp = heat_ramp(mode)
                lay = waterfall_layout(w, h, len(self.order))
                cx, cw = lay["cells"]
                rh = lay["row_h"]
                rows = []
                for name in self.order:
                    cells = waterfall_cells(self.trace.link(name), cx, cw, self.now)
                    if lay["spark"]:
                        sx, sw = lay["spark"]
                        dbm = self.trace.link_dbm(name)
                        lo, hi = chart_range([v for _t, v, _s in dbm])
                        spark = trace_segments(dbm, (sx, 0, sw, rh), self.now, WATERFALL_SECONDS, lo, hi)
                    else:
                        spark = []
                    rate = rate_tick(self.trace.rate(name), self.expected.get(name, 1.0)) if lay["rate"] else None
                    rows.append({"name": name, "cells": cells, "spark": spark, "rate": rate})
                self.prep = {"ramp": ramp, "lay": lay, "rows": rows}
            prep = self.prep
            ramp, lay = prep["ramp"], prep["lay"]
            cx, cw = lay["cells"]
            rh = lay["row_h"]
            cell_shift = self.cache.shift(self.now, WATERFALL_SECONDS, cw)   # between readings: slide the cells
            none = QBrush(muted, Qt.BrushStyle.Dense6Pattern)           # nothing heard: not the same as quiet
            hatch = QBrush(muted, Qt.BrushStyle.BDiagPattern)           # heard, but too thinly to trust
            for y, row in zip(lay["rows"], prep["rows"]):
                if lay["label"]:
                    p.setPen(text)
                    p.drawText(QPoint(lay["label"][0], y + min(rh, 12) - 2),
                               fm.elidedText(str(row["name"]), Qt.TextElideMode.ElideRight, lay["label"][1]))
                p.fillRect(cx, y, cw, rh, QColor(ramp[0]))
                p.fillRect(cx, y, cw, rh, none)
                p.save()
                p.setClipRect(cx, y, cw, rh)
                p.translate(-cell_shift, 0)
                for x, cell, db, sure in row["cells"]:
                    p.fillRect(x, y, cell, rh, QColor(heat_at(ramp, db)))
                    if not sure:
                        p.fillRect(x, y, cell, rh, hatch)
                p.restore()
                if lay["spark"]:
                    sx, sw = lay["spark"]
                    spark_shift = self.cache.shift(self.now, WATERFALL_SECONDS, sw)
                    p.save()
                    p.setClipRect(sx, y, sw, rh)
                    p.translate(-spark_shift, 0)
                    draw_pieces(p, [(sure, [(x, y + yy) for x, yy in pts]) for sure, pts in row["spark"]], muted, 1)
                    p.restore()
                if lay["rate"]:
                    rx, _rw = lay["rate"]
                    full, words = row["rate"]
                    tall = int(round(full * rh))
                    p.fillRect(rx, y + rh - tall, 3, tall, text)
                    p.setPen(muted)
                    p.drawText(QPoint(rx + 6, y + min(rh, 12) - 2), words)
            axis_y, words_y = lay["words"]
            p.setPen(text)
            p.drawText(QPoint(cx, axis_y), "2 minutes ago")
            p.drawText(QPoint(cx + cw - fm.horizontalAdvance("now"), axis_y), "now")
            p.setPen(muted)
            p.drawText(QPoint(2, words_y), fm.elidedText(ramp_caption(mode), Qt.TextElideMode.ElideRight, w - 4))
            p.end()

    class LevelBar(QWidget):
        """A calm bar that fills toward the line where the signal counts as varying, with a notch where it counts
        as steady again and a thin line at the highest recent reading. The fill is eased like a meter needle;
        the peak line only ever sits where a reading was. Hatched when the score cannot be trusted."""

        def __init__(self):
            super().__init__()
            self.setFixedHeight(24)
            self.bar, self.colour, self.sure = level_bar(0.0, dsp.MOTION_ON_DB, dsp.MOTION_OFF_DB), "#3fe0d0", False
            self.shown, self.peak, self.key = 0.0, 0.0, None
            self.setToolTip(LEVEL_TIP)

        def show_data(self, bar, colour, sure):
            self.bar, self.colour, self.sure, self.key = bar, colour, sure, None
            self.update()

        def advance(self, shown, peak):
            self.shown, self.peak = shown, peak
            key = (int(shown * self.width()), int(peak * self.width()))
            if key != self.key:
                self.key = key
                self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            text = text_colour()
            muted = muted_colour()
            w, top, tall = self.width() - 2, 2, 9
            p.setPen(QPen(muted, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRect(0, top, w, tall))
            brush = QBrush(QColor(self.colour))
            if not self.sure:
                brush.setStyle(Qt.BrushStyle.Dense4Pattern)
            p.fillRect(1, top + 1, int(self.shown * (w - 1)), tall - 1, brush)
            on_x, off_x = 1 + int(self.bar["on"] * (w - 2)), 1 + int(self.bar["off"] * (w - 2))
            p.fillRect(on_x, top - 2, 1, tall + 4, text)                     # the gate line
            p.fillRect(off_x, top, 1, 4, text)                               # the notch: steady again below this
            if self.peak > 0:
                p.fillRect(1 + int(self.peak * (w - 2)), top + 1, 1, tall - 1, text)
            fm = flat_font(p)
            p.setPen(muted)
            p.drawText(QPoint(1, top + tall + 11), "quiet")
            p.drawText(QPoint(min(on_x + 4, w - fm.horizontalAdvance("active")), top + tall + 11), "active")
            p.end()

    def theme():
        return getattr(win, "theme", "dark")

    class Scope(QWidget):
        """Spectral's log-radius scope. Angles are hash slots, never bearings."""

        def __init__(self):
            super().__init__()
            self.setMinimumSize(300, 300)
            self.nodes, self.state = [], "calibrating"
            self.ticks = 0
            self.live = False
            # Repaint only the box round the old and new wedge on each timer step.
            self.sweep_ms = 0
            self.sweep_rect = None
            self.sweep_timer = QTimer(self)
            self.sweep_timer.setInterval(presence_scope.SWEEP_STEP_MS)
            self.sweep_timer.timeout.connect(self.sweep_step)
            # Two cached layers so a sweep step only blits: the static dial (rebuilt on resize or theme) and the
            # marks with their labels (rebuilt when a reading arrives, on resize or theme).
            self._layout, self._layout_key = None, None
            self._dial_cache, self._dial_key = None, None
            self._marks_cache, self._marks_key = None, None

        def set_nodes(self, nodes, state):
            marks = []
            for node in nodes:
                name = node.get("name")
                kind = "ble" if str(name).startswith(sense_extra.BleLinks.PREFIX) else "wifi"
                mark = presence_scope.scope_mark(name, node.get("dbm"), kind, node.get("sure"))
                if mark:
                    marks.append(mark)
            # Only the movement rings change on an otherwise identical reading.
            if marks == self.nodes and state == self.state and state != "movement":
                self.sync_sweep()
                return
            self.nodes, self.state = marks, state
            self.ticks += 1
            self._marks_cache = None
            self.sync_sweep()
            self.update()

        def sync_sweep(self):
            if self.live and self.nodes and self.isVisible() and self.state != room3d.KIT_MOVING:
                if not self.sweep_timer.isActive():
                    self.sweep_timer.start()
            elif self.sweep_timer.isActive():
                self.sweep_timer.stop()
                if self.isVisible():
                    self.update(self.wedge_area())  # clear even before the first tick or after resizing

        def showEvent(self, event):
            super().showEvent(event)
            self.sync_sweep()

        def hideEvent(self, event):
            super().hideEvent(event)
            self.sweep_timer.stop()

        def geometry_key(self):
            return self.width(), self.height(), self.devicePixelRatioF(), style.FONT_OVERRIDE

        def dial(self):
            key = self.geometry_key()
            if key != self._layout_key:
                fm = QFontMetrics(style.pixel_font(16))
                lines = radar.caption_lines(SCOPE_CAPTION, self.width() - 8, fm.horizontalAdvance)
                height = max(40, self.height() - len(lines) * fm.lineSpacing() - 12)
                self._layout = presence_scope.layout(self.width(), height)
                self._layout_key = key
            return self._layout

        def wedge_area(self):
            lay = self.dial()
            phase = presence_scope.sweep_angle(self.sweep_ms) / presence_scope.TAU
            return QRect(*presence_scope.sweep_wedge_rect(phase, lay["R"], lay["cx"], lay["cy"]))

        def sweep_step(self):
            self.sweep_ms += presence_scope.SWEEP_STEP_MS
            self.sweep_rect = self.wedge_area()
            self.update(self.sweep_rect)

        def paint_sweep(self, p, cx, cy, R, mode):
            """Draw the sweep with twelve fading slices."""
            a = presence_scope.sweep_angle(self.sweep_ms)
            base = QColor(room3d.colours(mode)["device"])
            p.setPen(Qt.PenStyle.NoPen)
            slices = 12
            wedge = presence_scope.SWEEP_WEDGE
            for i in range(slices):
                u0, u1 = i / slices, (i + 1) / slices
                c = QColor(base)
                c.setAlphaF(presence_scope.sweep_alpha(u0))
                p.setBrush(c)
                a0, a1 = a - u0 * wedge, a - u1 * wedge
                p.drawPolygon(QPolygon([QPoint(int(cx), int(cy)),
                                        QPoint(int(cx + math.cos(a0) * R), int(cy + math.sin(a0) * R)),
                                        QPoint(int(cx + math.cos(a1) * R), int(cy + math.sin(a1) * R))]))

        def layer(self):
            """A transparent pixmap the widget's size, at the screen's pixel ratio."""
            ratio = self.devicePixelRatioF()
            pm = QPixmap(max(1, int(self.width() * ratio)), max(1, int(self.height() * ratio)))
            pm.setDevicePixelRatio(ratio)
            pm.fill(Qt.GlobalColor.transparent)
            return pm

        def dial_pixmap(self, mode):
            """The static dial: floor, shaded near/mid/far bands named in words, the axes and the bearing ticks.
            Cached, and only drawn again when the size or the theme changes."""
            key = (self.geometry_key(), mode, room3d.colours(mode))
            if self._dial_cache is not None and self._dial_key == key:
                return self._dial_cache
            pm = self.layer()
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            col = room3d.colours(mode)
            lay = self.dial()
            cx, cy, R, RB, k = lay["cx"], lay["cy"], lay["R"], lay["RB"], lay["k"]
            p.fillRect(0, 0, self.width(), self.height(), QColor(col["floor"]))
            # Near, mid and far, shaded from the outside in so the near band reads as the strongest. Named rather
            # than given in metres: a signal strength is not a range.
            bands = presence_scope.band_radii(R)
            p.setPen(Qt.PenStyle.NoPen)
            for i, (_name, _inner, outer) in reversed(list(enumerate(bands))):
                shade = QColor(col["grid"])
                shade.setAlphaF(0.10 + 0.08 * (len(bands) - 1 - i))
                p.setBrush(QColor(col["floor"]))
                p.drawEllipse(QPointF(cx, cy), outer, outer)
                p.setBrush(shade)
                p.drawEllipse(QPointF(cx, cy), outer, outer)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setFont(style.pixel_font(16))
            for name, _inner, outer in bands:
                p.setPen(QPen(QColor(col["grid"]), 1))
                p.drawEllipse(QPointF(cx, cy), outer, outer)
                p.setPen(QPen(QColor(col["text"]), 1))
                p.drawText(int(cx + 4), int(cy - outer + 16), name)
            p.setPen(QPen(QColor(col["grid"]), 1))
            for (x0, y0), (x1, y1) in presence_scope.crosshair(R, cx, cy):
                p.drawLine(int(x0), int(y0), int(x1), int(y1))
            for t in presence_scope.bearing_ticks(RB, k):
                a = t["a"]
                p.setPen(QPen(QColor(col["text"] if t["major"] else col["grid"]), 2 if t["major"] else 1))
                p.drawLine(int(cx + math.cos(a) * t["r0"]), int(cy + math.sin(a) * t["r0"]),
                           int(cx + math.cos(a) * t["r1"]), int(cy + math.sin(a) * t["r1"]))
            p.end()
            self._dial_cache, self._dial_key = pm, key
            return pm

        def marks_pixmap(self, mode):
            """The marks, the kit at the centre, their labels and the caption, on a transparent layer drawn over
            the sweep. Cached until the next reading, a resize or a theme change."""
            key = (self.geometry_key(), mode, room3d.colours(mode))
            if self._marks_cache is not None and self._marks_key == key:
                return self._marks_cache
            pm = self.layer()
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            w, h = self.width(), self.height()
            col = room3d.colours(mode)
            lay = self.dial()
            cx, cy, R, k = lay["cx"], lay["cy"], lay["R"], lay["k"]
            if self.state == "movement":
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(room3d.heat_colour(12.0, mode)), 1))
                for r_px, _fade in presence_scope.motion_rings((self.ticks % 16) / 16.0, R):
                    p.drawEllipse(QPointF(cx, cy), r_px + 12 * k, r_px + 12 * k)
            items = []
            for dx, dy, kind, text, sure in self.nodes:
                x, y = cx + dx * R, cy + dy * R
                dr = max(3.0, presence_scope.dot_radius(kind, k))
                p.setPen(QPen(QColor(col["text"] if sure else col["unsure"]), 1,
                              Qt.PenStyle.SolidLine if sure else Qt.PenStyle.DashLine))
                p.setBrush(QColor(presence_scope.method_colour(kind)))
                if kind == "ble":
                    p.drawRect(QRect(round(x - dr), round(y - dr), round(2 * dr), round(2 * dr)))
                else:
                    p.drawEllipse(QPointF(x, y), dr, dr)
                items.append((int(x), int(y - dr - radar.LABEL_CHIP_H - 2), text, sure, -math.hypot(dx, dy)))
            p.setPen(QPen(QColor(col["edge"]), 1))
            p.setBrush(QColor(col["device"]))
            p.drawRect(QRect(int(cx) - 5, int(cy) - 5, 10, 10))
            fm = flat_font(p)
            caption_top = flat_caption(p, fm, col, w, h, SCOPE_CAPTION)
            flat_labels(p, fm, col, items, w, caption_top)
            state_caption(p, fm, col, w, caption_top, self.state)
            p.end()
            self._marks_cache, self._marks_key = pm, key
            return pm

        def paintEvent(self, event):
            mode = theme()
            dial, marks = self.dial_pixmap(mode), self.marks_pixmap(mode)
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            p.setClipRect(event.rect())                          # a sweep step repaints only its wedge's box
            p.drawPixmap(0, 0, dial)
            lay = self.dial()
            if self.live and self.nodes and self.state != room3d.KIT_MOVING:
                self.paint_sweep(p, lay["cx"], lay["cy"], lay["R"], mode)
            p.drawPixmap(0, 0, marks)
            p.end()

    class Room3D(QWidget):
        """The room in 3D: the uConsole in the middle, a post for each followed sender, and a line for each link
        that lights up while its signal is disturbed and fades over the next minute. The floor is a plain grid and
        is never shaded, because no spot on it is a real place. It shows which links are disturbed, not people and
        not a place. Drag to turn it (it settles on a tidy angle), double click to reset."""

        def __init__(self):
            super().__init__()
            self.setMinimumSize(240, 230)
            self.posts, self.state = [], "calibrating"
            self.trails = {}
            self.yaw, self.drag = room3d.YAWS[0], None
            self.tick = 0                          # readings so far: the only thing that moves the picture

        def set_nodes(self, nodes, state):
            """New readings once a second: lay the posts out here, not while painting."""
            self.posts = room3d.layout(nodes)
            self.state = state
            self.tick += 1
            for p in self.posts:
                tr = self.trails.setdefault(p["name"], [])
                tr.append(p["height"])
                del tr[:-13]
            self.update()

        def mousePressEvent(self, e):
            if e.button() != Qt.MouseButton.LeftButton:
                return
            self.drag = (e.position().x(), self.yaw)

        def mouseMoveEvent(self, e):
            if e.buttons() != Qt.MouseButton.LeftButton:
                return
            if self.drag:
                self.yaw = self.drag[1] + (e.position().x() - self.drag[0]) * 0.012
                self.update()

        def mouseReleaseEvent(self, e):
            if e.button() != Qt.MouseButton.LeftButton:
                return
            if self.drag:
                self.yaw, self.drag = room3d.snap_yaw(self.yaw), None
                self.update()

        def mouseDoubleClickEvent(self, e):
            if e.button() != Qt.MouseButton.LeftButton:
                return
            self.yaw = room3d.YAWS[0]
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            w, h = self.width(), self.height()
            scale, cx, cy = room3d.fit(w, h, self.yaw)
            mode = theme()
            col = room3d.colours(mode)

            def P(x, y, z):
                sx, sy, d = room3d.project(x, y, z, self.yaw, scale, cx, cy)
                return QPoint(round(sx), round(sy)), d
            outline = QPen(QColor(col["grid"]), 1)
            n, step = room3d.CELLS, 2 * room3d.FLOOR / room3d.CELLS
            for i in range(n):
                for j in range(n):
                    x0, z0 = -room3d.FLOOR + i * step, -room3d.FLOOR + j * step
                    poly = QPolygon([P(x0, 0, z0)[0], P(x0 + step, 0, z0)[0], P(x0 + step, 0, z0 + step)[0], P(x0, 0, z0 + step)[0]])
                    p.setPen(outline)                                         # a plain grid: no tile is ever lit
                    p.setBrush(QColor(col["floor"]))
                    p.drawPolygon(poly)
            middle = P(0, 0, 0)[0]
            kit = self.state == room3d.KIT_MOVING                                # carried: nothing here is the room
            for q in self.posts:                                                 # each link, under the posts
                look = room3d.link_look(q["db"], q["trail"], q["sure"], self.state)
                if look["kind"] == "kit":
                    p.setPen(QPen(QColor(col["kit"]), 1))
                    p.drawLine(middle, P(q["x"], 0, q["z"])[0])
                    continue
                if look["kind"] == "unsure":                                     # not known: dashed, never "quiet"
                    p.setPen(QPen(QColor(col["unsure"]), 1, Qt.PenStyle.DashLine))
                elif look["kind"] == "quiet":
                    p.setPen(QPen(QColor(col["quiet"]), 1))
                else:
                    p.setPen(QPen(QColor(room3d.heat_colour(look["shown"], mode)), look["width"]))
                p.drawLine(middle, P(q["x"], 0, q["z"])[0])
                p.setPen(QPen(QColor(col["text"]), 1))
                for (ax, az), (bx, bz) in room3d.ripple_bars(q, self.tick):      # bars all along it, stepping per reading
                    p.drawLine(P(ax, 0, az)[0], P(bx, 0, bz)[0])

            def prism(x, z, half, height, colour, edge):
                base = [(x - half, z - half), (x + half, z - half), (x + half, z + half), (x - half, z + half)]
                faces = []
                for k in range(4):
                    (ax, az), (bx, bz) = base[k], base[(k + 1) % 4]
                    quad = QPolygon([P(ax, 0, az)[0], P(bx, 0, bz)[0], P(bx, height, bz)[0], P(ax, height, az)[0]])
                    faces.append((P((ax + bx) / 2, 0, (az + bz) / 2)[1], quad, 110 + 25 * k))
                for _d, quad, dark in sorted(faces, key=lambda f: f[0]):          # far sides first
                    p.setPen(QPen(edge, 1))
                    p.setBrush(QColor(colour).darker(dark))
                    p.drawPolygon(quad)
                p.setBrush(QColor(colour))
                p.drawPolygon(QPolygon([P(ax_, height, az_)[0] for ax_, az_ in base]))

            edge = QColor(col["edge"])
            items = [(P(0, 0, 0)[1], "device", None)] + [(P(q["x"], 0, q["z"])[1], "post", q) for q in self.posts]
            for _d, kind, q in sorted(items, key=lambda it: it[0]):                # far ones first, near ones over them
                if kind == "device":
                    prism(0, 0, 0.13, 0.32, col["device"], QColor("#ff9a6a") if self.state == "movement" else edge)
                    continue
                if not q["sure"]:                                                 # an empty outline: nothing known
                    prism(q["x"], q["z"], 0.09, 0.06, col["floor"], QColor(col["unsure"]))
                    continue
                if kit:                                                           # greyed out, no trail caps
                    prism(q["x"], q["z"], 0.09, q["height"], room3d.post_colour(q["db"], mode, self.state), edge)
                    continue
                for old in q_trail(self.trails.get(q["name"], [])):                # faint caps where it was a few seconds ago
                    p.setPen(QPen(QColor(room3d.heat_colour(4.0, mode)), 1))
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    h0 = 0.09
                    p.drawPolygon(QPolygon([P(q["x"] + dx, old, q["z"] + dz)[0] for dx, dz in ((-h0, -h0), (h0, -h0), (h0, h0), (-h0, h0))]))
                prism(q["x"], q["z"], 0.09, q["height"], room3d.heat_colour(q["db"], mode), edge)
            fm = flat_font(p)                                               # labels last, the same chamfered chips as the flat views
            items = []
            for q in self.posts:
                top = P(q["x"], q["height"] if q["sure"] else 0.06, q["z"])[0]
                items.append((top.x(), top.y() - 16, room3d.post_label(q["label"], q["db"], q["sure"]),
                              q["sure"], q["db"]))
            flat_labels(p, fm, col, items, w, h)
            p.setPen(QColor(col["caption"]))
            p.drawText(QPoint(4, h - 4), "nearer = stronger signal, direction unknown")
            state_caption(p, fm, col, w, h, self.state)
            p.end()

    class Strips(QWidget):
        """A thin strip for each link under the room: the last three minutes as quiet, subtle or strong, hatched
        where too few readings came in to say. Redrawn only when a new reading arrives."""

        ROW, NAME = 12, 108

        def __init__(self):
            super().__init__()
            self.rows = []
            self.setFixedHeight(0)

        def set_rows(self, rows):
            self.rows = rows
            self.setFixedHeight(len(rows) * (self.ROW + 2) + 2 if rows else 0)
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            mode = theme()
            col = room3d.colours(mode)
            font = QFont(self.font())
            font.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
            font.setPointSize(8)
            p.setFont(font)
            cell = max(2, (self.width() - self.NAME - 2) // STRIP_COLUMNS)
            for r, (label, codes) in enumerate(self.rows):
                y = 1 + r * (self.ROW + 2)
                p.setPen(QColor(col["text"]))
                p.drawText(QPoint(2, y + 10), str(label)[-16:])
                p.fillRect(self.NAME, y, cell * len(codes), self.ROW, QColor(col["floor"]))
                for i, code in enumerate(codes):
                    if code is None:
                        continue
                    brush = QBrush(QColor(room3d.strip_colour(code, mode)))
                    if code < 0:                                              # not sure: hatched, not a flat colour
                        brush.setStyle(Qt.BrushStyle.Dense5Pattern)
                    p.fillRect(self.NAME + i * cell, y, cell, self.ROW, brush)
            p.end()

    class Pulse(QWidget):
        """The header's activity mark: a dot with rings that grow with the motion level. Abstract on purpose, and
        in the header rather than the room: it is not a picture of anything and has no place."""

        def __init__(self):
            super().__init__()
            self.setFixedSize(30, 30)
            self.rings, self.colour = [], style.MUTED["dark"]
            self.setToolTip(PULSE_TIP)

        def show_rings(self, rings, colour):
            if (rings, colour) == (self.rings, self.colour):
                return
            self.rings, self.colour = rings, colour
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            c = QColor(self.colour)
            mid = self.width() // 2
            p.fillRect(mid - 2, mid - 2, 5, 5, c)
            p.setPen(QPen(c, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for f in self.rings:
                half = 3 + round(f * (mid - 4))
                p.drawRect(QRect(mid - half, mid - half, 2 * half, 2 * half))
            p.end()

    def link_pen(look, col, mode):
        """The pen for one link in the flat views, from the same look the room's lines use: dashed and muted when
        not sure, a thin calm line when quiet, else wider and hotter the more it is disturbed."""
        if look["kind"] == "kit":
            return QPen(QColor(col["kit"]), 1)
        if look["kind"] == "unsure":
            return QPen(QColor(col["unsure"]), 1, Qt.PenStyle.DashLine)
        if look["kind"] == "quiet":
            return QPen(QColor(col["quiet"]), 1)
        return QPen(QColor(room3d.heat_colour(look["shown"], mode)), look["width"])

    def flat_font(p):
        font = style.pixel_font(16)                       # crisp 16px Spleen, the smallest size the pixel font owns
        p.setFont(font)
        return QFontMetrics(font)

    def label_chip(p, rect, fill, line):
        """A chip with its top left and bottom right corners cut, the one shape the whole app uses, drawn straight
        into the view rather than from a skin image because it moves with its arc."""
        x, y, w, h = rect
        c = 4
        poly = QPolygon([QPoint(x + c, y), QPoint(x + w - 1, y), QPoint(x + w - 1, y + h - 1 - c),
                         QPoint(x + w - 1 - c, y + h - 1), QPoint(x, y + h - 1), QPoint(x, y + c)])
        p.setPen(QPen(QColor(line), 1))
        p.setBrush(QColor(fill))
        p.drawPolygon(poly)

    def flat_labels(p, fm, col, items, w, bottom):
        """Every sender's name as a chamfered 16px chip, measured and pushed apart so none ever writes over
        another. `items` is [(cx, top, text, sure, strong)]. Where a crowded view leaves no room, a sender gets a
        small numbered tag at its spot instead and is named by that number in a compact list above the caption,
        sure senders and stronger signals keeping their name first. The chip is drawn with the pen cleared to a
        line width of one so a thick link pen never thickens its edge."""
        anchors = [{"cx": cx, "top": top, "w": radar.chip_width(fm.horizontalAdvance(text)), "name": text,
                    "text": text, "sure": sure, "rank": (0 if sure else 1, -strong)}
                   for cx, top, text, sure, strong in items]
        laid = radar.place_labels(anchors, w, bottom)
        for chip in laid["chips"]:
            x, y, cw, ch = chip["rect"]
            label_chip(p, chip["rect"], col["label_bg"], col["label_edge"])
            p.setPen(QColor(col["text"] if chip["sure"] else col["caption"]))
            p.drawText(QPoint(x + radar.LABEL_CHIP_PAD, y + ch - 6), chip["text"])
        for tag in laid["tags"]:
            tx, ty = tag["at"]
            s = radar.LABEL_TAG
            x = max(2, min(w - s - 2, tx - s // 2))
            y = max(2, min(bottom - s, ty))
            label_chip(p, (x, y, s, s), col["label_bg"], col["label_edge"])
            p.setPen(QColor(col["text"] if tag["sure"] else col["caption"]))
            p.drawText(QPoint(x + 5, y + s - 4), str(tag["n"]))
        if laid["tags"]:                                  # the compact sender list: which number is which name
            p.setPen(QColor(col["caption"]))
            top = bottom - 16 * len(laid["tags"])
            for i, tag in enumerate(laid["tags"]):
                p.drawText(QPoint(4, top + 16 * i + 13), str(tag["n"]) + " " + tag["name"])

    def flat_caption(p, fm, col, w, h, parts):
        lines = radar.caption_lines(parts, w - 8, fm.horizontalAdvance)
        p.setPen(QColor(col["caption"]))
        first_baseline = h - 4 - fm.descent() - fm.lineSpacing() * (len(lines) - 1)
        for i, text in enumerate(lines):
            p.drawText(QPoint(4, first_baseline + fm.lineSpacing() * i), text)
        return first_baseline - fm.ascent() - radar.LABEL_GAP

    def state_caption(p, fm, col, w, h, state):
        """A caption centred over the whole view for a state that has one (the kit itself moving), on a card chip
        so it reads over the grid and the greyed bars."""
        text = room3d.state_caption(state)
        if not text:
            return
        tw, th = fm.horizontalAdvance(text) + 12, fm.height() + 6
        box = QRect((w - tw) // 2, (h - th) // 2, tw, th)
        p.setPen(QPen(QColor(col["label_edge"]), 1))
        p.setBrush(QColor(col["label_bg"]))
        p.drawRect(box)
        p.setPen(QColor(col["kit_caption"]))
        p.drawText(box, int(Qt.AlignmentFlag.AlignCenter), text)

    class Radar(QWidget):
        """Rings for signal strength and one arc for each sender. The arc thickens and heats while that link's
        signal is disturbed, keeps a fading colour for a minute after, and is dashed when too few readings arrive
        to say. There is no sweeping beam: a beam that turns looks like the radio searching in a direction, which
        it cannot do. Which part of the circle an arc takes means nothing. Redrawn only when a reading arrives."""

        def __init__(self):
            super().__init__()
            self.setMinimumSize(320, 260)
            self.segments, self.state = [], "calibrating"
            self.tick = 0                          # readings so far: the only thing that changes the picture

        def set_nodes(self, nodes, state):
            self.segments, self.state = radar.segments(nodes), state
            self.tick += 1
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            w, h = self.width(), self.height()
            cx, cy, big = w // 2, (h - 28) // 2, max(20, min(w, h - 28) // 2 - 10)
            mode = theme()
            col = room3d.colours(mode)
            p.fillRect(cx - big - 4, cy - big - 4, 2 * big + 8, 2 * big + 8, QColor(col["floor"]))
            p.setPen(QPen(QColor(col["grid"]), 1))
            for f in radar.RINGS:                                                # only a scale for signal strength
                p.drawPolyline(QPolygon([QPoint(x, y) for x, y in radar.ring_points(cx, cy, big * f)]))
            for s in self.segments:                                              # each link is its own arc
                look = room3d.link_look(s["db"], s["trail"], s["sure"])
                p.setPen(link_pen(look, col, mode))
                arc = radar.arc_points(cx, cy, big * s["r"], s["a0"], s["a1"])
                p.drawPolyline(QPolygon([QPoint(x, y) for x, y in arc]))
                p.setPen(QPen(QColor(col["text"]), 1))
                for (ax, ay), (bx, by) in radar.arc_ticks(s, self.tick, cx, cy, big):
                    p.drawLine(ax, ay, bx, by)
            p.setPen(QPen(QColor(col["edge"]), 1))
            p.setBrush(QColor(col["device"]))
            p.drawRect(QRect(cx - 5, cy - 5, 10, 10))
            fm = flat_font(p)
            items = []
            for s in self.segments:
                x, y = radar.label_spot(s, cx, cy, big)
                items.append((x, y - 6, room3d.post_label(s["label"], s["db"], s["sure"]), s["sure"], s["db"]))
            caption_top = flat_caption(p, fm, col, w, h, RADAR_CAPTION)
            flat_labels(p, fm, col, items, w, caption_top)
            p.end()

    class Ring(QWidget):
        """The room's own layout looked at straight down: the uConsole in the middle, a small plain square for
        each sender in its made up slot, and the link line between them, which is the only thing that lights up.
        The floor is a plain grid and no spot on it is a real place. Redrawn only when a reading arrives."""

        def __init__(self):
            super().__init__()
            self.setMinimumSize(240, 230)
            self.posts, self.state = [], "calibrating"
            self.tick = 0

        def set_nodes(self, nodes, state):
            self.posts, self.state = room3d.layout(nodes), state
            self.tick += 1
            self.update()

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            w, h = self.width(), self.height()
            scale, cx, cy = radar.plan_fit(w, h - 12)
            mode = theme()
            col = room3d.colours(mode)

            def P(x, z):
                return QPoint(*radar.plan_point(x, z, scale, cx, cy))
            corner, far = P(-room3d.FLOOR, -room3d.FLOOR), P(room3d.FLOOR, room3d.FLOOR)
            p.fillRect(QRect(corner, far), QColor(col["floor"]))                 # one flat colour: no patch is ever lit
            p.setPen(QPen(QColor(col["grid"]), 1))
            for (ax, ay), (bx, by) in radar.plan_grid(scale, cx, cy):
                p.drawLine(ax, ay, bx, by)
            middle = P(0, 0)
            for q in self.posts:
                look = room3d.link_look(q["db"], q["trail"], q["sure"], self.state)
                p.setPen(link_pen(look, col, mode))
                p.drawLine(middle, P(q["x"], q["z"]))
                if look["kind"] == "kit":                                        # carried: no bars stepping along
                    continue
                p.setPen(QPen(QColor(col["text"]), 1))
                for (ax, az), (bx, bz) in room3d.ripple_bars(q, self.tick):      # bars all along it, stepping per reading
                    p.drawLine(P(ax, az), P(bx, bz))
            for q in self.posts:                                                 # the sender: plain, it never lights up
                at = P(q["x"], q["z"])
                p.setPen(QPen(QColor(col["text"] if q["sure"] else col["unsure"]), 1))
                p.setBrush(QColor(col["label_bg"]))
                p.drawRect(QRect(at.x() - 4, at.y() - 4, 8, 8))
            p.setPen(QPen(QColor(col["edge"]), 1))
            p.setBrush(QColor(col["device"]))
            p.drawRect(QRect(middle.x() - 6, middle.y() - 6, 12, 12))
            fm = flat_font(p)
            items = []
            for q in self.posts:
                at = P(q["x"], q["z"])
                items.append((at.x(), at.y() + 7, room3d.post_label(q["label"], q["db"], q["sure"]),
                              q["sure"], q["db"]))
            caption_top = flat_caption(p, fm, col, w, h, ABOVE_CAPTION)
            flat_labels(p, fm, col, items, w, caption_top)
            state_caption(p, fm, col, w, h, self.state)
            p.end()

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.engine, self.source, self.recording = Engine(), None, None
            self.only = None                       # (bssid, channel) of the one network picked in Survey, if any
            self.tick_count = 0
            self.presentation_suspended = bool(getattr(win, "presentation_suspended", False))
            self._varying_warned = False           # whether a "Signal varying" notice is live for this interface
            self._pending_log = []
            self.links = LinkHistory()
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            # Bluetooth beacons from the Bluetooth page's scan; it always reads self.engine, so a rebuilt engine
            # (start, recalibrate) is fed without re-pointing anything.
            self.kit_timer = QTimer(self)
            self.kit_timer.timeout.connect(self.sample_kit)
            self.beacons = BeaconTap(lambda: self.engine)
            self.destroyed.connect(self.beacons.detach)
            self.timer.timeout.connect(self.show_ble_note)
            self.anim = QTimer(self)                # slides and eases the signal views; off whenever hidden
            self.anim.setInterval(FRAME_MS)
            self.anim.timeout.connect(self.frame)
            self.reset_views(build=False)
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(3)
            bar, bl = card()                                         # one row: the state, then the controls
            row = QHBoxLayout()
            row.setSpacing(6)
            self.state = QLabel("Watch is off.")
            self.state.setStyleSheet("font-size: 16pt; font-weight: bold;")
            self.state.setMinimumWidth(260)
            self.detail = QLabel("It listens to the signal strength of the network you are connected to. "
                                 "Nothing is sent or scanned.")
            self.detail.setWordWrap(True)
            self.detail.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            self.watch_b = QPushButton("Start watching")
            self.cal_b = QPushButton("Learn again")
            self.rec_b = QPushButton("Record")
            self.sens = QComboBox()
            for name in SENSITIVITY:
                self.sens.addItem(name)
            self.sens.setCurrentText("Medium")
            self.sens.setToolTip("Sensitivity")
            self.src = QComboBox()
            self.src.setToolTip("What to listen through")
            self.view = QComboBox()
            self.view.addItem("3D room", 0)
            self.view.addItem("From above", 1)
            self.view.addItem("Radar", 2)
            self.view.addItem("Presence scope", 3)
            self.view.setToolTip("How to draw the room")
            for w in (self.watch_b, self.cal_b, self.rec_b, self.sens, self.src, self.view):
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.watch_b.clicked.connect(self.toggle)
            self.cal_b.clicked.connect(self.recalibrate)
            self.rec_b.clicked.connect(self.toggle_record)
            self.sens.activated.connect(lambda _=0: self.engine.set_sensitivity(self.sens.currentText()))
            self.pulse = Pulse()
            row.addWidget(self.pulse)
            row.addWidget(self.state)
            for w in (self.watch_b, self.cal_b, self.rec_b, self.sens):
                row.addWidget(w)
            row.addWidget(self.src, 1)
            row.addWidget(self.view)
            bl.addLayout(row)
            bar.setToolTip("The air source listens to every sender around wlan1 in monitor mode and puts the radio back when "
                           "you stop. Breathing, heart rate and pose are not offered: signal strength cannot give them.")
            root.addWidget(bar)
            self.chart, self.waterfall, self.level = Chart(), Waterfall(), LevelBar()
            self.meter = QLabel("")
            self.meter.setStyleSheet("font-size: 12pt;")
            self.meter.setWordWrap(True)
            self.ring, self.room, self.radar, self.scope = Ring(), Room3D(), Radar(), Scope()
            self.radar_stack = QStackedWidget()                  # radar and the presence scope share the third slot
            self.radar_stack.addWidget(self.radar)
            self.radar_stack.addWidget(self.scope)
            self.stack = QStackedWidget()
            self.stack.addWidget(self.room)
            self.stack.addWidget(self.ring)
            self.stack.addWidget(self.radar_stack)
            self.view.activated.connect(lambda _=0: self.choose_view())
            self.vitals = QLabel("")
            self.vitals.setWordWrap(True)
            self.vitals.setStyleSheet("font-size: 12pt;")
            self.log = QPlainTextEdit()
            self.log.setReadOnly(True)
            hero, hl2 = card()                                       # the room takes the left, most of the page
            room_tag = QLabel("THE ROOM")
            room_tag.setObjectName("tag")
            self.line = QLabel("")                                  # which links are disturbed, in plain words
            self.line.setWordWrap(True)
            self.line.setStyleSheet("font-size: 12pt; font-weight: bold;")
            self.strips = Strips()
            self.strip_note = QLabel(LINK_CAPTION + " " + STRIP_CAPTION)
            self.strip_note.setWordWrap(True)
            self.strip_note.setStyleSheet("font-size: 10pt; color: #9e9e9e;")
            self.strip_note.hide()                                   # nothing to explain until there is a strip
            hl2.addWidget(room_tag, 0, Qt.AlignmentFlag.AlignLeft)
            hl2.addWidget(self.line)
            hl2.addWidget(self.stack, 1)
            hl2.addWidget(self.strips)
            hl2.addWidget(self.strip_note)
            hl2.addWidget(self.vitals)
            side, sl = card()                                        # the signal behind it, stacked on the right
            signal_tag = QLabel("SIGNAL")
            signal_tag.setObjectName("tag")
            sl.addWidget(signal_tag, 0, Qt.AlignmentFlag.AlignLeft)
            sl.addWidget(self.detail)
            from . import usb_offer                                 # #525: only the air source needs the rail
            self.usb_offer = usb_offer.build(win, "The air source", "The USB rail is off: the air source needs the "
                                             "internal Wi-Fi card (wlan1). Sensing through wlan0 still works.")
            sl.addWidget(self.usb_offer)
            self.ble_line = QLabel("")
            self.ble_line.setStyleSheet("font-size: 10pt; color: #9e9e9e;")      # as strip_note beside it
            sl.addWidget(self.ble_line)
            sl.addWidget(self.meter)
            sl.addWidget(self.level)
            sl.addWidget(self.chart, 3)
            sl.addWidget(self.waterfall, 2)
            sl.addWidget(self.log, 1)
            self.split = QSplitter(Qt.Orientation.Horizontal)
            self.split.setChildrenCollapsible(False)
            self.split.addWidget(hero)
            self.split.addWidget(side)
            self.split.setStretchFactor(0, 3)
            self.split.setStretchFactor(1, 2)
            self.split.setSizes([700, 460])
            root.addWidget(self.split, 1)
            self.refresh_sources()

        def choose_view(self):
            """Switch the picture. The radar and the presence scope share the third top-level slot, so picking the
            scope shows that slot with the scope on top; the other options show their own slot."""
            v = self.view.currentData()
            if v == 3:
                self.stack.setCurrentIndex(2)
                self.radar_stack.setCurrentIndex(1)
            else:
                self.stack.setCurrentIndex(v)
                if v == 2:
                    self.radar_stack.setCurrentIndex(0)

        def reset_views(self, build=True):
            """Forget what the signal views were showing: a new watch starts from nothing."""
            self.trace, self.raw = Trace(), []
            self.shown = self.peak = self.peak_age = self.target = 0.0
            self.pulse_shown = self.pulse_target = 0.0
            self.pulse_colour = style.MUTED["light" if theme() == "light" else "dark"]
            self.data_t, self.data_mono, self.frame_mono = None, 0.0, time.monotonic()
            self.order = []
            self._latest_display = None
            self._pending_log = []
            if build:
                self.scope.set_nodes([], "calibrating")
                self.chart.show_data(self.trace, self.raw, self.chart.colour, self.engine.gate_lines(), None, 0, 0.0)
                self.waterfall.show_data(self.trace, [], {}, 0.0)
                self.level.show_data(level_bar(0.0, *self.engine.gate_lines()), self.chart.colour, False)
                self.level.advance(0.0, 0.0)

        def sync_animation(self):
            """Run the sliding and easing only while watching and on screen."""
            animate = should_animate(self.timer.isActive(), self.isVisible() and not self.presentation_suspended)
            self.scope.live = animate
            if not self.timer.isActive() and self.scope.nodes:
                self.scope.set_nodes([], "stopped")
            self.scope.sync_sweep()
            if animate:
                if not self.anim.isActive():
                    self.frame_mono = time.monotonic()
                    self.anim.start()
            else:
                self.anim.stop()

        def presenting(self):
            return self.isVisible() and not self.presentation_suspended

        def resume_presentation(self):
            self.sync_animation()
            if self.presenting():
                if self._latest_display is not None:
                    self.present(self._latest_display)
                else:
                    for line in self._pending_log:
                        self.log.appendPlainText(line)
                    self._pending_log = []

        def set_presentation_suspended(self, suspended):
            changed = bool(suspended) != self.presentation_suspended
            self.presentation_suspended = bool(suspended)
            if changed:
                self.resume_presentation()

        def showEvent(self, event):
            super().showEvent(event)
            self.resume_presentation()

        def hideEvent(self, event):
            super().hideEvent(event)
            self.sync_animation()

        def frame(self):
            """One step of the animation. It moves marks that are already drawn and eases the level toward the
            newest reading. It never gives the page a value that was not read."""
            if not self.presenting():
                return
            mono = time.monotonic()
            dt, self.frame_mono = max(0.0, mono - self.frame_mono), mono
            if self.data_t is None:
                return
            age = mono - self.data_mono
            now = display_now(self.data_t, age)
            self.shown = ease(self.shown, self.target, dt)
            self.peak, self.peak_age = peak_hold(self.peak, self.peak_age, self.target, dt)
            self.pulse_shown = ease(self.pulse_shown, self.pulse_target, dt)
            self.level.advance(self.shown, self.peak)
            rings = [round(f, 2) for f in pulse_eased(self.pulse_shown, now_tick(age))]
            self.pulse.show_rings(rings, self.pulse_colour)
            self.chart.advance(now, age)
            self.waterfall.advance(now, age)

        def snapshot(self):
            """What the signal views are showing, as plain values, for a script driving the page."""
            return visual_snapshot(self.trace, theme(), None, self.engine.gate_lines(), self.engine.quiet_band(),
                                   self.engine.shared.links, self.shown, self.peak, self.anim.isActive(),
                                   None if self.data_t is None else time.monotonic() - self.data_mono, self.order)

        def refresh_sources(self):
            levels = read_levels()
            options = source_options(levels)
            if air_available() and AIR_IFACE not in levels:
                try:
                    where = subprocess.run(["/usr/sbin/iw", "dev", "wlan0", "info"], capture_output=True, text=True,
                                           timeout=3).stdout
                except (OSError, subprocess.SubprocessError):
                    where = ""
                ch = air_channel(where)
                options.append((air_source(ch), f"Air around {AIR_IFACE} (channel {ch}, every sender)"))
                if self.only:                      # the network picked in Survey stays in the list to go back to
                    mac, och = self.only
                    options.append((air_source(och, mac), f"Air around {AIR_IFACE} (channel {och}, only "
                                                          f"{win.bssid_registry.label(mac)})"))
            keep = self.src.currentData()                 # the interface name, not the display text: the text
            self.src.blockSignals(True)                    # includes the dBm reading, which changes every refresh
            fill_sources(self.src, options, csi_option())  # CSI is always listed; greyed with its reason if blocked
            at = self.src.findData(keep)
            if at < 0 or not self.src.model().item(at).isEnabled():
                at = 0                                     # never land on the greyed CSI entry
            self.src.setCurrentIndex(at)
            self.src.blockSignals(False)

        def toggle(self):
            self.stop() if self.timer.isActive() else self.start()

        def watch_only(self, bssid, channel):
            """Survey's "Sense this network": watch just that access point, on its channel. Whoever calls this has
            already stopped the survey, so the radio is free. If it cannot run, the page says why and stays off."""
            if self.timer.isActive():
                self.stop()
            self.only = (bssid, channel)
            blocked = air_blocker(air_available(), read_levels())
            if blocked:
                self.state.setText(blocked[0])
                self.detail.setText(blocked[1])
                return
            self.refresh_sources()
            at = self.src.findData(air_source(channel, bssid))
            if at < 0:
                return
            self.src.setCurrentIndex(at)
            self.start()

        def start(self):
            self.refresh_sources()
            self.source = self.src.currentData()
            if not self.source:
                self.state.setText("Nothing to listen through.")
                self.detail.setText("Connect wlan0 to a network first. This only listens to that connection.")
                return
            self.engine = Engine(self.sens.currentText())
            self._varying_warned = False
            self.tick_count = 0
            self.links = LinkHistory()
            self.log.clear()
            self.reset_views()
            self.feed, self.native, self.feed_kind = None, {}, "air"
            if self.source == CSI_SOURCE:
                blocked = csi_blocker()
                if blocked:
                    self.state.setText(blocked[0])
                    self.detail.setText(blocked[1])
                    return
                try:
                    self.air = None
                    self.feed, self.feed_kind = CsiFeed(), "csi"
                except (OSError, ValueError) as exc:
                    self.state.setText("Could not start the CSI listener.")
                    self.detail.setText(str(exc))
                    return
                self.timer.start(1000)
                self.state.setText("Starting CSI...")
                self.detail.setText("Listening to channel state from the access point wlan0 is connected to. "
                                    "Nothing is sent.")
            elif self.source.startswith(AIR_PREFIX):
                try:
                    channel, only = parse_air_source(self.source)
                    self.air = AirLinks(label_for=win.bssid_registry.label, only=only)
                    self.feed = AirFeed(channel)
                except (OSError, ValueError) as exc:
                    self.state.setText("Could not start the air listener.")
                    self.detail.setText(str(exc))
                    return
                self.timer.start(1000)
                if only:
                    self.state.setText("Waiting to hear it...")
                    self.detail.setText(f"Listening for {win.bssid_registry.label(only)} on channel {channel}. "
                                        "Nothing is sent.")
                else:
                    self.state.setText("Choosing which senders to follow...")
                    self.detail.setText("Listening to every sender in the air around the internal Wi-Fi radio. "
                                        "Nothing is sent.")
            else:
                self.timer.start(SAMPLE_MS)
            from . import position
            self.kit_feed = KitFeed(tpv=lambda: position.current(win))
            self.kit_timer.start(150)  # need five accelerometer samples/s even on a 1 Hz radio feed
            self.beacons.attach()
            self.show_ble_note()
            self.watch_b.setText("Stop watching")
            self.sync_animation()
            win.activity.add(f"Wi-Fi sense started on {source_title(self.source, win.bssid_registry.label)}")

        def stop(self):
            self.timer.stop()
            if getattr(self, "feed", None):
                self.feed.stop()
                self.feed = None
            self.kit_timer.stop()
            self.beacons.detach()
            self.ble_line.setText("")
            self.watch_b.setText("Start watching")
            self.state.setText("Watch is off.")
            self.line.setText("")                      # nothing is being measured now, so say nothing about the room
            self.pulse_target = self.pulse_shown = 0.0
            self.data_t = None                         # nothing new will arrive, so nothing slides
            self._latest_display = None                # a later restore must not resurrect the old watch state
            self.sync_animation()
            self.pulse.show_rings([], style.MUTED["light" if theme() == "light" else "dark"])
            if self.recording:
                self.toggle_record()
            win.activity.add("Wi-Fi sense stopped")

        def show_ble_note(self):
            if self.beacons.on:
                self.ble_line.setText(ble_note(self.engine, self.beacons.heard_at))

        def recalibrate(self):
            if getattr(self, "feed", None) and getattr(self, "feed_kind", "air") == "air":
                self.air, self.native = AirLinks(label_for=win.bssid_registry.label, only=self.air.only), {}
            self.engine = Engine(self.sens.currentText())
            self.links = LinkHistory()
            self.reset_views()
            self.log.clear()

        def toggle_record(self):
            if self.recording:
                self.recording.close()
                win.activity.add(f"Wi-Fi sense recording saved: {self.recording.name}")
                self.recording = None
                self.rec_b.setText("Record")
                return
            folder = os.path.join(os.path.expanduser("~"), "aiov2-captures")
            os.makedirs(folder, mode=0o700, exist_ok=True)
            path = os.path.join(folder, time.strftime("sense-%Y%m%d-%H%M%S.csv"))
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            self.recording = os.fdopen(fd, "w")
            self.recording.write("time,state,motion_db," + (self.source or "link") + ",events,latitude,longitude\n")
            self.rec_b.setText("Stop recording")

        def sample_kit(self):
            self.kit_feed.feed(self.engine, time.time())
            if not self.kit_feed.has_accel and self.kit_timer.interval() != 1000:
                self.kit_timer.setInterval(1000)

        def tick(self):
            if getattr(self, "feed", None):
                return self.tick_csi() if getattr(self, "feed_kind", "air") == "csi" else self.tick_air()
            now = time.time()
            level = read_levels().get(self.source)
            self.engine.add(self.source, now, level, native=1000.0 / SAMPLE_MS)
            self.raw = keep_recent(self.raw + [(now, level, True)], now, CHART_SECONDS)
            self.tick_count += 1
            if self.tick_count % 5:                      # the maths and the drawing run once a second
                return
            self.render(now, level, self.engine.step(now))

        def tick_air(self):
            """Take what the listener has printed since last time: one record a second."""
            done = self.feed.finished()                 # asked before taking records, so the last ones are not missed
            recs = self.feed.records()
            if not recs and done:
                self.timer.stop()
                self.kit_timer.stop()
                self.beacons.detach()
                self.ble_line.clear()
                msg = self.feed.problem() or "The listener stopped."
                self.state.setText("The air listener stopped.")
                self.detail.setText(msg + "  (Needs the internal USB Wi-Fi: switch the USB rail on, and run "
                                    "'sudo aiov2_ctl --setup-sudoers' once.)")
                self.feed.stop()
                self.feed = None
                self.watch_b.setText("Start watching")
                self.sync_animation()
                return
            for rec in recs:
                got = self.air.feed(rec)
                for name, pts in self.air.readings(rec).items():
                    rate = self.native.setdefault(name, 10.0 if len(pts) >= 6 else 1.0)
                    for when, dbm in pts:
                        self.engine.add(name, when, dbm, native=rate)
                # one chosen sender: chart its own signal, not the average of everything heard on the channel
                level = next(iter(got.values()), None) if self.air.only else rec.get("rssi")
                self.raw = keep_recent(self.raw + [(rec["t"], level, True)], rec["t"], CHART_SECONDS)
                # step() must run every record, not only when a pinned sender happened to appear in this one,
                # or a state such as MOVEMENT never gets the chance to time out once that sender goes quiet.
                events = self.engine.step(rec["t"])
                if self.air.only and self.engine.started is None:
                    # not heard at all yet: do not pretend to be learning a room from no readings
                    channel, _mac = parse_air_source(self.source)
                    self.detail.setText(waiting_text(self.air.label_for(self.air.only), channel))
                    continue
                if self.air.pinned is None:
                    self.detail.setText(f"Choosing which senders to follow ({self.air.seen} of {AIR_SETTLE} seconds)...")
                    continue
                self.render(rec["t"], level, events)

        def tick_csi(self):
            """Take what the CSI listener has printed since last time: one link per subcarrier group it reports,
            its signal strength fed through the same engine and views as every other source."""
            done = self.feed.finished()
            recs = self.feed.records()
            if not recs and done:
                self.timer.stop()
                self.kit_timer.stop()
                self.beacons.detach()
                self.ble_line.clear()
                msg = self.feed.problem() or "The CSI listener stopped."
                self.state.setText("The CSI listener stopped.")
                self.detail.setText(msg + "  (CSI needs a CM4 with the nexmon_csi firmware and the sudoers rule.)")
                self.feed.stop()
                self.feed = None
                self.watch_b.setText("Start watching")
                self.sync_animation()
                return
            for rec in recs:
                t, rssi = rec.get("t"), rec.get("r")
                if t is None:
                    continue
                name = CSI_PREFIX + str(rec.get("g"))
                if rssi is not None:
                    self.engine.add(name, t, float(rssi), native=10.0)
                self.raw = keep_recent(self.raw + [(t, rssi, True)], t, CHART_SECONDS)
                events = self.engine.step(t)
                if self.engine.started is None:
                    self.detail.setText("Waiting for channel-state reports from the access point...")
                    continue
                self.render(t, rssi, events)

        def render(self, now, level, events):
            for kind in events:
                self._pending_log = (self._pending_log + [event_text(kind, now)])[-200:]
                win.activity.add("Wi-Fi sense: " + event_text(kind, now).split("  ", 1)[1])
                action, self._varying_warned = varying_action(kind, getattr(self, "_varying_warned", False))
                if action == "notify":
                    # Per interface: raise once when it starts varying, not again while it stays varying.
                    on = source_title(self.source, win.bssid_registry.label)
                    win.notify_user("sense", "Signal varying", f"Wi-Fi signal on {on} is varying more than its baseline", "warn")
                elif action == "withdraw":
                    # Back to baseline: clear the still-showing notice from the corner.
                    w = getattr(getattr(win, "notifier", None), "withdraw", None)
                    if callable(w):
                        w("sense:varying:" + str(self.source))
            e = self.engine
            if self.recording:
                from . import position
                fix = position.event_coordinates(win, now) if events else {}
                self.recording.write(sense_record_line(now, e.state, e.db, {self.source: level}, events, fix) + "\n")
                self.recording.flush()
            air = bool(getattr(self, "air", None))               # the air listener keeps per-sender dBm; CSI does not
            dbm = dict(self.air.last) if air else {self.source: level}
            dbs, rel = e.link_dbs(), e.link_reliability()
            arrived = e.arrived
            hero, per = second_summary(e.link_scores(), rel, arrived, e.state == "calibrating")
            rates = dict(self.air.frames) if air else arrived
            self.trace.push(now, hero, level, e.fusion, learned=e.state != "calibrating", links={
                n: (db, ok, dbm.get(n) if arrived.get(n) else None, rates.get(n, 0)) for n, (db, ok) in per.items()})
            gates = e.gate_lines()
            bar = level_bar(e.db, *gates)
            colour = state_colour(e.state, theme())
            self.target, self.pulse_target, self.pulse_colour = bar["fill"], e.level(), colour
            self.data_t, self.data_mono = now, time.monotonic()
            self.order = steady_order(rel)
            doubt = [n for n in dbs if not link_sure(rel.get(n))]
            sure = {n: e.state != "calibrating" and n not in doubt for n in dbs}
            self.links.push(now, dbs, sure)
            self._latest_display = dict(now=now, level=level, colour=colour, air=air, dbm=dbm, dbs=dbs, rel=rel,
                                        hero=hero, gates=gates, bar=bar, doubt=doubt, sure=sure)
            if self.presenting():
                self.present(self._latest_display)

        def present(self, snapshot):
            """Prepare widgets only when they can be seen; never record or invent another sample on resume."""
            if not self.presenting():
                return
            for line in self._pending_log:
                self.log.appendPlainText(line)
            self._pending_log = []
            e = self.engine
            now, level, colour = snapshot["now"], snapshot["level"], snapshot["colour"]
            tag = trust_note(e.state, e.reliability(), len(e.links))
            kit = e.kit_label()                                  # 'kit moving' while the kit itself is carried
            word = STATE_WORDS[e.state] + (f" {int(e.progress * 100)}%" if e.state == "calibrating"
                                           else (f"  ({tag} reading)" if tag else ""))
            self.state.setText("KIT MOVING" if kit else word)
            self.state.setStyleSheet(f"font-size: 16pt; font-weight: bold; color: {colour};")
            air, dbm, dbs = snapshot["air"], snapshot["dbm"], snapshot["dbs"]
            hero, gates, bar = snapshot["hero"], snapshot["gates"], snapshot["bar"]
            doubt, sure = snapshot["doubt"], snapshot["sure"]
            self.chart.show_data(self.trace, self.raw, colour, gates, e.quiet_band(), e.shared.links, now)
            self.waterfall.show_data(self.trace, self.order, {n: link.native for n, link in e.links.items()}, now)
            self.level.show_data(bar, colour, hero[0] is not None and hero[1])
            self.frame()
            nodes = [{"name": n, "db": d, "dbm": dbm.get(n), "label": n, "sure": sure[n],
                      "trail": self.links.trail(n, now)} for n, d in dbs.items()]
            view_state = room3d.KIT_MOVING if kit else e.state   # carried: grey the bars, say it is relearning
            self.room.set_nodes(nodes, view_state)               # every view gets the same readings
            self.ring.set_nodes(nodes, view_state)
            self.radar.set_nodes(nodes, e.state)
            # The ordinary dbm map contains Wi-Fi only. Use the existing steady
            # beacon links for the scope without changing the other views.
            marks = []
            for node in nodes:
                name = node["name"]
                if name.startswith(sense_extra.BleLinks.PREFIX):
                    link = e.links.get(name)
                    if not link or not link.times or not 0 <= now - link.times[-1] <= BLE_HEARD_S:
                        continue
                    node = dict(node, dbm=link.values[-1])
                marks.append(node)
            self.scope.set_nodes(marks, view_state)
            # the connected link is named by its interface, so say whose access point the path runs to
            said = {n: n if air else f"the {n} access point" for n in dbs}
            act = e.activity
            self.line.setText(room_line(
                e.state, dbs, said, dsp.PRESENCE_ON_DB + e.offset,
                moving_for=None if act.moving_since is None else now - act.moving_since,
                still_for=None if act.last_moved is None else now - act.last_moved, unsure=doubt))
            self.strips.set_rows([(n, self.links.strip(n, now)) for n in sorted(dbs, key=str)])
            self.strip_note.setVisible(bool(dbs))
            now_s = f"{level:.0f} dBm" if level is not None else "no reading"
            self.meter.setText(f"Signal {now_s}    Motion {e.db:+.1f} dB ({dsp.classify(e.db)})    "
                               f"Readings {int(e.reliability() * 100)}% of expected    "
                               f"{shared_text(e.fusion, e.shared.links)}".rstrip())
            self.detail.setText({
                "calibrating": "Learning what a still room looks like. Keep the uConsole still and stay out of the way.",
                "quiet": "The signal is steady. Movement nearby, interference or a change in transmit power would make it vary.",
                "recent": "The signal varied a moment ago and is steady now.",
                "movement": "The signal on a path it takes is varying more than its baseline. Movement near a path is one cause; interference and the transmitter changing power are others."}[e.state])
            if kit:
                self.detail.setText("Room sensing paused until the kit is still.")
                self.line.setText("Keep the kit still to relearn the room.")
            self.vitals.setText(e.activity.history_text(now))

    return Page()
