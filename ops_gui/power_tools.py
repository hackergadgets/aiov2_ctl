"""
The Power tab: how the uConsole is set up for speed and battery, through `aiov2_ctl --power-report`,
`--power-profile`, `--power-auto` and `--benchmark` (one backend with the CLI: every reading, decision and change
is the controller's; this file only words and draws it).

It reads every five seconds while it is showing. Changing a profile goes through `sudo -n` like the other
privileged controls. Nothing here stops a service, switches a rail or sets anything at boot. The helpers at the
top are pure so they can be tested without Qt.
"""
import json
import subprocess
import threading

TAB = "Power"
NA = "not available on this unit"
PROFILES = ("performance", "balanced", "battery")
PROFILE_LINES = {
    "performance": "Fastest. Holds the top speed and uses the most power.",
    "balanced": "Speeds up when needed and slows down when idle.",
    "battery": "Holds the processor at its lowest speed and turns Wi-Fi power save on.",
}
REPORT_ARGS = ["aiov2_ctl", "--power-report", "--json"]
TEXT_ARGS = ["aiov2_ctl", "--power-report"]
AUTO_ARGS = ["aiov2_ctl", "--power-auto", "status", "--json"]
APPLY_ARGS = ["aiov2_ctl", "--power-auto", "apply"]
BENCH_ARGS = ["aiov2_ctl", "--benchmark", "all", "--json"]
HISTORY_ARGS = ["aiov2_ctl", "--benchmark", "history", "--json"]
REFRESH_MS = 5000
NOT_KEPT = "Profiles last until the next reboot."
WHO = "The rule is applied while this app or the tray is running, not by a system service."


def profile_args(name):
    return ["sudo", "-n", "aiov2_ctl", "--power-profile", name]


def auto_switch_args(on):
    return ["aiov2_ctl", "--power-auto", "on" if on else "off"]


def auto_set_args(source, name):
    return ["aiov2_ctl", "--power-auto", "set", f"{source}={name}"]


def parse_json(text, kind=dict):
    try:
        got = json.loads(text or "")
    except ValueError:
        return None
    return got if isinstance(got, kind) else None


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
        state = bat.get("status") or NA
        battery = (f"{_na(bat.get('percent'), '{}%')}  {_na(bat.get('volts'), '{:.2f} V')}  "
                   f"{_na(bat.get('amps'), '{:.2f} A')}  {_na(bat.get('watts'), '{:.2f} W')}  {state}")
        wear = NA if bat.get("wear_percent") is None else f"{bat['wear_percent']}% worn, health {_na(bat.get('health'))}"
    else:
        battery = wear = NA
    rails = r.get("rails")
    return [
        ("Governor", _na(cpu.get("governor"))),
        ("CPU now", _mhz(cpu.get("cur_khz"))),
        ("CPU range", f"{_mhz(cpu.get('min_khz'))} to {_mhz(cpu.get('max_khz'))}"),
        ("Temperature", _na(r.get("temperature_c"), "{:.1f} C")),
        ("Throttling", throttle),
        ("Battery", battery),
        ("Battery wear", wear),
        ("Charge limit", _na(bat.get("charge_limit_a"), "{:.2f} A")),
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
    if "password" in out.lower() or "sudo" in out.lower() and "required" in out.lower():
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


def bench_rows(latest, previous=None):
    """(test, this run, previous run, change) rows for the comparison table. Higher is better for all."""
    rows = []
    for label, test, key, unit in BENCH_ROWS:
        now, before = _score(latest, test, key), _score(previous, test, key)
        change = ""
        if now is not None and before:
            change = f"{(now - before) / before * 100:+.0f}%"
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
        except ValueError:
            throttled = 0
        if throttled:
            notes.append(f"{name}: the device was throttled by the end, so this result is lower than it could be.")
        before = r.get("before") or {}
        if before.get("temperature_c") is not None and after.get("temperature_c") is not None:
            notes.append(f"{name}: {before['temperature_c']:.1f} C to {after['temperature_c']:.1f} C"
                         + (f", drawing {after['battery_watts']:.2f} W from the battery"
                            if after.get("battery_watts") is not None else ""))
    return notes


def build_panel(win):
    from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QPushButton,
                                 QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
                                 QAbstractItemView, QHeaderView)

    class Signals(QObject):
        done = pyqtSignal(str, int, str)
        progress = pyqtSignal(str)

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

    def button(text, slot, checkable=False):
        b = QPushButton(text)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setCheckable(checkable)
        b.clicked.connect(lambda _=False: slot())
        return b

    def note_label(text=""):
        lab = QLabel(text)
        lab.setWordWrap(True)
        lab.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
        return lab

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.report, self.auto, self.history = None, None, []
            self.bench_running, self.busy = False, set()
            self.last_message = ""
            self.steady = SourceSteady()
            self.signals = Signals()
            self.signals.done.connect(self.on_done)
            self.signals.progress.connect(lambda t: self.bench_note.setText(t))
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh)

            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            body = QWidget()
            scroll.setWidget(body)
            outer.addWidget(scroll)
            cols = QHBoxLayout(body)
            left, right = QVBoxLayout(), QVBoxLayout()
            cols.addLayout(left, 1)
            cols.addLayout(right, 1)

            # Now: the mode in force, and three buttons to change it by hand
            box, lay = card("NOW")
            self.now_label = QLabel("Reading...")
            self.now_label.setWordWrap(True)
            self.now_label.setStyleSheet("font-size: 15pt; font-weight: bold;")
            self.source_label = note_label("")
            lay.addWidget(self.now_label)
            lay.addWidget(self.source_label)
            row = QHBoxLayout()
            self.profile_buttons = {}
            for name in PROFILES:
                b = button(name.capitalize(), lambda n=name: self.set_profile(n), checkable=True)
                self.profile_buttons[name] = b
                row.addWidget(b)
            lay.addLayout(row)
            self.profile_note = note_label(NOT_KEPT)
            lay.addWidget(self.profile_note)
            left.addWidget(box)

            # Automatically: the rule that picks the mode
            box, lay = card("AUTOMATICALLY")
            self.auto_switch = button("Rule off", self.toggle_auto, checkable=True)
            lay.addWidget(self.auto_switch)
            self.rule_buttons = {}
            for source, title in (("battery", "On battery"), ("charging", "On charge")):
                lay.addWidget(QLabel(title))
                seg = QHBoxLayout()
                seg.setSpacing(0)
                for name in PROFILES:
                    b = button(name.capitalize(), lambda s=source, n=name: self.set_rule(s, n), checkable=True)
                    self.rule_buttons[(source, name)] = b
                    seg.addWidget(b)
                lay.addLayout(seg)
            grid = QGridLayout()
            for i, name in enumerate(PROFILES):
                head = QLabel(name.capitalize())
                head.setStyleSheet("font-weight: bold;")
                grid.addWidget(head, i, 0)
                grid.addWidget(note_label(PROFILE_LINES[name]), i, 1)
            lay.addLayout(grid)
            self.rule_note = note_label("")
            lay.addWidget(self.rule_note)
            left.addWidget(box)

            box, lay = card("FINDINGS")
            self.findings = QListWidget()
            self.findings.setWordWrap(True)
            self.findings.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            lay.addWidget(self.findings)
            self.copy_b = button("Copy report", self.copy_report)
            lay.addWidget(self.copy_b)
            left.addWidget(box, 1)

            box, lay = card("READINGS")
            self.grid = QGridLayout()
            self.values = {}
            for i, (label, _) in enumerate(reading_rows({})):
                self.grid.addWidget(QLabel(label), i, 0)
                v = QLabel(NA)
                v.setWordWrap(True)
                self.values[label] = v
                self.grid.addWidget(v, i, 1)
            lay.addLayout(self.grid)
            right.addWidget(box)

            box, lay = card("BENCHMARK")
            self.bench_b = button("Run benchmark (about 20 s)", self.start_benchmark)
            lay.addWidget(self.bench_b)
            self.bench_table = QTableWidget(0, 4)
            self.bench_table.setHorizontalHeaderLabels(["Test", "This run", "Previous", "Change"])
            self.bench_table.verticalHeader().setVisible(False)
            self.bench_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            self.bench_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.bench_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            lay.addWidget(self.bench_table)
            self.bench_note = note_label("Runs only when you press it. Close other programs first.")
            lay.addWidget(self.bench_note)
            right.addWidget(box, 1)
            self.status = note_label("")
            outer.addWidget(self.status)

        # ---- running the controller off the screen's thread
        def run(self, tag, args, timeout):
            if tag in self.busy:
                return
            self.busy.add(tag)

            def work():
                try:
                    out = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
                    code, text = out.returncode, (out.stdout or "") if tag in ("report", "auto", "history", "bench") \
                        else ((out.stdout or "") + (out.stderr or ""))
                except Exception as e:
                    code, text = 1, f"Error: {e}"
                self.signals.done.emit(tag, code, text)

            threading.Thread(target=work, daemon=True).start()

        def showEvent(self, event):
            super().showEvent(event)
            self.refresh()
            if not self.history:
                self.run("history", HISTORY_ARGS, 15)
            self.timer.start(REFRESH_MS)

        def hideEvent(self, event):
            super().hideEvent(event)
            self.timer.stop()

        def refresh(self):
            self.run("report", REPORT_ARGS, 20)
            self.run("auto", AUTO_ARGS, 15)

        # ---- actions (a driver script can call these)
        def set_profile(self, name):
            self.status.setText(f"Switching to {name}...")
            self.run("profile:" + name, profile_args(name), 40)

        def toggle_auto(self):
            on = not bool(((self.auto or {}).get("rule") or {}).get("enabled"))
            self.run("rule", auto_switch_args(on), 15)

        def set_rule(self, source, name):
            self.run("rule", auto_set_args(source, name), 15)

        def start_benchmark(self):
            if self.bench_running:
                return
            self.bench_running = True
            self.bench_b.setEnabled(False)
            self.bench_note.setText("Starting...")
            win.activity.add("power benchmark started")

            def work():
                try:
                    proc = subprocess.Popen(BENCH_ARGS, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    for line in proc.stderr:
                        self.signals.progress.emit(line.strip())
                    out = proc.stdout.read()
                    code = proc.wait(timeout=300)
                except Exception as e:
                    code, out = 1, f"Error: {e}"
                self.signals.done.emit("bench", code, out)

            threading.Thread(target=work, daemon=True).start()

        def copy_report(self):
            try:
                text = subprocess.run(TEXT_ARGS, text=True, capture_output=True, timeout=30).stdout
            except Exception as e:
                text = f"Could not read the report: {e}"
            QApplication.clipboard().setText(text)
            self.status.setText("The full report is on the clipboard.")

        # ---- answers
        def on_done(self, tag, code, text):
            self.busy.discard(tag)
            if tag == "report":
                got = parse_json(text)
                if got is not None:
                    self.report = got
                    self.draw_report()
            elif tag == "auto":
                got = parse_json(text)
                if got is not None:
                    self.auto = got
                    self.draw_auto()
                    if self.steady.feed(got.get("source")) and (got.get("rule") or {}).get("enabled"):
                        self.run("apply", APPLY_ARGS, 60)
            elif tag.startswith("profile:"):
                name = tag.split(":", 1)[1]
                self.last_message = result_text(name, code == 0, text)
                self.status.setText(self.last_message)
                if code == 0:
                    win.activity.add(f"power profile {name}")
                self.refresh()
            elif tag == "rule":
                self.status.setText(text.strip().splitlines()[0] if text.strip() else "")
                self.steady = SourceSteady()          # a rule just changed: apply it on the next steady reading
                self.refresh()
            elif tag == "apply":
                if text.strip():
                    self.status.setText(text.strip().splitlines()[-1])
                self.refresh()
            elif tag == "history":
                self.history = parse_json(text, list) or []
                self.draw_bench()
            elif tag == "bench":
                self.bench_running = False
                self.bench_b.setEnabled(True)
                entry = parse_json(text)
                if entry is None:
                    self.bench_note.setText("The benchmark did not finish: " + (text.strip() or "no answer"))
                else:
                    self.history.append(entry)
                    self.draw_bench()
                    win.activity.add("power benchmark finished")

        def draw_report(self):
            for label, value in reading_rows(self.report):
                self.values[label].setText(value)
            self.findings.clear()
            self.findings.addItems((self.report or {}).get("findings") or [])

        def draw_auto(self):
            a = self.auto or {}
            self.now_label.setText(now_text(a))
            self.source_label.setText(source_words(a.get("source")) + ". " + NOT_KEPT)
            active = active_profile(a)
            for name, b in self.profile_buttons.items():
                b.setChecked(name == active)
            rule = a.get("rule") or {}
            self.auto_switch.setChecked(bool(rule.get("enabled")))
            self.auto_switch.setText("Rule on" if rule.get("enabled") else "Rule off")
            for (source, name), b in self.rule_buttons.items():
                b.setChecked(rule.get(source) == name)       # choices can be set while the rule is off too
            self.rule_note.setText(rule_text(a))

        def draw_bench(self):
            latest = self.history[-1] if self.history else None
            previous = self.history[-2] if len(self.history) > 1 else None
            rows = bench_rows(latest, previous) if latest else []
            self.bench_table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, text in enumerate(row):
                    self.bench_table.setItem(r, c, QTableWidgetItem(text))
            if latest:
                self.bench_note.setText("\n".join(bench_notes(latest)))

    page = Page()
    win.power_page = page
    return page

