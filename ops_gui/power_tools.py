"""
The Power tab: how the uConsole is set up for speed and battery, through `aiov2_ctl --power-report`,
`--power-profile`, `--power-auto` and `--benchmark` (one backend with the CLI: every reading, decision and change
is the controller's; this file only words and draws it).

It reads every five seconds while it is showing. Changing a profile goes through `sudo -n` like the other
privileged controls. Nothing here stops a service, switches a rail or sets anything at boot. The helpers at the
top are pure so they can be tested without Qt.
"""
import json
import math
import os
import selectors
import signal
import subprocess
import threading
import time

TAB = "Power"
NA = "not available on this unit"
PROFILES = ("performance", "balanced", "battery")
PROFILE_LINES = {
    "performance": "Fastest. Holds the top speed and uses the most power. Wi-Fi power save off.",
    "balanced": "Speeds up when needed, slows down when idle. Wi-Fi power save off.",
    "battery": "Holds the processor at its lowest speed. Wi-Fi power save on.",
}
# The program for the read-only commands. AIOV2_CTL_PROGRAM points the tab at another copy (a checkout) for
# testing; profile changes always go through sudo to the installed one, as the password-free rules allow.
CTL = os.environ.get("AIOV2_CTL_PROGRAM") or "aiov2_ctl"
REPORT_ARGS = [CTL, "--power-report", "--json"]
TEXT_ARGS = [CTL, "--power-report"]
AUTO_ARGS = [CTL, "--power-auto", "status", "--json"]
APPLY_ARGS = [CTL, "--power-auto", "apply"]
BENCH_ARGS = [CTL, "--benchmark", "all", "--json"]
HISTORY_ARGS = [CTL, "--benchmark", "history", "--json"]
REFRESH_MS = 5000
NOT_KEPT = "Profiles last until the next reboot."
WHO = "The rule is applied while this app or the tray is running, not by a system service."
SWITCH_LABEL = "Switch profile automatically"
TOO_OLD = ("The installed aiov2_ctl is older than this app and has no power commands yet. "
           "Update it: aiov2_ctl --update")


def profile_args(name):
    return ["sudo", "-n", "aiov2_ctl", "--power-profile", name]


# ---- radio silence (#470): Wi-Fi, Bluetooth and LoRa off in one go, put back as they were afterwards. The
# switching and the saved state are the controller's (--radio-silence); this only words its answers.
SILENCE_ARGS = [CTL, "--radio-silence", "status", "--json"]
SILENCE_LABEL = "Radio silence: Wi-Fi, Bluetooth and LoRa off"
SILENCE_NAMES = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth", "lora": "LoRa rail", "mesh": "mesh engine"}


def silence_args(on):
    return ["sudo", "-n", "aiov2_ctl", "--radio-silence", "on" if on else "off", "--json"]


def _names(keys):
    return ", ".join(SILENCE_NAMES.get(k, k) for k in keys or ())


def silence_status_text(status):
    """The radio silence line, from --radio-silence status --json."""
    if not isinstance(status, dict):
        return f"Radio silence status {NA}."
    if status.get("unknown"):
        return f"Unverified. Cannot read: {_names(status['unknown'])}."
    if status.get("silent"):
        return "ON. Wi-Fi, Bluetooth and LoRa off. Switch off to put back what was on."
    if status.get("engaged"):
        return f"ON, but these are live again: {_names(status.get('transmitting')) or 'unknown'}. Switch on again."
    live = _names(status.get("transmitting"))
    return f"OFF. Live: {live or 'nothing'}."


def silence_result_text(on, code, words):
    """What the switch says after on/off: the controller's JSON when it gave some, else the sudo/age wording."""
    got = parse_json(words)
    if isinstance(got, dict):
        if got.get("error"):
            return f"Could not change radio silence: {got['error']}"
        failed = _names(got.get("failed"))
        if not failed and (code or got.get("ok") is False):
            return "Could not confirm radio silence. Check the current status."
        if on:
            return "Radio silence on." if not failed else f"Radio silence incomplete. Check: {failed}."
        if failed:
            return f"Could not put back: {failed}. Saved state kept; switch off again."
        restored = _names(got.get("restored"))
        return "Radio silence off. Put back: " + (restored or "nothing was on before") + "."
    out = (words or "").strip()
    if controller_too_old(out, expect_json=True) and "sudo" not in out.lower() and "password" not in out.lower():
        return TOO_OLD.replace("power commands", "radio silence")
    if "password" in out.lower() or ("sudo" in out.lower() and "required" in out.lower()):
        return ("Could not change radio silence: the password-free rules are missing. Run "
                "'sudo aiov2_ctl --setup-sudoers' once, then try again.")
    return f"Could not change radio silence: {out or 'no answer from aiov2_ctl'}"


def auto_switch_args(on):
    return [CTL, "--power-auto", "on" if on else "off"]


def auto_set_args(source, name):
    return [CTL, "--power-auto", "set", f"{source}={name}"]


def parse_json(text, kind=dict):
    try:
        got = json.loads(text or "")
    except (ValueError, RecursionError):
        return None
    return got if isinstance(got, kind) else None


def controller_too_old(text, expect_json=False):
    """Whether this answer means the controller does not know the power commands: an older aiov2_ctl answers an
    unknown command with 'Use --help', and gives no JSON where the power commands always do."""
    text = (text or "").strip()
    if "Use --help" in text:
        return True
    if expect_json and not text.startswith(("{", "[")) and "Traceback" not in text:
        return True
    return False


def _na(v, fmt="{}"):
    return NA if v is None else fmt.format(v)


def _mhz(khz):
    return NA if khz is None else f"{khz // 1000} MHz"


def reading_rows(report):
    """(label, value) for the readings grid, from --power-report --json."""
    r = report or {}
    cpu, bat = r.get("cpu") or {}, r.get("battery") or {}
    light, wifi, bt = r.get("backlight"), r.get("wifi") or {}, r.get("bluetooth") or {}
    mem = r.get("memory") or {}
    flags = [f["text"] for f in r.get("throttle_flags") or [] if f.get("set")]
    if r.get("throttled") is None:
        throttle = NA
    else:
        throttle = "none" if not flags else "; ".join(flags)
    if bat.get("present"):
        amps = NA if bat.get("amps") is None else (f"{abs(bat['amps']):.2f} A"
                                                    + (f" {bat['direction']}" if bat.get("direction") else ""))
        battery = (f"{_na(bat.get('percent'), '{}%')}  {_na(bat.get('volts'), '{:.2f} V')}  {amps}  "
                   f"{_na(bat.get('watts'), '{:.2f} W')}  {bat.get('status') or NA}")
        wear = NA if bat.get("wear_percent") is None else f"{bat['wear_percent']}% worn, health {_na(bat.get('health'))}"
    else:
        battery = wear = NA
    # A connected supply can power the board without charging the cells.
    online = bat.get("charger_online")
    charger = "connected" if online is True else "disconnected" if online is False else NA
    input_limit = bat.get("input_limit_a") if online is True else None
    limit_text = "unplugged" if online is False else _na(input_limit, "{:.2f} A")
    if online is True and isinstance(limits := bat.get("input_limits_a"), dict) and limits:
        limit_text = ", ".join(f"{name} {_na(amps, '{:.2f} A')}" for name, amps in limits.items())
    rails = r.get("rails")
    return [
        ("Governor", _na(cpu.get("governor"))),
        ("CPU now", _mhz(cpu.get("cur_khz"))),
        ("CPU range", f"{_mhz(cpu.get('min_khz'))} to {_mhz(cpu.get('max_khz'))}"),
        ("Temperature", _na(r.get("temperature_c"), "{:.1f} C")),
        *([("RP1 chip temperature", f"{r['rp1_temperature_c']:.1f} C")] if r.get("rp1_temperature_c") is not None else []),
        ("Throttling", throttle),
        ("Battery", battery),
        ("Battery wear", wear),
        ("Charge limit", _na(bat.get("charge_limit_a"), "{:.2f} A")),
        ("Charger", charger),
        ("Input limit", limit_text),
        ("Brightness", NA if not light else f"{light['level']} of {_na(light.get('max'))}"),
        ("Wi-Fi power save", NA if wifi.get("power_save") is None else ("on" if wifi["power_save"] else "off")),
        ("Bluetooth", NA if bt.get("service") is None else ("on" if bt["service"] else "off")),
        ("AIO rails", NA if not rails else "  ".join(f"{k} {v}" for k, v in rails.items())),
        ("Memory free", NA if mem.get("total_mb") is None else f"{_na(mem.get('available_mb'))} of {mem['total_mb']} MB"),
    ]


def source_words(source):
    return {"charging": "On charge", "battery": "On battery"}.get(source, f"Power source {NA}")


def now_text(auto):
    """The "Now" headline: the profile in force and who chose it, from --power-auto status --json."""
    a = auto or {}
    prof = (a.get("profile") or {}).get("name")
    last = a.get("last") or {}
    rule = a.get("rule") or {}
    if not prof:
        return f"CPU frequency control is {NA}."
    head = prof.capitalize()
    if prof == "custom":
        differs = (a.get("profile") or {}).get("differs") or []
        return "Custom: " + ("; ".join(differs) if differs else "not one of the three profiles") + "."
    if last.get("profile") == prof and last.get("by") == "hand":
        if rule.get("enabled"):
            return f"{head}, chosen by hand. The rule takes over again when you plug in or unplug."
        return f"{head}, chosen by hand."
    if last.get("profile") == prof and last.get("by") == "rule":
        return f"{head}, set by the automatic rule ({source_words(last.get('source')).lower()})."
    return f"{head}."


def rule_text(auto):
    rule = (auto or {}).get("rule") or {}
    if not rule.get("enabled"):
        return "Off: the profile only changes when you pick one. " + WHO
    return (f"On: {rule.get('battery')} on battery, {rule.get('charging')} on charge. " + WHO)


def active_profile(auto):
    return ((auto or {}).get("profile") or {}).get("name")


def result_text(name, ok, out):
    """What a profile button says afterwards: the CLI's own words when it fails."""
    if ok:
        return f"{name.capitalize()} applied. {NOT_KEPT}"
    out = (out or "").strip()
    if controller_too_old(out):
        return TOO_OLD
    if "password" in out.lower() or ("sudo" in out.lower() and "required" in out.lower()):
        return ("Could not change the profile: the password-free rules are missing. Run "
                "'sudo aiov2_ctl --setup-sudoers' once, then try again.")
    return f"Could not change the profile: {out or 'no answer from aiov2_ctl'}"


class SourceSteady:
    """When to ask the controller to apply the rule: the power source has read the same twice in a row (one
    refresh apart) and is not the one already acted on. The decision itself is the controller's."""

    def __init__(self):
        self.seen = None
        self.acted = object()

    def feed(self, source):
        steady = source is not None and source == self.seen and source != self.acted
        self.seen = source
        if steady:
            self.acted = source
            return True
        return False


def _score(entry, test, key):
    try:
        return entry["tests"][test][key]
    except (KeyError, TypeError):
        return None


BENCH_ROWS = (("CPU, one core", "cpu", "single_score", "M steps/s"),
              ("CPU, all cores", "cpu", "multi_score", "M steps/s"),
              ("openssl sha256", "cpu", "openssl_sha256_mb_s", "MB/s"),
              ("Memory copy", "memory", "copy_gb_s", "GB/s"),
              ("Disk write", "disk", "write_mb_s", "MB/s"),
              ("Disk read", "disk", "read_mb_s", "MB/s"))


def valid_benchmark(entry):
    """Only compare recognised results that the table and notes can safely display."""
    if not isinstance(entry, dict) or type(entry.get("history_saved", True)) is not bool:
        return False
    if entry.get("profile") is not None and not isinstance(entry["profile"], str):
        return False
    tests = entry.get("tests")
    if not isinstance(tests, dict) or not tests:
        return False

    def number(value):
        try:
            return type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            return False

    for name, result in tests.items():
        if not isinstance(result, dict):
            return False
        if any(not isinstance(result.get(key, ""), str) for key in ("error", "skipped")):
            return False
        scores = [result.get(key) for _, test, key, _ in BENCH_ROWS if test == name]
        if not scores or not (any(v is not None for v in scores) or result.get("error") or result.get("skipped")):
            return False
        if any(v is not None and (not number(v) or v < 0) for v in scores):
            return False
        for key in ("before", "after"):
            context = result.get(key, {})
            if not isinstance(context, dict):
                return False
            for metric in ("temperature_c", "battery_watts"):
                if context.get(metric) is not None and not number(context[metric]):
                    return False
    return True


def run_bench_process(progress, timeout=300):
    """Drain both controller pipes while enforcing one deadline, even on silent runs."""
    proc = subprocess.Popen(BENCH_ARGS, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    deadline = time.monotonic() + timeout
    output, pending = bytearray(), b""
    save_failed = False
    try:
        with selectors.DefaultSelector() as pipes:
            for stream in (proc.stdout, proc.stderr):
                pipes.register(stream, selectors.EVENT_READ)
            while pipes.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not (ready := pipes.select(remaining)):
                    raise subprocess.TimeoutExpired(BENCH_ARGS, timeout)
                for key, _ in ready:
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        pipes.unregister(key.fileobj)
                    if key.fileobj is proc.stdout:
                        output.extend(chunk)
                        if len(output) > 1024 * 1024:
                            raise ValueError("Benchmark reply too large")
                    else:
                        pending += chunk
                        lines = pending.split(b"\n")
                        pending = lines.pop() if chunk else b""
                        if len(pending) > 65536:
                            raise ValueError("Benchmark progress too large")
                        for line in lines:
                            if line.startswith(b"Could not keep this run"):
                                save_failed = True
                            elif line.startswith((b"Running ", b"The CPU tests")):
                                progress(line.decode("utf-8", "replace").strip())
        code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        return (1 if save_failed else code), output.decode("utf-8")
    except Exception:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        raise
    finally:
        proc.stdout.close()
        proc.stderr.close()


def bench_rows(latest, previous=None):
    """(test, this run, previous run, change) rows for the comparison table. Higher is better for all."""
    rows = []
    for label, test, key, unit in BENCH_ROWS:
        now, before = _score(latest, test, key), _score(previous, test, key)
        change = ""
        if now is not None and before:
            percent = (now - before) / before * 100
            if math.isfinite(percent):
                change = f"{percent:+.0f}%"
        rows.append((label, NA if now is None else f"{now} {unit}",
                     "" if previous is None else (NA if before is None else f"{before} {unit}"), change))
    return rows


def bench_notes(entry):
    """Plain notes about one run: the profile, throttling and battery draw seen around each test."""
    if not entry:
        return []
    notes = [f"Profile during the run: {entry.get('profile') or NA}."]
    for name, r in (entry.get("tests") or {}).items():
        if r.get("error"):
            notes.append(f"{name}: failed: {r['error']}")
        if r.get("skipped"):
            notes.append(f"{name}: {r['skipped']}")
        after = r.get("after") or {}
        try:
            throttled = int(after.get("throttled") or "0x0", 16) & 0xF
        except (ValueError, TypeError):
            throttled = 0
        if throttled:
            notes.append(f"{name}: the device was throttled by the end, so this result is lower than it could be.")
        before = r.get("before") or {}
        if before.get("temperature_c") is not None and after.get("temperature_c") is not None:
            notes.append(f"{name}: {before['temperature_c']:.1f} C to {after['temperature_c']:.1f} C"
                         + (f", drawing {after['battery_watts']:.2f} W from the battery"
                            if after.get("battery_watts") is not None else ""))
    return notes


# ---- the phone: USB charging and the Bluetooth tether keeper (ops_agent.phone_charge and phone_link own the
# work; this only words their status and flips the opt-in flags, both off by default)
PHONE_FLAGS = (("iphone_charge_control", "Manage iPhone charging over USB"),
               ("tether_keeper", "Keep the phone tether alive"))
# Each switch only saves a setting; the service that acts on it is a system unit the installer leaves disabled.
# Switching on offers to enable it, once, and nothing is started unless the person says yes.
PHONE_SERVICES = {"iphone_charge_control": "aiov2-phone-charge.service",
                  "tether_keeper": "aiov2-phone-link.service"}
PHONE_JOBS = {"iphone_charge_control": "manages the charging of an iPhone on the USB port",
              "tether_keeper": "keeps the Bluetooth tether to your phone (iPhone or Android) alive"}
SYSTEMCTL = "/usr/bin/systemctl"
PKEXEC = "/usr/bin/pkexec"
SERVICE_ARGS = [SYSTEMCTL, "show", *PHONE_SERVICES.values(), "-p", "Id", "-p", "LoadState", "-p", "ActiveState"]


def enable_args(key):
    """The one privileged command a yes runs: enable the unit at boot and start it now, through pkexec."""
    return [PKEXEC, SYSTEMCTL, "enable", "--now", PHONE_SERVICES[key]]


def enable_question(key):
    unit = PHONE_SERVICES[key]
    return (f"Enable {unit}?\n\nThis setting does nothing until that service runs. It {PHONE_JOBS[key]}. "
            "Yes enables it at boot and starts it now, and your system may ask for your password. "
            "No only saves the setting: nothing is started or enabled.")


def parse_services(words):
    """{unit: 'running' | 'stopped' | 'missing' | 'unknown'} from ``systemctl show`` output for the phone units."""
    states = {}
    for block in (words or "").strip().split("\n\n"):
        props = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        unit = props.get("Id")
        if unit not in PHONE_SERVICES.values():
            continue
        if props.get("LoadState") == "not-found":
            states[unit] = "missing"
        elif props.get("ActiveState") == "active":
            states[unit] = "running"
        elif props.get("ActiveState") in ("inactive", "failed"):
            states[unit] = "stopped"
        else:
            states[unit] = "unknown"
    return states


def service_text(key, state):
    """A plain line when a switched-on feature's service is not running. '' when it is, or not yet known."""
    unit = PHONE_SERVICES[key]
    return {"stopped": f"{unit} is not running, so this does nothing yet. Switch it off and on to enable it.",
            "missing": f"{unit} is not installed. Install the phone services from the controller installer.",
            "unknown": f"Could not tell whether {unit} is running."}.get(state, "")


def enable_result(key, code, words):
    unit = PHONE_SERVICES[key]
    if code == 0:
        return f"{unit} enabled and started."
    if code in (126, 127):
        return f"{unit} was not enabled: authorisation was cancelled or refused."
    last = (words or "").strip().splitlines()
    return f"{unit} was not enabled" + (f": {last[-1][:200]}" if last else ".")


def offer_phone_service(win, key, run=subprocess.run, background=None):
    """The Power page's offer, for a switch elsewhere: read the service off the GUI thread, then ask once if it is
    not running. Nothing is enabled without a yes."""
    if background is None:
        from .media import in_background as background

    def call(args, timeout):
        try:
            out = run(args, text=True, capture_output=True, timeout=timeout)
        except Exception as e:
            return 1, str(e)
        return out.returncode, (out.stdout or "") + (out.stderr or "")

    def closing():
        return getattr(win, "_closing", False) is True

    def enabled(answer):
        if closing():
            return
        win.say(enable_result(key, *answer), 12)
        if answer[0] == 0 and hasattr(win, "activity"):
            win.activity.add("enabled " + PHONE_SERVICES[key])

    def read(answer):
        if closing() or not flag_on(win, key):             # switched off again while it was being read
            return
        state = (parse_services(answer[1]) if answer[0] == 0 else {}).get(PHONE_SERVICES[key], "unknown")
        if state == "running":
            return
        if state == "missing":
            win.say(service_text(key, state), 12)
        elif win.ask(enable_question(key)):
            background(lambda: call(enable_args(key), 120), enabled)
        else:
            win.say(f"{PHONE_SERVICES[key]} left as it was.")

    background(lambda: call(SERVICE_ARGS, 10), read)


def flag_on(win, key):
    getter = getattr(win, "flag", None)
    if callable(getter):
        return bool(getter(key))
    return bool((getattr(win, "settings", None) or {}).get(key))


def charge_text(on, status_line):
    """The charging line: what is on USB, and whether this app is allowed to manage it."""
    head = "Charge policy selected (requires aiov2-phone-charge.service)." if on else "Charge policy off."
    return f"{head} {status_line[:1].upper()}{status_line[1:]}." if status_line else head


BELOW_STEP = 5


def below_text(below, on=True):
    """The auto rule's line: when charging is cut, and when it comes back (the hysteresis)."""
    from ops_agent import phone_charge
    words = f"Cut charging below {below}% on battery; back on at {below + phone_charge.HYSTERESIS}%."
    return words if on else words + " (needs charge control on)"


def step_below(below, delta):
    """The threshold moved by ``delta`` and kept within the allowed range."""
    from ops_agent import phone_charge
    return phone_charge.clamp_below(below + delta)


def tether_text(on, state, why="", paused=False):
    """The tether line from the keeper's state file, its reason file and the pause file."""
    if not on:
        return "Tether keeper off: the Bluetooth link is never touched."
    if paused:
        return "Tether keeper on, but paused on this unit (the off file is present)."
    words = f"Tether keeper on. Link: {state or 'no status from aiov2-phone-link.service (is it running?)'}."
    return f"{words} {why.strip()}" if why and why.strip() else words


def read_tether(paths=None):
    """(state, why, paused) from phone_link's files; missing files read as empty."""
    from ops_agent import phone_link
    paths = paths or phone_link.Paths()

    def read(path):
        try:
            with open(path) as f:
                return f.read().strip(), os.fstat(f.fileno()).st_mtime
        except FileNotFoundError:
            return "", None
        except (OSError, UnicodeError):
            return None, None

    state, changed = read(paths.state)
    paused = os.path.exists(paths.off)
    if state is None:
        return "unknown", "Keeper state unreadable.", paused
    # The keeper rewrites transient states each step. Idle can legitimately
    # persist through a long refusal backoff or a clean service stop.
    if state in ("linked", "connecting", "paused", "yielding"):
        if not 0 <= time.time() - changed <= phone_link.LONGEST_KEEPALIVE * phone_link.MISSES:
            return "unknown", "No recent keeper update.", paused
    reason, _ = read(paths.why)
    return state, reason or "", paused


def charge_restore_warning():
    """Only check attached phones if the service recorded a failed restoration."""
    from ops_agent import phone_charge
    charger = phone_charge.Charger(logger=lambda _m: None)
    state = charger.read_state()
    if "restore failed" in state.values():
        if any(state.get(charger.device_key(phone)) == "restore failed" for phone in charger.phones()):
            return "Charging restore failed. The phone may still be unable to charge. Check the USB connection"
    return ""


def charge_status():
    from ops_agent import phone_charge
    try:
        return phone_charge.Charger(logger=lambda _m: None).status_line()
    except Exception:
        return ""


def build_panel(win, Switch=None):
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QFrame, QGridLayout, QHBoxLayout,
                                 QHeaderView, QLabel, QListWidget, QPushButton, QScrollArea, QTableWidget,
                                 QTableWidgetItem, QVBoxLayout, QWidget)
    from . import style

    class Signals(QObject):
        done = pyqtSignal(str, int, str)
        progress = pyqtSignal(str)

    def text(words="", pt=12, muted=False, bold=False):
        """A label in the app's pixel font, like every other tab's text."""
        lab = QLabel(words)
        lab.setWordWrap(True)
        sheet = f"font-size: {pt}pt;" + (" color: #9e9e9e;" if muted else "") + (" font-weight: bold;" if bold else "")
        lab.setStyleSheet(style.pixelise_sheet(sheet, force=True))
        return lab

    def card(title):
        box = QFrame()
        box.setObjectName("card")
        lay = QVBoxLayout(box)
        tag = QLabel(title)
        tag.setObjectName("tag")
        row = QHBoxLayout()
        row.addWidget(tag)
        row.addStretch(1)
        lay.addLayout(row)
        return box, lay

    def button(words, slot, checkable=False):
        b = QPushButton(words)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setCheckable(checkable)
        b.clicked.connect(lambda _=False: slot())
        return b

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.report, self.auto, self.history = None, None, []
            self.unsaved_bench, self.history_error = None, ""
            self.bench_running, self.too_old, self.busy = False, False, set()
            self.steady = SourceSteady()
            self.signals = Signals()
            self.signals.done.connect(self.on_done)
            self.signals.progress.connect(lambda t: self.bench_note.setText(t))
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)

            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            self.banner = text(TOO_OLD, 13, bold=True)
            self.banner.hide()
            outer.addWidget(self.banner)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            body = QWidget()
            scroll.setWidget(body)
            outer.addWidget(scroll, 1)
            page = QVBoxLayout(body)
            cols = QHBoxLayout()
            page.addLayout(cols)
            left, right = QVBoxLayout(), QVBoxLayout()
            cols.addLayout(left, 1)
            cols.addLayout(right, 1)

            # Now: the mode in force, and three buttons to change it by hand, each with what it does under it
            box, lay = card("NOW")
            self.now_label = text("Reading...", 15, bold=True)
            self.source_label = text("", 12, muted=True)
            lay.addWidget(self.now_label)
            lay.addWidget(self.source_label)
            self.profile_buttons = {}
            row = QHBoxLayout()
            row.setProperty("aceCassette", True)
            captions = QHBoxLayout()
            for name in PROFILES:
                b = button(name.capitalize(), lambda n=name: self.set_profile(n), checkable=True)
                self.profile_buttons[name] = b
                b.setAccessibleDescription(PROFILE_LINES[name])
                row.addWidget(b, 1)
                captions.addWidget(text(PROFILE_LINES[name], 10, muted=True), 1, Qt.AlignmentFlag.AlignTop)
            lay.addLayout(row)
            lay.addLayout(captions)
            left.addWidget(box)

            # Automatically: the rule that picks the mode
            box, lay = card("AUTOMATICALLY")
            row = QHBoxLayout()
            self.auto_switch = Switch() if Switch else QCheckBox()
            self.auto_switch.setEnabled(False)
            self.auto_switch.clicked.connect(lambda on=False: self.set_auto(bool(on)))
            row.addWidget(self.auto_switch)
            row.addWidget(text(SWITCH_LABEL, 12))
            row.addStretch(1)
            lay.addLayout(row)
            self.rule_buttons = {}
            for source, title in (("battery", "On battery"), ("charging", "On charge")):
                lay.addWidget(text(title, 12))
                seg = QHBoxLayout()
                seg.setProperty("aceCassette", True)
                seg.setSpacing(0)
                for name in PROFILES:
                    b = button(name.capitalize(), lambda s=source, n=name: self.set_rule(s, n), checkable=True)
                    self.rule_buttons[(source, name)] = b
                    b.setAccessibleName(f"{title}: {b.text()}")
                    seg.addWidget(b, 1)
                lay.addLayout(seg)
            self.rule_note = text("", 11, muted=True)
            lay.addWidget(self.rule_note)
            left.addWidget(box)
            left.addStretch(1)

            box, lay = card("READINGS")
            grid = QGridLayout()
            self.values, self.value_names = {}, {}
            for i, (label, _) in enumerate(reading_rows({"rp1_temperature_c": 0.0})):    # every row a report can have
                self.value_names[label] = name = text(label, 11, muted=True)
                grid.addWidget(name, i, 0)
                v = text(NA, 11)
                self.values[label] = v
                grid.addWidget(v, i, 1)
            grid.setColumnStretch(1, 1)
            lay.addLayout(grid)
            right.addWidget(box)

            box, lay = card("FINDINGS")
            self.findings = QListWidget()
            self.findings.setWordWrap(True)
            self.findings.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.findings.setMinimumHeight(120)
            vp = self.findings.viewport()
            vp.menu_target_at = self._finding_menu_target_at
            vp.menu_do = self._finding_menu_do
            lay.addWidget(self.findings)
            self.copy_b = button("Copy report", self.copy_report)
            self.copy_b.setProperty("aceCompact", True)
            lay.addWidget(self.copy_b)
            right.addWidget(box, 1)

            box, lay = card("PHONE")
            self.phone_switches = {}
            self.charge_pending = {}
            for key, words in PHONE_FLAGS:
                row = QHBoxLayout()
                sw = Switch() if Switch else QCheckBox()
                sw.setChecked(flag_on(win, key))
                sw.clicked.connect(lambda on=False, k=key: self.set_phone_flag(k, bool(on)))
                self.phone_switches[key] = sw
                row.addWidget(sw)
                row.addWidget(text(words, 12))
                row.addStretch(1)
                lay.addLayout(row)
            self.charge_label = text("", 11, muted=True)
            self.tether_label = text("", 11, muted=True)
            lay.addWidget(self.charge_label)
            from ops_agent import phone_charge
            self.below = phone_charge.load_below(getattr(win, "settings", {}))
            row = QHBoxLayout()
            self.below_label = text("", 11, muted=True)
            self.below_down = button("-5%", lambda: self.set_below(step_below(self.below, -BELOW_STEP)))
            self.below_up = button("+5%", lambda: self.set_below(step_below(self.below, BELOW_STEP)))
            row.addWidget(self.below_label, 1)
            steps = QHBoxLayout()
            steps.setProperty("aceCassette", True)
            steps.addWidget(self.below_down)
            steps.addWidget(self.below_up)
            row.addLayout(steps)
            lay.addLayout(row)
            lay.addWidget(self.tether_label)
            self.usb_tether_label = text("", 11, muted=True)     # a phone's USB tether, Android or iPhone
            lay.addWidget(self.usb_tether_label)
            self.service_states = {}                             # unit: state, from the last systemctl show
            self.service_note = ""                               # the last enable answer, until the next read
            self.service_label = text("", 11, muted=True)
            self.service_label.setWordWrap(True)
            lay.addWidget(self.service_label)
            right.addWidget(box)
            self.draw_phone()

            box, lay = card("RADIO SILENCE")
            row = QHBoxLayout()
            self.silence_switch = Switch() if Switch else QCheckBox()
            self.silence_switch.clicked.connect(lambda on=False: self.set_silence(bool(on)))
            row.addWidget(self.silence_switch)
            row.addWidget(text(SILENCE_LABEL, 12))
            row.addStretch(1)
            lay.addLayout(row)
            self.silence_label = text("Reading...", 11, muted=True)
            lay.addWidget(self.silence_label)
            self.silence = None
            left.insertWidget(left.count() - 1, box)

            box, lay = card("BENCHMARK")
            self.bench_b = button("Run benchmark (about 20 s)", self.start_benchmark)
            self.bench_b.setProperty("aceCompact", True)
            lay.addWidget(self.bench_b)
            self.bench_table = QTableWidget(0, 4)
            self.bench_table.setHorizontalHeaderLabels(["Test", "This run", "Previous", "Change"])
            self.bench_table.verticalHeader().setVisible(False)
            self.bench_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.bench_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.bench_table.setMinimumHeight(220)
            self.bench_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            lay.addWidget(self.bench_table)
            self.bench_note = text("Runs only when you press it. Close other programs first.", 11, muted=True)
            self.bench_note.setTextFormat(Qt.TextFormat.PlainText)
            lay.addWidget(self.bench_note)
            page.addWidget(box)
            self.status = text("", 11, muted=True)
            outer.addWidget(self.status)
            self.controls = [*self.profile_buttons.values(), *self.rule_buttons.values(), self.auto_switch,
                             self.bench_b, self.copy_b]

        # ---- running the controller off the screen's thread
        def run(self, tag, args, timeout):
            if tag in self.busy:
                return
            self.busy.add(tag)

            def work():
                try:
                    out = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
                    code, words = out.returncode, (out.stdout or "") + (out.stderr or "")
                    if (tag in ("report", "auto", "history") or tag.startswith("silence")) and out.stdout.strip().startswith(("{", "[")):
                        words = out.stdout
                    elif tag == "phone-services":
                        words = out.stdout
                except Exception as e:
                    code, words = 1, f"Error: {e}"
                self.signals.done.emit(tag, code, words)

            threading.Thread(target=work, daemon=True).start()

        def showEvent(self, event):
            super().showEvent(event)
            self.refresh()
            if not self.bench_running and (not self.history or self.history_error):
                self.bench_b.setEnabled(False)
                self.run("history", HISTORY_ARGS, 15)
            self.timer.start(REFRESH_MS)

        def hideEvent(self, event):
            super().hideEvent(event)
            self.timer.stop()

        def save_charge(self, key, value):
            """The service reads disk. A failed directory sync can leave either value visible."""
            from . import data
            try:
                saved = data.save_settings(dict(data.load_settings(), **{key: value}))
            except (OSError, ValueError, TypeError, RecursionError):
                saved = False
            if not saved:
                self.charge_pending[key] = value
                return False
            self.charge_pending.pop(key, None)
            win.settings[key] = value
            return True

        def set_phone_flag(self, key, on):
            if key == "iphone_charge_control":
                self.save_charge(key, on)
            else:
                setter = getattr(win, "set_flag", None)
                if callable(setter):
                    setter(key, on)
            if on and flag_on(win, key):
                self.offer_service(key)
            self.draw_phone()

        def offer_service(self, key):
            """Ask once to enable the switch's service. Nothing runs without a yes; a running or missing unit,
            or a window that cannot ask, is never offered."""
            unit = PHONE_SERVICES[key]
            state = self.service_states.get(unit)
            ask = getattr(win, "ask", None)
            if state in ("running", "missing") or not callable(ask) or ("phone-enable:" + key) in self.busy:
                return
            if not ask(enable_question(key)):
                self.service_note = f"{unit} left as it was."
                return
            self.service_note = f"Enabling {unit}..."
            self.run("phone-enable:" + key, enable_args(key), 120)

        def set_below(self, value):
            from ops_agent import phone_charge
            value = phone_charge.clamp_below(value)
            if self.save_charge("iphone_charge_below", value):
                self.below = value
            self.draw_phone()

        def draw_phone(self):
            key = "iphone_charge_control"
            charge_on = flag_on(win, key)
            self.phone_switches[key].setChecked(charge_on)
            if key in self.charge_pending:
                requested = "on" if self.charge_pending[key] else "off"
                self.charge_label.setText(f"Charge policy {requested} unconfirmed. Try the switch again.")
            else:
                self.charge_label.setText(charge_text(charge_on, charge_status() if charge_on else charge_restore_warning()))
            pending = self.charge_pending.get("iphone_charge_below")
            if pending is not None:
                self.below_label.setText(f"Threshold {pending}% unconfirmed. Adjust again from {self.below}%.")
            else:
                self.below_label.setText(below_text(self.below, charge_on))
            self.tether_label.setText(tether_text(flag_on(win, "tether_keeper"), *read_tether()))
            from . import usb_tether
            words = usb_tether.read_text()                       # read only; '' while no phone is on USB
            self.usb_tether_label.setText(words)
            self.usb_tether_label.setVisible(bool(words))
            lines = [self.service_note] if self.service_note else []
            for k, _ in PHONE_FLAGS:
                if flag_on(win, k):
                    line = service_text(k, self.service_states.get(PHONE_SERVICES[k]))
                    if line:
                        lines.append(line)
            self.service_label.setText("\n".join(lines))
            self.service_label.setVisible(bool(lines))

        def refresh(self):
            self.draw_phone()
            self.run("phone-services", SERVICE_ARGS, 10)
            self.run("report", REPORT_ARGS, 20)
            self.run("auto", AUTO_ARGS, 15)
            self.run("silence", SILENCE_ARGS, 15)

        def set_silence(self, on):
            if any(tag.startswith("silence:") for tag in self.busy):
                self.draw_silence()
                return
            win.silence_check = None
            self.silence_switch.setEnabled(False)
            self.draw_silence()                       # the switch follows the controller, not the click
            self.silence_label.setText("Switching radio silence " + ("on..." if on else "off..."))
            self.run("silence:" + ("on" if on else "off"), silence_args(on), 120)

        def toggle_silence(self):
            self.set_silence(not bool((self.silence or {}).get("engaged")))

        def draw_silence(self):
            self.silence_switch.setChecked(bool((self.silence or {}).get("engaged")))
            if self.silence is not None:
                self.silence_label.setText(silence_status_text(self.silence))

        # ---- actions (a driver script can call these)
        def set_profile(self, name):
            self.draw_auto()                          # the highlight follows the controller, not the click
            self.status.setText(f"Switching to {name}...")
            self.run("profile:" + name, profile_args(name), 40)

        def set_auto(self, on):
            self.run("rule", auto_switch_args(on), 15)

        def toggle_auto(self):
            if self.auto_switch.isEnabled():
                self.set_auto(not bool(((self.auto or {}).get("rule") or {}).get("enabled")))

        def set_rule(self, source, name):
            self.draw_auto()
            self.run("rule", auto_set_args(source, name), 15)

        def start_benchmark(self):
            if self.bench_running or self.too_old or "history" in self.busy:
                return
            self.bench_running = True
            self.bench_b.setEnabled(False)
            self.bench_note.setText("Starting...")
            win.activity.add("power benchmark started")

            def work():
                try:
                    code, out = run_bench_process(self.signals.progress.emit)
                except subprocess.TimeoutExpired:
                    code, out = 124, ""
                except Exception:
                    code, out = 1, ""
                self.signals.done.emit("bench", code, out)

            threading.Thread(target=work, daemon=True).start()

        def _finding_menu_target_at(self, pos):
            """A finding row: copy that finding, or copy the full report. The line is captured now."""
            r = self.findings.indexAt(pos).row()
            if not (0 <= r < self.findings.count()):
                return None
            self._finding_pick = self.findings.item(r).text()
            return ("power_finding", {"text": bool(self._finding_pick)})

        def _finding_menu_do(self, item_id):
            if item_id == "copy":
                win.copy_text(getattr(self, "_finding_pick", ""), "Finding copied.")
            elif item_id == "copy_report":
                self.copy_report()

        def copy_report(self):
            try:
                words = subprocess.run(TEXT_ARGS, text=True, capture_output=True, timeout=30).stdout
            except Exception as e:
                words = f"Could not read the report: {e}"
            QApplication.clipboard().setText(words)
            self.status.setText("The full report is on the clipboard.")

        def set_too_old(self, old):
            self.too_old = old
            self.banner.setVisible(old)
            for w in self.controls:
                w.setEnabled(not old and not (w is self.bench_b and (self.bench_running or "history" in self.busy))
                             and not (w is self.auto_switch and self.auto is None))

        # ---- answers
        def on_done(self, tag, code, words):
            self.busy.discard(tag)
            if tag in ("report", "auto"):
                got = parse_json(words) if code == 0 else None
                if not got:
                    if tag == "report":
                        self.report = None
                        self.draw_report()
                    else:
                        self.auto = None
                        self.steady.feed(None)
                        self.draw_auto()
                    if controller_too_old(words, expect_json=code == 0):
                        self.set_too_old(True)
                    return
                self.set_too_old(False)
                if tag == "report":
                    self.report = got
                    self.draw_report()
                else:
                    self.auto = got
                    self.draw_auto()
                    if self.steady.feed(got.get("source")) and (got.get("rule") or {}).get("enabled"):
                        self.run("apply", APPLY_ARGS, 60)
            elif tag == "phone-services":
                # A failed read is 'unknown' for every unit, worded plainly, never a guess that it runs.
                got = parse_services(words) if code == 0 else {}
                self.service_states = {u: got.get(u, "unknown") for u in PHONE_SERVICES.values()}
                self.draw_phone()
            elif tag.startswith("phone-enable:"):
                key = tag.split(":", 1)[1]
                self.service_note = enable_result(key, code, words)
                if code == 0 and hasattr(win, "activity"):
                    win.activity.add("enabled " + PHONE_SERVICES[key])
                self.run("phone-services", SERVICE_ARGS, 10)
                self.draw_phone()
            elif tag.startswith("profile:"):
                name = tag.split(":", 1)[1]
                self.status.setText(result_text(name, code == 0, words))
                if code == 0:
                    win.activity.add(f"power profile {name}")
                elif controller_too_old(words):
                    self.set_too_old(True)
                self.refresh()
            elif tag == "rule":
                if controller_too_old(words):
                    self.set_too_old(True)
                else:
                    self.status.setText(words.strip().splitlines()[0] if words.strip() else "")
                self.steady = SourceSteady()          # a rule just changed: apply it on the next steady reading
                self.refresh()
            elif tag == "apply":
                if words.strip():
                    self.status.setText(words.strip().splitlines()[-1])
                self.refresh()
            elif tag == "silence":
                self.silence = parse_json(words)
                win.silence_check = (time.monotonic(), bool((self.silence or {}).get("silent")))
                if self.silence is None:
                    self.silence_label.setText(silence_result_text(False, code, words)
                                               if controller_too_old(words, True) else silence_status_text(None))
                    self.silence_switch.setChecked(False)
                else:
                    self.draw_silence()
            elif tag.startswith("silence:"):
                self.silence_switch.setEnabled(True)
                on = tag.endswith(":on")
                self.silence_label.setText(silence_result_text(on, code, words))
                if code == 0:
                    win.activity.add("radio silence " + ("on" if on else "off"))
                self.run("silence", SILENCE_ARGS, 15)
            elif tag == "history":
                self.bench_b.setEnabled(not self.too_old and not self.bench_running)
                rows = parse_json(words, list) if code == 0 else None
                if rows is None or not all(valid_benchmark(row) and row.get("history_saved", True) for row in rows):
                    self.history_error = "Could not read benchmark history. Any previous results are cached."
                else:
                    self.history, self.history_error = rows, ""
                self.draw_bench()
            elif tag == "bench":
                self.bench_running = False
                self.bench_b.setEnabled(not self.too_old)
                entry = parse_json(words)
                if not valid_benchmark(entry):
                    message = "The benchmark timed out." if code == 124 else "No valid benchmark result received."
                    self.draw_bench(TOO_OLD if controller_too_old(words) else message)
                    return
                saved = entry.get("history_saved", code == 0)
                self.unsaved_bench = None if saved else entry
                if saved:
                    self.history.append(entry)
                self.draw_bench()
                win.activity.add("power benchmark finished" if saved else "power benchmark save unconfirmed")

        def draw_report(self):
            rows = reading_rows(self.report)
            for label in self.values:
                for part in (self.values[label], self.value_names[label]):
                    part.setVisible(label in dict(rows))
            for label, value in rows:
                self.values[label].setText(value if self.report is not None else "Reading unavailable")
            self.findings.clear()
            self.findings.addItems((self.report or {}).get("findings") or [])

        def draw_auto(self):
            a = self.auto or {}
            if self.auto is not None:
                self.now_label.setText(now_text(a))
                self.source_label.setText(source_words(a.get("source")) + ". " + NOT_KEPT)
            else:
                self.now_label.setText("Current profile unavailable.")
                self.source_label.setText("Power source unavailable.")
                self.rule_note.setText("Automatic rule unavailable.")
            self.auto_switch.setEnabled(self.auto is not None and not self.too_old)
            active = active_profile(a)
            for name, b in self.profile_buttons.items():
                b.setChecked(name == active)
            rule = a.get("rule") or {}
            self.auto_switch.setChecked(bool(rule.get("enabled")))
            for (source, name), b in self.rule_buttons.items():
                b.setChecked(rule.get(source) == name)       # choices can be set while the rule is off too
            if self.auto is not None:
                self.rule_note.setText(rule_text(a))

        def draw_bench(self, message=""):
            runs = self.history[-2:]
            if self.unsaved_bench:
                runs.append(self.unsaved_bench)
            latest = runs[-1] if runs else None
            previous = runs[-2] if len(runs) > 1 else None
            rows = bench_rows(latest, previous) if latest else []
            self.bench_table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, words in enumerate(row):
                    self.bench_table.setItem(r, c, QTableWidgetItem(words))
            if message and latest:
                message += " Showing the previous result."
            notes = [message, self.history_error]
            if self.unsaved_bench:
                notes.append("Save unconfirmed. This result is only shown here and may be lost on close.")
            notes.extend(bench_notes(latest))
            self.bench_note.setText("\n".join(filter(None, notes)) or "No saved benchmarks yet.")

    page = Page()
    win.power_page = page
    return page

