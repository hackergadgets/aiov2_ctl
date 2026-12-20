"""Pure helpers for the SDR tab's recording buttons, decoder line, band plan strip and rigctl bridge.

Nothing here needs Qt or a dongle, so it is all unit tested. The panel in sdr_panel.py stays thin: it asks these
functions what to show and hands the answers to its widgets. Receive only: nothing here transmits.
"""

import math
import queue
import re
import threading

from ops_agent import rigctld

RIGCTL_PORT_DEFAULT = rigctld.DEFAULT_PORT
RIGCTL_PORT_MIN = 1024
RIGCTL_PORT_MAX = 65535


def human_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000.0


def clock(seconds):
    s = int(max(0, seconds or 0))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def recorder_bytes(rec):
    meta = getattr(rec, "meta", None)
    if isinstance(meta, dict):
        return meta.get("bytes", 0)
    return getattr(rec, "frames", 0) * 2


def recorder_dropped(rec):
    meta = getattr(rec, "meta", None)
    return meta.get("dropped_bytes", 0) if isinstance(meta, dict) else 0


def record_readout(iq=None, audio=None):
    """One short line for the recordings that are running, '' when none. Says so when I/Q chunks were lost."""
    parts = []
    for tag, rec in (("I/Q", iq), ("Audio", audio)):
        if rec is None:
            continue
        text = f"REC {tag} {clock(rec.seconds)} {human_size(recorder_bytes(rec))}"
        dropped = recorder_dropped(rec)
        if dropped:
            text += f" ({human_size(dropped)} dropped, card too slow)"
        parts.append(text)
    return "  ".join(parts)


def record_button_label(kind, running):
    return ("STOP " if running else "REC ") + ("IQ" if kind == "iq" else "AUD")


def decode_line(mode, rds=None, morse=None):
    """The decoder text under the waterfall: RDS in WFM, Morse in USB, LSB and CW. '' when nothing to show."""
    if mode == "WFM" and rds:
        bits = []
        if rds.get("ps"):
            bits.append(str(rds["ps"]).strip())
        if rds.get("pty_name") and rds.get("pty_name") != "None":
            bits.append(f"[{rds['pty_name']}]")
        if rds.get("radiotext"):
            bits.append(str(rds["radiotext"]).strip())
        if not bits:
            return "RDS: listening" if not rds.get("synced") else "RDS: synced"
        return "RDS: " + " ".join(b for b in bits if b)
    if mode in ("USB", "LSB", "CW") and morse:
        text = (morse.get("text") or "").strip()
        if not text and not morse.get("wpm"):
            return ""
        wpm = morse.get("wpm")
        head = f"CW {wpm:.0f} wpm: " if wpm else "CW: "
        return head + text[-80:]
    return ""


def vor_line(vor):
    """The VOR readout (#462): radial, how steady it is and the ident. '' when not decoding."""
    if not vor:
        return ""
    if vor.get("radial") is None:
        return "VOR: " + (vor.get("err") or "listening")
    bearing = vor.get("mean") if vor.get("mean") is not None else vor["radial"]
    text = f"VOR: radial {bearing:03.0f}"
    if vor.get("true") is not None:
        text += f" ({vor['true']:03.0f} true)"
    if vor.get("spread") is not None:
        text += f", spread {vor['spread']:.0f} deg"
    if vor.get("ident"):
        text += f", ident {vor['ident']}"
    return text


def fox_fix(tpv):
    """(lat, lon) for the fox hunt heading from a gpsd TPV reading, or None without a real 2D or 3D fix (#462)."""
    if not isinstance(tpv, dict) or tpv.get("mode") not in (2, 3):
        return None
    lat, lon = tpv.get("lat"), tpv.get("lon")
    for v, limit in ((lat, 90), (lon, 180)):
        if type(v) not in (int, float) or not math.isfinite(v) or not -limit <= v <= limit:
            return None
    return (float(lat), float(lon))


def fox_meter_text(fox):
    if fox["level_db"] is None:
        return "FOX   Waiting for signal"
    course = "..." if fox["heading"] is None else f"{fox['heading'] % 360:03.0f}"
    return (f"SNR {fox['level_db']:.1f} dB   Peak {fox['peak_db']:.1f}   "
            f"{fox['trend'].upper()}   GPS {course}")


def fox_lines(fox):
    """The fox hunt view (#462): a big level line and a detail line, from FoxHunt.state()."""
    if not fox or fox.get("level_db") is None:
        return "No level yet", "Tune to the transmitter and keep the SDR tab open."
    big = f"{fox['level_db']:.1f} dB  {fox['trend'].upper()}"
    bits = [f"peak {fox['peak_db']:.1f} dB, {fox['below_peak_db']:.1f} dB below it"]
    if fox.get("heading") is not None:
        bits.append(f"heading {fox['heading']:03.0f}")
    if fox.get("saturating"):
        bits.append("too strong: add attenuation")
    return big, ", ".join(bits)


def trim_activity_words(act):
    """What Auto trim found (#451), from recorder.activity(), for the confirm box."""
    if act.get("all_quiet"):
        return None
    return (f"{act['bars']}\n\nActivity from {act['start_s']:.1f} s to {act['end_s']:.1f} s, peak {act['peak']:.0f} dB over a "
            f"{act['floor']:.0f} dB floor. Keeps {human_size(act['keep_bytes'])} and saves "
            f"{human_size(act['saves_bytes'])}. Save the trim as a new file?")


def replay_words(result):
    """The rtl_433 replay result (#451) in a few lines."""
    lines = [result.get("summary") or "rtl_433 found nothing."]
    for item in (result.get("named") or [])[:12]:
        name = item.get("model") or "unknown" if isinstance(item, dict) else str(item)
        count = item.get("count", 1) if isinstance(item, dict) else 1
        lines.append(f"{name} (heard {count} times)" if count > 1 else name)
    return "\n".join(lines)


def strip_entries(plan, centre_mhz, span_hz, width, levels=("band", "segment")):
    """What the band plan strip draws: (x0, x1, entry) in pixels for the visible span, bands before segments."""
    from . import bandplan
    if not width or not span_hz:
        return []
    lo = centre_mhz * 1e6 - span_hz / 2
    hi = centre_mhz * 1e6 + span_hz / 2
    out = []
    for e in bandplan.overlapping(plan, lo, hi, levels):
        x0 = int(round((max(e["lo"], lo) - lo) / span_hz * width))
        x1 = int(round((min(e["hi"], hi) - lo) / span_hz * width))
        if x1 > x0:
            out.append((x0, x1, e))
    out.sort(key=lambda t: (t[2]["level"] != "band", t[0]))
    return out


def strip_tooltip(plan, mhz):
    from . import bandplan
    name = bandplan.name_at(plan, mhz * 1e6)
    if not name:
        return f"{mhz:.4f} MHz: outside the band plan"
    src = ""
    for e in bandplan.overlapping(plan, mhz * 1e6 - 1, mhz * 1e6 + 1, ("band",)):
        src = e.get("source") or src
    return f"{mhz:.4f} MHz: {name}" + (f"\n{src}" if src else "")


def rigctl_port(value):
    """A port from Settings, or the default when it is missing or outside 1024 to 65535."""
    try:
        port = int(value)
    except (TypeError, ValueError):
        return RIGCTL_PORT_DEFAULT
    return port if RIGCTL_PORT_MIN <= port <= RIGCTL_PORT_MAX else RIGCTL_PORT_DEFAULT


class RigBridge(rigctld.RigBackend):
    """The rigctl backend. The server runs on its own thread, so it never touches the engine: it reads a
    snapshot the Qt thread refreshes each tick, and its tunes and mode changes wait in a queue that the Qt
    thread drains with take()."""

    def __init__(self, modes=("WFM", "FM", "NFM", "AM", "USB", "LSB", "CW")):
        self.modes = tuple(modes)
        self._lock = threading.Lock()
        self._snap = {"hz": 0, "mode": "WFM", "passband": 0, "levels": {}}
        self._queue = queue.Queue(maxsize=32)

    def update(self, hz, mode, passband_hz=0, levels=None):
        with self._lock:
            self._snap = {"hz": int(hz), "mode": mode, "passband": int(passband_hz or 0),
                          "levels": dict(levels or {})}

    def get_frequency(self):
        with self._lock:
            return self._snap["hz"]

    def set_frequency(self, hz):
        try:
            self._queue.put_nowait(("freq", int(hz)))
        except queue.Full:
            return False
        with self._lock:
            self._snap["hz"] = int(hz)
        return True

    def get_mode(self):
        with self._lock:
            mode = self._snap["mode"]
            return ("FM" if mode == "NFM" else mode), self._snap["passband"]

    def set_mode(self, mode, passband_hz):
        ours = {"PKTFM": "FM", "CWR": "CW", "PKTUSB": "USB", "PKTLSB": "LSB"}.get(mode, mode)
        if ours not in self.modes:
            return False
        try:
            self._queue.put_nowait(("mode", ours))
        except queue.Full:
            return False
        return True

    def get_level(self, name):
        with self._lock:
            return self._snap["levels"].get(name)

    def take(self):
        """Everything asked for since last time, oldest first, as (kind, value)."""
        out = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except queue.Empty:
                return out


def recording_label(entry):
    """How a recording reads in the Media tab list: kind, frequency, length and size."""
    kind = "I/Q" if entry.get("kind") == "iq" else "Audio"
    freq = entry.get("frequency_hz")
    where = f"{freq / 1e6:.4f} MHz" if freq else entry.get("name", "")
    length = clock(entry["seconds"]) if entry.get("seconds") is not None else "?"
    note = "" if entry.get("kind") != "iq" or entry.get("complete", True) else ", unfinished"
    if entry.get("truncated"):
        note = ", truncated"
    if entry.get("stopped"):
        note = ", low disk space" if entry["stopped"] == "low_disk" else ", write error"
    return f"[{kind}] {where} {length} {human_size(entry.get('size'))}{note}"


def parse_trim(text):
    """'5 30', '5-30' or '5' (to the end) as (start_s, end_s or None). None when it does not make sense."""
    cleaned = re.sub(r"\bto\b", " ", (text or "")).replace(",", " ")
    # Split on whitespace, or on a hyphen that follows a digit (the '5-30' range form). A leading
    # hyphen stays attached to its number, so '-5' parses as negative and is rejected below.
    tokens = [t for t in re.split(r"\s+|(?<=\d)-", cleaned.strip()) if t]
    try:
        nums = [float(x) for x in tokens]
    except ValueError:
        return None
    if not all(math.isfinite(n) and n >= 0 for n in nums):
        return None
    if len(nums) == 1 and nums[0] >= 0:
        return nums[0], None
    if len(nums) == 2 and 0 <= nums[0] < nums[1]:
        return nums[0], nums[1]
    return None


def sweep_bands(profiles, limits):
    """Supported profile ranges, clipped to the receiver's current tuning limits."""
    low, high = limits
    bands = []
    for profile in profiles:
        lo = max(low, profile["range_low_mhz"])
        hi = min(high, profile["range_high_mhz"])
        if lo < hi:
            bands.append(dict(profile, range_low_mhz=lo, range_high_mhz=hi))
    return sorted(bands, key=lambda p: p["range_low_mhz"])


def threshold_crossed(previous, level, threshold):
    """Alert on entry above the threshold; a measured quiet window rearms the watch."""
    above = level is not None and level >= threshold
    return above, above and not previous


def hunt_counts(snapshot):
    """Counts from the shared radio snapshot, with idle sources shown as unavailable."""
    from .radio_snapshot import wifi_heard

    def active(key):
        source = snapshot.get(key, {})
        return source.get("data", {}) if source.get("state") == "active" else None

    wifi, bt, mesh = (active(key) for key in ("wifi", "bt", "mesh"))
    return (
        len(wifi_heard(wifi.get("survey_aps"), wifi.get("networks"))) if wifi is not None else None,
        len({row["addr"] for row in bt.get("devices", ()) if row.get("addr")}) if bt is not None else None,
        len(mesh["node_info"]) if mesh is not None and "node_info" in mesh else None,
    )


def hunt_threshold(value):
    """A persisted threshold clamped to the detector's supported range."""
    try:
        return max(10, min(80, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 20
