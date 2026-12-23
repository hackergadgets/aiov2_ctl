"""
The bottom status bar: CPU, memory, temperature, disk, uptime, address and anything throttling.

Everything is read from /proc and /sys (plus one quick vcgencmd now and then), so it costs next to
nothing. The helpers are pure where they can be, so they can be tested without a uConsole.
"""
import html
import os
import socket
import subprocess
import threading
import time

COLOURS = {"ok": "#9e9e9e", "good": "#43a047", "warn": "#f59f00", "hot": "#e03131"}
THROTTLE_BITS = ((0x1, "under voltage"), (0x2, "frequency capped"), (0x4, "throttled"), (0x8, "soft temperature limit"))


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def parse_cpu(text):
    """(busy, total) jiffies from the first line of /proc/stat, or None."""
    for line in (text or "").splitlines():
        if line.startswith("cpu "):
            try:
                v = [int(x) for x in line.split()[1:9]]
            except ValueError:
                return None
            idle = v[3] + (v[4] if len(v) > 4 else 0)
            total = sum(v)
            return total - idle, total
    return None


def cpu_percent(prev, cur):
    if not prev or not cur or cur[1] <= prev[1]:
        return None
    return max(0.0, min(100.0, 100.0 * (cur[0] - prev[0]) / (cur[1] - prev[1])))


def parse_mem(text):
    mem = {}
    for line in (text or "").splitlines():
        k, _, v = line.partition(":")
        if v.split() and v.split()[0].isdigit():
            mem[k] = int(v.split()[0])
    if not mem.get("MemTotal"):
        return None
    used = mem["MemTotal"] - mem.get("MemAvailable", 0)
    return used / 1048576, mem["MemTotal"] / 1048576, 100.0 * used / mem["MemTotal"]


def uptime_text(seconds):
    s = int(seconds)
    d, rest = divmod(s, 86400)
    h, rest = divmod(rest, 3600)
    m = rest // 60
    return f"{d}d {h}h" if d else f"{h}h {m:02d}m" if h else f"{m}m"


def throttle_text(value):
    """Words for a get_throttled value, or '' when nothing is wrong right now."""
    if not value:
        return ""
    return ", ".join(label for bit, label in THROTTLE_BITS if value & bit)


def parse_throttled(text):
    """The firmware's bitmask, or None when its response is not a reading."""
    try:
        name, value = (text or "").strip().split("=", 1)
        if name != "throttled" or not value.startswith("0x"):
            return None
        number = int(value, 16)
        return number if number >= 0 else None
    except (TypeError, ValueError):
        return None


def local_address():
    """This machine's main address without sending anything: a UDP socket is only pointed, never used."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return ""


def read_throttled():
    """Read firmware state on a worker. Failure is unknown, never a healthy zero."""
    try:
        result = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_throttled(result.stdout) if result.returncode == 0 else None


class ThrottledMonitor:
    """One shared firmware reading, refreshed off the GUI thread at most every ten seconds.

    Readers only request work and copy cached state. Workers never call Qt, and close invalidates a late
    result without waiting for its subprocess. A stuck check retains the sole slot instead of piling up.
    """

    def __init__(self, reader=None, clock=None, interval=10.0):
        self._reader = reader or read_throttled
        self._clock = clock or time.monotonic
        self._interval = interval
        self._lock = threading.Lock()
        self._worker = None
        self._closed = False
        self._generation = 0
        self._next_check = 0.0
        self._value = self._last_known = None
        self._checked_at = self._observed_at = None

    def request(self):
        now = self._clock()
        with self._lock:
            if self._closed or self._worker is not None or now < self._next_check:
                return False
            generation = self._generation
            self._next_check = now + self._interval
            self._worker = threading.Thread(target=self._read, args=(generation,),
                                            name="throttled-check", daemon=True)
            worker = self._worker
        worker.start()
        return True

    def _read(self, generation):
        try:
            value = self._reader()
        except Exception:
            value = None
        with self._lock:
            if not self._closed and generation == self._generation:
                self._value = value
                self._checked_at = self._clock()
                if value is not None:
                    self._last_known = value
                    self._observed_at = self._checked_at
            self._worker = None

    def snapshot(self):
        with self._lock:
            return {"value": self._value, "last_known": self._last_known,
                    "checked_at": self._checked_at, "observed_at": self._observed_at,
                    "in_flight": self._worker is not None}

    def close(self):
        with self._lock:
            self._closed = True
            self._generation += 1


def throttle_warning(sample):
    """Keep a known safety warning active until a successful reading actually clears it."""
    value = sample.get("value")
    if value is None:
        previous = throttle_text(sample.get("last_known"))
        return f"last known: {previous}" if previous else ""
    return throttle_text(value)


def read_stats(prev_cpu=None, throttled=None):
    """A dict of what the bar shows, plus the cpu sample to pass in next time."""
    cpu = parse_cpu(_read("/proc/stat"))
    temp = _read("/sys/class/thermal/thermal_zone0/temp").strip()
    load = _read("/proc/loadavg").split()
    up = _read("/proc/uptime").split()
    disk = None
    try:
        st = os.statvfs("/")
        disk = 100.0 * (1 - st.f_bavail / st.f_blocks) if st.f_blocks else None
    except OSError:
        pass
    return {
        "cpu": cpu_percent(prev_cpu, cpu), "sample": cpu,
        "temp": int(temp) / 1000 if temp.isdigit() else None,
        "load": float(load[0]) if load else None,
        "mem": parse_mem(_read("/proc/meminfo")),
        "disk": disk, "uptime": float(up[0]) if up else None,
        "ip": local_address(), "throttled": throttled,
    }


def level(value, warn, hot):
    if value is None:
        return "ok"
    return "hot" if value >= hot else "warn" if value >= warn else "good"


def chip_items(stats, dark=True):
    """[(key, text, level)] for the bar, in a stable order. Missing readings are left out. `dark` picks the
    temperature colours that can be read on that theme."""
    out = []
    if stats.get("cpu") is not None:
        out.append(("cpu", f"CPU {stats['cpu']:.0f}%", level(stats["cpu"], 70, 90)))
    if stats.get("temp") is not None:
        from .pixel import temp_colour
        out.append(("temp", f"{stats['temp']:.0f}\u00b0C", temp_colour(stats["temp"], dark)))
    if stats.get("mem"):
        used, total, pct = stats["mem"]
        out.append(("ram", f"RAM {used:.1f}/{total:.1f} GB", level(pct, 75, 90)))
    if stats.get("load") is not None:
        out.append(("load", f"load {stats['load']:.2f}", "ok"))
    if stats.get("disk") is not None:
        out.append(("disk", f"disk {stats['disk']:.0f}%", level(stats["disk"], 80, 92)))
    if stats.get("uptime") is not None:
        out.append(("uptime", f"up {uptime_text(stats['uptime'])}", "ok"))
    if stats.get("ip"):
        out.append(("ip", stats["ip"], "ok"))
    words = throttle_text(stats.get("throttled"))
    if words:
        out.append(("power", f"power: {words}", "hot"))
    elif "throttled" in stats and stats["throttled"] is None:
        previous = throttle_text(stats.get("throttle_last_known"))
        out.append(("power", f"power: {previous} (last known)" if previous else "power: unknown",
                    "hot" if previous else "warn"))
    return out


NOT_RUNNING = ("not running", "is not running", "no such file")


def _decoder_now(d):
    """One running decoder as a 'now' phrase, after Spectral's header (Main.qml)."""
    key, status, count = d.get("key"), (d.get("status") or "").strip(), d.get("count") or 0
    if any(w in status.lower() for w in NOT_RUNNING):
        name = {"adsb": "AIRCRAFT", "ais": "SHIPS"}.get(key, str(key or "").upper())
        return f"\u25b6 {name}  {status}"
    if key == "adsb":
        return f"\u25b6 AIRCRAFT {count}"
    if key == "ais":
        return f"\u25b6 SHIPS {count}"
    if key == "aprs":
        return "\u25b6 APRS 144.39 MHz"
    if key == "p25dmr":
        return ("\u25b6 P25 " + status).rstrip()
    words = "" if status.lower() in ("", "working", "running") else " " + status
    return f"\u25b6 {str(key or '').upper()}{words}"


def now_line(state):
    """The status bar line from radio_snapshot.now_state: what is decoding or listening, with SCAN/HOLD
    while the SDR scans. '' when nothing is active, so the bar shows nothing rather than a stale word."""
    if not state:
        return ""
    parts = [_decoder_now(d) for d in state.get("decoders") or () if d.get("key")]
    sdr = state.get("sdr")
    if sdr:
        mhz = sdr.get("mhz")
        line = "\u25b6 LISTEN" + (f" {mhz:.3f} MHz" if mhz is not None else "")
        if sdr.get("scanning"):
            line += "  HOLD" if sdr.get("holding") else "  SCAN"
        elif sdr.get("seeking"):
            line += "  SEEK"
        parts.append(line)
    return "   ".join(parts)


def radio_line(state, playback):
    """Combine decoder activity with the tuner snapshot without repeating its SDR."""
    if not playback:
        return now_line(state)
    parts = []
    if playback.get("playing"):
        name = " ".join(str(playback.get("station") or "").split()) or "FM radio"
        frequency = playback.get("frequency")
        suffix = f"  {frequency:.2f} MHz" if isinstance(frequency, (float, int)) else ""
        sdr = (state or {}).get("sdr") or {}
        if sdr.get("scanning"):
            suffix += "  HOLD" if sdr.get("holding") else "  SCAN"
        elif sdr.get("seeking"):
            suffix += "  SEEK"
        parts.append(f"▶ {name}{suffix}")
    # Pausing or stopping audio can leave the SDR running on the same frequency.
    rest = now_line(dict(state or {}, sdr=None))
    if rest:
        parts.append(rest)
    return "   ".join(parts)


def radio_ticker(parent):
    """One clipped status-bar cell. Only animate when there is visible overflow."""
    from PyQt6.QtCore import QEvent, Qt, QTimer
    from PyQt6.QtGui import QPainter
    from PyQt6.QtWidgets import QLabel, QSizePolicy

    class Ticker(QLabel):
        def __init__(self):
            super().__init__("", parent)
            self.setObjectName("statusStats")
            self.setTextFormat(Qt.TextFormat.PlainText)
            self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.state, self.playback = {}, None
            self.offset, self.period = 0, 0
            self.motion = True
            self.timer = QTimer(self)
            self.timer.setInterval(50)
            self.timer.timeout.connect(self.advance)
            self.hide()

        def set_state(self, state):
            self.state = state
            self.refresh()

        def set_playback(self, playback):
            self.playback = playback
            self.refresh()

        def refresh(self):
            text = radio_line(self.state, self.playback)
            if text != self.text():
                self.setText(text)
                self.setAccessibleName(text)
                self.setToolTip(f"<pre>{html.escape(text)}</pre>" if text else "")
                self.setVisible(bool(text))
                self.reflow()

        def set_motion(self, enabled):
            if enabled != self.motion:
                self.motion = enabled
                self.reflow()

        def reflow(self):
            self.offset = 0
            width = self.fontMetrics().horizontalAdvance(self.text())
            self.period = width + 32
            if self.motion and self.isVisible() and width > self.contentsRect().width() > 0:
                self.timer.start()
            else:
                self.timer.stop()
            self.update()

        def advance(self):
            overlay = getattr(self.window(), "tour_overlay", None)
            if overlay is not None and overlay.isVisible():
                return                                      # dimmed behind a card: every step would paint both
            self.offset = (self.offset + 2) % self.period
            self.update()

        def showEvent(self, event):
            super().showEvent(event)
            self.reflow()

        def hideEvent(self, event):
            self.timer.stop()
            super().hideEvent(event)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.reflow()

        def changeEvent(self, event):
            super().changeEvent(event)
            if event.type() == QEvent.Type.FontChange and hasattr(self, "timer"):
                self.reflow()

        def paintEvent(self, event):
            if not self.timer.isActive():
                return super().paintEvent(event)
            painter = QPainter(self)
            painter.setPen(self.palette().windowText().color())
            rect = self.contentsRect()
            painter.setClipRect(rect)
            rect.setWidth(self.period)
            for x in (-self.offset, self.period - self.offset):
                painter.drawText(rect.translated(x, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                                 self.text())
            painter.end()

    return Ticker()


SETTINGS_LINK = "settings"


def kit_chips(kit):
    """[(key, text, kind)] for the header's kit chips, after Spectral's (Main.qml): SDR rail, MESH engine with
    unread, GPS 2D/3D and satellites, Wi-Fi, clock and the way to Settings. kind is '' (plain), 'on', 'warn'
    or 'bad'. A source with no reading says so plainly instead of being guessed."""
    if not kit:
        return []
    verified = kit.get("silence_verified")
    badge = "RADIO SILENT" if verified else "CHECK RADIOS" if verified is False else "SILENCE SET"
    out = [("silence", badge, "bad")] if kit.get("silent") else []
    sdr = kit.get("sdr")
    out.append(("sdr", "SDR " + ("on" if sdr else "off" if sdr is not None else "?"), "on" if sdr else ""))
    mesh = kit.get("mesh")
    if mesh:
        unread = int(mesh.get("unread") or 0)
        out.append(("mesh", f"MESH {mesh.get('kind') or 'on'}" + (f" \u2709{unread}" if unread else ""),
                    "warn" if unread else "on"))
    else:
        out.append(("mesh", "MESH off", ""))
    gps = kit.get("gps")
    if gps is None:
        out.append(("gps", "GPS off", ""))
    elif (gps.get("mode") or 0) >= 2:
        sats = gps.get("sats")
        out.append(("gps", "GPS " + ("3D" if gps["mode"] == 3 else "2D") + (f" {sats}" if sats is not None else ""),
                    "on"))
    else:
        out.append(("gps", "GPS no fix", "warn"))
    wifi = kit.get("wifi") or {}
    if wifi.get("monitor"):
        out.append(("wifi", "WIFI MON", "warn"))
    else:
        conn = wifi.get("ssid")
        up = wifi.get("up")
        text = "WIFI " + (str(conn)[:10] if conn else "up" if up else "\u2014")
        out.append(("wifi", text, "on" if conn or up else ""))
    if kit.get("clock"):
        out.append(("clock", kit["clock"], "on"))
    out.append(("settings", "\u2699 SETTINGS", ""))
    return out


def kit_colour(kind, tokens):
    """The colour a kit chip is drawn in, from the live style tokens (so it follows either skin)."""
    return {"on": tokens.get("toast_good"), "warn": tokens.get("toast_warn"),
            "bad": tokens.get("toast_hot")}.get(kind) or tokens.get("muted") or COLOURS["ok"]


def kit_extra(kit, tokens):
    """kit_chips as chips_html 'extra' entries: (text, colour) and, for Settings, (text, colour, link)."""
    from .focusnav import STOP_RADIO_HINT
    return [(STOP_RADIO_HINT, tokens["accent"])] + [
        (text, kit_colour(kind, tokens)) + ((SETTINGS_LINK,) if key == "settings" else ())
        for key, text, kind in kit_chips(kit)]


def chips(stats, hidden=(), dark=True):
    """[(text, level)] for the bar, without the items the user turned off."""
    return [(text, lv) for key, text, lv in chip_items(stats, dark) if key not in hidden]


def luminance(colour):
    """How bright a #rrggbb colour is, 0 (black) to 1 (white), as contrast is worked out from."""
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def legible(colour, background, want=4.5):
    """`colour`, made darker (on a light background) or lighter (on a dark one) only as far as it takes to be
    read on `background`. The bar's colours were picked for the dark theme: its grey and its green are too pale
    on a light one. A colour that can already be read is returned as it is."""
    try:
        if not background or contrast(colour, background) >= want:
            return colour
        towards = 0 if luminance(background) > 0.5 else 255
        rgb = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
        for step in range(1, 21):
            mixed = "#" + "".join(f"{round(c + (towards - c) * step / 20):02x}" for c in rgb)
            if contrast(mixed, background) >= want:
                return mixed
        return "#000000" if towards == 0 else "#ffffff"
    except (ValueError, IndexError, TypeError):
        return colour


def chips_html(chip_list, extra=(), background=None):
    """Rich text for the bar. `extra` chips (like the battery) come first. With `background`, the colour the
    bar is drawn on, each colour is kept readable on it (see legible)."""
    parts = []
    for chip in list(extra) + list(chip_list):
        text, lv, link = chip[0], chip[1], (chip[2] if len(chip) > 2 else None)
        colour = legible(lv if lv.startswith("#") else COLOURS.get(lv, COLOURS["ok"]), background)
        if link:
            parts.append(f'<a href="{html.escape(link, quote=True)}" style="color:{colour}; text-decoration:none">'
                         f'{html.escape(text)}</a>')
        else:
            parts.append(f'<span style="color:{colour}">{html.escape(text)}</span>')
    return '&nbsp;<span style="color:#e95420">/</span>&nbsp;'.join(parts)
