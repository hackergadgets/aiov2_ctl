"""The Room check page in Tools (#475): walks a person through the steps and ends with a private report.

It owns no radio. It drives the Wi-Fi survey and the Bluetooth scan through their own pages, runs the Occupancy sweep
under the same dongle lock, and asks the usual question before a rail is switched on. What the readings mean is
decided in ops_agent.room_sweep. Everything slow runs on a thread.
"""
import json
import os
import shutil
import subprocess
import threading
import time

from ops_agent import dongles, occupancy, room_sweep as rs
from ops_agent.files_store import Denied, FilesStore

from . import net_panel, reports, sense

RAIL_WAIT = 30              # seconds a radio is given to appear after its rail was switched on here
WHO = "The room check"
NO_SDR = "No SDR receiver is plugged in or switched on."
MARKS = {"todo": "", "done": "  done", "skipped": "  skipped"}


def looks_path():
    return os.path.join(reports.state_dir(), "room_looks.json")


def load_looks(path=None):
    try:
        with open(path or looks_path(), encoding="utf-8") as f:
            return rs.clean_looks(json.load(f))
    except (OSError, ValueError, RecursionError):
        return []


def keep_look(look, path=None):
    """Add a look to the private file. The file is read again first, so Clear local data is respected."""
    from .bt_memory import write_private
    path = path or looks_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    looks = rs.clean_looks(load_looks(path) + [look])
    return looks, write_private(path, rs.looks_text(looks))


def take_look(where, begin=lambda rec: None, say=lambda text: None, recorder=occupancy.Recorder,
              lock=occupancy.take_lock, present=dongles.present, patience=0.0):
    """(look, '') or (None, why). Runs on a thread: a few short receive-only passes over each band."""
    if not present():
        return None, NO_SDR
    until = time.monotonic() + patience             # our own sweep, stopped a moment ago, is still letting go
    while True:
        try:
            held = lock()
            break
        except OSError:
            if time.monotonic() >= until:
                return None, "The SDR is in use by another screen. Stop it there, then try again."
            time.sleep(0.1)
    sessions = {}
    try:
        for key in rs.SWEEP_BANDS:
            name, lo, hi, width, gain = occupancy.BANDS[key]
            say(f"Sweeping {name}. Keep the uConsole still.")
            session = occupancy.Session(lo, hi, width, name=name, gain=gain)
            rec = recorder(session, interval=1)
            if begin(rec) is False:
                return None, "Stopped."
            rec.record(passes=rs.SWEEP_PASSES)
            sessions[key] = session
    except Exception as exc:                        # rtl_power or the receiver: say so, nothing half read is kept
        return None, f"The SDR sweep did not work: {exc}"
    finally:
        os.close(held)
    look = rs.make_look(sessions, where)
    return (look, "") if look["bands"] else (None, "The sweep read nothing.")


def read_neighbours(run=subprocess.run):
    """(rows, '') or (None, why): what the system already knows. Nothing is sent."""
    try:
        out = run(net_panel.NEIGH_ARGS, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"Could not read the network's devices: {exc}"
    text = out.stdout or out.stderr
    wrong = net_panel.error_line(text)
    if wrong or out.returncode:
        return None, wrong or "Could not read the network's devices."
    return net_panel.parse_json_list(text), ""


def save_report(text, now=None, store=None):
    """The file name in Files > notes, readable by its owner only."""
    store = store or FilesStore()
    os.makedirs(store.root_of("notes")[0], mode=0o700, exist_ok=True)
    return store.write_note(time.strftime("room-check-%Y%m%d-%H%M%S", time.localtime(now)), text)


def count_text(n, what="worth a look"):
    return f"{n} {what}." if n else f"None {what}."


def build(win):
    from PyQt6.QtCore import Qt, QTimer, pyqtSignal
    from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                                 QScrollArea, QVBoxLayout, QWidget)

    def words(text="", size=12, bold=False):
        lab = QLabel(text)
        lab.setTextFormat(Qt.TextFormat.PlainText)
        lab.setWordWrap(True)
        lab.setStyleSheet(f"font-size: {size}pt;" + (" font-weight: bold;" if bold else ""))
        return lab

    def press(text, slot):
        b = QPushButton(text)
        b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        b.setStyleSheet("font-size: 13pt;")
        b.clicked.connect(lambda _=False: slot())
        return b

    class Page(QWidget):
        told = pyqtSignal(int, object, object)      # run number, slot, result
        aside = pyqtSignal(object, object)          # slot, result: file work that is no part of a step
        saying = pyqtSignal(int, str)

        def __init__(self):
            super().__init__()
            self.sweep, self.walk = rs.Sweep(), rs.Walk()
            self.run, self.busy, self.step = 0, "", "wifi"
            self.own = {"wifi": False, "bt": False}     # scans this page started, so only those are stopped
            self.legs, self.until, self.began = list(rs.LEGS), 0.0, 0.0
            self.rail_at, self.looks, self.recorder, self.where, self.last_bt = 0.0, [], None, "", None
            self.told.connect(self.on_told)
            self.aside.connect(lambda then, result: then(result))
            self.saying.connect(lambda run, text: run == self.run and self.status.setText(text))
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(4, 4, 4, 4)
            lay.setSpacing(6)
            lay.addWidget(words("Check a room one step at a time. It only listens. It points out things worth a look and "
                                "cannot show that a room is clear."))
            row = QHBoxLayout()
            row.setSpacing(10)
            side = QVBoxLayout()
            side.setSpacing(4)
            self.steps = {}
            for key in rs.STEP_KEYS:
                b = press(rs.TITLES[key], lambda k=key: self.pick(k))
                b.setCheckable(True)
                self.steps[key] = b
                side.addWidget(b)
            side.addStretch(1)
            row.addLayout(side, 2)
            box = QFrame()
            box.setObjectName("card")
            v = QVBoxLayout(box)
            v.setContentsMargins(12, 8, 12, 8)
            v.setSpacing(6)
            self.title, self.text, self.status = words(size=15, bold=True), words(size=13), words(size=13, bold=True)
            for w in (self.title, self.text, self.status):
                v.addWidget(w)
            self.against = QComboBox()
            self.against.setAccessibleName("Compare with")
            self.against.setStyleSheet("font-size: 13pt;")
            v.addWidget(self.against)
            v.addStretch(1)
            buttons = QHBoxLayout()
            self.go = press("Start", self.start)
            self.other = press("Look in another room first", lambda: self.start_look(True))
            self.halt = press("Stop", self.stop)
            self.pass_by = press("Skip this step", self.skip)
            for b in (self.go, self.other, self.halt, self.pass_by):
                buttons.addWidget(b)
            v.addLayout(buttons)
            row.addWidget(box, 5)
            lay.addLayout(row)
            self.found_box = QFrame()
            self.found_box.setObjectName("card")
            self.found = QVBoxLayout(self.found_box)
            lay.addWidget(self.found_box)
            end = QHBoxLayout()
            self.show_b = press("Show report", self.show_report)
            self.save_b = press("Save report", self.save)
            self.again = press("Start again", self.reset)
            for b in (self.show_b, self.save_b, self.again):
                end.addWidget(b)
            end.addStretch(1)
            lay.addLayout(end)
            self.saved = words("The report never holds an address. A name goes in only if you tick it.")
            lay.addWidget(self.saved)
            self.paper = QPlainTextEdit()               # keeps the arrows while there is more to read
            self.paper.setReadOnly(True)
            self.paper.setAccessibleName("Room check report")
            self.paper.setStyleSheet("font-size: 12pt;")
            self.paper.setMinimumHeight(300)
            self.paper.hide()
            lay.addWidget(self.paper)
            lay.addStretch(1)
            self.fill_found()
            self.pick("wifi")

        # ---- threads: a result that belongs to a stopped run is dropped
        def work(self, busy, task, then):
            self.busy, run = busy, self.run
            self.sync()

            def body():
                try:
                    result = task()
                except Exception as exc:                # shown on the page instead of dying quietly on a thread
                    result = exc
                try:
                    self.told.emit(run, then, result)
                except RuntimeError:
                    pass                                # the window closed
            threading.Thread(target=body, daemon=True).start()

        def on_told(self, run, then, result):
            if run != self.run:
                return
            self.busy = ""
            if isinstance(result, Exception):
                self.status.setText(f"That did not work: {result}")
            else:
                then(result)
            self.sync()

        def showEvent(self, event):
            super().showEvent(event)
            if not self.busy:
                self.read_looks()

        def read_looks(self):
            def body():
                looks = load_looks()
                try:
                    self.aside.emit(self.use_looks, looks)
                except RuntimeError:
                    pass
            threading.Thread(target=body, daemon=True).start()

        def use_looks(self, looks):
            self.looks = looks
            keep = self.against.currentData()
            self.against.clear()
            for look in reversed(looks):
                when = time.strftime("%d %b %H:%M", time.localtime(look["t"]))
                self.against.addItem(f"Compare with {look['where']}, {when}", look["t"])
            self.against.addItem("Do not compare", None)
            at = self.against.findData(keep) if keep else 0
            self.against.setCurrentIndex(max(0, at))

        # ---- what is showing
        def pick(self, key):
            if self.busy:
                key = self.step
            elif key != self.step and self.step == "bt":
                self.release("bt")
                self.legs = list(rs.LEGS)
            self.step = key
            self.title.setText(rs.TITLES[key])
            self.text.setText(next(text for k, _t, text in rs.STEPS if k == key))
            state, note = self.sweep.state[key]
            if not self.busy:
                self.status.setText(note)
            self.sync()

        def sync(self):
            key, busy = self.step, bool(self.busy)
            for k, b in self.steps.items():
                state = self.sweep.state[k][0]
                b.setText(f"{rs.STEP_KEYS.index(k) + 1}. {rs.TITLES[k]}{MARKS[state]}")
                b.setChecked(k == key)
            leg = self.legs[0] if self.legs else "in"
            text = {"bt": {"in": "Listen in the room", "out": "I am outside", "back": "I am back"}[leg],
                    "trackers": "Do the Bluetooth walk", "radio": "Look in this room"}.get(key, "Start")
            again = self.sweep.state[key][0] != "todo" and not (key == "bt" and leg != "in")
            self.go.setText(text + (" again" if again and key != "trackers" else ""))
            focus = self.focusWidget()
            had = focus in (self.go, self.other, self.halt, self.pass_by) and focus.hasFocus()
            self.go.setVisible(not busy)
            self.pass_by.setVisible(not busy)
            self.halt.setVisible(busy)
            self.other.setVisible(key == "radio" and not busy)
            self.against.setVisible(key == "radio" and not busy)
            if had and not focus.isVisible():           # keep the D-pad where the person left it
                (self.halt if busy else self.go).setFocus()

        def finish(self, step, note, findings=()):
            self.sweep.done(step, note, findings)
            self.move_on(step)

        def leave_out(self, step, why):
            self.sweep.skip(step, why)
            if step == "bt":
                self.sweep.skip("trackers", "It needs the Bluetooth walk.")
            self.move_on(step)

        def move_on(self, step):
            self.fill_found()
            note = self.sweep.state[step][1]
            following = self.sweep.next()
            if following is None:
                self.pick(step)
                self.status.setText(f"{note} Every step has been done or skipped: read or save the report below.")
                self.show_b.setFocus()
                return
            self.pick(following)
            self.status.setText(f"{rs.TITLES[step]}: {note} Next: {rs.TITLES[following]}.")

        def fill_found(self):
            while self.found.count():
                item = self.found.takeAt(0).widget()
                if item is not None:
                    item.hide()
                    item.deleteLater()
            self.write_paper()
            rows = self.sweep.findings()
            self.found_box.setVisible(bool(rows))
            for step, i, f in rows:
                level = f" ({f['strength']:.0f} dBm)" if f["strength"] is not None else ""
                self.found.addWidget(words(f"{f['what']}{level}", 13, True))
                self.found.addWidget(words(f["why"]))
                if f["name"]:
                    tick = QCheckBox(f'Put its name "{f["name"]}" in the report')
                    tick.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                    tick.setStyleSheet("font-size: 12pt;")
                    tick.setChecked((step, i) in self.sweep.named)
                    tick.toggled.connect(lambda on, s=step, n=i: self.tick_name(s, n, on))
                    self.found.addWidget(tick)

        # ---- running a step
        def ready(self, rail, there, missing):
            """True when the step can start. Asks for the rail; a step without its hardware is skipped and says so."""
            said = win.offer_rail(WHO, rail)
            if said:
                if win.rail_busy:
                    self.rail_at = time.time()
                    self.status.setText(said)
                else:
                    self.leave_out(self.step, said)
                return False
            if there():
                return True
            if time.time() - self.rail_at < RAIL_WAIT:
                self.status.setText("The rail is on and the radio is still starting. Press again in a few seconds.")
            else:
                self.leave_out(self.step, missing)
            return False

        def start(self):
            if not self.busy:
                {"wifi": self.start_wifi, "bt": self.start_leg, "trackers": lambda: self.pick("bt"),
                 "radio": lambda: self.start_look(False), "wired": self.start_wired}[self.step]()

        def skip(self):
            if not self.busy:
                self.release(self.step)
                self.legs = list(rs.LEGS)
                self.leave_out(self.step, "You skipped it.")

        def stop(self):
            """Stop what is running and leave the step to be done again."""
            self.timer.stop()
            self.run += 1
            self.busy = ""
            if self.recorder is not None:
                self.recorder.stop()
            for key in self.own:
                self.release(key)
            self.legs = list(rs.LEGS)
            self.pick(self.step)
            self.status.setText("Stopped. Start this step again, or skip it.")

        def scan_page(self, key):
            return (win.pages.get("Bluetooth") if key == "bt"
                    else getattr(getattr(win, "wifi_panel", None), "survey", None))

        def running(self, key):
            page = self.scan_page(key)
            return bool(page is not None and (page.feed or getattr(page, "waiting", 0)))

        def begin_scan(self, key):
            """Use the scan that is running, or start one through its own page and its own questions."""
            if self.running(key):
                return True
            page = self.scan_page(key)
            page.start()
            if self.running(key):
                self.own[key] = True
                return True
            self.status.setText(" ".join(t for t in (page.state.text(), page.detail.text()) if t))
            return False

        def release(self, key):
            if self.own.get(key):
                self.own[key] = False
                if self.running(key):
                    self.scan_page(key).stop()

        def start_wifi(self):
            if self.ready("USB", lambda: self.scan_page("wifi") is not None and sense.air_available(),
                          "The internal Wi-Fi card is not there.") and self.begin_scan("wifi"):
                self.run_for("wifi")

        def start_leg(self):
            from . import bt_panel
            if not self.ready("USB", lambda: self.scan_page("bt") is not None and bt_panel.adapter_available(),
                              "The internal Bluetooth radio is not there."):
                return
            if self.legs == list(rs.LEGS):
                self.walk = rs.Walk()
            if self.begin_scan("bt"):
                self.walk.start(self.legs[0], time.time())
                self.run_for("bt")

        def run_for(self, busy):
            self.busy, self.began = busy, time.time()
            self.until = self.began + rs.LEG_SECONDS
            self.timer.start(1000)
            self.sync()
            self.tick()

        def tick(self):
            now, key = time.time(), self.busy
            if key not in self.own:
                self.timer.stop()
                return
            page = self.scan_page(key)
            if not self.running(key):
                self.stop()
                self.status.setText(f"The {'Bluetooth scan' if key == 'bt' else 'Wi-Fi survey'} stopped early. "
                                    "Start this step again, or skip it.")
                return
            if key == "bt" and page.last_snap is not self.last_bt:
                self.last_bt = page.last_snap
                self.walk.feed(page.last_snap)
            left = int(self.until - now)
            if left > 0:
                where = {"in": "Stay in the room", "out": "Stay outside, well away from the room",
                         "back": "Stay in the room"}[self.legs[0]] if key == "bt" else "Stay in the room"
                self.status.setText(f"Listening. {where}: {left} s left.")
                return
            self.timer.stop()
            self.wifi_heard(page) if key == "wifi" else self.leg_done(page)

        def wifi_heard(self, page):
            snap = page.last_snap
            devices = rs.wifi_devices(snap, self.began) if snap and snap.get("t", 0) >= self.began else []
            self.release("wifi")
            if not devices:
                self.busy = ""
                self.status.setText("Nothing was heard, not even a network. Start this step again, or skip it.")
                self.sync()
                return
            many = len({d["mac"] for d in devices})
            self.work("wifi", lambda: rs.camera_findings("wifi", devices, "heard on Wi-Fi"),
                      lambda found: self.finish("wifi", f"{many} addresses heard. "
                                                + count_text(len(found), "from a camera maker"), found))

        def leg_done(self, page):
            self.busy = ""
            leg = self.legs.pop(0)
            if self.legs:
                self.sync()
                self.status.setText("Now walk out, well away from the room, and press I am outside." if leg == "in" else
                                    "Now go back to where you started and press I am back.")
                self.go.setFocus()
                return
            self.legs = list(rs.LEGS)
            self.release("bt")
            mine = page.memory.is_mine
            found, tags = rs.walk_findings(self.walk, mine), rs.tracker_findings(self.walk, mine)
            self.sweep.done("trackers", count_text(len(tags), "away from their owner"), tags)
            note = (f"{len(self.walk.devices)} addresses heard. " + count_text(len(found), "stayed in or near the room")
                    if self.walk.complete() else
                    "Nothing was heard on one part of the walk, so nothing could be compared.")
            self.finish("bt", note, found)

        def start_look(self, elsewhere):
            if self.busy or not self.ready("SDR", lambda: bool(shutil.which("rtl_power")),
                                           f"rtl_power is not installed ({occupancy.INSTALL_HINT})."):
                return
            where = "another room" if elsewhere else "an earlier room check"
            run, stopped = self.run, lambda: self.run
            other = next((x for x in self.looks if x["t"] == self.against.currentData()), None)

            def begin(rec):
                self.recorder = rec
                return stopped() == run                 # Stop pressed between two bands

            def task():
                look, why = take_look(where, begin, lambda text: self.saying.emit(run, text), patience=5.0)
                if look is None or stopped() != run:
                    return None, why or "Stopped.", None, True
                return (look, "", *keep_look(look))

            def then(result):
                look, why, looks, kept = result
                self.recorder = None
                if look is None:
                    if why == NO_SDR and time.time() - self.rail_at >= RAIL_WAIT:
                        self.leave_out("radio", why)
                    else:
                        self.status.setText(why + " Try again, or skip this step.")
                    return
                self.use_looks(looks)
                lost = "" if kept else " It could not be saved for another time."
                if elsewhere:
                    self.against.setCurrentIndex(max(0, self.against.findData(look["t"])))
                    self.status.setText(f"That look is ready to compare with.{lost} Go to the room you are checking and "
                                        "press Look in this room.")
                    return
                found = rs.carrier_findings(look, other)
                self.finish("radio", (f"Compared with {other['where']}. " + count_text(len(found), "stood out") if other else
                                      "No other look to compare with, so nothing was picked out. This one is kept for "
                                      "next time.") + lost, found)

            self.status.setText("Starting the sweep.")
            self.work("radio", task, then)

        def start_wired(self):
            def task():
                rows, why = read_neighbours()
                return rows, why, rs.wired_findings(rows)

            def then(result):
                rows, why, found = result
                if rows is None:
                    self.status.setText(why + " Try again, or skip this step.")
                elif not rows:
                    self.leave_out("wired", "This uConsole knows no devices on a network. Join the room's network first.")
                else:
                    many = f"{len(rows)} device{'s' if len(rows) != 1 else ''}"
                    self.finish("wired", f"{many} known. " + count_text(len(found), "from a camera maker") + " " + rs.WIRED_LIMIT, found)

            self.work("wired", task, then)

        # ---- the end
        def show_report(self):
            on = self.paper.isHidden()
            self.paper.setVisible(on)
            self.show_b.setText("Hide report" if on else "Show report")
            self.write_paper()
            if on:                                      # once it has its place, bring it into view
                QTimer.singleShot(50, self.go_to_paper)

        def go_to_paper(self):
            if not self.paper.isVisible():
                return
            getattr(win, "nav_to", lambda w: w.setFocus())(self.paper)
            area = self.parentWidget()
            while area is not None and not isinstance(area, QScrollArea):
                area = area.parentWidget()
            if area is not None:                        # the report is the last thing on the page
                area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())

        def write_paper(self):
            if not self.paper.isHidden():
                self.paper.setPlainText(self.sweep.report())

        def tick_name(self, step, index, on):
            self.sweep.name(step, index, on)
            self.write_paper()

        def save(self):
            text = self.sweep.report()

            def body():
                try:
                    said = f"Saved privately in Files, notes: {save_report(text)}"
                except (OSError, Denied) as exc:
                    said = f"The report could not be saved: {exc}"
                try:
                    self.aside.emit(self.saved.setText, said)
                except RuntimeError:
                    pass
            threading.Thread(target=body, daemon=True).start()

        def reset(self):
            self.stop()
            self.sweep, self.walk = rs.Sweep(), rs.Walk()
            self.fill_found()
            self.pick("wifi")
            self.saved.setText("The report never holds an address. A name goes in only if you tick it.")

    return Page()
