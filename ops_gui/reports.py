"""
Local logs, crash reports and manual problem reports for the native app.

Everything here is opt in and local. Nothing is ever sent by the app: a report is
built on screen, the person reads it, and then copies it or opens a pre-filled
GitHub issue in their own browser and submits it themselves.
"""
from datetime import datetime
import hashlib
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse

from . import data

ISSUE_REPO = "hackergadgets/aiov2_ctl"
LOG_KEEP_LINES = 400
REPEAT_SECONDS = 60
SESSION_ID = secrets.token_hex(6)  # local correlation only, regenerated for every app process


def state_dir():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "ops_gui")


def log_path():
    return os.path.join(state_dir(), "ops_gui.log")


def crash_dir():
    return os.path.join(state_dir(), "crashes")


def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def redact(text, home=None, user=None, host=None):
    """Strip what identifies a person or their network from text meant to be shared."""
    home = home or os.path.expanduser("~")
    user = user or os.environ.get("USER") or os.path.basename(home)
    if not host:
        try:
            host = os.uname().nodename
        except AttributeError:
            host = ""
    # JSON status and tracebacks may contain labelled credentials or coordinates.
    # Keep the key for diagnosis, including when the string uses escaped quotes.
    out = re.sub(r'("(?:password|passphrase|psk|access_code|token|api_key|ssid|lat|lon|latitude|longitude)"\s*:\s*)'
                 r'(?:"(?:\\.|[^"\\\n])*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)',
                 r'\1"<redacted>"', text or "", flags=re.I)
    if home and home != "/":
        out = out.replace(home, "~")
    if user and len(user) > 1:
        out = re.sub(rf"\b{re.escape(user)}\b", "<user>", out)
    if host and len(host) > 1:
        out = re.sub(rf"\b{re.escape(host)}\b", "<host>", out)
    out = re.sub(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b", "<mac>", out)
    out = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "<ip>", out)
    return out


def write_log(message, enabled):
    """Append one line to the local log, only when the person turned logging on."""
    if not enabled:
        return False
    try:
        _private_dir(state_dir())
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n"
        fd = os.open(log_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(line)
        trim_log()
        return True
    except OSError:
        return False


def trim_log(keep=LOG_KEEP_LINES):
    try:
        with open(log_path()) as f:
            lines = f.readlines()
        if len(lines) > keep * 2:
            with open(log_path(), "w") as f:
                f.writelines(lines[-keep:])
    except OSError:
        pass


def tail_log(count=200):
    try:
        with open(log_path()) as f:
            return "".join(f.readlines()[-count:])
    except OSError:
        return ""


def save_crash(exc_type, exc, tb):
    """Write a single report directly. The app hook handles opt-in and repeat suppression."""
    return _write_crash("".join(traceback.format_exception(exc_type, exc, tb)))


def _write_crash(text):
    try:
        d = _private_dir(crash_dir())
        # Keep legacy files intact. A suffix sorts after the original same-second report.
        stem = os.path.join(d, f"crash-{time.strftime('%Y%m%d-%H%M%S')}")
        for index in range(10000):
            name = stem + (f"_{index:04d}" if index else "") + ".txt"
            try:
                fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                break
            except FileExistsError:
                continue
        else:
            return None
        with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as f:
            f.write(f"App session: {SESSION_ID}\n")
            f.write(text)
        return name
    except OSError:
        return None


def install_crash_hook(is_enabled):
    """Wrap sys.excepthook. `is_enabled` is read at crash time, so turning it off takes effect at once."""
    # Rebuilding the main window should replace the opt-in callback without
    # stacking hooks or forgetting reports just written by this process.
    state = getattr(sys.excepthook, "__dict__", {}).get("_ops_crash_state")
    previous, recent, lock = state or (sys.excepthook, {}, threading.Lock())

    def hook(exc_type, exc, tb):
        try:
            if is_enabled():
                # The issue fingerprint ignores messages and line numbers. Only
                # coalesce identical tracebacks, retaining no exception objects.
                text = "".join(traceback.format_exception(exc_type, exc, tb))
                key = hashlib.sha256(text.encode("utf-8", "backslashreplace")).digest()
                with lock:
                    now = time.monotonic()
                    if key not in recent or now - recent[key] >= REPEAT_SECONDS:
                        if _write_crash(text):
                            recent.pop(key, None)
                            recent[key] = now
                            if len(recent) > 128:
                                recent.pop(next(iter(recent)))
        finally:
            previous(exc_type, exc, tb)

    hook._ops_crash_state = previous, recent, lock
    sys.excepthook = hook


def pending_crashes():
    try:
        return sorted(f for f in os.listdir(crash_dir()) if f.endswith(".txt"))
    except OSError:
        return []


_FRAME = re.compile(r'^\s*File "([^"]+)", line \d+, in (\S+)', re.M)


def crash_signature(text):
    """(fingerprint, summary) for a saved crash, or None when it holds no error line. The fingerprint is made
    from the kind of error and the functions it passed through, not from line numbers, messages or folders, so
    the same crash on another uConsole or a later version gets the same one and reports of it can be found
    together. The summary is 'KeyError in wifi_ui.refresh'."""
    kind = ""
    for line in reversed((text or "").strip().splitlines()):
        m = re.match(r"^([A-Za-z_][\w.]*)(:|$)", line)
        if m and not line.startswith(("Traceback", "File ")):
            kind = m.group(1)
            break
    if not kind:
        return None
    frames = [(os.path.splitext(os.path.basename(p.replace("\\", "/")))[0], fn) for p, fn in _FRAME.findall(text)]
    key = kind + "|" + "|".join(f"{mod}.{fn}" for mod, fn in frames)
    where = f" in {frames[-1][0]}.{frames[-1][1]}" if frames else ""
    return hashlib.sha256(key.encode()).hexdigest()[:8], f"{kind}{where}"


def crash_title(text):
    """The issue title for a crash: it starts with the fingerprint, which is what a search finds."""
    sig = crash_signature(text)
    return f"Crash {sig[0]}: {sig[1]}" if sig else "uConsole app crash"


def latest_crash():
    """(file name, text) of the newest saved crash, or None."""
    names = pending_crashes()
    if not names:
        return None
    try:
        with open(os.path.join(crash_dir(), names[-1])) as f:
            return names[-1], f.read()
    except OSError:
        return None


def crash_notice(latest, dismissed=""):
    """What the pop-up says when a crash was saved and has not been looked at: {id, title, body} or None."""
    if not latest or latest[0] == dismissed:
        return None
    sig = crash_signature(latest[1])
    what = f" ({sig[1]})" if sig else ""
    when = ""
    match = re.fullmatch(r"crash-([0-9]{8}-[0-9]{6})(?:_[0-9]+)?\.txt", latest[0])
    if match:
        try:
            stamp = datetime.strptime(match[1], "%Y%m%d-%H%M%S")
            when = f" on {stamp:%Y-%m-%d at %H:%M:%S}"
        except ValueError:
            pass
    return {"id": latest[0], "title": "Previous app error",
            "body": f"Report saved{when} on this uConsole{what}. Nothing has been sent."}


def find_url(text):
    """A search of the project's issues for this crash's fingerprint, open or closed. Only the fingerprint
    goes into the address."""
    sig = crash_signature(text)
    if not sig:
        return None
    q = urllib.parse.urlencode({"q": f'is:issue "Crash {sig[0]}"'})
    return f"https://github.com/{ISSUE_REPO}/issues?{q}"


def clear_all():
    """Delete the local log, the list of tool calls, every field log, every Everything session (and the CSV copies made from them),
    every crash file, the Bluetooth page's memory of addresses, the Room check's radio looks, the saved Flock sightings
    and the encyclopedia's recent entries, but not its saved ones. Returns how many files were removed."""
    from ops_agent import encyclopedia, flock_log, toolbox

    from . import bt_memory, everything, fieldlog
    removed = bt_memory.clear_files() + flock_log.WRITER.clear() + encyclopedia.clear_recent()
    for path in ([log_path(), toolbox.log_path(), os.path.join(state_dir(), "kit-test.json"),
                  os.path.join(state_dir(), "room_looks.json")] + fieldlog.files() + everything.all_files()
                 + [os.path.join(crash_dir(), f) for f in pending_crashes()]):
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return removed


def _run(args, timeout=20):
    try:
        r = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
        return (r.stdout or r.stderr or "").strip()
    except Exception as e:
        return f"(could not run: {e})"


def build_info():
    """Only accept expected build identifiers, never a command error or an arbitrary path."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rev = _run(["git", "-C", here, "rev-parse", "--short", "HEAD"], 5)
    version = _run(["aiov2_ctl", "--version"], 5)
    match = re.fullmatch(r"aiov2_ctl (v?[0-9][A-Za-z0-9.+_-]{0,47}) \(controller SHA-256 ([a-f0-9]{64})\)", version.split("\n")[0])
    return {"app": rev if re.fullmatch(r"[a-f0-9]{7,40}", rev) else "unknown",
            "controller_version": match[1] if match else "unknown",
            "controller_sha256": match[2] if match else "unknown"}


def build_report(tab_names=None):
    """The text a person reviews before sharing. Redacted, and no scan or capture data."""
    from ops_agent import selfcheck

    from . import installed_release, kit_test
    build = build_info()
    try:
        from PyQt6.QtCore import QT_VERSION_STR, PYQT_VERSION_STR
        qt = f"Qt {QT_VERSION_STR}, PyQt {PYQT_VERSION_STR}"
    except Exception:
        qt = "Qt unknown"
    parts = [
        "## Environment",
        f"Installed release: {installed_release.label(build)}",
        f"ops_gui revision: {build['app']}",
        f"Controller version: {build['controller_version']}",
        f"Controller SHA-256: {build['controller_sha256']}",
        f"Python {sys.version.split()[0]}, {qt}",
        f"Tabs shown: {', '.join(tab_names or [])}",
        "",
        "## aiov2_ctl status",
        _run(["aiov2_ctl", "--status", "--json"]),
        "",
        "## aiov2_ctl --doctor",
        _run(["aiov2_ctl", "--doctor"], 40),
        "",
        "## No-radio self-check",
        selfcheck_report_text(selfcheck.report_section()["selfcheck"]),
        "",
        "## Kit test",
        kit_test.report_text(),
        "",
        "## Recent app log",
        tail_log() or "(logging is off or empty)",
    ]
    crashes = pending_crashes()
    if crashes:
        parts += ["", "## Crash reports on disk"]
        for name in crashes[-3:]:
            try:
                with open(os.path.join(crash_dir(), name)) as f:
                    parts += [f"### {name}", f.read()]
            except OSError:
                pass
    return redact("\n".join(parts))


def selfcheck_report_text(report):
    counts = report["counts"]
    return (f"{counts['pass']} passed / {counts['fail']} failed / {counts['skipped']} skipped\n"
            f"{report['summary']}")


PREPARE_USUAL_S = 30       # the health check asks apt what an upgrade would do, which is the slow part


def preparing_text(seconds):
    """What the Prepare button says while the report is being put together, so a half-minute wait is not
    mistaken for a freeze."""
    return f"Preparing... {int(max(0, seconds))} s"


def preparing_note(seconds):
    """The line shown where the report will appear while it is being made."""
    if seconds > PREPARE_USUAL_S * 2:
        return ("Still running the health check. It is taking longer than usual; "
                "it gives up by itself after about a minute and a half.")
    return f"Running the health check. This usually takes about {PREPARE_USUAL_S} seconds."


def issue_url(title="uConsole app problem", labels=()):
    """A pre-filled new issue page. The body only asks for the report to be pasted."""
    body = ("What happened:\n\n\nWhat I expected:\n\n\nPaste the report here "
            "(the app copied it for you, or saved it to a file):\n")
    fields = {"title": title, "body": body}
    if labels:
        fields["labels"] = ",".join(labels)
    q = urllib.parse.urlencode(fields)
    return f"https://github.com/{ISSUE_REPO}/issues/new?{q}"


# ---- headless debug CLI helpers
#
# These format the read only reports that aiov2_ctl's --crash, --report, --home,
# --battery and --app commands print, so a person can read the app's state over
# SSH when the screen is dead. Everything here is pure: it takes already gathered
# data and returns text or a plain dict, so all of it is unit tested. aiov2_ctl
# gathers the live telemetry and hands it in, and passes every printed string
# through redact() itself, so nothing here needs to.
from . import runtime as _runtime, data as _appdata

RAIL_WORDS = {"GPS": "GPS", "LORA": "LoRa", "SDR": "SDR", "USB": "USB"}


def resolve_crash(names, which=None):
    """The crash file for a selector: 'latest' (or nothing) gives the newest, a 1 based number gives that one
    in the list, a file name gives itself. None when the list is empty or the number is out of range."""
    if not names:
        return None
    if which in (None, "", "latest"):
        return names[-1]
    if which in names:
        return which
    try:
        n = int(which)
    except (TypeError, ValueError):
        return None
    return names[n - 1] if 1 <= n <= len(names) else None


def crash_list_text(names):
    """The numbered list --crash list prints. Newest last, the order pending_crashes returns."""
    if not names:
        return "No crash reports saved."
    head = f"{len(names)} crash report{'' if len(names) == 1 else 's'} saved (newest last):"
    return "\n".join([head] + [f"  {i + 1}. {n}" for i, n in enumerate(names)])


def crash_show_text(name, text):
    """One crash in full: its file name, the issue title (which carries its fingerprint) and the traceback.
    Redaction is the caller's job."""
    return "\n".join([f"=== {name}", crash_title(text), "", (text or "").rstrip()])


def gps_words(gps):
    """A short phrase for the GPS tile from {'on', 'present', 'mode', 'sats'}."""
    gps = gps or {}
    if not gps.get("on"):
        return "off"
    if not gps.get("present"):
        return "on, gpsd not reachable"
    mode, sats = gps.get("mode"), gps.get("sats")
    fix = {3: "3D fix", 2: "2D fix"}.get(mode, "no fix")
    return f"{fix}, {sats} satellites used" if sats else fix


def _battery_direction(power):
    return _runtime.direction(power) or (power or {}).get("direction")


def battery_time(power, wh_per_pct):
    """(label, words) for the battery's time estimate, or (label, None) when it cannot be worked out from a
    single reading. Only the discharging estimate can: time to full needs the app running to learn the rate."""
    if not power:
        return None, None
    direction = _battery_direction(power)
    if direction == "discharging":
        hours = _runtime.hours_left(power.get("capacity"), wh_per_pct, power.get("power"))
        return "time left", (_runtime.duration_words(hours) if hours is not None else None)
    if direction == "charging":
        return "time to full", None
    return None, None


def rail_draw_lines(draws):
    """['GPS: 1.2 W', ...] for the rails whose draw was measured on battery, biggest first."""
    items = sorted((draws or {}).items(), key=lambda kv: kv[1], reverse=True)
    return [f"{RAIL_WORDS.get(name, name)}: {watts:.1f} W" for name, watts in items]


def battery_dict(power, wh_per_pct=None, draws=None):
    """The data --battery --json prints."""
    if not power:
        return {"reading": False}
    direction = _battery_direction(power)
    label, words = battery_time(power, wh_per_pct)
    return {
        "reading": True,
        "percent": power.get("capacity"),
        "percent_estimated": power.get("capacity_source") == "voltage",
        "direction": direction,
        "volts": power.get("voltage"),
        "amps": power.get("current"),
        "watts": power.get("power"),
        "time_label": label,
        "time": words,
        "wh_per_pct": wh_per_pct,
        "rail_draws": {RAIL_WORDS.get(n, n): round(w, 2) for n, w in (draws or {}).items()},
    }


def battery_lines(power, wh_per_pct=None, draws=None):
    """The lines --battery prints."""
    if not power:
        return ["Battery: no reading. Check the battery contacts."]
    estimated = power.get("capacity_source") == "voltage"
    lines = [
        f"Battery   : {_appdata.percent_text(power.get('capacity'), estimated)}"
        + (" (estimated from the cell voltage)" if estimated else " (from the gauge)"),
        f"Direction : {_battery_direction(power)}",
        f"Voltage   : {power.get('voltage')} V",
        f"Current   : {power.get('current')} A",
        f"Power     : {power.get('power')} W",
    ]
    label, words = battery_time(power, wh_per_pct)
    if label == "time left":
        lines.append(f"Time left : {words}" if words else
                     "Time left : working it out (needs the app watching the battery fall, or a learned size)")
    elif label == "time to full":
        lines.append("Time full : charging; time to full needs the app running to learn the rate")
    draw_lines = rail_draw_lines(draws)
    if draw_lines:
        lines.append("Rail draw : " + ", ".join(draw_lines) + " (measured earlier, one at a time)")
    return lines


def home_dict(facts):
    """The data --home --json prints, from the gathered Home tile facts."""
    facts = facts or {}
    power = facts.get("power") or {}
    label, words = battery_time(power, facts.get("wh_per_pct"))
    return {
        "rails": facts.get("rails") or {},
        "battery": battery_dict(power or None, facts.get("wh_per_pct"), facts.get("draws")),
        "cpu_percent": facts.get("cpu"),
        "temp_c": facts.get("temp"),
        "load": facts.get("load"),
        "wifi": facts.get("wifi"),
        "gps": gps_words(facts.get("gps")),
        "services": facts.get("services") or {},
    }


def home_lines(facts):
    """The text version of the Home tiles. The key report for a dead screen."""
    facts = facts or {}
    rails = facts.get("rails") or {}
    power = facts.get("power")
    out = ["Home", "===="]
    rail_text = "  ".join(f"{n}:{str(rails.get(n, '?')).upper()}" for n in ("GPS", "LORA", "SDR", "USB"))
    out.append(f"Rails     : {rail_text}")
    if power:
        estimated = power.get("capacity_source") == "voltage"
        d = _battery_direction(power)
        label, words = battery_time(power, facts.get("wh_per_pct"))
        tail = f", {label} {words}" if words else ""
        out.append(f"Battery   : {_appdata.percent_text(power.get('capacity'), estimated)}  "
                   f"{power.get('power')} W {d}{tail}")
    else:
        out.append("Battery   : no reading")
    cpu = facts.get("cpu")
    temp = facts.get("temp")
    out.append("CPU/temp  : "
               + (f"{cpu:.0f}%" if isinstance(cpu, (int, float)) else "--")
               + "  "
               + (f"{temp:.0f} C" if isinstance(temp, (int, float)) else "-- C")
               + (f"  load {facts['load']:.2f}" if isinstance(facts.get("load"), (int, float)) else ""))
    wifi = facts.get("wifi") or {}
    if wifi.get("connected"):
        sig = f" ({wifi['signal']}%)" if isinstance(wifi.get("signal"), (int, float)) else ""
        out.append(f"Wi-Fi     : {wifi.get('ssid') or 'connected'}{sig}")
    else:
        out.append("Wi-Fi     : not connected")
    out.append(f"GPS       : {gps_words(facts.get('gps'))}")
    services = facts.get("services") or {}
    svc = []
    if services.get("sdr_mhz"):
        svc.append(f"SDR {services['sdr_mhz']:.3f} MHz")
    if services.get("mesh"):
        svc.append("meshtasticd")
    svc += list(services.get("running") or [])
    out.append("Services  : " + (", ".join(svc) if svc else "none detected"))
    return out


def app_status_lines(procs):
    """Whether the GUI is running and on which display, from [{'pid', 'kind', 'display'}] gathered from
    /proc. 'kind' is 'app' or 'tray'."""
    if not procs:
        return ["App: not running (no ops_gui or tray process found)."]
    out = []
    for p in procs:
        where = f" on {p['display']}" if p.get("display") else " (no display in its environment)"
        out.append(f"App: {p.get('kind', 'process')} running, pid {p['pid']}{where}.")
    return out


def parse_crash_args(args):
    """(sub, selector, as_json, yes) for --crash. sub is 'list', 'show', 'latest' or 'clear'. selector is the
    thing to show ('latest' or a number); yes is whether --yes was given (clear needs it)."""
    as_json = "--json" in args
    yes = "--yes" in args
    rest = [a for a in args if a not in ("--json", "--yes")]
    sub = rest[0] if rest else "list"
    if sub == "latest":
        selector = "latest"
    elif sub == "show":
        selector = rest[1] if len(rest) > 1 else "latest"
    else:
        selector = None
    return sub, selector, as_json, yes


def parse_app_args(args):
    """(sub, count, error) for --app. sub is 'status', 'restart' or 'log'; count is the log line count."""
    sub = args[0] if args else "status"
    if sub not in ("status", "restart", "log"):
        return sub, None, f"Unknown --app command: {sub}"
    count = 200
    if sub == "log" and len(args) >= 2:
        if args[1] == "-n" and len(args) >= 3:
            try:
                count = int(args[2])
            except ValueError:
                return sub, None, f"Invalid line count: {args[2]}"
        elif args[1] != "-n":
            return sub, None, "Usage: aiov2_ctl --app log [-n 200]"
        else:
            return sub, None, "Usage: aiov2_ctl --app log [-n 200]"
    return sub, count, None


def parse_report_args(args):
    """(save_path, issue_url, error) for --report."""
    save, issue, i = None, False, 0
    while i < len(args):
        a = args[i]
        if a == "--issue-url":
            issue, i = True, i + 1
        elif a == "--save" and i + 1 < len(args):
            save, i = args[i + 1], i + 2
        else:
            return None, False, f"Unknown argument: {a}"
    return save, issue, None


# ---- the network scan's draft report
#
# Built from the scan the Network tab last ran (NmapRunner's on_done dict) and saved as report.html in the scan's
# own folder, next to the nmap XML files it was made from (ops_agent.netscan.STATE_DIR unless the runner was
# given another). A draft for the owner to read and correct: every scanned string is escaped, nothing is sent.
import html as _html

NET_REPORT_NAME = "report.html"
_SEVERITIES = ("high", "warn", "info")


def _esc(value):
    return _html.escape("" if value is None else str(value), quote=True)


def _port_text(p):
    soft = " ".join(str(p.get(k)) for k in ("product", "version") if p.get(k))
    return "%s/%s %s%s" % (p.get("port", "?"), p.get("proto", "?"), p.get("service") or "",
                           (" (%s)" % soft) if soft else "")


def _net_css(t):
    return ("body{background:%(bg)s;color:%(text)s;font-family:sans-serif;margin:1em}"
            "h1,h2{color:%(accent)s}.muted{color:%(muted)s}"
            "table{border-collapse:collapse;width:100%%}th,td{border:1px solid %(border)s;padding:4px;"
            "text-align:left;vertical-align:top}th{background:%(card)s}"
            ".high{color:%(toast_hot)s}.warn{color:%(toast_warn)s}.info{color:%(toast_info)s}" % t)


def net_report_html(result, meta=None, tokens=None, both=None, speed=None):
    """The draft report as one HTML page. `tokens` is one skin's colours (style.TOKENS[theme]) for the in-app
    view; `both` is the whole {'dark', 'light'} map for the saved file, which then follows the reader's own
    light or dark setting. Every value that came off the network is escaped."""
    speed_only = result is None and bool(speed)
    result, meta = result or {}, meta or {}
    profs = [p for p in result.get("profiles") or [] if not p.get("is_kit")]
    found = result.get("findings") or []
    if both:
        css = _net_css(both["light"]) + "@media (prefers-color-scheme: dark){" + _net_css(both["dark"]) + "}"
    else:
        css = _net_css(tokens) if tokens else ""
    measurement = ("<h2>Speed test</h2><p>%s</p>"
                   '<p class="muted">The system chose the connection for this test.</p>' % _esc(speed)) if speed else ""
    if speed_only:
        return ('<!DOCTYPE html><html><head><meta charset="utf-8"><title>Speed test report</title>'
                '<style>%s</style></head><body>%s</body></html>' % (css, measurement))
    when = meta.get("when") or time.strftime("%Y-%m-%d %H:%M")
    out = ["<!DOCTYPE html>",
           '<html><head><meta charset="utf-8"><title>Network scan draft report</title>',
           "<style>%s</style></head><body>" % css,
           "<h1>Network scan: draft report</h1>",
           '<p class="muted">%s of %s on %s, %s. A draft written from the scan: rules of thumb, so check each '
           "device yourself.</p>" % (_esc(meta.get("tier") or "Network scan"), _esc(meta.get("net") or "the wired link"),
                                     _esc(when), "gentle pace" if meta.get("gentle") else "normal pace")]
    if result.get("error"):
        out.append('<p class="warn">The scan ended early: %s.</p>' % _esc(result["error"]))
    out.append("<h2>Summary</h2><p>%d device%s found, %d thing%s to check.</p>"
               % (len(profs), "" if len(profs) == 1 else "s", len(found), "" if len(found) == 1 else "s"))
    if measurement:
        out.append(measurement)
    out.append("<h2>Things to check</h2>")
    if found:
        out.append("<ul>")
        for f in found:
            sev = f.get("severity") if f.get("severity") in _SEVERITIES else "info"
            out.append('<li><span class="%s">[%s]</span> %s<br><span class="muted">%s %s</span></li>'
                       % (sev, sev, _esc(f.get("what")), _esc(f.get("why")), _esc(f.get("fix"))))
        out.append("</ul>")
    else:
        out.append('<p class="muted">Nothing flagged.</p>')
    out.append("<h2>Devices</h2>")
    if profs:
        out.append("<table><tr><th>Address</th><th>What it seems to be</th><th>Maker / MAC</th><th>System</th>"
                   "<th>Open ports</th><th>Flags</th></tr>")
        for p in profs:
            ports = [q for q in p.get("ports") or [] if q.get("state", "open") == "open"]
            out.append('<tr><td>%s</td><td>%s</td><td>%s<br><span class="muted">%s</span></td><td>%s</td>'
                       "<td>%s</td><td>%s</td></tr>"
                       % (_esc(p.get("ip")), _esc(p.get("guess") or "unknown"), _esc(p.get("maker") or ""),
                          _esc(p.get("mac") or ""), _esc(p.get("os") or ""),
                          "<br>".join(_esc(_port_text(q)) for q in ports) or '<span class="muted">none</span>',
                          "<br>".join(_esc(x) for x in p.get("flags") or [])))
        out.append("</table>")
    else:
        out.append('<p class="muted">No devices in this scan.</p>')
    out.append("</body></html>")
    return "\n".join(out)


def net_report_path(folder=None):
    """Where report.html goes: the scan folder the nmap XML files are written to."""
    if folder is None:
        from ops_agent import netscan
        folder = netscan.STATE_DIR
    return os.path.join(folder, NET_REPORT_NAME)


def save_net_report(text, folder=None, *, speed_only=False):
    """Keep standalone measurements separate from the last scan. Save only on explicit request."""
    from ops_agent.persistence import atomic_write_text
    path = net_report_path(folder)
    if speed_only:
        path = os.path.join(os.path.dirname(path), "speed.html")
    try:
        atomic_write_text(path, text, mode=0o600)
        return path
    except OSError:
        return None
