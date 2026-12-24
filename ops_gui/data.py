"""
Data for the native app. One source of truth: `aiov2_ctl --status --json`.

Pure helpers turn that into the words and colours the window shows, so they
can be tested without a screen. Nothing here changes hardware.
"""
import fcntl
import json
import math
import os
import subprocess
import time
from collections import namedtuple
from contextlib import contextmanager

from ops_agent import quick_ctl
from ops_agent.persistence import regular_file_opener
from . import usb_guard
from ops_agent.persistence import atomic_write_bytes, atomic_write_text, ensure_directory, file_matches_text, sync_directory

TIMEOUT_SECONDS = 15


STATUS_SHARE_SECONDS = 2.0           # how long one reading of the board serves everyone (as in aiov2_ctl)


def status_cache_path(environ=None, uid=None, isdir=os.path.isdir):
    """Where aiov2_ctl keeps its last full status reading, beside the rails mark."""
    return rails_stamp_path(environ, uid, isdir)[:-len(".rails")] + ".status.json"


def status_cache_fresh(written, now, mark_time, max_age):
    """The same rule aiov2_ctl uses: recent enough, not from the future, and no rail switched since."""
    if written is None or max_age <= 0:
        return False
    if not 0 <= now - written <= max_age:
        return False
    return mark_time is None or mark_time <= written


def shared_snapshot(max_age=STATUS_SHARE_SECONDS, now=None, path=None, mark=None):
    """The status the tray or the command line read from the board a moment ago, if it can still be used;
    otherwise None. Reading it costs one small file instead of starting aiov2_ctl. With an older aiov2_ctl
    there is no such file and this is always None."""
    import time
    try:
        with open(path or status_cache_path()) as f:
            kept = json.load(f)
        written, status = kept.get("written"), kept.get("status")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(status, dict) or "rails" not in status or not isinstance(written, (int, float)):
        return None
    try:
        mark_time = os.path.getmtime(mark or rails_stamp_path())
    except OSError:
        mark_time = None
    now = time.time() if now is None else now
    return status if status_cache_fresh(written, now, mark_time, max_age) else None


def companions_from_snapshot(snapshot):
    """What `aiov2_ctl --companions --json` would say, taken from a status that already holds it, or None when
    the status does not (then it has to be asked for)."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    devices = snap.get("companions")
    if not isinstance(devices, list):
        return None
    return {"usb_rail": (snap.get("rails") or {}).get("USB"), "devices": devices}


class SnapshotResult(namedtuple("SnapshotResult", "status refreshed_at error")):
    """Only a successful refresh carries board state. Times describe completion of the refresh."""

    def label(self, last_good):
        if self.error and last_good is None:
            return f"Board status unavailable · No successful refresh · {self.error}"
        when = time.strftime("%d %b %H:%M:%S", time.localtime(last_good.refreshed_at))
        if self.error:
            return f"Board status stale · Last refreshed {when} · {self.error}"
        return f"Board status refreshed {when}"

    def compact_label(self, last_good):
        """Short board status for the existing footer. The details retain the date and failure reason."""
        if self.error:
            return "Board stale" if last_good is not None else "Board unavailable"
        when = time.strftime("%H:%M:%S", time.localtime(self.refreshed_at))
        return f"Board {when}"


def fetch_snapshot(max_age=STATUS_SHARE_SECONDS):
    """Use the shared reading or collect one with the same age policy. Never return stale hardware state."""
    from . import battery_guard
    try:
        status = shared_snapshot(max_age=max_age) if max_age > 0 else None
        if status is None:
            result = subprocess.run(quick_ctl.argv("--status", "--json", "--max-age", str(max_age)),
                                    text=True, capture_output=True, timeout=TIMEOUT_SECONDS)
            if result.returncode:
                detail = " ".join((result.stderr or "").split())[:160]
                reason = f"aiov2_ctl exited with status {result.returncode}"
                return SnapshotResult({}, None, f"{reason}: {detail}" if detail else reason)
            if not result.stdout.strip():
                return SnapshotResult({}, None, "aiov2_ctl returned no output")
            status = json.loads(result.stdout)
        if not isinstance(status, dict) or not isinstance(status.get("rails"), dict):
            return SnapshotResult({}, None, "Board status has no valid rail readings")
        return SnapshotResult(battery_guard.normalise(status), time.time(), "")
    except subprocess.TimeoutExpired:
        reason = f"aiov2_ctl timed out after {TIMEOUT_SECONDS} seconds"
    except FileNotFoundError:
        reason = "aiov2_ctl was not found"
    except json.JSONDecodeError as exc:
        reason = f"Invalid status JSON at line {exc.lineno}, column {exc.colno}"
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        reason = f"Could not read board status: {str(exc)[:160]}"
    return SnapshotResult({}, None, reason)


def battery_card(snapshot):
    """(headline, detail lines, level) for the battery card. level: ok, warn or none."""
    power = (snapshot or {}).get("power")
    if not power:
        ign = (snapshot or {}).get("gauge_ignored") or {}
        why = ("The battery gauge readings were not believable. Check the battery contacts."
               if ign.get("taken") and ign.get("ignored") == ign.get("taken") else "No battery reading.")
        return "n/a", [why], "none"
    lines = [f"{power['voltage']:.2f} V   {power['current']:+.2f} A   {power['power']:+.2f} W",
             f"{power['status']} ({power['mode']})"]
    level = "ok"
    estimated = battery_estimated(snapshot)
    if estimated:
        lines.append(f"The battery gauge says {power.get('capacity_gauge')}%, which the cell voltage rules out. "
                     f"About {power['capacity']}% is worked out from the voltage instead, and is rough.")
        level = "warn"
    elif snapshot.get("gauge_warning"):
        lines.append("The gauge and the cell voltage disagree. Check the battery.")
        level = "warn"
    ign = snapshot.get("gauge_ignored") or {}
    if ign.get("ignored"):
        lines.append(f"{ign['ignored']} of {ign['taken']} readings ignored as implausible.")
    return percent_text(power["capacity"], estimated), lines, level


def is_charging(power):
    """True only while the battery is being charged. The word "discharging" contains "charging", and looking
    for that inside the status made the status bar say "charging" on battery."""
    p = power or {}
    direction = str(p.get("direction", "")).lower()
    if direction in ("charging", "discharging", "idle"):
        return direction == "charging"
    return str(p.get("status", "")).strip().lower().startswith("charg")


def battery_estimated(snapshot):
    """True when the percentage in this status is aiov2_ctl's estimate from the cell voltage, given because the
    gauge's own figure could not be true."""
    return ((snapshot or {}).get("power") or {}).get("capacity_source") == "voltage"


def percent_text(pct, estimated=False):
    """The percentage as shown: '52%', or '~52%' when it is an estimate and not a measurement."""
    return "---" if pct is None else f"{'~' if estimated else ''}{pct}%"


def known_wh_per_percent(snapshot):
    """Watt hours in one percent of the battery, from the pack size the kernel reports, or None."""
    wh = ((snapshot or {}).get("power") or {}).get("energy_full_wh")
    return wh / 100.0 if isinstance(wh, (int, float)) and 2 <= wh <= 200 else None


def rail_pills(snapshot):
    """[(name, 'on'|'off')] in a stable order."""
    rails = (snapshot or {}).get("rails") or {}
    return [(name, rails[name]) for name in ("GPS", "LORA", "SDR", "USB") if name in rails]


def companion_lines(snapshot):
    """One line per detected companion. Empty when there are none, so the card can hide."""
    out = []
    for d in (snapshot or {}).get("companions") or []:
        label = d.get("label") or d.get("name") or "device"
        out.append(label + (f"  {d['tty']}" if d.get("tty") else ""))
    return out


# ---- tabs: Wi-Fi, Flipper, companions, help ----

def run_json(args, timeout=TIMEOUT_SECONDS):
    """Run aiov2_ctl with args and parse its JSON. {} on any failure."""
    try:
        out = subprocess.run(quick_ctl.argv(*args), text=True,
                             capture_output=True, timeout=timeout).stdout
        result = json.loads(out)
    except Exception:
        return {}
    return result if isinstance(result, dict) else {}


def fetch_wifi_scan():
    return run_json(["--wifi", "scan", "--json"], timeout=45)


def fetch_flipper_status():
    return run_json(["--flipper", "status", "--json"])


FLIPPER_USB = ("0483", "5740")           # the Flipper Zero's USB vendor and product, as aiov2_ctl knows it
FLIPPER_ABSENT = {"absent": True}        # what the window is told when the Flipper has been unplugged


def usb_ids(root="/sys/bus/usb/devices"):
    """[(vendor, product)] of everything on USB right now, read from sysfs. Costs nothing and asks no device."""
    import os
    out = []
    try:
        names = os.listdir(root)
    except OSError:
        return out
    for name in names:
        vendor = _read(os.path.join(root, name, "idVendor")).strip().lower()
        product = _read(os.path.join(root, name, "idProduct")).strip().lower()
        if vendor and product:
            out.append((vendor, product))
    return out


def rails_stamp_path(environ=None, uid=None, isdir=os.path.isdir):
    """The file aiov2_ctl touches whenever a rail is switched, by the tray, the command line or this app. Watching
    it is how a switch made anywhere shows here at once. The rule for where it lives must match aiov2_ctl's
    rails_stamp_path."""
    env = os.environ if environ is None else environ
    if uid is None:
        sudo_uid = env.get("SUDO_UID", "")
        uid = int(sudo_uid) if sudo_uid.isdigit() else os.getuid()
    base = f"/run/user/{uid}"
    return os.path.join(base, "aiov2_ctl.rails") if isdir(base) else f"/tmp/aiov2_ctl-{uid}.rails"


def flipper_plugged(ids=None):
    """True while a Flipper is on USB, whatever mode it is in and whether or not it answers."""
    return FLIPPER_USB in (usb_ids() if ids is None else ids)


def companion_status(companions, probe=True):
    """Reuse the current device list and never probe a missing serial port.
    With probe False the Flipper is not asked anything (the live display has its port): the answer only
    says whether it is still plugged in, so what is on screen stays or goes."""
    devices = companions.get("devices") if isinstance(companions, dict) else None
    plugged = isinstance(devices, list) and any(
        isinstance(d, dict) and d.get("kind") == "flipper" and d.get("tty") for d in devices
    )
    return flipper_report(fetch_flipper_status() if plugged and probe else {}, plugged)


def flipper_report(status, plugged):
    """What to tell the window after a Flipper probe. An empty status on its own does not say much: the port may
    just be busy, and then what is on screen should stay. An empty status with no Flipper on USB means it has
    been unplugged, and its tab should go."""
    return status if status or plugged else dict(FLIPPER_ABSENT)


RADIOS_TTL = 15.0                        # radios change rarely (a USB dongle, the Marauder board): no need to ask every tick
_radios_cache = {"t": 0.0, "val": None}


def fetch_radios(ttl=RADIOS_TTL, now=None):
    """`aiov2_ctl --wifi radios --json`, but kept for a few seconds so the periodic refresh does not spawn the
    CLI (~360 ms) every tick just to re-read a list that almost never changes. A real answer is cached; a failure
    ({}) is not, so a transient error is retried at once. invalidate_radios() drops it when hardware has changed
    (a rail switched, a Flipper plugged or unplugged) so the next refresh re-reads straight away."""
    import time
    now = time.monotonic() if now is None else now
    c = _radios_cache
    if c["val"] is not None and 0 <= now - c["t"] < ttl:
        return c["val"]
    val = run_json(["--wifi", "radios", "--json"])
    if val:
        c["t"], c["val"] = now, val
    return val


def invalidate_radios():
    """Forget the cached radios so the next fetch_radios() asks the CLI again."""
    _radios_cache["val"] = None


def _read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def rp1_temperature(root="/sys/class/hwmon"):
    """The CM5's RP1 chip in degrees C, or None where there is none."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return None
    for name in names:
        if _read(os.path.join(root, name, "name")).strip() == "rp1_adc":
            raw = _read(os.path.join(root, name, "temp1_input")).strip()
            return int(raw) / 1000 if raw.isdigit() else None
    return None


def system_lines():
    """CPU temperature, load, memory, disk and uptime, read straight from /proc and /sys."""
    out = []
    raw = _read("/sys/class/thermal/thermal_zone0/temp").strip()
    load = _read("/proc/loadavg").split()
    head = []
    if raw.isdigit():
        head.append(f"CPU {int(raw) / 1000:.0f} C")
    rp1 = rp1_temperature()
    if rp1 is not None:
        head.append(f"RP1 {rp1:.0f} C")
    if load:
        head.append("load " + " ".join(load[:3]))
    if head:
        out.append("   ".join(head))
    mem = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        if v.split():
            mem[k] = int(v.split()[0])
    if mem.get("MemTotal"):
        used = mem["MemTotal"] - mem.get("MemAvailable", 0)
        out.append(f"Memory {used / 1048576:.1f} of {mem['MemTotal'] / 1048576:.1f} GB")
    try:
        st = os.statvfs("/")
        total, free = st.f_blocks * st.f_frsize, st.f_bavail * st.f_frsize
        out.append(f"Disk {(total - free) / 1e9:.1f} of {total / 1e9:.1f} GB")
    except OSError:
        pass
    up = _read("/proc/uptime").split()
    if up:
        mins = int(float(up[0]) // 60)
        out.append(f"Up {mins // 1440}d {mins // 60 % 24}h {mins % 60}m")
    return out


def radios_overview(result):
    """One line per Wi-Fi radio. Empty when the answer is missing."""
    out = []
    for r in (result or {}).get("radios") or []:
        kind = str(r.get("kind", "")).replace("-", " ")
        out.append(f"{r.get('name', '?')}  {kind}  {'up' if r.get('up') else 'down'}")
    return out


def fetch_companions(snapshot=None):
    """The companion devices. The status already lists them, so with a status in hand nothing more is asked."""
    known = companions_from_snapshot(snapshot)
    return known if known is not None else run_json(["--companions", "--json"])


def fit_frame(frame_w, frame_h, box_w, box_h):
    """(width, height) to draw a Flipper screen frame at inside its box: the whole frame, as large as fits,
    keeping its shape. A whole-number enlargement is used when one fits, so the Flipper's pixels stay square
    and sharp. The frame used to be shown at its own size, which is larger than the box, so only a corner of
    the Flipper's screen could be seen. (0, 0) for a frame or box with no size."""
    if min(frame_w, frame_h, box_w, box_h) <= 0:
        return 0, 0
    scale = min(box_w / frame_w, box_h / frame_h)
    if scale >= 1:
        scale = int(scale)
    return max(1, int(frame_w * scale)), max(1, int(frame_h * scale))


def fetch_flipper_png(directory, name="screen.png"):
    """Ask for one frame of the Flipper display. Returns the path or None.
    The target must not exist, so any old frame is removed first."""
    path = os.path.join(directory, name)
    try:
        if os.path.exists(path):
            os.remove(path)
        subprocess.run(["aiov2_ctl", "--flipper", "screen", "--png", path],
                       capture_output=True, timeout=10)
    except Exception:
        return None
    return path if os.path.isfile(path) and os.path.getsize(path) > 0 else None


def flipper_detected(status):
    """True when the status names a device or a serial port (bridge mode has no device
    info but is still a Flipper), so the tab stays hidden when nothing is plugged in."""
    return bool(isinstance(status, dict) and (status.get("device") or status.get("port")))


def _fmt(value):
    if isinstance(value, dict):
        return ", ".join(f"{k} {_fmt(v)}" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(_fmt(v) for v in value) or "none"
    return str(value)


def _flipper_device(dev):
    """('Flipper Zero (name)', 'unlshd-095 (Unleashed)') from the CLI's long device dictionary."""
    if not isinstance(dev, dict):
        return _fmt(dev), ""
    model = dev.get("hardware_model") or "Flipper"
    name = dev.get("hardware_name")
    fw, fork = dev.get("firmware_version"), dev.get("firmware_origin_fork")
    firmware = " ".join(x for x in (str(fw) if fw else "", f"({fork})" if fork else "") if x)
    return (f"{model} ({name})" if name else model), firmware


def _flipper_battery(bat):
    if isinstance(bat, dict) and bat.get("charge.level") is not None:
        state = bat.get("charge.state")
        return f"{bat['charge.level']}%" + (f" ({state})" if state else "")
    return _fmt(bat)


def _flipper_apps(apps, limit=6):
    if isinstance(apps, (list, tuple)) and len(apps) > limit:
        return ", ".join(map(str, apps[:limit])) + f" and {len(apps) - limit} more"
    return _fmt(apps)


def flipper_lines(status):
    """Short plain text lines for the Flipper status. Empty when no Flipper."""
    if not flipper_detected(status):
        return []
    device, firmware = _flipper_device(status.get("device"))
    shown = {
        "device": device if status.get("device") not in (None, "", [], {}) else None,
        "firmware": firmware or None,
        "port": status.get("port"), "mode": status.get("mode"),
        "battery": _flipper_battery(status["battery"]) if status.get("battery") else None,
        "sd_card": status.get("sd_card"),
        "apps": _flipper_apps(status["apps"]) if status.get("apps") else None,
        "wifi_board": status.get("wifi_board"),
    }
    names = [("device", "Device"), ("firmware", "Firmware"), ("port", "Port"), ("mode", "Mode"),
             ("battery", "Battery"), ("sd_card", "SD card"), ("apps", "Apps"), ("wifi_board", "Wi-Fi board")]
    lines = [f"{label}: {shown[key]}" for key, label in names if shown[key] not in (None, "", [], {})]
    for hint in status.get("suggestions") or []:
        lines.append(f"Tip: {_fmt(hint)}")
    return lines


def flipper_facts(status, with_apps=False):
    """[(label, value)] for a tidy Flipper card. Empty when no Flipper."""
    if not flipper_detected(status):
        return []
    device, firmware = _flipper_device(status.get("device"))
    rows = [("Device", device if status.get("device") not in (None, "", [], {}) else None),
            ("Firmware", firmware or None),
            ("Battery", _flipper_battery(status["battery"]) if status.get("battery") else None),
            ("SD card", status.get("sd_card")),
            ("Mode", {"bridge": "USB-UART bridge", "cli": "CLI"}.get(status.get("mode"), status.get("mode"))),
            ("Port", status.get("port")),
            ("Wi-Fi board", status.get("wifi_board"))]
    if with_apps and status.get("apps"):
        rows.append(("Apps", _flipper_apps(status["apps"])))
    return [(k, str(v)) for k, v in rows if v not in (None, "", [], {})]


def flipper_tips(status):
    return [_fmt(h) for h in (status or {}).get("suggestions") or []]


def facts_html(facts, tips=(), muted="#9e9e9e"):
    """A small two column table, plus tips underneath, as rich text for a label."""
    import html
    rows = "".join(f'<tr><td style="color:{muted}; padding-right:14px">{html.escape(k)}</td>'
                   f'<td><b>{html.escape(v)}</b></td></tr>' for k, v in facts)
    out = f"<table cellspacing='3'>{rows}</table>" if rows else ""
    for tip in tips:
        out += f'<p style="color:{muted}; margin:4px 0 0 0">{html.escape(tip)}</p>'
    return out


def signal_bars(dbm):
    """Four step bar string for a dBm value."""
    if dbm is None:
        return "----"
    steps = sum(dbm >= t for t in (-85, -75, -65, -55))
    return "#" * steps + "-" * (4 - steps)


def band_of(freq_mhz, channel=0):
    if freq_mhz:
        return "2.4" if freq_mhz < 3000 else ("6" if freq_mhz >= 5925 else "5")
    return "2.4" if channel and channel <= 14 else "5"


def wifi_rows(scan):
    """Rows (ssid, signal text, bars, channel, security, radio), strongest first."""
    nets = (scan or {}).get("networks") or []
    nets = sorted(nets, key=lambda n: n.get("signal_dbm") if n.get("signal_dbm") is not None else -999,
                  reverse=True)
    rows = []
    for n in nets:
        dbm = n.get("signal_dbm")
        rows.append((n.get("ssid") or "(hidden)",
                     f"{dbm} dBm" if dbm is not None else "?",
                     signal_bars(dbm), str(n.get("channel", "?")),
                     n.get("security") or "open", n.get("radio") or "?"))
    return rows


def channel_congestion(scan):
    """{band: {channel: count}} counting networks per channel."""
    out = {}
    for n in (scan or {}).get("networks") or []:
        ch = n.get("channel")
        if not ch:
            continue
        band = band_of(n.get("freq_mhz"), ch)
        out.setdefault(band, {})
        out[band][ch] = out[band].get(ch, 0) + 1
    return out


def congestion_summary(scan):
    """Short lines: busiest channel per band and a quiet 2.4 GHz suggestion."""
    cong = channel_congestion(scan)
    if not cong:
        return ["No networks seen."]
    lines = []
    for band in sorted(cong):
        chans = cong[band]
        top = max(chans, key=lambda c: (chans[c], -c))
        lines.append(f"{band} GHz: {sum(chans.values())} networks, busiest channel {top} ({chans[top]})")
    if "2.4" in cong:
        # channels 1, 6 and 11 do not overlap; load counts neighbours within 4 channels
        chans = cong["2.4"]
        load = {c: sum(n for ch, n in chans.items() if abs(ch - c) < 5) for c in (1, 6, 11)}
        best = min(load, key=lambda c: (load[c], c))
        lines.append(f"Quietest 2.4 GHz choice: channel {best} ({load[best]} overlapping)")
    return lines


def radio_lines(scan):
    out = []
    for r in (scan or {}).get("radios") or []:
        out.append(f"{r.get('name', '?')} {r.get('kind', '')} {r.get('driver', '')} "
                   f"{'up' if r.get('up') else 'down'}".replace("  ", " ").strip())
    return out


def companions_text(result, snapshot=None):
    """Lines for the Companions tab from --companions --json, else the status snapshot."""
    items = result.get("companions") if isinstance(result, dict) else None
    if items is None and isinstance(result, dict) and result:
        items = [{"label": k, "tty": v if isinstance(v, str) else ""} for k, v in result.items()]
    lines = []
    for d in items or []:
        if isinstance(d, dict):
            label = d.get("label") or d.get("name") or "device"
            lines.append(label + (f"  {d['tty']}" if d.get("tty") else ""))
        else:
            lines.append(str(d))
    return lines or companion_lines(snapshot) or ["No companion devices detected."]


def tab_keys(tab_names):
    """{'1': 'Home', ...} for the shown tabs, in order, at most nine."""
    return {str(i + 1): name for i, name in enumerate(tab_names[:9])}


def footer_for(tab, count, live=False):
    def k(id):
        return ACTION_BY_ID[id].seqs[0]
    base = (f"{k('tab-1')}-{k(f'tab-{max(1, min(count, 9))}')} or {k('next-tab')}: switch   "
            f"{k('refresh')}: refresh   {k('quit')}: quit")
    extra = {"Wi-Fi": f"   {k('scan')}: scan", "Help": f"   {k('theme')}: light/dark",
             "Flipper": f"   {k('live')}: live display " + ("ON" if live else "off")}
    return base + extra.get(tab, "")


def radio_activity_text(snapshot):
    """Compact text from held radio readings, ignoring idle and powered-off sources."""
    from math import isfinite

    parts = []
    sdr = (snapshot or {}).get("sdr") or {}
    if sdr.get("state") == "active":
        reading = sdr.get("data") or {}
        label = sdr.get("holder") or "SDR"
        mhz = reading.get("mhz")
        if isinstance(mhz, (int, float)) and isfinite(mhz):
            label += f" {mhz:.3f}".rstrip("0").rstrip(".") + " MHz"
        parts.append(label)
    decoders = (snapshot or {}).get("decoders") or {}
    if decoders.get("state") == "active":
        count = (decoders.get("data") or {}).get("count", 0)
        if count > 0:
            parts.append(f"{count} decoder" + ("s" if count != 1 else ""))
    return "  ·  ".join(parts)


# ---- antenna tabs and theme

ANTENNA_RAILS = (("GPS", "GPS"), ("LoRa", "LORA"), ("SDR", "SDR"))


def has_ethernet(base="/sys/class/net"):
    """True when there is a real wired interface (ethernet, not wireless, not docker or a bridge)."""
    try:
        for name in os.listdir(base):
            path = os.path.join(base, name)
            if _read(os.path.join(path, "type")).strip() != "1" or os.path.isdir(os.path.join(path, "wireless")):
                continue
            if "/devices/virtual/" not in os.path.realpath(path):
                return True
    except OSError:
        pass
    return False


def has_modem(net="/sys/class/net", usb="/sys/class/usbmisc",
              saved="/etc/NetworkManager/system-connections/aiov2-modem.nmconnection"):
    """True with a 4G modem plugged in, or once `aiov2_ctl --modem setup` has been run. Looks at names only."""
    for folder, starts in ((net, ("wwan", "wwp")), (usb, ("cdc-wdm",))):
        try:
            if any(name.startswith(starts) for name in os.listdir(folder)):
                return True
        except OSError:
            pass
    return os.path.exists(saved)


def tab_names(snapshot, flipper_shown, marauder_shown=False, home=False, network=False, bluetooth=False,
              everything=False, wiki=False, apps=False, ghost=False, iga=False, power=False,
              media=False, terminal=False, wifi_active=False, map_tab=False, radio=False,
              decoders=False, transmit=False, satellites=False, favourites=False, files=False,
              webaccess=False, occupancy=False, shortcuts=False,
              tools=False, comms_plan=False, library=False, open_windows=False, together=False):
    """Tabs in order: Home, Shortcuts, Wi-Fi, Bluetooth, hardware and app tabs, Tools, Everything, Credits,
    Help, the optional add-ons, and Settings last. Bluetooth, like every hardware tab, only while its radio is there (the internal card, on the USB rail).
    Everything is always there in the app: it has no radio of its own and uses whichever are on."""
    from ops_agent import dongles
    snapshot = dongles.snapshot_for_radio(snapshot)
    rails = (snapshot or {}).get("rails") or {}
    names = (["Home"] if home else []) + (["Shortcuts"] if shortcuts else []) + ["Wi-Fi"]
    if bluetooth:
        names.append("Bluetooth")
    if network:
        names.append("Network")
    if webaccess:                               # the phone web access tab, after Network
        anchor = "Network" if "Network" in names else None
        names.insert(names.index(anchor) + 1 if anchor else len(names), "Web access")
    if power:                                   # the Power tab: on unless switched off in Settings
        names.append("Power")
    if marauder_shown:
        names.append("Marauder")
    names += [tab for tab, rail in ANTENNA_RAILS if rails.get(rail) == "on"]
    if radio and "SDR" in names:                # the retro FM tuner sits beside SDR, sharing its dongle
        names.insert(names.index("SDR") + 1, "Radio")
    if decoders:                               # the Decoders area: the index of receive-only decoders, near SDR
        anchor = "Radio" if "Radio" in names else ("SDR" if "SDR" in names else None)
        names.insert(names.index(anchor) + 1 if anchor else len(names), "Decoders")
    if transmit:                               # the Transmit area: the gated builders, every send through txguard
        anchor = ("Decoders" if "Decoders" in names else "Radio" if "Radio" in names
                  else ("SDR" if "SDR" in names else None))
        names.insert(names.index(anchor) + 1 if anchor else len(names), "Transmit")
    if satellites:                             # satellite passes, beside the SDR family (needs SDR and GPS)
        anchor = "Radio" if "Radio" in names else ("SDR" if "SDR" in names else None)
        names.insert(names.index(anchor) + 1 if anchor else len(names), "Satellites")
    if occupancy:                              # long-term spectrum occupancy, beside the SDR family (#489)
        anchor = ("Satellites" if "Satellites" in names else "Radio" if "Radio" in names
                  else ("SDR" if "SDR" in names else None))
        names.insert(names.index(anchor) + 1 if anchor else len(names), "Occupancy")
    if favourites:                             # saved frequencies, channels and places
        anchor = ("Satellites" if "Satellites" in names else "Radio" if "Radio" in names
                  else ("SDR" if "SDR" in names else None))
        names.insert(names.index(anchor) + 1 if anchor else len(names), "Favourites")
    if files:                                  # saved files and quick notes, beside Decoders
        anchor = "Decoders" if "Decoders" in names else None
        names.insert(names.index(anchor) + 1 if anchor else len(names), "Files")
    if flipper_shown:
        names.append("Flipper")
    if map_tab:                                 # the Map tab, when switched on in Settings > Map
        names.append("Map")
    if apps:                                    # the installed programs, when switched on in Settings
        names.append("Apps")
    if open_windows:                            # a card for each open window, beside the programs
        names.append("Windows")
    if tools:                                   # the stopwatch, calculators and checks: things you use
        names.append("Tools")
    if comms_plan:                              # the private comms plan, when switched on in Settings (#536)
        names.append("Comms plan")
    if everything:
        names.append("Everything")
    names += ["Credits", "Help"]
    if wiki:                                    # the local wiki, when the installer's feature is on: after Help
        names.append("Wiki")
    if library:                                 # the offline library and reader, beside the wiki (#537)
        names.append("Library")
    if ghost:                                   # the optional Ghost hunt add-on, only when it is installed
        names.append("Ghost hunt")
    if iga:                                     # the optional IGA browser, only when it is installed
        names.append("IGA")
    if media:                                   # the optional native media player, only when it is installed
        names.append("Media")
    if terminal:                                # the optional interactive terminal, only when it is installed
        names.append("Terminal")
    if together:                                # the optional tab for to.gether.earth, only when it is installed
        names.append("Together")
    if wifi_active:                             # the opt-in, operator-only Wi-Fi+ tab, only when its switch is on
        names.append("Wi-Fi+")
    names.append("Settings")                    # preferences come last, after every tab you work in
    return names


def remember_order(visible: list[str], saved: list[str] | None) -> list[str]:
    """Reorder the visible tabs without forgetting slots hidden by a disabled rail."""
    previous = dict.fromkeys(item for item in (saved or []) if isinstance(item, str) and item)
    slots = iter(visible)
    result = [next(slots) if name in visible else name for name in previous]
    return result + list(slots)


def apply_order(canonical, saved):
    """The tabs to show, in the order the person last left them. `canonical` is the ordered set that should be
    present now (tab_names); `saved` is the order remembered from a drag, which may name tabs that are no longer
    present and may be missing tabs that have appeared since. A remembered tab keeps its place; a tab not in the
    saved order (one just enabled, a rail switched on, or a fresh install) slots in beside the canonical
    neighbour it follows; a tab that has gone simply drops out. With nothing saved the canonical order stands,
    so this is a no-op until the person drags something."""
    present = list(canonical)
    # Keep each present tab once, in the saved order. A settings file written by hand or corrupted could name the
    # same tab twice; without this a repeated name would appear twice and break the one-row-per-tab invariant.
    result = []
    for name in (saved or []):
        if name in present and name not in result:
            result.append(name)
    for i, name in enumerate(present):
        if name in result:
            continue
        anchor = next((present[j] for j in range(i - 1, -1, -1) if present[j] in result), None)
        result.insert(0 if anchor is None else result.index(anchor) + 1, name)
    return result


SERVICE_TTL = 8.0                        # a unit's active state and the USB list are read on the UI thread in
_unit_cache = {}                         # antenna_lines each refresh; cache them briefly so a tick does not block
_usb_cache = {"t": 0.0, "out": None}     # on systemctl/lsusb while a GPS/LoRa/SDR rail is on


def _unit_active(unit, ttl=SERVICE_TTL, now=None):
    import time
    now = time.monotonic() if now is None else now
    hit = _unit_cache.get(unit)
    if hit is not None and 0 <= now - hit[0] < ttl:
        return hit[1]
    try:
        r = subprocess.run(["systemctl", "is-active", unit], text=True, capture_output=True, timeout=5)
        active = r.stdout.strip() == "active"
    except Exception:
        active = False
    _unit_cache[unit] = (now, active)
    return active


def _usb_has(vid_pid, ttl=SERVICE_TTL, now=None):
    import time
    now = time.monotonic() if now is None else now
    c = _usb_cache
    if c["out"] is None or not (0 <= now - c["t"] < ttl):
        try:
            c["out"] = subprocess.run(["lsusb"], text=True, capture_output=True, timeout=5).stdout
        except Exception:
            c["out"] = ""
        c["t"] = now
    return vid_pid in c["out"]


def antenna_lines(name, snapshot):
    """Short, passive status for a GPS, LoRa or SDR tab. Reads only."""
    rails = (snapshot or {}).get("rails") or {}
    rail = dict(ANTENNA_RAILS).get(name)
    lines = [f"Power rail {rail}: {rails.get(rail, 'unknown')}"]
    if name == "GPS":
        lines.append("gpsd: " + ("running" if _unit_active("gpsd") else "not running"))
    elif name == "LoRa":
        lines.append("meshtasticd: " + ("running" if _unit_active("meshtasticd") else "stopped"))
        lines.append("SPI radio node: " + ("present" if os.path.exists("/dev/spidev1.0") else "missing"))
    elif name == "SDR":
        lines.append("RTL-SDR dongle: " + ("detected" if _usb_has("0bda:2838") else "not detected"))
    return lines


def resolve_theme(saved, system_dark):
    """'dark' or 'light'. A saved choice wins, otherwise follow the system."""
    if saved in ("dark", "light"):
        return saved
    return "dark" if system_dark else "light"


def settings_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "ops_gui", "settings.json")


# The settings we know how to check. A key that is present but holds the wrong
# kind of value is dropped on load, so the caller's own default stands in rather
# than a bad value reaching int() or .get(). Unknown keys are left untouched, so
# feature toggles and anything a newer build writes survive a round trip.
SETTINGS_SCHEMA = {
    "tether_keeper": {"kind": "bool"},
    "iphone_charge_control": {"kind": "bool"},
    "iphone_charge_below": {"kind": "int", "min": 5, "max": 95},
    "refresh_s": {"kind": "int", "min": 1, "max": 3600},
    "saver_lock_minutes": {"kind": "int", "min": 0, "max": 60},
    "saver_minutes": {"kind": "int", "min": 1, "max": 1440},
    "capture_keep_days": {"kind": "int", "min": 0, "max": 3650},
    "trackball_longpress_ms": {"kind": "int", "min": 50, "max": 10000},
    "reduce_motion": {"kind": "bool"},
    "reading_preset": {"kind": "bool"},
    "notice_seconds": {"kind": "int", "min": 3, "max": 30},
    "high_contrast": {"kind": "bool"},
    "crash_reports": {"kind": "bool"},
    "alert_watch": {"kind": "bool"},
    "home_tab": {"kind": "bool"},
    "home_sitrep": {"kind": "bool"},
    "shortcuts_tab": {"kind": "bool"},
    "shortcut_slots": {"kind": "list"},
    "power_tab": {"kind": "bool"},
    "apps_tab": {"kind": "bool"},
    "games_tab": {"kind": "bool"},
    "saver_on": {"kind": "bool"},
    "light_sleep": {"kind": "bool"},
    "online_album_art": {"kind": "bool"},
    "trackball_left_click": {"kind": "bool"},
    "trackball_longpress": {"kind": "bool"},
    "narration": {"kind": "bool"},
    "squelch_on": {"kind": "bool"},
    "squelch_voice": {"kind": "bool"},
    "squelch_voice_id": {"kind": "str"},
    "squelch_voice_services": {"kind": "dict"},
    "squelch_agent": {"kind": "str"},
    "squelch_radio": {"kind": "str"},
    "squelch_told": {"kind": "list"},
    "squelch_full": {"kind": "bool"},
    "squelch_head": {"kind": "bool"},
    "squelch_dance": {"kind": "bool"},
    "device_tests_offered": {"kind": "list"},
    "squelch_guidance": {"kind": "str"},
    "audio_output": {"kind": "str"},
    "audio_input": {"kind": "str"},
    "audio_output_seen": {"kind": "str"},                   # what the system used when the app last looked
    "audio_input_seen": {"kind": "str"},
    "mic_mode": {"kind": "str"},
    "mic_key": {"kind": "str"},
    "squelch_volume": {"kind": "int", "min": 0, "max": 100},
    "mini_player_place": {"kind": "dict"},
    "squelch_pitch": {"kind": "int", "min": 0, "max": 100},
    "squelch_speed": {"kind": "int", "min": 0, "max": 100},
    "squelch_tone": {"kind": "int", "min": 0, "max": 100},
    "squelch_expression": {"kind": "int", "min": 0, "max": 100},
    "accent": {"kind": "str"},
    "font": {"kind": "str"},
    "background": {"kind": "str"},
    "theme": {"kind": "str"},
    "saver_kind": {"kind": "str"},
    "tab_order": {"kind": "list"},
    "mesh_quick_replies": {"kind": "list"},
    "mesh_quick_replies_on": {"kind": "bool"},
    "notifications": {"kind": "dict"},
    "dashboard": {"kind": "dict"},
    "data_sources": {"kind": "dict"},
    "data_exact_positions": {"kind": "bool"},
    "kit_works_seen": {"kind": "bool"},
    "whats_new_seen": {"kind": "str"},
}

_TRUE_WORDS = {"1", "true", "yes", "on"}
_FALSE_WORDS = {"0", "false", "no", "off"}
_MISSING = object()


def _coerce_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _MISSING if isinstance(value, float) and not math.isfinite(value) else bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _TRUE_WORDS:
            return True
        if token in _FALSE_WORDS:
            return False
    return _MISSING


def _coerce_int(value, spec):
    if isinstance(value, bool):
        return _MISSING
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            number = int(float(value))
        except (TypeError, ValueError, OverflowError):
            return _MISSING
    low, high = spec.get("min"), spec.get("max")
    if low is not None:
        number = max(low, number)
    if high is not None:
        number = min(high, number)
    return number


def _coerce_value(value, spec):
    kind = spec["kind"]
    if kind == "bool":
        return _coerce_bool(value)
    if kind == "int":
        return _coerce_int(value, spec)
    if kind == "str":
        return value if isinstance(value, str) else _MISSING
    if kind == "list":
        return value if isinstance(value, list) else _MISSING
    if kind == "dict":
        return value if isinstance(value, dict) else _MISSING
    return value


RENAMED_TABS = {"Local chat": "Local AI"}                    # old tab name: the name it has now
TAB_LISTS = ("tab_order", "shortcut_slots")
# Tabs that are now part of another one: old tab name: the tab it is in. The old name still opens that part.
MERGED_TABS = {"Offline maps": "Map", "Tool index": "Tools"}


def merged_order(names):
    """A saved list of tabs with each merged tab under the name of the tab it is in, kept once, where it first was."""
    result = []
    for name in names:
        name = MERGED_TABS.get(name, name) if isinstance(name, str) else name
        if not (name in MERGED_TABS.values() and name in result):
            result.append(name)
    return result


def coerce_settings(data, schema=SETTINGS_SCHEMA):
    """Return a clean copy of a settings dict: each known field validated and
    bounded, a bad individual value dropped so the caller's default applies, and
    every unknown key kept as it was. A renamed tab keeps its place and its shortcut. A merged
    tab gives its place to the tab it is in, but keeps its shortcut, which still opens that part.
    Not a dict in, empty dict out."""
    if not isinstance(data, dict):
        return {}
    clean = {}
    for key, value in data.items():
        spec = schema.get(key)
        if spec is None:
            clean[key] = value
            continue
        coerced = _coerce_value(value, spec)
        if coerced is not _MISSING:
            clean[key] = coerced
        if key in TAB_LISTS and key in clean:
            clean[key] = [RENAMED_TABS.get(name, name) if isinstance(name, str) else name for name in clean[key]]
        if key == "tab_order" and key in clean:
            clean[key] = merged_order(clean[key])
    return clean


def _last_good_path(path):
    return path + ".last-good"


def _corrupt_path(path):
    return path + ".corrupt"


def _parse_settings(raw):
    """Reject repeated keys and non-finite numbers before trusting a settings snapshot."""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("repeated setting key")
        return result

    def finite(token):
        number = float(token)
        if not math.isfinite(number):
            raise ValueError("non-finite setting")
        return number

    values = json.loads(raw, object_pairs_hook=unique, parse_constant=finite, parse_float=finite)
    if not isinstance(values, dict):
        raise ValueError("expected a settings object")
    return values


@contextmanager
def _settings_lock(path, mode, *, wait):
    # Atomic replacement changes the file inode. Lock the stable parent, as console
    # preferences do. Never wait on reads and bound contention even on re-entry.
    folder = os.path.dirname(path) or "."
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for attempt in range(21):
            try:
                fcntl.flock(fd, mode | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not wait or attempt == 20:
                    raise
                time.sleep(0.005)
        yield
    finally:
        os.close(fd)


def _keep_last_good(path, raw, *, wait=False):
    """Publish only a complete snapshot still current when we obtain exclusive access."""
    try:
        values = _parse_settings(raw)
        if len(coerce_settings(values)) != len(values):
            return False
        if file_matches_text(_last_good_path(path), raw):
            return True  # unchanged reads need no lock or extra primary read
        with _settings_lock(path, fcntl.LOCK_EX, wait=wait):
            if not file_matches_text(path, raw):
                return False
            if not file_matches_text(_last_good_path(path), raw):
                atomic_write_text(_last_good_path(path), raw)
        return True
    except (OSError, TypeError, ValueError, RecursionError):
        return False


def _recover_settings(path):
    try:
        with open(_last_good_path(path), encoding="utf-8", opener=regular_file_opener) as stream:
            return coerce_settings(_parse_settings(stream.read()))
    except (OSError, ValueError, RecursionError):
        return {}


def _recover_display_fields(path, values, clean):
    """Only replace rejected fields that are still present. Missing keys can be deliberate resets."""
    damaged = (values.keys() - clean.keys()) & {"font", "theme", "accent", "background"}
    if not damaged:
        return
    from .colour import valid_hex

    previous = _recover_settings(path)
    for key in damaged:
        value = previous.get(key)
        if not isinstance(value, str):
            continue
        if key == "theme" and value not in ("light", "dark"):
            continue
        if key == "background" and value not in ("gradient", "plain", "black"):
            continue
        if key == "accent" and not valid_hex(value):
            continue
        if key == "font" and value and (not value.isprintable() or not value.strip()):
            continue
        clean[key] = value


def load_settings(path=None):
    path = os.fspath(path or settings_path())
    try:
        with open(path, "rb", opener=regular_file_opener) as stream:
            raw_bytes = stream.read()
    except OSError:
        return _recover_settings(path)
    try:
        raw = raw_bytes.decode("utf-8")
        values = _parse_settings(raw)
    except (ValueError, RecursionError):
        # Keep damaged bytes aside without risking the validated recovery copy.
        try:
            atomic_write_bytes(_corrupt_path(path), raw_bytes)
        except OSError:
            pass
        return _recover_settings(path)
    clean = coerce_settings(values)
    if len(clean) == len(values):
        _keep_last_good(path, raw)
    else:
        _recover_display_fields(path, values, clean)
    return clean


def _preserve_before_save(path):
    """A read may have fallen back to defaults or a recovery copy. Keep damaged
    bytes before publishing a replacement, even if the earlier backup failed."""
    try:
        with open(path, "rb", opener=regular_file_opener) as stream:
            original = stream.read()
    except FileNotFoundError:
        return
    try:
        previous = _parse_settings(original.decode("utf-8"))
        if len(coerce_settings(previous)) == len(previous):
            return
    except (ValueError, RecursionError):
        pass
    atomic_write_bytes(_corrupt_path(path), original, mode=0o600)


def save_settings(values, path=None):
    """True once the primary settings file is durable; the last-good backup remains best effort.

    False after a post-rename directory-sync failure means the new file may be visible but durability is
    unconfirmed. The previous backup is preserved, and a concurrent writer is never rolled back.
    """
    if not isinstance(values, dict):
        return False
    path = os.fspath(path or settings_path())
    try:
        raw = json.dumps(values, allow_nan=False)
        # Distinct Python keys such as 1 and "1" can encode as the same JSON key.
        _parse_settings(raw)
        ensure_directory(os.path.dirname(path) or ".")
        # Independent primary saves may overlap, but never a backup publication.
        with _settings_lock(path, fcntl.LOCK_SH, wait=True):
            _preserve_before_save(path)
            atomic_write_text(path, raw)
    except (OSError, TypeError, ValueError, RecursionError):
        return False
    _keep_last_good(path, raw, wait=True)
    return True

def claude_key_path():
    """Path to the dedicated 0600 file holding the owner's Anthropic API key.
    Kept out of the shared settings JSON on purpose."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "ops_gui", "claude_key")


def save_claude_key(key, path=None):
    """Durably save the separate key with mode 0600, or durably remove it when empty.

    False can mean a replacement or deletion is visible but its directory sync failed. Never roll it back,
    and never log or copy the key into settings or recovery files.
    """
    path = os.fspath(path or claude_key_path())
    key = (key or "").strip()
    try:
        if not key:
            try:
                os.unlink(path)
            except FileNotFoundError:
                return True
            sync_directory(os.path.dirname(path) or ".")
            return True
        atomic_write_text(path, key, mode=0o600)
        return True
    except (OSError, UnicodeError):
        return False

def load_claude_key(path=None):
    """Read the owner's Anthropic API key from its 0600 file, or "" if none."""
    try:
        with open(path or claude_key_path()) as f:
            return f.read().strip()
    except OSError:
        return ""


# ---- pixel icons

TAB_ICONS = {"Wi-Fi": "globe", "GPS": "compass", "LoRa": "email",
             "SDR": "search", "Flipper": "code", "Settings": "cog", "Credits": "people", "Help": "notes", "Wiki": "domain", "Apps": "rocket", "Marauder": "shield", "Home": "heartbeat", "Network": "server", "Power": "power",
             "Bluetooth": "bluetooth", "Shortcuts": "rocket", "Tools": "blocks", "Everything": "growth", "Ghost hunt": "media",
             "IGA": "iga", "Media": "media", "Terminal": "code", "Radio": "media", "Decoders": "search", "Transmit": "shield",
             "Satellites": "compass", "Favourites": "notes", "Files": "notes", "Offline maps": "globe",
             "Web access": "server", "Tool index": "search", "Occupancy": "growth",
             "Comms plan": "email", "Library": "notes", "Windows": "blocks", "Together": "globe"}

SUN = [
    "................",
    ".......##.......",
    "..#....##....#..",
    "...#........#...",
    "......####......",
    "....########....",
    "....########....",
    ".##.########.##.",
    ".##.########.##.",
    "....########....",
    "....########....",
    "......####......",
    "...#........#...",
    "..#....##....#..",
    ".......##.......",
    "................",
]

MOON = [
    "................",
    ".....#####......",
    "....####........",
    "...####.........",
    "..####..........",
    "..####..........",
    ".####...........",
    ".####...........",
    ".####...........",
    ".####...........",
    "..####..........",
    "..####.....##...",
    "...####..####...",
    "....########....",
    ".....######.....",
    "................",
]


TERMINAL = [
    "................",
    ".##############.",
    ".#............#.",
    ".#............#.",
    ".#.##.........#.",
    ".#..##........#.",
    ".#...##.......#.",
    ".#....##......#.",
    ".#...##.......#.",
    ".#..##........#.",
    ".#.##.....###.#.",
    ".#............#.",
    ".#............#.",
    ".##############.",
    "................",
    "................",
]

FULLSCREEN = [
    "................",
    "................",
    ".####......####.",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    "................",
    "................",
    "................",
    "................",
    ".#............#.",
    ".#............#.",
    ".#............#.",
    ".####......####.",
    "................",
    "................",
]


def tab_icon_path(tab, size=32):
    """Path of the pixel icon for a tab, or None when the file is missing."""
    name = TAB_ICONS.get(tab)
    if not name:
        return None
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons", str(size), f"{name}-bare.png")
    return path if os.path.exists(path) else None


# ---- rail control and measured power

RAILS = ("GPS", "LORA", "SDR", "USB")
RAIL_LABEL = {"GPS": "GPS", "LORA": "LoRa", "SDR": "SDR", "USB": "USB"}
RAIL_KEYS = {"GPS": "g", "LORA": "m", "SDR": "d", "USB": "u"}


# ---- the action catalogue: one description per primary action
#
# The shortcut bindings (app.py), the Help cards (helpview.py) and the on-screen
# hints (footer_for) all read this list, so a label or a key lives in one place
# and cannot drift between the three. Each action names its handler (a Window
# method) rather than holding one, so the catalogue stays pure and can be tested
# without a screen. The gated actions are marked here; their real checks stay in
# the handlers that run them.

ActionContext = namedtuple("ActionContext", "names flip_shown rails console")


def action_context(names=None, flip_shown=False, rails=None, console=False):
    """The small, pure view of the app that an availability predicate reads."""
    return ActionContext(tuple(names or ()), bool(flip_shown), dict(rails or {}), bool(console))


class Action:
    """One primary action, described once.

    `handler` is the name of a Window method; `arg` is a fixed argument for it (a
    rail name) or None; `seq_as_arg` passes the matched key sequence instead (the
    way full screen tells f from F11). `available` is a pure predicate over an
    ActionContext. `gated` names the kept-check kind (transmitting, destructive or
    operator) or is empty for the plain ones.
    """

    __slots__ = ("id", "label", "keys", "seqs", "handler", "arg", "group",
                 "guarded", "gated", "available", "seq_as_arg", "palette")

    def __init__(self, id, label, keys, seqs, handler, arg=None, group="key",
                 guarded=True, gated="", available=None, seq_as_arg=False, palette=True):
        self.id = id
        self.label = label
        self.keys = tuple(keys)
        self.seqs = tuple(seqs)
        self.handler = handler
        self.arg = arg
        self.group = group
        self.guarded = guarded
        self.gated = gated
        self.available = available or (lambda ctx: True)
        self.seq_as_arg = seq_as_arg
        self.palette = palette

    def display_label(self, ctx):
        if self.group == "tab":
            return f"Open {ctx.names[self.arg]}"
        return self.label

    def matches(self, ctx, query):
        return action_matches(query, self.display_label(ctx), *self.seqs, "".join(self.keys), self.gated)

    def is_available(self, ctx):
        return bool(self.available(ctx))


def _tab_action(index):
    # Only the first nine positions have keyboard shortcuts.
    keys = (str(index + 1),) if index < 9 else ()
    return Action(f"tab-{index + 1}", "open tab", keys, keys, "goto", arg=index,
                  group="tab", available=lambda ctx: index < len(ctx.names))


def _build_actions():
    actions = [
        Action("next-tab", "next tab", ("Tab",), ("Tab",), "step", arg=1,
               group="general", guarded=False),
        Action("prev-tab", "previous tab", ("Shift", "+", "Tab"),
               ("Shift+Tab", "Backtab"), "step", arg=-1, group="general", guarded=False),
        Action("refresh", "refresh", ("R",), ("r",), "refresh"),
        Action("scan", "scan Wi-Fi", ("S",), ("s",), "start_scan",
               available=lambda ctx: "Wi-Fi" in ctx.names),
        Action("live", "Flipper live display (read only)", ("I",), ("i",),
               "toggle_live", available=lambda ctx: ctx.flip_shown),
        Action("theme", "switch light or dark mode", ("T", "/", "F4"), ("t", "F4"), "toggle_theme"),
        Action("drawer", "open the activity drawer", ("X", "/", "F3"), ("x", "F3"),
               "toggle_drawer"),
        Action("everything", "Everything: open it and start a session", ("E", "/", "F6"), ("e", "F6"),
               "home_key", arg=5, available=lambda ctx: "Everything" in ctx.names),
        Action("fullscreen", "full screen on or off", ("F", "/", "F11", "/", "F5"), ("f", "F11", "F5"),
               "fullscreen_key", guarded=False, seq_as_arg=True),
        Action("back", "leave full screen, close the drawer", ("Esc",), ("Escape",),
               "back", guarded=False),
        Action("quit", "quit", ("Q",), ("q",), "close"),
        Action("scan-open", "open Wi-Fi and scan", ("F1",), ("F1",), "home_key", arg=0,
               guarded=False, available=lambda ctx: "Wi-Fi" in ctx.names),
        Action("home", "open Home", ("F2",), ("F2",), "home_key", arg=1,
               guarded=False, available=lambda ctx: "Home" in ctx.names),
        Action("console", "switch to console", (), (), "open_terminal",
               available=lambda ctx: ctx.console),
        Action("dictate", "talk, and it types (Settings > Audio)", ("F7",), ("F7",), "dictate", guarded=False),
        Action("tab-guide", "show current tab guidance", (), (), "show_tab_guidance"),
        Action("palette", "open the command palette", ("Ctrl", "+", "K"), ("Ctrl+K",),
               "open_palette", palette=False),
    ]
    actions.extend(_tab_action(index) for index in range(9))
    for name in RAILS:
        key = RAIL_KEYS[name].upper()
        actions.append(Action(f"rail-{name.lower()}", f"{RAIL_LABEL[name]} rail",
                              (key,), (RAIL_KEYS[name],), "toggle_rail", arg=name,
                              group="rail", gated="operator",
                              available=lambda ctx, n=name: n in ctx.rails))
    for name in RAILS:
        key = RAIL_KEYS[name].upper()
        actions.append(Action(f"measure-{name.lower()}", f"measure {RAIL_LABEL[name]} power draw",
                              ("Shift", "+", key), (f"Shift+{key}",), "measure_rail", arg=name,
                              group="rail", gated="operator",
                              available=lambda ctx, n=name: n in ctx.rails))
    return actions


ACTIONS = _build_actions()
ACTION_BY_ID = {a.id: a for a in ACTIONS}


def action(id):
    """The catalogue entry with this id."""
    return ACTION_BY_ID[id]


def action_help_rows(group):
    """The Help card rows for a group as (keys list, text)."""
    return [(list(a.keys), a.label) for a in ACTIONS if a.group == group]


def action_matches(query, *parts):
    haystack = " ".join(parts).casefold()
    return all(term in haystack for term in query.casefold().split())


def palette_items(ctx, query=""):
    """The available actions for the command palette, filtered by `query` against
    the label and the keys, in catalogue order. Pure, so the matching is tested
    without a screen."""
    rows = []
    for action in ACTIONS:
        if action.palette and action.is_available(ctx) and action.matches(ctx, query):
            rows.append(action)
        if action.id == "tab-9":
            for index in range(9, len(ctx.names)):
                tab = _tab_action(index)
                if tab.matches(ctx, query):
                    rows.append(tab)
    return rows


def palette_target(ctx, action_id, tab_name):
    """Resolve a tab by its displayed name in case the live layout changed while filtering."""
    if tab_name is not None:
        return _tab_action(ctx.names.index(tab_name)) if tab_name in ctx.names else None
    return ACTION_BY_ID.get(action_id)


def run_privileged(args, timeout):
    """aiov2_ctl through sudo -n, the same way the CLI itself escalates. (ok, stdout)."""
    try:
        r = subprocess.run(["sudo", "-n", "aiov2_ctl", *args], text=True,
                           capture_output=True, timeout=timeout)
    except Exception as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout or r.stderr or "").strip()


def set_rail(name, on, runner=run_privileged):
    """Turn one power rail on or off. Returns (ok, message)."""
    if name not in RAILS:
        return False, f"Unknown rail {name}."
    ok, out = runner([name, "on" if on else "off"], 40)
    word = "on" if on else "off"
    lines = (out or "").splitlines()
    if ok and on and any(line.startswith(f"WARNING: {name}: ") for line in lines):
        # The CLI looked for the device behind the rail and it never turned up. Say so; do not report a clean on.
        return True, (f"{RAIL_LABEL[name]} rail is on, but its device has not appeared. "
                      "Check the board is seated, then run: aiov2_ctl --rail-check")
    # What is left once the CLI's own device lines are set aside is a note from the USB-on guard.
    notes = "\n".join(line for line in lines if not line.startswith((f"{name}: ", "WARNING: "))).strip()
    if ok and name == "USB" and on and notes:
        # The guard saw the brown-out symptom and switched the rail back off. Surface that to the window
        # instead of the bland default.
        return True, notes
    return ok, (f"{RAIL_LABEL[name]} rail turned {word}." if ok else
                f"Could not turn {RAIL_LABEL[name]} {word}: {out or 'no answer from aiov2_ctl'}")


def parse_measure(text):
    """{'off': W, 'on': W, 'delta': W, 'source': 'AC'|'battery'} from aiov2_ctl --measure."""
    import re
    def num(label):
        m = re.search(rf"^{label}\s*:\s*([0-9.]+) W", text or "", re.M)
        return float(m.group(1)) if m else None
    off, on = num("OFF"), num("ON ?")
    if off is None or on is None:
        return None
    sources = [line.removeprefix("Power source:").strip() for line in text.splitlines()
               if line.startswith("Power source:")]
    if len(sources) != 1 or sources[0] not in ("AC online", "Battery"):
        return None
    src = "AC" if sources[0] == "AC online" else "battery"
    return {"off": off, "on": on, "delta": round(on - off, 2), "source": src}


def measure_rail(name, runner=run_privileged):
    """Measure one rail's draw by toggling it briefly. aiov2_ctl puts the rail back."""
    if name not in RAILS:
        return None
    ok, out = runner(["--measure", name, "--seconds", "3", "--settle", "1"], 90)
    return parse_measure(out) if ok else None


def rail_cache_path():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "ops_gui", "rail-power.json")


def load_rail_power(path=None):
    return load_settings(path or rail_cache_path())


def save_rail_power(name, result, when, path=None):
    path = path or rail_cache_path()
    cache = load_rail_power(path)
    cache[name] = dict(result, when=when)
    return save_settings(cache, path)


def rail_power_text(name, cache):
    """Words for the power column. The board has one gauge, so these are measured, not live."""
    m = (cache or {}).get(name)
    if not m or "delta" not in m:
        return "not measured"
    if m.get("source") == "AC":
        return "not reliable on AC: unplug the charger, then measure again"
    return f"about {m['delta']:+.2f} W (measured {m.get('when', '?')}, on {m.get('source', '?')})"


def rails_estimate(snapshot, cache):
    """Sum of the measured draw of the rails that are on, or None if none were measured."""
    rails = (snapshot or {}).get("rails") or {}
    parts = [cache[n]["delta"] for n in RAILS if rails.get(n) == "on" and n in (cache or {})
             and "delta" in cache[n] and cache[n].get("source") != "AC"]
    return round(sum(parts), 2) if parts else None


def rail_warning(name, turning_on, snapshot, radios=None, flipper_shown=False):
    """What turning a rail off will take away. Empty when there is nothing to warn about.
    One exception: turning the USB rail ON on a unit marked affected by the brown-out
    issue returns a warning, so the app can caution before enabling and let the user override."""
    if turning_on:
        if name == "USB" and usb_guard.is_affected():
            return usb_guard.warning_text()
        return ""
    if name == "USB":
        bits = []
        if any(r.get("kind") == "internal-usb" for r in (radios or {}).get("radios", [])):
            bits.append("the internal Wi-Fi (wlan1)")
        if flipper_shown:
            bits.append("the Flipper link")
        return "Turning USB off drops " + (" and ".join(bits) if bits else "everything on the AIO USB hub") + "."
    if name == "SDR":
        return "Turning SDR off stops anything using the RTL-SDR dongle."
    if name == "LORA":
        return "Turning LoRa off stops meshtasticd."
    return ""


def measure_warning(name):
    extra = " It also stops and restarts meshtasticd." if name == "LORA" else ""
    if name == "USB":
        extra = " Devices on the USB hub drop for a few seconds."
    return (f"Measuring {RAIL_LABEL.get(name, name)} switches the rail the other way for about 10 seconds "
            f"and puts it back.{extra} On AC power the battery gauge cannot see the load, so the "
            "figure is only trustworthy on battery.")


RAIL_INFO = {
    "GPS": ("GPS", "compass", "GNSS receiver (GP-02)"),
    "LORA": ("LoRa", "email", "SX1262 mesh radio"),
    "SDR": ("SDR", "search", "RTL-SDR dongle, 24 MHz and up"),
    "USB": ("USB hub", "server", "AIO hub: internal Wi-Fi"),
}


def on_battery(snapshot):
    """True only when the gauge says we are running on the battery (so a measurement means something)."""
    power = (snapshot or {}).get("power") or {}
    return isinstance(power, dict) and power.get("source") in ("BAT", "battery")


def rail_icon_path(name, size=32):
    icon = RAIL_INFO.get(name, (None, None, None))[1]
    if not icon:
        return None
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons", str(size), f"{icon}-bare.png")
    return path if os.path.exists(path) else None


# ---- responsive layout

def rail_columns(width):
    """Rail rows: one column on a narrow window, two once there is room."""
    return 1 if width < 820 else 2


def lower_columns(width):
    """Companions, radios and system cards: stack, pair up, or sit in a row as width allows."""
    if width < 760:
        return 1
    if width < 1150:
        return 2
    return 3 if width < 1240 else 4


def stat_tiles(snapshot):
    """[(caption, value)] for the battery row, empty when there is no reading."""
    power = (snapshot or {}).get("power")
    if not power:
        return []
    return [("Voltage", f"{power['voltage']:.2f} V"), ("Current", f"{power['current']:+.2f} A"),
            ("Power", f"{power['power']:+.2f} W")]


def marauder_present(radios_result):
    """True when `aiov2_ctl --wifi radios` lists the Flipper's Marauder board."""
    return any(isinstance(r, dict) and r.get("kind") == "flipper-marauder"
               for r in (radios_result or {}).get("radios") or [])

