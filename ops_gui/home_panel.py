"""
The Home tab: a pixel art start screen in Debian colours.

Three blocks along the top (clock, power, a ticker screen) and three columns below (a live rack of what is
switched on and what it is doing, the machine's vitals, and the radios), then six soft keys (F1 to F6).
The optional live features view shares the clock, power, ticker and soft keys.
Everything that carries data is drawn at 24 pixels or more in the Spleen pixel font (Debian: fonts-spleen).

Built to be cheap on a battery. The frames, labels and background are drawn once into a pixmap. Once a
second each block works out what it would show, and only a block whose text changed is repainted. The
ticker's cursor ticks twice a second. Slow things (addresses, the SDR and mesh) are fetched in a
thread every ten seconds. All timers stop while the tab is hidden. No effects, no antialiasing.
"""
import json
import math
import os
import socket
import subprocess
import threading
import time

from . import data as appdata, flipper_session, home_awareness, home_tiles, pixel, resources, runtime, sitrep_strip, slideswitch, statusbar

SLOW_SECONDS = 10


def _rects_meet(a, b):
    """Whether two (x, y, w, h) rectangles share any pixels. Empty rectangles meet nothing."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    if aw <= 0 or ah <= 0 or bw <= 0 or bh <= 0:
        return False
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def dirty_blocks(region_rects, blocks):
    """The blocks a repaint must redraw: those that meet the real dirty region, not merely its bounding box.

    region_rects is the sequence of (x, y, w, h) rectangles Qt splits the dirty region into, and blocks is a
    sequence of (key, (x, y, w, h)). A block whose rectangle falls in the gap between two separate dirty
    rectangles is left out, so its drawing code never runs. Returns the matching keys in the order given.
    """
    return [key for key, rect in blocks if any(_rects_meet(rect, dr) for dr in region_rects)]


def home_layout(width, height):
    """Fit the interface cards and divide the soft-key span into adjoining depth keys."""
    lay = pixel.layout(width, height)
    # Three interfaces can be present together, with the channel histogram below them.
    _, y, _, h = lay["rack_panel"]
    right = lay["links"][0]
    gap = 8
    link_h = (h - 3 * gap) // 4
    lay["links"] = [(right[0], y + i * (link_h + gap), right[2], link_h) for i in range(4)]
    keys = lay["keys"]
    x, y, _, h = keys[0]
    span = keys[-1][0] + keys[-1][2] - x
    n = len(keys)
    edges = [x + span * i // n for i in range(n + 1)]
    lay["depth_keys"] = [(left, y, right - left, h) for left, right in zip(edges, edges[1:])]
    return lay


def interface_counters(raw):
    """Receive and transmit byte counters by interface from /proc/net/dev."""
    counters = {}
    for line in raw.splitlines():
        name, sep, data = line.partition(":")
        fields = data.split()
        if sep and name.strip() and len(fields) >= 16:
            try:
                rx, tx = int(fields[0]), int(fields[8])
            except ValueError:
                continue
            if rx >= 0 and tx >= 0:
                counters[name.strip()] = (rx, tx)
    return counters


def interface_rates(previous, current, elapsed):
    """Combined receive/transmit KiB/s, omitting new or reset counters."""
    rates = {}
    if elapsed > 0:
        for name, (rx, tx) in current.items():
            if name in previous:
                old_rx, old_tx = previous[name]
                if rx >= old_rx and tx >= old_tx:
                    rates[name] = (rx - old_rx + tx - old_tx) / elapsed / 1024
    return rates


def interface_action(card, names):
    """The available tab for a wired or wireless interface card."""
    if not card:
        return None
    tab = "Network" if card["state"] == "LINK" else "Wi-Fi"
    return tab if tab in names else None


_GPSD_LINE_BYTES = 16_384
_GPSD_QUERY_BYTES = 256 * 1024


def _gpsd_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate gpsd key")
    return obj


def _gpsd_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Non-finite gpsd number")
    return value


def _gpsd_report(raw):
    """Validate a complete report while preserving the receiver's original JSON text."""
    try:
        line = raw.removesuffix(b"\r").decode("utf-8")
        report = json.loads(line, object_pairs_hook=_gpsd_object, parse_constant=_gpsd_number,
                            parse_float=_gpsd_number)
    except (ValueError, RecursionError):
        return None
    if not isinstance(report, dict) or not isinstance(report.get("class"), str):
        return None
    pending = [(report, 1)]
    while pending:
        item, depth = pending.pop()
        if depth > 32:
            return None
        children = item.values() if isinstance(item, dict) else item
        pending.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))
    return line, report["class"]


def query_gpsd(wait=1.6):
    """Raw, complete JSON lines from gpsd for a moment, or [] when it is not there."""
    lines = []
    needed = {"TPV", "SKY"}
    budget = _GPSD_QUERY_BYTES
    pending = b""
    dropping = False
    try:
        with socket.create_connection(("127.0.0.1", 2947), timeout=0.5) as s:
            s.sendall(b'?WATCH={"enable":true,"json":true}\n')
            end = time.monotonic() + wait
            while budget and needed:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    break
                s.settimeout(min(0.4, remaining))
                try:
                    chunk = s.recv(min(4096, budget))
                except socket.timeout:
                    continue
                if not chunk:
                    break
                budget -= len(chunk)
                parts = (pending + chunk).split(b"\n")
                pending = parts.pop()
                for raw in parts:
                    if dropping:
                        dropping = False
                        continue
                    if len(raw) <= _GPSD_LINE_BYTES:
                        result = _gpsd_report(raw)
                        if result is not None:
                            line, kind = result
                            lines.append(line)
                            needed.discard(kind)
                # Discard the whole oversized record, even if its tail looks like valid JSON.
                if dropping or len(pending) > _GPSD_LINE_BYTES:
                    dropping = True
                    pending = b""
    except OSError:
        return []
    return lines


def scan_processes():
    """(rtl_sdr frequency in MHz or None, whether meshtasticd is running) from /proc, no subprocess."""
    mhz, mesh = None, False
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return None, False
    for pid in pids:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read(400).decode(errors="ignore")
        except OSError:
            continue
        if "rtl_sdr" in raw and mhz is None:
            mhz = pixel.parse_rtl_cmdline(raw)
        if raw.split("\x00", 1)[0].endswith("meshtasticd"):
            mesh = True
    return mhz, mesh


COMPANION_SLOT = 4                  # the rack row a Flipper (or the Bluetooth radio) takes
FLIPPER_TEXT_LEFT = 14 + slideswitch.WIDTH + 12


def flipper_chars(row_width):
    """How many 8 pixel characters fit on a line of the Flipper block in a rack row this wide."""
    return max(12, (int(row_width) - FLIPPER_TEXT_LEFT - 16) // 8)


def rack_slots(rows, flipper=None, chars=36):
    """The rack's six slots from pixel.rack_rows() and the Flipper's Home record (None when none is plugged in).

    Each slot is (name, level, value, lines) or None for a slot left empty. Home never advertises a Flipper:
    with none plugged in the "FLIPPER NONE" row is dropped, the rows after it move up and the last slot stays
    empty. While one is plugged in it takes the companion slot, and `lines` holds the (heading, state, detail)
    its block draws. Every other row has lines None."""
    rows = list(rows)
    out = []
    for i, (name, level, value) in enumerate(rows):
        if flipper is not None and i == COMPANION_SLOT:
            out.append(("FLIPPER", flipper["level"], flipper["state"],
                        flipper_session.home_lines(flipper, chars)))
        elif name == "FLIPPER":
            continue
        else:
            out.append((name, level, value, None))
    return out + [None] * (len(rows) - len(out))


def _power_block(win, now, width, ticks, safe):
    """Only animate current readings. display_snapshot retains the last good board for layout."""
    snap = win.snap or {}
    pct, state, watts = pixel.battery_summary(snap)
    if pct is None:
        if not snap and win.display_snapshot().get("power"):
            state = "STALE"
        return None, state, "", "dim", False, False, 0, safe
    colour = "good" if pct >= 30 else "warn" if pct >= 15 else "hot"
    estimated = appdata.battery_estimated(snap)
    est = getattr(win, "runtime", None)
    if est is not None:
        watts = pixel.power_line(watts, runtime.short_options(est.estimate(now)),
                                 pixel.power_chars(width, pct, estimated, pixel.battery_size()[0] + pixel.BATTERY_GAP))
    charging = appdata.is_charging(snap.get("power"))
    return pct, state, watts, colour, estimated, charging, ticks if charging else 0, safe


def _ticker_power(block):
    """Use exactly the same reading and charging indication as the Home battery."""
    pct, state, _, _, _, charging, _, _ = block
    return {"pct": pct, "state": state, "charging": charging}


def safe_shutdown_state():
    """Whether safe shutdown is on now, read through the one shared helper the Settings toggle also uses."""
    from . import battery_guard
    return battery_guard.read_safe_shutdown()


def toggle_safe_shutdown():
    """Flip safe shutdown and return the state it has afterwards, read back so the Home toggle shows the truth
    even if the write did not take. Uses the same read/write as the Settings toggle and the battery guard."""
    from . import battery_guard
    battery_guard.write_safe_shutdown(not battery_guard.read_safe_shutdown())
    return battery_guard.read_safe_shutdown()


def slot_action(name):
    """What a tap on a rack row that is not a rail does: ("key", 0) scans for Wi-Fi, ("tab", name) opens the
    Flipper's or the Bluetooth tab, None for anything else (an empty slot included)."""
    if name == "WIFI":
        return ("key", 0)
    tab = pixel.rack_tab(name) if name else None
    return ("tab", tab) if tab else None


HOME_TILES = ("Wi-Fi", "Bluetooth", "LoRa", "GPS", "SDR", "Satellites")   # every live tile, display order
HIDDEN_TILES_KEY = "home_tiles_hidden"                                  # settings: the tiles switched off


def shown_tile_names(names, hidden):
    """The tab names the live tiles may show: open tabs less the tiles chosen hidden in Settings.
    Nothing saved, or a saved value that is not a list, hides nothing."""
    hidden = set(hidden) if isinstance(hidden, (list, tuple)) else set()
    return tuple(name for name in names if name not in hidden)


def feature_tiles(radio, names, *, wifi_scanning=False, wifi_count=None, mesh_count=None,
                  seeker=None, passes=(), now=0, bluetooth_off=False):
    """Immutable (tab, state, summary) records from held readings, in display order. `bluetooth_off` keeps the
    Bluetooth tile while its tab is hidden because the USB rail is off: pressing it asks for the rail."""
    def reading(key):
        record = radio.get(key) or {}
        return record.get("state", "idle"), record.get("data") or {}

    def count(value, noun):
        return f"{value} {noun}{'' if value == 1 else 's'}" if value is not None else "Waiting for readings"

    tiles = []
    state, wifi = reading("wifi")
    if wifi_scanning:
        tiles.append(("Wi-Fi", "Scanning", "Scan in progress"))
    elif state == "active":
        tiles.append(("Wi-Fi", "Running", count(len(wifi.get("survey_aps", ())), "access point")))
    else:
        tiles.append(("Wi-Fi", "Idle", count(wifi_count, "network") if wifi_count is not None else "Ready to scan"))
    state, bt = reading("bt")
    tiles.append(("Bluetooth", "Off", "The USB rail is off") if bluetooth_off else
                 ("Bluetooth", "Running" if state == "active" else "Idle",
                  count(bt.get("heard_count"), "device") if state == "active" else "Ready to scan"))
    state, _ = reading("mesh")
    tiles.append(("LoRa", "Running" if state == "active" else state.capitalize(),
                  count(mesh_count, "node") if state == "active" else "Mesh receiver"))
    state, gps = reading("gps")
    fix = gps.get("fix") or {}
    has_fix = state != "off" and fix.get("mode") in (2, 3)
    tiles.append(("GPS", "Running" if state == "active" or has_fix else state.capitalize(),
                  f"{fix['mode']}D fix, {count(gps.get('used'), 'satellite')}" if has_fix
                  else "Waiting for fix" if state == "active" else "GPS receiver"))
    state, sdr = reading("sdr")
    mhz = sdr.get("mhz")
    scanning = state == "active" and getattr(seeker, "active", False)
    summary = f"{mhz:.3f} MHz" if state == "active" and mhz is not None else "SDR receiver"
    if scanning:
        low, high = getattr(seeker, "low", None), getattr(seeker, "high", None)
        if mhz is not None and low is not None and high is not None and high > low:
            progress = max(0, min(100, round(100 * (mhz - low) / (high - low))))
            if seeker.direction < 0:
                progress = 100 - progress
            summary += f", {progress}%"
    tiles.append(("SDR", ("Scanning" if seeker.scanning else "Seeking") if scanning else
                  "Running" if state == "active" else state.capitalize(), summary))
    upcoming = min((p for p in passes if p["los"] > now), key=lambda p: p["aos"], default=None)
    if upcoming:
        from ops_agent.satlib import countdown
        when = "on now" if upcoming["aos"] <= now else countdown(upcoming["aos"] - now)
        tiles.append(("Satellites", "Pass now" if upcoming["aos"] <= now else "Upcoming",
                      f"{upcoming['sat']} {when}"))
    else:
        tiles.append(("Satellites", "Idle", "Open to calculate passes"))
    return tuple(tile for tile in tiles if tile[0] in names)


def deliver_slow(bridge, result):
    """A background sample may finish after Qt destroys its receiver."""
    from PyQt6 import sip
    try:
        bridge.got.emit(result)
    except RuntimeError:
        if not sip.isdeleted(bridge):
            raise


def build_panel(win):
    from PyQt6.QtCore import QObject, QPoint, QRect, QRectF, QTimer, Qt, pyqtSignal
    from PyQt6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QPainter, QPixmap, QPolygon
    from PyQt6.QtWidgets import QPushButton, QWidget

    from . import ace_controls, style

    class AccessibleControl(QPushButton):
        """Expose the Home control to assistive technology. The Home panel paints its face."""
        def paintEvent(self, _event):
            pass

    class PaintCommands:
        """Record the original raster painter calls, including their order."""
        def __init__(self, painter):
            self.painter = painter
            self.commands = []
            self.cacheable = True

        def __getattr__(self, name):
            method = getattr(self.painter, name)
            if name not in ("fillRect", "drawPixmap", "setFont", "setPen",
                            "setBrush", "drawPolygon", "drawText"):
                # A new painter operation must be explicitly supported before
                # replaying this block. Queries are used only to build commands.
                if name not in ("fontMetrics", "pen"):
                    self.cacheable = False
                return method

            def record(*args):
                self.commands.append((name, args))
                return method(*args)
            return record

    class Slow(QObject):
        got = pyqtSignal(object)

    class Home(QWidget):
        top = 0                     # what the SITREP strip takes, while it is switched on

        def __init__(self):
            super().__init__()
            self.setMinimumSize(900, 320)
            self.mode, self.pal = "dark", pixel.palette("dark")
            self.layout_home(1256, 560)
            self.static = None
            self.static_depth = None
            self.accessible_controls = {}
            self.leds = {}
            self.scan = None
            self.fonts = {}
            self.paint_cache = {}
            self.switch_cache = {}
            self.panel_geometry = {}
            self.available = set(QFontDatabase.families())
            self.host = socket.gethostname()
            self.content = {}
            self.tiles_view = (getattr(win, "settings", None) or {}).get(home_tiles.VIEW_KEY) is True
            self.tiles = ()
            self.extra_tiles = home_tiles.Extra()
            self.awareness = ()
            self.vit, self.cpu_hist, self.cpu_sample = [], [], None
            self.history = {k: [] for k in pixel.SPARK_RANGES}
            self.interface_sample = None
            self.interface_history = {}
            self.toggling, self.toggle_until = None, 0.0
            self.safe_shutdown = safe_shutdown_state()
            self.hover_target, self.hover_level, self.pressed = None, {}, None
            self.press_target = None                     # what the button went down on, of any kind
            self.anim = QTimer(self)
            self.anim.setInterval(40)
            self.anim.timeout.connect(self.step_hover)
            self.setMouseTracking(True)
            self.ticks = 0
            self.presentation_suspended = bool(getattr(win, "presentation_suspended", False))
            self.throttled = None
            self.throttle_warning = ""
            self.gps_status = None
            self.sdr_mhz, self.mesh_up = None, None
            self.rp1 = None                              # the CM5's RP1 chip in degrees C, read with the slow facts
            self.addrs, self.nmdev = {}, {}
            self.slow_runs = 0
            self.wifi_key, self.wifi_cache = None, ((0, ""), [])
            self.slow = Slow()
            self.slow.got.connect(self.set_slow)
            self.timer = QTimer(self)
            self.timer.setTimerType(Qt.TimerType.VeryCoarseTimer)
            self.timer.timeout.connect(self.tick)
            self.slow_timer = QTimer(self)
            self.slow_timer.timeout.connect(self.fetch_slow)
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.sitrep = sitrep_strip.build_strip(self, win)

        # ---- presentation work pauses while hidden, covered or minimised
        def set_presentation_suspended(self, suspended):
            self.presentation_suspended = bool(suspended)
            self.sync_presentation()

        def sync_presentation(self):
            if self.presentation_suspended or not self.isVisible():
                self.timer.stop()
                self.slow_timer.stop()
                self.anim.stop()
                self.hover_target = self.pressed = self.press_target = None
                self.hover_level.clear()
                self.interface_sample = None
            elif not self.timer.isActive():
                self.fetch_slow()
                self.refresh(True)
                self.timer.start(500)
                self.slow_timer.start(SLOW_SECONDS * 1000)

        def showEvent(self, event):
            super().showEvent(event)
            self.sync_presentation()

        def hideEvent(self, event):
            super().hideEvent(event)
            self.sync_presentation()

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.relayout()

        def relayout(self):
            """Fit the dashboard to the widget, below the SITREP strip when that is showing."""
            self.sitrep.place()
            self.layout_home(self.width(), self.height())
            self.static = None
            for target, rect in self.nav_targets():
                if target in self.accessible_controls:
                    self.accessible_controls[target].setGeometry(*rect)

        def layout_home(self, width, height):
            # Reserve the full soft-key height. Compress the dashboard above it when the
            # tab bar and status bar leave less room than the full drawing needs.
            height -= self.top
            self.draw_lay = home_layout(width, max(560, height))
            self.lay = home_layout(width, height)
            self.dashboard_scale = self.lay["keys"][0][1] / self.draw_lay["keys"][0][1]
            for key, rect in self.draw_lay.items():
                if key in ("keys", "depth_keys"):
                    self.lay[key] = [(x, y + self.top, w, h) for x, y, w, h in self.lay[key]]
                    continue
                self.lay[key] = ([self.dashboard_rect(r) for r in rect] if isinstance(rect, list)
                                 else self.dashboard_rect(rect))

        def dashboard_rect(self, rect):
            x, y, w, h = rect
            top = round(y * self.dashboard_scale)
            return x, top + self.top, w, round((y + h) * self.dashboard_scale) - top

        def refresh_palette(self):
            """The feature colour changed: draw everything again with it."""
            self.pal = pixel.palette(self.mode)
            self.static, self.leds, self.scan, self.content = None, {}, None, {}
            self.update()

        def set_mode(self, mode):
            if mode != self.mode:
                self.mode, self.pal = mode, pixel.palette(mode)
                self.static, self.leds, self.scan, self.content = None, {}, None, {}
                self.update()

        # ---- data
        def tick(self):
            if self.presentation_suspended or not self.isVisible():
                return
            self.ticks += 1
            self.refresh(self.ticks % 2 == 0)

        def fetch_slow(self):
            if self.presentation_suspended or not self.isVisible():
                return
            self.slow_runs += 1
            full = self.slow_runs % 3 == 1

            def run(cmd):
                try:
                    return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
                except (OSError, subprocess.SubprocessError):
                    return ""

            def work():
                out = {}
                out["sdr"], out["mesh"] = scan_processes()
                out["rp1"] = appdata.rp1_temperature()
                if full:
                    out["addrs"] = pixel.parse_ip_addr(run(["ip", "-4", "-o", "addr"]))
                    out["nm"] = pixel.parse_nmcli_dev(run(["nmcli", "-t", "-f", "DEVICE,STATE,CONNECTION", "dev"]))
                if not getattr(win, "_closing", False):
                    deliver_slow(self.slow, out)

            threading.Thread(target=work, daemon=True).start()

        def set_slow(self, out):
            self.sdr_mhz, self.mesh_up = out.get("sdr"), out.get("mesh")
            self.rp1 = out.get("rp1")
            if "addrs" in out:
                self.addrs, self.nmdev = out["addrs"], out["nm"]
            self.refresh(True)

        def wifi_info(self):
            """((networks, best SSID), channel histogram) from the last scan, cached until a new scan arrives."""
            panel = getattr(win, "wifi_panel", None)
            data = getattr(panel, "scan_data", None) or {}
            key = id(data)
            if key != self.wifi_key:
                from . import wifi_panel
                rows = wifi_panel.merged_rows(data.get("networks"))
                info = (len(rows), rows[0]["ssid"] if rows else "") if rows else None
                self.wifi_key = key
                self.wifi_cache = (info, pixel.channel_histogram(data.get("networks")) if rows else None)
            return self.wifi_cache

        def refresh(self, second):
            """Work out what each block shows; repaint only the ones that changed."""
            if self.presentation_suspended or not self.isVisible():
                return
            snap = win.display_snapshot()
            new = {}
            if second:
                throttle = win.throttle_monitor.snapshot()
                self.throttled = throttle["value"]
                self.throttle_warning = statusbar.throttle_warning(throttle)
                stats = statusbar.read_stats(self.cpu_sample, self.throttled)
                self.cpu_sample = stats["sample"]
                self.cpu_hist = (self.cpu_hist + [stats["cpu"]])[-3:]
                stats["cpu"] = pixel.average(self.cpu_hist)
                self.vit = pixel.vital_rows(stats, self.vit)
                self.stats = stats
                for row in self.vit:
                    value = {"TEMP": stats.get("temp")}.get(row[0], row[2])
                    self.history[row[0]] = pixel.push_history(self.history[row[0]], value)
                self.safe_shutdown = safe_shutdown_state()   # once a second, not per frame: a tiny state read
            else:
                stats = getattr(self, "stats", {})
            self.set_mode(win.theme if getattr(win, "theme", None) in ("light", "dark") else "dark")
            now = time.time()
            new["clock"] = (pixel.clock_text(now, int(now) % 2 == 0), pixel.date_text(now), self.host)
            new["power"] = _power_block(win, now, self.lay["power"][2], self.ticks, self.safe_shutdown)
            wifi, hist = self.wifi_info()
            names = getattr(win, "names", ())
            # The Flipper: the app's own detection decides (its tab is only there while one is plugged in).
            flipper = flipper_session.home_status(
                getattr(win, "flip_status", None), "Flipper" in names, bool(getattr(win, "live", False)),
                bool(getattr(getattr(win, "flip_panel", None), "busy", False)))
            flip = (getattr(win, "flip_status", None) or {}).get("mode") if flipper else None
            from . import position, radio_snapshot
            # The shared reader polls even without a GPS tab. Never substitute an
            # unaged gpsd mode when the snapshot has withdrawn a fix.
            if second and position.gps_rail_on(win.snap):
                position.shared(win).poll()
            radio = radio_snapshot.capture(win, wall_now=now, include=("wifi", "bt", "mesh", "gps", "sdr"), summary=True)
            bt = (radio["bt"]["data"].get("heard_count") or 0) if "Bluetooth" in names else None
            gps_data = radio["gps"]["data"]
            fix = gps_data.get("fix")
            gps = (fix["mode"] if fix else 0, gps_data.get("used") if fix else None)
            gps_status = (radio["gps"]["state"], gps)
            gps_changed = self.gps_status != gps_status
            self.gps_status = gps_status
            sdr_mhz = radio["sdr"]["data"].get("mhz") or self.sdr_mhz
            mesh_up = radio["mesh"]["state"] == "active" or self.mesh_up
            rack = pixel.rack_rows(snap, gps, sdr_mhz, mesh_up, flip, wifi, bt)
            if self.toggling and (time.time() > self.toggle_until or not getattr(win, "rail_busy", False)):
                self.toggling = None
            for i in range(len(pixel.SOFT_KEYS)):
                new[("key", i)] = 0
            slots = rack_slots(rack, flipper, flipper_chars(self.lay["rack"][COMPANION_SLOT][2]))
            for i, row in enumerate(slots):
                busy = self.toggling is not None and pixel.rack_toggle(i) == self.toggling
                # an empty slot (no Flipper to show) is an empty tuple: its rectangle is cleared and stays blank
                new[("rack", i)] = () if row is None else row[:3] + (pixel.rack_toggle(i) is not None, busy, row[3])
            for i, row in enumerate(self.vit):
                series = self.history.get(row[0], [])
                new[("vit", i)] = row + (tuple(series[-60:]),)
                if row[0] == "TEMP" and self.rp1 is not None:
                    new[("vit", i)] += (f"RP1 {self.rp1:.0f}C",)
            cards = pixel.interface_cards(getattr(win, "radio_result", {}), self.addrs, self.nmdev)
            wired = pixel.ethernet_card(addrs=self.addrs)
            if wired:
                cards = cards[:2] + [wired] + cards[2:]
            if second:
                self.sample_interfaces(cards)
            for i in range(3):
                if i < len(cards):
                    card = dict(cards[i])
                    card["history"] = tuple(self.interface_history.get(card["name"], ()))
                    card["tab"] = interface_action(card, names)
                    new["link", i] = tuple(sorted(card.items()))
                else:
                    new["link", i] = ()
            new["link", 3] = tuple(h[1] for h in hist) if hist else ()
            gps_msg = None
            if (snap.get("rails") or {}).get("GPS") == "on":
                mode, sats = gps
                gps_msg = ({3: "3D FIX", 2: "2D FIX"}.get(mode, "NO FIX"),
                           f"{sats} SATELLITES USED" if sats else "POSITION FIXED" if fix else "SEARCHING",
                           "good" if fix else "warn")
            ctx = {**_ticker_power(new["power"]),
                   "temp": (stats or {}).get("temp"), "throttled": self.throttle_warning,
                   "gps": gps_msg, "wifi": wifi, "sdr": f"{sdr_mhz:.3f}M" if sdr_mhz else None,
                   "lora": bool(mesh_up) if (snap.get("rails") or {}).get("LORA") == "on" else None,
                   "bt": bt, "flipper": flip if flip in ("cli", "bridge") else None,
                   "uptime": (stats or {}).get("uptime"), "load": (stats or {}).get("load") or 0.0,
                   "ip": self.addrs.get("wlan0") or next(iter(self.addrs.values()), ""),
                   "ssid": (self.nmdev.get("wlan0") or ("", ""))[1]}
            every = getattr(win, "pages", {}).get("Everything") if "Everything" in names else None
            if getattr(every, "recording", False) and getattr(every, "session", None) is not None:
                ctx["session"] = now - every.session.t0
            head, sub, level, _pinned = pixel.pick_ticker(pixel.ticker_messages(ctx), self.ticks)
            if second:
                self.sitrep.refresh(radio, mesh_up, now)
            if second or gps_changed:
                bluetooth = (getattr(win, "pages", None) or {}).get("Bluetooth")
                awareness = home_awareness.indicators(radio, bluetooth, now)
                if self.awareness != awareness:
                    self.awareness = awareness
                    self.setAccessibleDescription(". ".join(item[3] for item in awareness))
            new["ticker"] = (head, sub, level, self.ticks % 2 == 0, self.awareness)
            if self.tiles_view:
                if second or gps_changed or not self.tiles:
                    pages = getattr(win, "pages", {})
                    mesh_count = None
                    engine = getattr(getattr(win, "mesh_hub", None), "engine", None)
                    if radio["mesh"]["state"] == "active" and engine is not None:
                        with engine.lock:
                            mesh_count = len(engine.node_info)
                    off = resources.tab_offer("Bluetooth", names, snap.get("rails"))["kind"] == "rail_on"
                    tiles = feature_tiles(
                        radio, shown_tile_names((*names, "Bluetooth") if off else names,
                                                (getattr(win, "settings", None) or {}).get(HIDDEN_TILES_KEY)),
                        bluetooth_off=off,
                        wifi_scanning=getattr(getattr(win, "wifi_panel", None), "running", False),
                        wifi_count=wifi[0] if wifi else None, mesh_count=mesh_count,
                        seeker=getattr(pages.get("SDR"), "seeker", None),
                        passes=getattr(pages.get("Satellites"), "_passes", ()), now=now)
                    tiles += self.extra_tiles.tiles(win, radio, names, now)
                    if tuple(tile[0] for tile in tiles) != tuple(tile[0] for tile in self.tiles):
                        self.static = None
                        self.update()
                    self.tiles = tiles
                new = {key: value for key, value in new.items()
                       if not isinstance(key, tuple) or key[0] == "key"}
                new.update({("tile", i): tile for i, tile in enumerate(self.tiles)})
            new["view"] = self.tiles_view
            for key in self.content.keys() - new.keys():
                del self.content[key]
            for key, state_ in new.items():
                if self.content.get(key) != state_:
                    self.content[key] = state_
                    rect = self.rect_of(key)
                    if rect is not None:
                        self.update(rect)
            self.sync_accessible_controls(snap.get("rails") or {})

        def sample_interfaces(self, cards):
            now = time.monotonic()
            try:
                with open("/proc/net/dev") as stream:
                    counters = interface_counters(stream.read())
            except OSError:
                counters = {}
            current = {card["name"]: counters[card["name"]] for card in cards
                       if card["name"] in counters}
            rates = {}
            if self.interface_sample is not None:
                then, previous = self.interface_sample
                rates = interface_rates(previous, current, now - then)
            self.interface_sample = (now, current)
            self.interface_history = {
                name: pixel.push_history(self.interface_history.get(name, []), rate)
                for name, rate in rates.items()
            }

        def sync_accessible_controls(self, rails):
            targets = dict(self.nav_targets())
            key_names = ("Scan Wi-Fi", "Show rails", "Activity drawer", "Switch theme",
                         "Toggle fullscreen", "Record Everything")
            for target, rect in targets.items():
                kind, index = target
                rail = pixel.rack_toggle(index) if kind == "row" else None
                button = self.accessible_controls.get(target)
                if button is None:
                    button = AccessibleControl(self)
                    # These buttons expose the painted controls to accessibility. Their
                    # geometry must not inherit the global flat or depth button minimum.
                    button.setStyleSheet("min-width: 0px; min-height: 0px; padding: 0px; border: none;")
                    button.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
                    button.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                    button.clicked.connect(lambda _checked=False, item=target: self.activate(item))
                    self.accessible_controls[target] = button
                button.setGeometry(*rect)
                if kind == "interface":
                    card = dict(self.content["link", index])
                    button.setAccessibleName(f"Open {card['tab']} for {card['name'].upper()}")
                    button.show()
                    continue
                if kind in ("tile", "view"):
                    if kind == "tile":
                        name, state, summary = self.tiles[index]
                        button.setAccessibleName(name)
                        button.setAccessibleDescription(f"{state}. {summary}. Open tab.")
                    else:
                        button.setAccessibleName("Show rack view" if self.tiles_view else "Show live features")
                    button.show()
                    continue
                if kind == "power":
                    button.setAccessibleName("Safe shutdown")
                    button.setCheckable(True)
                    button.setChecked(bool(self.safe_shutdown))
                    button.setAccessibleDescription("Shut down safely when the battery is about to cut out. "
                                                    "Activate to turn it on or off.")
                    button.setEnabled(True)
                    button.show()
                    continue
                name = key_names[index] if kind == "key" else (rail or self.slot_name(index))
                button.setAccessibleName(f"{name} rail" if rail else name)
                if rail:
                    button.setCheckable(True)
                    button.setChecked(rails.get(rail) == "on")
                    button.setAccessibleDescription("Switch power for this rail. " +
                                                    ("State unknown." if rail not in rails else ""))
                    button.setEnabled(not getattr(win, "rail_busy", False))
                elif kind == "key":
                    button.setAccessibleDescription("Shortcut " + pixel.SOFT_KEYS[index][0])
                button.show()
            for target, button in self.accessible_controls.items():
                if target not in targets:
                    button.hide()

        def key_rects(self):
            return self.lay["depth_keys" if style.DEPTH_CONTROLS else "keys"]

        def cassette_rect(self):
            keys = self.key_rects()
            return QRect(*keys[0]).united(QRect(*keys[-1]))

        def rect_of(self, key, drawing=False):
            lay = self.draw_lay if drawing else self.lay
            if key == "view":
                x, y, w, _ = self.draw_lay["vitals_panel"]
                rect = (x + w - 160, y + 2, 150, 28)
                return QRect(*(rect if drawing else self.dashboard_rect(rect)))
            if isinstance(key, tuple):
                kind, i = key
                if kind == "tile":
                    return QRect(*self.tile_rects(drawing)[i])
                if kind == "interface":
                    x, y, w, h = self.draw_lay["links"][i]
                    height = ace_controls.COMPACT_HEIGHT
                    rect = (x + w - 118, y + h - height - 6, 104, height)
                    return QRect(*(rect if drawing else self.dashboard_rect(rect)))
                src = {"rack": lay["rack"], "vit": lay["vitals"], "link": lay["links"], "key": self.key_rects()}[kind]
                return QRect(*src[i])
            return QRect(*lay[key])

        def tile_rects(self, drawing=False):
            x, y, w, h = self.draw_lay["rack_panel"]
            right = self.draw_lay["links"][0][0] + self.draw_lay["links"][0][2]
            gap = 8
            cols, rows = home_tiles.columns(len(self.tiles))
            width = (right - x - (cols - 1) * gap) // cols
            height = (h - 36 - (rows - 1) * gap) // rows
            rects = [(x + col * (width + gap), y + 36 + row * (height + gap), width, height)
                     for row in range(rows) for col in range(cols)]
            return rects if drawing else [self.dashboard_rect(rect) for rect in rects]

        # ---- drawing helpers
        def font(self, px):
            size = pixel.nearest_size(px)
            if size not in self.fonts:
                fam = pixel.font_family(size, self.available)
                f = QFont(fam) if fam else QFont()
                f.setPixelSize(size)
                f.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
                f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
                self.fonts[size] = f
            return QFont(self.fonts[size])

        def text(self, p, x, y, s, px, colour, align="left", width=0):
            f = self.font(px)
            p.setFont(f)
            p.setPen(QColor(colour))
            size = pixel.nearest_size(px)
            w = p.fontMetrics().horizontalAdvance(s)
            if align == "right":
                x = x + width - w
            elif align == "centre":
                x = x + (width - w) // 2
            p.drawText(QPoint(x, y + size - max(2, size // 8)), s)
            return w

        def key_label(self, p, x, y, w, h, lx, label, colour):
            size = 24 if QFontMetrics(self.font(24)).horizontalAdvance(label) <= w - lx - 4 else 16
            return self.text(p, x + lx, y + (h - size) // 2, label, size, colour)

        def colour(self, level):
            return self.pal.get(level, self.pal["dim"]) if level not in ("off", "dim") else self.pal["dim"]

        def panel(self, p, rect, fill=None, title=None, tick=True, line=None, part="all"):
            """A panel with two chamfered corners, a red title tab and an orange tick. `part` draws only the
            "shape" (the body and its frame) or only the "marks" (tick and title), for the static layer, where
            the shapes are glass and the marks are not."""
            x, y, w, h = rect
            c = 8
            if part != "marks":
                geometry = getattr(self, "panel_geometry", {})
                poly = geometry.get(rect)
                if poly is None:
                    poly = QPolygon([QPoint(x + c, y), QPoint(x + w - 1, y), QPoint(x + w - 1, y + h - 1 - c),
                                     QPoint(x + w - 1 - c, y + h - 1), QPoint(x, y + h - 1), QPoint(x, y + c)])
                    if len(geometry) >= 128:
                        geometry.clear()
                    geometry[rect] = poly
                poly = QPolygon(poly)
                p.setPen(QColor(line or self.pal["line"]))
                p.setBrush(QColor(fill or self.pal["panel"]))
                pen = p.pen()
                pen.setWidth(2)
                p.setPen(pen)
                p.drawPolygon(poly)
            if part == "shape":
                return
            if tick:
                p.fillRect(x + w - 22, y, 14, 4, QColor(self.pal["accent2"]))
            if title:
                self.text(p, x, y, "", 16, "#ffffff")
                tw = len(title) * 8 + 20
                p.fillRect(x + 14, y - 2, tw, 22, QColor(self.pal["accent"]))
                self.text(p, x + 24, y + 1, title, 16, "#ffffff")

        def spark(self, p, x, y, w, h, hist, label, col, limits=None):
            """A pixel line chart: a 2 pixel line on a 4 pixel grid with a dithered fill underneath."""
            lo, hi = limits or pixel.SPARK_RANGES[label]
            cols = pixel.spark_columns(list(hist), lo, hi, w, h)
            if not cols or (len(cols) < 2 and limits is None):
                return
            c = QColor(col)
            fill = QColor(col)
            fill.setAlpha(70)
            prev = None
            for cx, cy in cols:
                for yy in range(cy + 4, h, 4):
                    if (cx // 4 + yy // 4) % 2 == 0:
                        p.fillRect(x + cx, y + yy, 4, 2, fill)
                p.fillRect(x + cx, y + cy, 4, 2, c)
                if prev is not None and prev != cy:
                    p.fillRect(x + cx, y + min(prev, cy), 2, abs(prev - cy) + 2, c)
                prev = cy

        def divider(self, p, x, y, w):
            """A pixel divider: dashes with an orange cap at each end, like a cut line on a circuit board."""
            line = QColor(self.pal["line"])
            for dx in range(6, w - 6, 12):
                p.fillRect(x + dx, y, 8, 2, line)
            for cap in (x, x + w - 4):
                p.fillRect(cap, y - 1, 4, 4, QColor(self.pal["accent2"]))

        def segments(self, p, x, y, w, h, percent, colour, n=20):
            gap = 3
            on_colour, off_colour = QColor(colour), QColor(self.pal["off"])
            sw = (w - gap * (n - 1)) // n
            lit = pixel.lit_segments(percent, n)
            for i in range(n):
                p.fillRect(x + i * (sw + gap), y, sw, h, on_colour if i < lit else off_colour)

        def pixel_switch(self, p, x, y, on, busy):
            """The same slide switch as every panel's (slideswitch.py), drawn at x, y.
            Amber while its rail is still switching."""
            cache = getattr(self, "switch_cache", {})
            key = (x, y, on, busy, self.paint_theme())
            commands = cache.get(key)
            if commands is None:
                # Coalesce horizontal runs of opaque ink, retaining cell order.
                # A translated QPicture can shift a scaled switch by a pixel, so
                # use the original absolute coordinates on the target painter.
                cells = []
                for cx, cy, w, h, colour in slideswitch.cells(on, busy=busy):
                    if cells:
                        lx, ly, lw, lh, ink = cells[-1]
                        if (ly, lh, ink, lx + lw) == (cy, h, colour, cx):
                            cells[-1] = (lx, ly, lw + w, lh, ink)
                            continue
                    cells.append((cx, cy, w, h, colour))
                u = slideswitch.UNIT
                colours = {}
                commands = []
                for cx, cy, w, h, colour in cells:
                    if colour not in colours:
                        colours[colour] = QColor(colour)
                    commands.append((x + cx * u, y + cy * u, w * u, h * u, colours[colour]))
                commands = tuple(commands)
                if len(cache) >= 64:
                    cache.clear()
                cache[key] = commands
            for command in commands:
                p.fillRect(*command)

        def draw_switch(self, p, x, y, on, busy):
            u = slideswitch.UNIT
            colours = {}
            for cx, cy, w, h, colour in slideswitch.cells(on, busy=busy):
                if colour not in colours:
                    colours[colour] = QColor(colour)
                p.fillRect(x + cx * u, y + cy * u, w * u, h * u, colours[colour])

        def paint_theme(self):
            return (self.mode, style.theme(), style.DEPTH_CONTROLS,
                    tuple(sorted(self.pal.items())),
                    tuple(sorted(style.TOKENS["dark"].items())),
                    tuple(sorted(style.TOKENS["light"].items())),
                    tuple(sorted(pixel.palette("dark").items())))

        def flipper_block(self, p, x, y, w, h, lines, level):
            """The Flipper's block inside its rack row: a frame in the feature colour with the usual orange tick,
            the heading and state on one line and what it is doing on the next. Only draws what
            flipper_session.home_lines() worked out."""
            pal = self.pal
            head, state, detail = lines
            fx, fy, fw, fh = x + 6, y + 3, w - 12, h - 6
            frame = QColor(pal["accent"])
            for rx, ry, rw, rh in ((fx, fy, fw, 2), (fx, fy + fh - 2, fw, 2), (fx, fy, 2, fh), (fx + fw - 2, fy, 2, fh)):
                p.fillRect(rx, ry, rw, rh, frame)
            p.fillRect(fx + fw - 22, fy, 14, 4, QColor(pal["accent2"]))
            tx, ty = x + FLIPPER_TEXT_LEFT, y + max(4, (h - 34) // 2)
            self.text(p, tx, ty, head, 16, pal["label"])
            self.text(p, x, ty, state, 16, self.colour(level), "right", w - 16)
            self.text(p, tx, ty + 18, detail, 16, pal["text"])

        @staticmethod
        def stair_rect(p, x, y, w, h, colour):
            c = QColor(colour)
            p.fillRect(x + 2, y, w - 4, h, c)
            p.fillRect(x, y + 2, w, h - 4, c)
            p.fillRect(x + 1, y + 1, w - 2, h - 2, c)

        def led(self, level):
            key = (level, self.paint_theme())
            if key not in self.leds:
                pm = QPixmap(36, 36)
                pm.fill(Qt.GlobalColor.transparent)
                q = QPainter(pm)
                col = QColor(self.colour(level) if level in ("good", "warn", "hot") else self.pal["off"])
                if level in ("good", "warn", "hot"):
                    halo = QColor(col)
                    halo.setAlpha(70)
                    for yy in range(0, 36, 2):
                        for xx in range((yy // 2) % 2, 36, 2):
                            if min(xx, yy, 35 - xx, 35 - yy) < 4:
                                q.fillRect(xx, yy, 1, 1, halo)
                q.fillRect(4, 4, 28, 28, QColor(self.pal["line"]))
                q.fillRect(6, 6, 24, 24, col)
                q.end()
                if len(self.leds) >= 32:
                    self.leds.clear()
                self.leds[key] = pm
            return QPixmap(self.leds[key])

        # ---- the static layer: drawn once
        def interface_frames(self):
            # Cards fill from the top. Keep the first frame for the empty state.
            if self.content.get(("link", 2)):
                return 3
            return 2 if self.content.get(("link", 1)) else 1

        def build_static(self):
            # Home has no background of its own: the pane it sits in (and the window's gradient behind that) is
            # the background, as on every other tab. Its panels are glass like the cards elsewhere: drawn solid
            # into one layer, which is then laid down once at the glass opacity so a frame and its body, or two
            # panels that touch, never stack up.
            from .skin import GLASS_ALPHA
            tokens = style.TOKENS[self.mode]
            pal, lay = self.pal, self.draw_lay
            self.static_interfaces = self.interface_frames()

            def panels(q, part):
                q.save()
                q.translate(0, self.top)
                q.scale(1, self.dashboard_scale)
                for key in ("clock", "power"):
                    self.panel(q, lay[key], part=part)
                self.panel(q, lay["ticker"], pal["screen"], part=part)
                if self.tiles_view:
                    for rect in self.tile_rects(True)[:len(self.tiles)]:
                        self.panel(q, rect, tokens["card"], tick=False, line=tokens["border"], part=part)
                else:
                    self.panel(q, lay["rack_panel"], title="RACK", part=part)
                    self.panel(q, lay["vitals_panel"], title="VITALS", part=part)
                    for i, rect in enumerate(lay["links"]):
                        if i == 3 or i < self.static_interfaces:
                            self.panel(q, rect, title="AIR" if i == 3 else None, part=part)
                q.restore()
                if not style.DEPTH_CONTROLS:
                    for rect in self.lay["keys"]:
                        self.panel(q, rect, pal["raised"], tick=False, part=part)

            shapes = QPixmap(max(1, self.width()), max(1, self.height()))
            shapes.fill(Qt.GlobalColor.transparent)
            q = QPainter(shapes)
            panels(q, "shape")
            q.end()
            pm = QPixmap(shapes.size())
            pm.fill(Qt.GlobalColor.transparent)
            p = QPainter(pm)
            p.setOpacity(GLASS_ALPHA / 255)
            p.drawPixmap(0, 0, shapes)
            p.setOpacity(1.0)
            panels(p, "marks")
            p.save()
            p.translate(0, self.top)
            p.scale(1, self.dashboard_scale)
            if not self.tiles_view:
                for i, name in enumerate(pixel.RACK_NAMES):
                    x, y, w, h = lay["rack"][i]
                    if i < COMPANION_SLOT:                   # the last two rows change with what is plugged in
                        self.text(p, x + 14 + slideswitch.WIDTH + 12, y + (h - 24) // 2, name, 24, pal["label"])
                    if i and i < len(pixel.RACK_NAMES) - 1:  # the last slot draws its own divider, when it has a row
                        self.divider(p, x + 12, y, w - 24)
                for i, name in enumerate(("CPU", "TEMP", "RAM", "DISK")):
                    x, y, w, h = lay["vitals"][i]
                    self.text(p, x + 14, y + 8, name, 24, pal["label"])
                    if i:
                        self.divider(p, x + 12, y, w - 24)
                rx, ry, rw, rh = lay["rack_panel"]
                self.text(p, rx + 100, ry + 4, "TAP A RAIL TO SWITCH IT", 16, pal["dim"])
            else:
                x, y, _, _ = lay["rack_panel"]
                self.text(p, x + 12, y + 4, "LIVE FEATURES", 24, tokens["text"])
            p.restore()
            if not style.DEPTH_CONTROLS:
                for rect, (key, label) in zip(self.lay["keys"], pixel.SOFT_KEYS):
                    x, y, w, h = rect
                    kx, lx = pixel.key_text_x(w)
                    self.text(p, x + kx, y + (h - 24) // 2, key, 24, pal["label"])
                    self.key_label(p, x, y, w, h, lx, label, pal["text"])
            p.end()
            self.static = pm
            self.static_depth = style.DEPTH_CONTROLS
            self.static_theme = self.paint_theme()

        def scanlines(self, size):
            if self.scan is None or self.scan.size() != size:
                pm = QPixmap(size)
                pm.fill(Qt.GlobalColor.transparent)
                q = QPainter(pm)
                for y in range(0, size.height(), 2):
                    q.fillRect(0, y, size.width(), 1, QColor(0, 0, 0, 64))
                q.end()
                self.scan = pm
            return QPixmap(self.scan)

        # ---- the dynamic blocks
        def paintEvent(self, event):
            if (self.static is None or self.static.size() != self.size()
                    or self.static_depth != style.DEPTH_CONTROLS
                    or self.static_interfaces != self.interface_frames()
                    or getattr(self, "static_theme", None) != self.paint_theme()):
                self.build_static()
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            # Honour the whole dirty region, not its bounding box: restore the cached background for each
            # rectangle Qt actually invalidated, so the untouched gap between two separate changes is left be.
            region = event.region()
            region_rects = region_rects_of(region)
            for rx, ry, rw, rh in region_rects:
                src = QRect(rx, ry, rw, rh)
                p.drawPixmap(src, self.static, src)
            if style.DEPTH_CONTROLS:
                cassette = self.cassette_rect()
                if any(_rects_meet(cassette.getRect(), rect) for rect in region_rects):
                    items = []
                    _, _, travel, hover = ace_controls.depth_metrics(cassette.height())
                    for i, label in enumerate(pixel.SOFT_KEYS):
                        key = ("key", i)
                        pressed = self.pressed == key
                        shift = travel if pressed else round(hover * min(3, self.hover_level.get(key, 0)) / 3)
                        items.append((" ".join(label), pressed, True, shift))
                    ace_controls.paint_cassette(p, cassette, items, font=self.font(16))
            if not self.content:
                p.end()
                return
            # Depth keys are painted together above. There is no separate block
            # to redraw for any of them.
            rect_by_key = {key: self.rect_of(key) for key in self.content
                           if not (style.DEPTH_CONTROLS and isinstance(key, tuple) and key[0] == "key")}
            blocks = [(key, r) for key, r in rect_by_key.items() if r is not None]
            geoms = [(key, (r.x(), r.y(), r.width(), r.height())) for key, r in blocks]
            for key in dirty_blocks(region_rects, geoms):
                if isinstance(key, tuple) and key[0] == "key":
                    self.paint_block(p, key, self.content[key], rect_by_key[key])
                else:
                    p.save()
                    p.translate(0, self.top)
                    p.scale(1, self.dashboard_scale)
                    self.paint_block(p, key, self.content[key], self.rect_of(key, drawing=True))
                    p.restore()
            p.end()

        def paint_block(self, p, key, st, rect):
            # QPicture changes text rasterisation under dashboard scaling. Replay
            # the original painter calls directly so text and translucent ink keep
            # exactly the same rasterisation and composition.
            if style.DEPTH_CONTROLS and isinstance(key, tuple) and key[0] == "link" and key[1] < 3:
                # Depth faces have their own geometry caches and painter state.
                self.draw_block(p, key, st, rect)
                return
            cache = getattr(self, "paint_cache", {})
            hover = self.hover_level.get(key, 0)
            if isinstance(key, tuple) and key[0] == "rack":
                hover = self.hover_level.get(("row", key[1]), 0)
            pressed_target = ("interface", key[1]) if isinstance(key, tuple) and key[0] == "link" else key
            device = p.device()
            signature = (rect.getRect(), st, hover, self.paint_theme(), self.dashboard_scale,
                         self.pressed == pressed_target, device.logicalDpiX(), device.logicalDpiY(),
                         device.devicePixelRatioF())
            entry = cache.get(key)
            if entry is not None and entry[0] == signature:
                for method, args in entry[1]:
                    getattr(p, method)(*args)
                return
            recorder = PaintCommands(p)
            self.draw_block(recorder, key, st, rect)
            if recorder.cacheable:
                cache[key] = (signature, tuple(recorder.commands))
            else:
                cache.pop(key, None)

        def draw_block(self, p, key, st, rect):
            pal = self.pal
            x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
            if key == "view":
                tokens = style.TOKENS[self.mode]
                self.panel(p, (x, y, w, h), tokens["btn"], tick=False, line=tokens["border"])
                self.text(p, x, y + 6, "RACK VIEW" if st else "LIVE FEATURES", 16,
                          tokens["text"], "centre", w)
            elif isinstance(key, tuple) and key[0] == "tile":
                tokens = style.TOKENS[self.mode]
                name, state, summary = st
                active = state in ("Running", "Scanning", "Seeking", "Pass now", *home_tiles.ACTIVE)
                light = tokens["toast_hot"] if state in home_tiles.URGENT else (
                    tokens["toast_good"] if active else tokens["muted"])
                p.fillRect(x + 12, y + 12, 8, 8, QColor(light))
                self.text(p, x + 28, y + 6, name.upper(), 24, tokens["text"])
                self.text(p, x + 12, y + 33, state.upper(), 16, light)
                p.setFont(self.font(16))
                summary = p.fontMetrics().elidedText(summary, Qt.TextElideMode.ElideRight, w - 24)
                self.text(p, x + 12, y + 53, summary, 16, tokens["text"])
            elif key == "clock":
                time_s, date_s, host = st
                self.text(p, x + 14, y + 12, time_s, 64, pal["text"])
                self.text(p, x, y + 14, date_s, 24, pal["label"], "right", w - 14)
                self.text(p, x, y + 46, pixel.fit(host, 14), 24, pal["dim"], "right", w - 14)
                self.text(p, x + 14, y + 86, "DEBIAN 13", 24, pal["label"])
            elif key == "power":
                pct, state, watts, level, estimated, charging, phase, safe = st
                col = self.colour(level)
                # the pixel battery, to the left of the percentage
                u = pixel.BATTERY_UNIT
                bw, bh = pixel.battery_size()
                bx, by = x + 14, y + 10 + (64 - bh) // 2
                shades = {"wall": pal["text"], "lit": col, "empty": pal["off"], "bolt": "#ffffff", "stroke": "#0f1114",
                          "sweep": pixel.blend(col, "#ffffff", 0.55), "pulse": pixel.blend(col, pal["off"], 0.5)}
                for cx, cy, cw, ch, role in pixel.battery_cells(pct, charging, phase):
                    p.fillRect(bx + cx * u, by + cy * u, cw * u, ch * u, QColor(shades[role]))
                self.text(p, bx + bw + pixel.BATTERY_GAP, y + 10, appdata.percent_text(pct, estimated), 64, col)
                self.text(p, x, y + 14, state, 24, col, "right", w - 14)
                self.text(p, x, y + 46, watts, 24, pal["dim"], "right", w - 14)
                # The safe-shutdown toggle, in the same slide switch the rails use, with its SAFE label to the
                # left. Tapping anywhere on this block flips it (see activate); the switch shows the live state.
                sw, sh = slideswitch.WIDTH, slideswitch.HEIGHT
                sx, sy = x + w - 14 - sw, y + h - 12 - sh
                self.pixel_switch(p, sx, sy, bool(safe), False)
                self.text(p, x, sy + (sh - 16) // 2, "SAFE", 16, pal["label"] if safe else pal["dim"],
                          "right", sx - 10 - x)
                self.segments(p, x + 14, y + h - 32, max(40, w - 154), 18, pct, col)
            elif key == "ticker":
                # the ticker is a dark "screen" in both themes, so it keeps the dark palette's bright text
                head, sub, level, cursor, awareness = st
                dp = pixel.palette("dark")
                head_col = dp[level] if level in ("good", "warn", "hot", "data") else dp["text"]
                self.text(p, x + 14, y + 18, pixel.fit(head, (w - 28) // 16), 32, head_col)
                end = self.text(p, x + 14, y + 66, pixel.fit(sub, (w - 56) // 12), 24, dp["dim"])
                if cursor:
                    p.fillRect(x + 14 + end + 8, y + 68, 12, 22, QColor(dp["data"]))
                p.drawPixmap(x, y, self.scanlines(rect.size()))
                left = x + 14
                for label, value, tone, _ in awareness:
                    if isinstance(value, int) and value > 9:
                        value = "9+"
                    left += self.text(p, left, y + 95, f"{label} {value}", 16, dp[tone]) + 5
            elif key[0] == "key":
                if style.DEPTH_CONTROLS:
                    return
                level = self.hover_level.get(key, 0)
                if level:
                    f = min(1.0, level / 3)
                    fill = pixel.blend(pal["raised"], pal["accent"], 0.65 * f)
                    self.panel(p, (x, y, w, h), fill, tick=False, line=pal["accent2"] if level >= 2 else pal["accent"])
                    p.fillRect(x + 6, y + 8, 4, int((h - 16) * f), QColor(pal["accent2"]))
                    kk, label = pixel.SOFT_KEYS[key[1]]
                    kx, lx = pixel.key_text_x(w)
                    self.text(p, x + kx, y + (h - 24) // 2, kk, 24, "#ffffff")
                    label_width = self.key_label(p, x, y, w, h, lx, label, "#ffffff")
                    if level >= 2 and lx + label_width + 26 <= w:
                        self.text(p, x, y + (h - 24) // 2, ">", 24, pal["accent2"] if level < 4 else "#ffffff", "right", w - 14)
            elif key[0] == "rack":
                if not st:                               # an empty slot: nothing is drawn, not even a name
                    return
                name, level, value, is_rail, busy, lines = st
                if key[1] == len(pixel.RACK_NAMES) - 1:
                    self.divider(p, x + 12, y + 1, w - 24)
                hov = self.hover_level.get(("row", key[1]), 0) if is_rail or key[1] in (4, 5) else 0
                if hov:
                    tint = QColor(pal["accent"])
                    tint.setAlpha(28 * hov)
                    p.fillRect(x + 6, y + 2, w - 12, h - 4, tint)
                    p.fillRect(x + 6, y + 6, 3 * hov, h - 12, QColor(pal["accent2"]))
                if is_rail:
                    self.pixel_switch(p, x + 14, y + (h - slideswitch.HEIGHT) // 2, level in ("good", "warn", "hot", "dim") and value != "OFF", busy)
                else:
                    p.drawPixmap(x + 14 + (slideswitch.WIDTH - 36) // 2, y + (h - 36) // 2, self.led(level))
                if lines:                                # the Flipper's block: a framed pair of small lines
                    self.flipper_block(p, x, y, w, h, lines, level)
                    return
                if key[1] >= COMPANION_SLOT:
                    self.text(p, x + 14 + slideswitch.WIDTH + 12, y + (h - 24) // 2, name, 24, pal["label"])
                value = "WAIT" if busy else value
                self.text(p, x, y + (h - 24) // 2, value, 24, self.colour(level) if level in ("good", "warn", "hot") else pal["dim"], "right", w - 16)
            elif key[0] == "vit":
                label, value, pct, level, hist, *second = st     # second: the RP1's own reading, on a CM5
                col = self.colour(level)
                if label == "TEMP":
                    last = hist[-1] if hist else None
                    col = pixel.temp_colour(last, self.mode == "dark") or col
                self.text(p, x, y + 4, value, 32, col, "right", w - 16)
                if second:
                    self.text(p, x, y + h - 26, second[0], 16, pal["label"], "right", w - 16)
                self.segments(p, x + 14, y + h - 26, w - 28 - (80 if second else 0), 16, pct, col)
                self.spark(p, x + 84, y + 6, w - 84 - 96, 34, hist, label, col)
            elif key[0] == "link":
                if key[1] < 3:
                    card = dict(st)
                    tokens = style.TOKENS[self.mode]
                    if not card:
                        if key[1] == 0:
                            self.text(p, x + 14, y + 28, "NO NETWORK DATA", 16, tokens["muted"])
                        return
                    left_w = w - 146
                    p.setFont(self.font(24))
                    heading = p.fontMetrics().elidedText(card["name"].upper(), Qt.TextElideMode.ElideRight,
                                                       left_w - 54)
                    self.text(p, x + 14, y + 6, heading, 24, tokens["text"])
                    self.text(p, x + 14, y + 10, card["state"], 16,
                              tokens["toast_good"] if card["level"] == "good" else tokens["muted"],
                              "right", left_w)
                    p.setFont(self.font(16))
                    detail = p.fontMetrics().elidedText(card["detail"], Qt.TextElideMode.ElideRight, left_w)
                    self.text(p, x + 14, y + 34, detail, 16, tokens["text"])
                    self.text(p, x + 14, y + 56, card["ip"], 16, tokens["muted"])
                    hist = card["history"][-26:]
                    chart_x = x + w - 118
                    rate = f"{hist[-1]:.0f} KiB/s" if hist else "RX+TX --"
                    rate = p.fontMetrics().elidedText(rate, Qt.TextElideMode.ElideRight, 104)
                    self.text(p, chart_x, y + 5, rate, 16, tokens["muted"], "right", 104)
                    p.fillRect(chart_x, y + 22, 104, 18, QColor(tokens["field"]))
                    self.spark(p, chart_x, y + 22, 104, 18, hist, None, tokens["toast_info"],
                               limits=(0, max(1, *hist)) if hist else (0, 1))
                    if card["tab"]:
                        target = ("interface", key[1])
                        button = self.rect_of(target, drawing=True)
                        label = card["tab"].upper()
                        if style.DEPTH_CONTROLS:
                            ace_controls.paint_depth_face(p, button, variant="pixel", text=label,
                                                          font=self.font(16), pressed=self.pressed == target,
                                                          circle=False)
                        else:
                            self.panel(p, button.getRect(), tokens["btn"], tick=False,
                                       line=tokens["accent"] if self.pressed == target else tokens["border"])
                            self.text(p, button.x(), button.y() + 9, label, 16, tokens["text"],
                                      "centre", button.width())
                else:
                    if not st:
                        self.text(p, x + 14, y + 44, "PRESS F1 TO SCAN", 24, pal["dim"])
                        return
                    top = max(max(st), 1)
                    inner_w, base = w - 28, y + h - 26
                    bw = inner_w // len(st)
                    for i, n in enumerate(st):
                        bh = int((h - 56) * n / top) if n else 2
                        col = pal["data"] if i < 13 else pal["accent2"]
                        p.fillRect(x + 14 + i * bw, base - bh, bw - 3, bh, QColor(col if n else pal["off"]))
                    for idx, label in ((0, "1"), (5, "6"), (10, "11"), (13, "5G")):
                        self.text(p, x + 14 + idx * bw, base + 2, label, 16, pal["dim"])

        # ---- the D-pad on the Home screen (see focusnav.py)
        def nav_targets(self):
            """[(target, rect)] for everything on this screen that does something, as hit() would name it."""
            from . import focusnav as _  # noqa: F401  (kept beside the rules it follows)
            out = []
            pr = self.rect_of("power")
            if pr is not None:
                out.append((("power", 0), (pr.x(), pr.y(), pr.width(), pr.height())))
            view = self.rect_of("view")
            out.append((("view", 0), (view.x(), view.y(), view.width(), view.height())))
            if self.tiles_view:
                out.extend((("tile", i), rect) for i, rect in enumerate(self.tile_rects()[:len(self.tiles)]))
            for row in range(0 if self.tiles_view else len(self.lay["rack"])):
                if pixel.rack_toggle(row) or slot_action(self.slot_name(row)):
                    r = self.rect_of(("rack", row))
                    if r is not None:
                        out.append((("row", row), (r.x(), r.y(), r.width(), r.height())))
            if not self.tiles_view:
                for i in range(3):
                    card = dict(self.content.get(("link", i), ()))
                    if interface_action(card, getattr(win, "names", ())):
                        out.append((("interface", i), self.rect_of(("interface", i)).getRect()))
            for i in range(len(self.lay["keys"])):
                r = self.rect_of(("key", i))
                if r is not None:
                    out.append((("key", i), (r.x(), r.y(), r.width(), r.height())))
            return out

        def slot_name(self, row):
            """The name of what is in a rack slot now, or "" for an empty one."""
            return (self.content.get(("rack", row)) or ("",))[0]

        def nav_enter(self):
            targets = dict(self.nav_targets())
            if getattr(self, "nav_target", None) not in targets:
                from . import focusnav
                self.nav_target = focusnav.first_in_reading_order(list(targets.items()))

        def nav_move(self, direction):
            """Move between the rail rows and the soft keys. False when there is nothing further that way, so
            the highlight can leave this screen (up, to the row of tabs)."""
            from . import focusnav
            targets = dict(self.nav_targets())
            current = getattr(self, "nav_target", None)
            if current not in targets:
                self.nav_enter()
                return self.nav_target is not None
            there = focusnav.next_in_direction(targets[current], [(k, r) for k, r in targets.items() if k != current],
                                               direction)
            if there is None:
                return False
            self.nav_target = there
            return True

        def nav_rect(self):
            from PyQt6.QtCore import QRect
            rect = dict(self.nav_targets()).get(getattr(self, "nav_target", None))
            return QRect(*rect) if rect else None

        def nav_activate(self):
            """A on the highlighted row or key: exactly what a tap on it does."""
            target = getattr(self, "nav_target", None)
            if target is not None:
                self.activate(target)

        def open_rails(self):
            """Show the rack for the Rails key and Steam Link hint without switching power."""
            win.goto(win.names.index("Home"))
            if self.tiles_view:
                self.activate(("view", 0), remember=False)

        def activate(self, target, remember=True):
            kind, n = target
            if kind == "view":
                self.tiles_view = not self.tiles_view
                if remember:
                    home_tiles.remember_view(win, self.tiles_view)
                self.hover_level.clear()
                self.hover_target = None
                self.anim.stop()
                self.static = None
                self.content = {}
                self.refresh(True)
                self.update()
                return
            if kind == "tile":
                if self.tiles_view and n < len(self.tiles):
                    tab = home_tiles.tab_for(self.tiles[n][0])
                    if tab in getattr(win, "names", ()):
                        win.goto(win.names.index(tab))
                    elif tab == "Bluetooth":
                        win.open_tab(tab)           # hidden with its rail off: asks the usual rail question
                return
            if kind == "interface":
                if not self.tiles_view:
                    card = dict(self.content.get(("link", n), ()))
                    tab = interface_action(card, getattr(win, "names", ()))
                    if tab:
                        win.goto(win.names.index(tab))
                return
            if kind == "key":
                win.home_key(n)
                return
            if kind == "power":                          # a tap on the battery block flips safe shutdown
                self.safe_shutdown = toggle_safe_shutdown()
                self.refresh(True)
                return
            rail = pixel.rack_toggle(n)
            if rail:
                self.toggling, self.toggle_until = rail, time.time() + 25
                win.toggle_rail(rail)
                self.refresh(True)
            else:                                       # Wi-Fi scans; the Flipper or Bluetooth row opens its tab
                action = slot_action(self.slot_name(n))
                if action and action[0] == "key":
                    win.home_key(action[1])
                elif action and action[1] in getattr(win, "names", ()):
                    win.goto(win.names.index(action[1]))

        def hit(self, x, y):
            """Find the same control under the pointer that the D-pad can select."""
            for target, (rx, ry, rw, rh) in self.nav_targets():
                if rx <= x < rx + rw and ry <= y < ry + rh:
                    return target
            return None

        def menu_target_at(self, pos):
            """Right-click on the rack: a rail row offers the rail's own context menu (turn on/off, open, info);
            the WIFI row offers Scan and Open Wi-Fi tab; feature tiles and interface cards offer Open tab. The soft
            keys and empty slots do nothing, so they show no menu and the window does not jump Home either. What
            was picked is remembered for menu_do."""
            target = self.hit(pos.x(), pos.y())
            self._menu_rail = self._menu_tab = None
            if not target:
                return None
            kind, row = target
            if kind != "row":
                names = getattr(win, "names", ())
                if kind == "tile" and self.tiles_view and row < len(self.tiles):
                    self._menu_tab = home_tiles.tab_for(self.tiles[row][0])
                elif kind == "interface" and not self.tiles_view:
                    self._menu_tab = interface_action(dict(self.content.get(("link", row), ())), names)
                return ("home_app", {}) if self._menu_tab in names else None
            rail = pixel.rack_toggle(row)
            self._menu_rail = rail
            if rail:
                return win.rail_menu_state(rail)
            # A non-rail row: WIFI scans and opens its tab; the Flipper or Bluetooth row opens its tab.
            action = slot_action(self.slot_name(row))
            if action and action[0] == "key":
                self._menu_tab = "Wi-Fi"
                return ("home_wifi", {"has_tab": "Wi-Fi" in getattr(win, "names", ())})
            if action and action[0] == "tab" and action[1] in getattr(win, "names", ()):
                self._menu_tab = action[1]
                return ("home_app", {})
            return None

        def menu_do(self, item_id):
            rail = getattr(self, "_menu_rail", None)
            if rail:
                win.rail_menu_do(rail, item_id)
                return
            if item_id == "scan":
                win.home_key(0)
            elif item_id == "open":
                tab = getattr(self, "_menu_tab", None)
                if tab and tab in getattr(win, "names", ()):
                    win.goto(win.names.index(tab))

        def mouseMoveEvent(self, event):
            if self.presentation_suspended:
                return
            target = self.hit(event.position().x(), event.position().y())
            if target != self.hover_target:
                self.hover_target = target
                self.setCursor(Qt.CursorShape.PointingHandCursor if target else Qt.CursorShape.ArrowCursor)
                if not self.anim.isActive():
                    self.anim.start()

        def leaveEvent(self, event):
            if self.presentation_suspended:
                return
            self.hover_target = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if not self.anim.isActive():
                self.anim.start()

        def mousePressEvent(self, event):
            if event.button() != Qt.MouseButton.LeftButton:
                return
            target = self.press_target = self.hit(event.position().x(), event.position().y())
            if target and target[0] == "interface":
                self.pressed = target
                self.update(self.rect_of(target))
            elif target and target[0] == "key":
                self.pressed = target
                self.hover_level[target] = 4
                self.update(self.cassette_rect() if style.DEPTH_CONTROLS else self.rect_of(target))

        def step_hover(self):
            """Move each hover level one step toward where it is heading; stop the timer when all are settled."""
            if self.presentation_suspended or not self.isVisible():
                return
            keys = set(self.hover_level) | ({self.hover_target} if self.hover_target else set())
            keys = {k for k in keys if k[0] in ("key", "row")}   # the battery block has no hover tint to animate
            moving = False
            for k in keys:
                goal = (3 if k == self.hover_target else 0)
                now = self.hover_level.get(k, 0)
                new = now + (1 if goal > now else -1) if now != goal else now
                if now == 4 and goal == 3:
                    new = 3
                if new != now:
                    moving = True
                    self.hover_level[k] = new
                    rect = self.rect_of(("key", k[1])) if k[0] == "key" else self.rect_of(("rack", k[1]))
                    if rect is not None:
                        self.update(rect)
                if new == 0:
                    self.hover_level.pop(k, None)
            if not moving:
                self.anim.stop()

        def mouseReleaseEvent(self, event):
            if event.button() != Qt.MouseButton.LeftButton:
                return
            if self.pressed is not None and self.pressed[0] == "interface":
                self.update(self.rect_of(self.pressed))
            elif style.DEPTH_CONTROLS and self.pressed is not None:
                self.update(self.cassette_rect())
                if not self.anim.isActive():
                    self.anim.start()
            self.pressed = None
            x, y = event.position().x(), event.position().y()
            target, began = self.hit(x, y), self.press_target
            self.press_target = None
            if target is not None and target == began:      # a slip onto another control does nothing
                self.activate(target)

    return Home()


def region_rects_of(region):
    """The (x, y, w, h) rectangles Qt actually invalidated. A QRegion is not iterable on every Qt build, so use
    rects() where it is available and fall back to the bounding rectangle, which is always correct."""
    try:
        rects = list(region.rects())
    except (AttributeError, TypeError):
        rects = [region.boundingRect()]
    return [(r.x(), r.y(), r.width(), r.height()) for r in rects]
