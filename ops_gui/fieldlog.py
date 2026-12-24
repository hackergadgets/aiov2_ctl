"""
The field log: a detailed record of a session, for reading afterwards.

The plain debug log says what the app did. This says what the hardware reported while it did it, so that an hour
outdoors can be gone through later: every few seconds the GPS reading (fix, position, both altitudes, error
estimates, satellites and their signal), every half minute the rails, battery, temperature and what each
listening page has gathered, plus anything the kernel said about the radios, and every line of the activity log.

It follows the same switch as the debug log (Settings > Debug) and the same rules: off until switched on, kept
only on this uConsole in a private file, never put into a problem report (it holds positions), and removed by the
same Clear button. The app sends it nowhere by itself. An assistant can read from it through ops_agent.data_sources
only once the person turns that on or says yes on the screen. One file a day, one JSON object a line, written straight
away so a flat battery loses nothing. A day's file stops growing at FILE_CAP.

The helpers at the top are pure so they can be tested without a receiver or a window.
"""
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time

# Stable key for the "Field log not being written" notice, so it can be withdrawn once logging works again.
FIELDLOG_WARN_KEY = "fieldlog:write"


def warn_action(why, failure, on, warned):
    """Decide what the timer should do with the "Field log not being written" notice, given the reason this
    tick (empty unless logging has just started failing), whether logging is still in a failed state, whether
    it is switched on, and whether a notice is already showing. Returns (action, warned-now) where action is
    'add' to raise it once, 'withdraw' to clear it, or None to leave things as they are."""
    if why:
        return "add", True
    if warned and (not on or not failure):
        return "withdraw", False
    return None, warned


GPS_EVERY = 5.0              # seconds between GPS lines while the GPS rail is on
STATE_EVERY = 30.0           # seconds between state lines, and between looks at the kernel log
FILE_CAP = 20 * 1024 * 1024  # a day's file stops growing here (an hour is about half a megabyte)
# The whole capture area (sessions, bookmarks and field logs share one directory) stops growing at this, and
# saving stops cleanly while the disk's free space would fall below the reserve. Kept here so the field log and
# the Everything session writer bound the same directory by the same figures.
CAPTURE_DIR_CAP = 1024 * 1024 * 1024
FREE_RESERVE = 200 * 1024 * 1024
KERNEL_WORDS = re.compile(r"hci\d|bluetooth|usb \d|mt79|brcmf|wlan\d|tty(ACM|USB|AMA|S)\d|under-?voltage|"
                          r"throttl|thermal|gps|pps|rtl|dvb|sx12|spi|i2c|oom|segfault|error|fail", re.I)


# Where the installer records what this copy was installed from. Its "branch" is the update channel: main is
# stable, beta is beta, anything else is someone's own branch (treated as not beta, so the default stays off).
INSTALL_META_PATH = "/usr/local/share/aiov2_ctl/install.json"


def channel_of_branch(branch):
    """'stable', 'beta', or None for a branch that is not a channel. Mirrors aiov2_ctl.channel_of."""
    return {"main": "stable", "beta": "beta"}.get((branch or "").strip() if isinstance(branch, str) else "")


def on_beta_channel(meta_path=INSTALL_META_PATH):
    """True when this install follows the beta channel, read from the installer metadata the app already writes.
    Anything unreadable, or an own branch, counts as not beta so the debug/field log default stays off."""
    try:
        with open(meta_path) as f:
            meta = json.load(f)
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(meta, dict) and channel_of_branch(meta.get("branch")) == "beta"


def log_dir():
    from . import reports
    return reports.state_dir()


def path_for(now, directory=None):
    return os.path.join(directory or log_dir(), time.strftime("field-%Y%m%d.jsonl", time.localtime(now)))


def record(kind, fields, now):
    """One line's worth: when (local time and epoch), what kind, then the fields that have a value."""
    out = {"t": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "ts": round(now, 1), "k": kind}
    out.update({k: v for k, v in (fields or {}).items() if v is not None and v != ""})
    return out


def newest(lines, cls):
    """The newest gpsd report of one class (TPV, SKY) among raw JSON lines, or None."""
    found = None
    for line in lines or []:
        try:
            rec = json.loads(line)
        except (TypeError, ValueError, RecursionError):
            continue
        if isinstance(rec, dict) and rec.get("class") == cls:
            found = rec
    return found


def _reading(value, low=-math.inf, high=math.inf):
    """Keep finite gpsd numbers only, excluding flags and oversized JSON integers."""
    try:
        if type(value) in (int, float) and math.isfinite(value) and low <= value <= high:
            return value
    except OverflowError:
        pass
    return None


def _mode(value):
    return value if type(value) is int and 0 <= value <= 3 else None


def sky_summary(sky):
    """Satellites seen and used, the dilution figures, and the signal of the ones in use. {} with no SKY report."""
    if not isinstance(sky, dict) or not sky:
        return {}
    entries = sky.get("satellites")
    sats = [s for s in entries if isinstance(s, dict)] if isinstance(entries, list) else []
    used = [s for s in sats if s.get("used") is True]

    def count(key, fallback):
        value = sky.get(key)
        if type(value) is int and _reading(value, 0) is not None:
            return value
        return fallback if sats else None

    snr = [s["ss"] for s in used if _reading(s.get("ss"), 0) is not None]
    all_snr = [s["ss"] for s in sats if _reading(s.get("ss"), 0) is not None]
    out = {key: _reading(sky.get(key), 0) for key in ("hdop", "vdop", "pdop")}
    out.update(seen=count("nSat", len(sats)), used=count("uSat", len(used)))
    if snr:
        out["snr_used_max"], out["snr_used_mean"] = max(snr), _reading(round(sum(snr) / len(snr), 1))
    if all_snr:
        out["snr_max"] = max(all_snr)
    return out


def gps_fields(tpv, sky):
    """What one GPS line holds. Both altitudes are kept as the receiver gave them: above mean sea level and above
    the ellipsoid differ by tens of metres, and which one a reading was matters when checking it afterwards.
    With no answer from gpsd at all, says so."""
    if not tpv and not sky:
        return {"answer": False}
    t = tpv if isinstance(tpv, dict) else {}
    out = {"mode": _mode(t.get("mode", 0)), "lat": _reading(t.get("lat"), -90, 90),
           "lon": _reading(t.get("lon"), -180, 180),
           "alt_msl": _reading(t.get("altMSL", t.get("alt"))), "alt_hae": _reading(t.get("altHAE")),
           "speed": _reading(t.get("speed"), 0), "track": _reading(t.get("track"), 0, 360),
           "climb": _reading(t.get("climb")), "eph": _reading(t.get("eph"), 0),
           "epv": _reading(t.get("epv"), 0), "gps_time": t.get("time") if isinstance(t.get("time"), str) else None}
    if out["mode"] != 3:
        out["alt_msl"] = out["alt_hae"] = out["climb"] = None
    out.update(sky_summary(sky))
    return out


class FixWatch:
    """Turns a stream of fix modes into the moments worth a line of their own: the rail coming on, the first fix
    and how long it took, a fix lost and found again."""

    def __init__(self):
        self.on_since, self.had_fix, self.fixed = None, False, False

    def update(self, rail_on, mode, now):
        """[(kind, fields)] for this reading. `mode` is gpsd's (2 or 3 is a fix), or None with no answer."""
        out = []
        if not rail_on:
            if self.on_since is not None:
                out.append(("gps_rail_off", {}))
            self.on_since, self.had_fix, self.fixed = None, False, False
            return out
        if self.on_since is None:
            self.on_since = now
            out.append(("gps_rail_on", {}))
        if mode is not None and _mode(mode) is None:
            return out
        fix = (mode or 0) >= 2
        if fix and not self.fixed:
            took = {"seconds_since_rail_on": round(now - self.on_since, 1), "mode": mode}
            out.append(("gps_fix_back", took) if self.had_fix else ("gps_first_fix", took))
            self.had_fix = True
        elif not fix and self.fixed:
            out.append(("gps_fix_lost", {"mode": mode}))
        self.fixed = fix
        return out


def state_fields(snapshot, stats=None, names=None, tab=None, sdr_mhz=None, mesh_up=None, battery=None):
    """The half-minute picture: which rails are on, the battery, how hot and how loaded, which tabs exist.
    `battery` is (percent, state, watts) as the Home screen shows it."""
    snap = snapshot or {}
    pct, state, watts = battery or (None, None, None)
    s = stats or {}
    return {"rails": snap.get("rails") or {}, "battery": pct, "power": state, "watts": watts,
            "temp": s.get("temp"), "cpu": s.get("cpu"),
            "load": s.get("load"), "tabs": list(names or []), "tab": tab,
            "sdr_mhz": sdr_mhz, "mesh_up": mesh_up}


SDR_DROP_KEY = re.compile(r"sdr_[a-z_]{1,40}\Z")
SDR_DROP_QUIET = ("sdr_squelch_closed",)     # routine, and it can flap: counted in the state line, never an event


def sdr_drop_counts(engine):
    """The receiver's drop-out counters as {fixed key: count}: which kind of drop-out happened and how often.
    Keys and whole-number counts only, whatever the engine holds, so no frequency, path or address can ride
    along. {} when there is no receiver or it has had none."""
    counts = getattr(engine, "drop_counts", None)
    if not isinstance(counts, dict):
        return {}
    return {k: v for k, v in sorted(counts.items(), key=str)
            if isinstance(k, str) and SDR_DROP_KEY.match(k) and type(v) is int and 0 < v < 10 ** 9}


def sdr_drop_events(counts, seen):
    """The counters that have risen since `seen` (updated in place), as [(key, count)], for one event line
    each at the moment it happens. A new receiver starts counting again from nothing."""
    out = []
    for key in list(seen):
        if counts.get(key, 0) < seen[key]:
            del seen[key]
    for key, count in counts.items():
        if count > seen.get(key, 0):
            seen[key] = count
            if key not in SDR_DROP_QUIET:
                out.append((key, count))
    return out


def kernel_lines(text, limit=40, seen=None):
    """The kernel lines worth keeping from a stretch of its log: radios, USB, power and heat, errors.
    `seen` is a list of lines already written: the log is asked for "since the last look" to the second, so a
    line on the boundary came back twice. Lines in `seen` are left out, and the new ones are added to it."""
    lines = [line.strip() for line in (text or "").splitlines() if KERNEL_WORDS.search(line)]
    if seen is not None:
        lines = [line for line in lines if line not in seen]
        seen.extend(lines)
        del seen[:-400]
    return lines[-limit:]


def megabytes(n):
    return f"{n / (1024 * 1024):.0f} MB" if n >= 1024 * 1024 else f"{n} bytes"


def human_bytes(n):
    """A short size for the screen: bytes, KB, MB or GB, whichever reads cleanest."""
    n = max(0, int(n))
    for unit, step in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{n} bytes"


def within_budget(used, add, free, cap, reserve=0):
    """True when `add` more bytes may be written to the capture area: the area stays within its byte `cap`, and
    the disk keeps at least `reserve` free afterwards. `free` is None when the free space is unknown, in which
    case only the cap is checked. `cap` None means no byte cap. This is how saving stops cleanly, keeping the
    valid output already written, rather than filling the disk."""
    if cap is not None and used + add > cap:
        return False
    if free is not None and reserve and free - add < reserve:
        return False
    return True


def full_reason(cap):
    return f"today's file is full ({megabytes(cap)}), so nothing more is kept until tomorrow."


def low_storage_reason():
    return "the device is low on storage, so nothing more is kept until there is room."


def dir_bytes(directory):
    """How many bytes the saved captures in a directory take up (hidden temp files aside), for the byte budget."""
    total = 0
    try:
        for name in os.listdir(directory):
            if name.startswith("."):
                continue
            try:
                total += os.path.getsize(os.path.join(directory, name))
            except OSError:
                continue
    except OSError:
        pass
    return total


def free_bytes(directory):
    """Bytes free on the disk the captures live on, or None when it cannot be read."""
    try:
        return shutil.disk_usage(directory).free
    except OSError:
        return None


def write_reason(exc):
    """Why a line could not be written, in plain words."""
    text = getattr(exc, "strerror", None) or str(exc) or type(exc).__name__
    return f"the file could not be written ({text[:1].lower() + text[1:]})."


def status_text(log, on, clock_text=None):
    """The line Settings > Debug shows about the field log: whether lines are really reaching the file, and when
    the last one did. '' while logging is off."""
    if not on or log is None:
        return ""
    stamp = clock_text or (lambda t: time.strftime("%H:%M:%S", time.localtime(t)))
    last = f"The last line was written at {stamp(log.ok_at)}." if log.ok_at else "Nothing has been written this session."
    if log.failure:
        return f"Logging is switched on but is NOT being written: {log.failure} {last}"
    return f"Field log is being written. {last}" if log.ok_at else "Field log is on. Nothing has been written yet."


class FieldLog:
    """Appends lines to today's file while `enabled()` says so. Never raises: a log that cannot be written is
    not a reason for the app to stop. It does keep count, though: `ok_at` is when a line last reached the file
    and `failure` says why lines are not reaching it now ('' while they are), so the app can stop saying that
    logging is on when it is not."""

    def __init__(self, enabled, directory=None, clock=time.time, cap=FILE_CAP,
                 dir_cap=CAPTURE_DIR_CAP, reserve=FREE_RESERVE):
        self.enabled, self.directory, self.clock, self.cap = enabled, directory, clock, cap
        self.dir_cap, self.reserve = dir_cap, reserve
        self.lock, self.full_said = threading.Lock(), None
        self.ok_at, self.failure, self.failed_at, self.told = None, "", None, False

    def _failed(self, reason, now):
        if not self.failure:
            self.failed_at, self.told = now, False
        self.failure = reason

    def news(self):
        """The reason, once, the first time this is asked after lines stopped reaching the file; '' otherwise.
        (Writes happen in worker threads; the window asks this from its own timer and shows one notification.)"""
        if self.failure and not self.told:
            self.told = True
            return self.failure
        return ""

    def event(self, kind, **fields):
        if not self.enabled():
            return False
        now = self.clock()
        path = path_for(now, self.directory)
        try:
            from . import gps_track
            gps_track.ensure_directory(os.path.dirname(path) or ".")
            directory = os.path.dirname(path)
            with self.lock:
                size, clean = gps_track.tail_state(path)
                if self.full_said == path:
                    self._failed(full_reason(self.cap), now)
                    return False
                line = json.dumps(record(kind, fields, now), separators=(",", ":"), default=str, allow_nan=False) + "\n"
                # Charge the encoded bytes, including the separator after an incomplete line.
                # Keep space for a single closing notice within the daily limit.
                needed = len(line.encode("utf-8")) + int(not clean)
                notice = json.dumps(record("log_full", {"bytes": size}, now), separators=(",", ":")) + "\n"
                closing = len(notice.encode("utf-8")) + int(not clean)
                if not within_budget(dir_bytes(directory), needed, free_bytes(directory), self.dir_cap, self.reserve):
                    self._failed(low_storage_reason(), now)
                    return False
                full = size + needed + closing > self.cap
                if full:
                    self._failed(full_reason(self.cap), now)
                    if size + closing > self.cap or (closing > needed and not within_budget(
                            dir_bytes(directory), closing, free_bytes(directory), self.dir_cap, self.reserve)):
                        return False
                    line = notice

                def valid(tail):
                    try:
                        value = json.loads(tail)
                    except (ValueError, UnicodeError, RecursionError):
                        return False
                    return isinstance(value, dict) and isinstance(value.get("k"), str)
                gps_track.append_record(path, line, tail_valid=valid)
                if full:
                    self.full_said = path
                    return False
                self.ok_at, self.failure, self.failed_at = now, "", None
            return True
        except (OSError, TypeError, ValueError, RecursionError, OverflowError) as exc:
            reason = write_reason(exc) if isinstance(exc, OSError) else "The last event contained invalid data."
            self._failed(reason, now)
            return False


def files(directory=None):
    """Every field log on this device, oldest first."""
    d = directory or log_dir()
    try:
        return sorted(os.path.join(d, f) for f in os.listdir(d) if f.startswith("field-") and f.endswith(".jsonl"))
    except OSError:
        return []


def session_fields():
    """What was running, for the line written when logging starts."""
    from . import reports

    def run(args):
        try:
            return subprocess.run(args, capture_output=True, text=True, timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    return {**reports.build_info(), "session": reports.SESSION_ID, "kernel": run(["uname", "-r"]),
            "gpsd": run(["gpsd", "-V"])[:60]}


def start_session(log):
    """Link the private field record to the shareable build line without copying any field readings."""
    from . import reports
    if not log.enabled():
        return
    info = session_fields()
    log.event("session", **info)
    reports.write_log(f"App session: {info['session']} revision={info['app']} "
                      f"controller={info['controller_version']} sha256={info['controller_sha256']}", log.enabled())


def attach(win):
    """Start the field log for a window: mirror its activity log, and sample on a timer. Qt is imported here.
    Everything slow (gpsd, the kernel log) is asked in a thread; with logging off the timer does nothing."""
    from PyQt6.QtCore import QTimer
    from . import home_panel, pixel, statusbar

    log = FieldLog(lambda: bool(win.settings.get("debug_log")))
    watch = FixWatch()
    st = {"gps_at": -math.inf, "state_at": -math.inf, "kernel_from": time.time(), "busy": False, "cpu": None, "was_on": False,
          "log_warned": False, "sdr_seen": {}}
    win.activity.listeners.append(lambda e: log.event("activity", text=e[2], level=e[1]))

    def page_fields():
        out = {}
        bt = win.pages.get("Bluetooth") if hasattr(win, "pages") else None
        if bt is not None:
            out["bt"] = {"scanning": bool(getattr(bt, "feed", None)), "heard": getattr(bt, "heard", 0),
                         "radio_restarts": getattr(bt, "resumes", 0),
                         "logged": len(getattr(getattr(bt, "log", None), "nets", None) or ())}
        sv = getattr(getattr(win, "wifi_panel", None), "survey", None)
        if sv is not None:
            out["survey"] = {"running": bool(getattr(sv, "feed", None)),
                             "networks": sv.aps.rowCount() if hasattr(sv, "aps") else None,
                             "devices": sv.stas.rowCount() if hasattr(sv, "stas") else None,
                             "logged": len(getattr(getattr(sv, "log", None), "nets", None) or ())}
        scan = getattr(getattr(win, "wifi_panel", None), "scan_data", None) or {}
        if scan.get("networks"):
            out["wifi_scan_networks"] = len(scan["networks"])
        drops = sdr_drop_counts(getattr(win, "sdr", None))
        if drops:
            out["sdr_drops"] = drops
        return out

    def work(now, rail_on, do_gps, do_state, snap, names, tab, pages):
        try:
            if do_gps:
                from . import position
                lines = position.gpsd_lines(2.0) if rail_on else []
                tpv, sky = newest(lines, "TPV"), newest(lines, "SKY")
                for kind, fields in watch.update(rail_on, (tpv or {}).get("mode") if rail_on else None, now):
                    log.event(kind, **fields)
                if rail_on:
                    log.event("gps", **gps_fields(tpv, sky))
            if do_state:
                stats = statusbar.read_stats(st["cpu"], 0)
                st["cpu"] = stats.get("sample")
                mhz, mesh = home_panel.scan_processes()
                log.event("state", **dict(state_fields(snap, stats, names, tab, mhz, mesh,
                                                       pixel.battery_summary(snap)), **pages))
                # Journal timestamps use wall time. A clock correction must not
                # leave the next query starting in the future.
                wall = time.time()
                since = st["kernel_from"]
                if since > wall:
                    since = wall - STATE_EVERY
                st["kernel_from"] = wall
                try:
                    text = subprocess.run(["journalctl", "-k", "-q", "--no-pager", "-o", "short-iso",
                                           f"--since=@{int(since)}"], capture_output=True, text=True, timeout=8).stdout
                except (OSError, subprocess.SubprocessError):
                    text = ""
                kept = kernel_lines(text, seen=st.setdefault("kernel_seen", []))
                if kept:
                    log.event("kernel", lines=kept)
        finally:
            st["busy"] = False

    def tick():
        on = log.enabled()
        why = log.news() if on else ""
        action, st["log_warned"] = warn_action(why, log.failure, on, st["log_warned"])
        if action == "add":                                # once per failure, not once per lost line
            win.notifier.add("warnings", "Field log not being written", "Logging is on, but " + why, "warn")
        elif action == "withdraw":
            # Logging has resumed, or been switched off: clear the still-showing warning from the corner.
            w = getattr(win.notifier, "withdraw", None)
            if callable(w):
                w(FIELDLOG_WARN_KEY)
        if on and not st["was_on"]:                       # just switched on (or on at start): say what is running
            st["kernel_from"] = time.time()
            threading.Thread(target=start_session, args=(log,), daemon=True).start()
        st["was_on"] = on
        if on:                                            # a receiver drop-out, at the second it happened
            for key, count in sdr_drop_events(sdr_drop_counts(getattr(win, "sdr", None)), st["sdr_seen"]):
                log.event("sdr_drop", key=key, count=count)
        if not on or st["busy"]:
            return
        now = time.monotonic()
        rail_on = ((win.snap or {}).get("rails") or {}).get("GPS") == "on"
        do_gps = now - st["gps_at"] >= GPS_EVERY and (rail_on or watch.on_since is not None)
        do_state = now - st["state_at"] >= STATE_EVERY
        if not (do_gps or do_state):
            return
        if do_gps:
            st["gps_at"] = now
        if do_state:
            st["state_at"] = now
        st["busy"] = True
        names = list(getattr(win, "names", ()))
        idx = win.tabs.currentIndex() if hasattr(win, "tabs") else -1
        tab = names[idx] if 0 <= idx < len(names) else None
        threading.Thread(target=work, args=(now, rail_on, do_gps, do_state, win.snap, names, tab,
                                            page_fields() if do_state else {}), daemon=True).start()

    timer = QTimer(win)
    timer.timeout.connect(tick)
    timer.start(1000)
    log.timer = timer
    return log
