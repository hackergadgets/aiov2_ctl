"""The guided kit test (#556): checks each part of the uConsole on a timer while showing the page it belongs to.

It uses the tour's window, but moves on by itself. Results go to one private file that the debug report includes.
Nobody has to do anything while it runs, unless they chose to be guided: then it says what to press, waits for it, and
does it itself when asked or after HANDS_S. Rails are only switched after the one question start() asks, and every rail
switched on here is put back however the test ends. Nothing transmits: the LoRa radio is powered without starting the
mesh service, and is only asked who it is."""
import hashlib
import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ops_agent import narrate

from . import data, device_check, kit_face, reports, together_check

LOW_BATTERY = 15
FILE = "kit-test.json"
WORDS = {"pass": "Passed", "fail": "Failed", "skip": "Skipped"}


@dataclass(frozen=True)
class Check:
    key: str
    title: str
    text: str
    work: object = None             # work() in the worker thread -> (state, detail)
    look: object = None             # look(overlay) on the page, once work has passed -> (state, detail) or None yet
    tab: str = "Home"
    rail: str = ""                  # the rail it needs
    seconds: int = 6                # the least time it stays up, so it can be read
    limit: int = 30


# ---- what each check does. Details must hold no names, addresses or positions: they go into a report.

def speed_work():
    block, done, start = b"\0" * (1 << 20), 0, time.perf_counter()
    while time.perf_counter() - start < 1.0:
        hashlib.sha256(block).digest()
        done += 1
    cpu = done / (time.perf_counter() - start)
    folder = reports._private_dir(reports.state_dir())
    path = os.path.join(folder, "kit-test.tmp")
    chunk = os.urandom(1 << 20)
    try:
        start = time.perf_counter()
        with open(path, "wb") as handle:
            for _ in range(16):
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        disk = 16 / max(1e-6, time.perf_counter() - start)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    free = shutil.disk_usage(folder).free / (1 << 30)
    return "pass", f"processor {cpu:.0f} MB/s, storage write {disk:.0f} MB/s, {free:.0f} GB free"


def decoder_work():
    from ops_agent import selfcheck
    found = selfcheck.report_section()["selfcheck"]
    counts = found["counts"]
    state = "fail" if counts["fail"] else "pass" if counts["pass"] else "skip"
    return state, f"{counts['pass']} passed, {counts['fail']} failed, {counts['skipped']} skipped"


def rail_line(text, rail):
    """(state, detail) for one rail from `aiov2_ctl --rail-check`."""
    for line in (text or "").splitlines():
        tag, _, rest = line.partition("  ")
        if rest.strip().startswith(rail + ":"):
            return {"PASS": "pass", "FAIL": "fail"}.get(tag, "skip"), rest.strip()[len(rail) + 1:].strip()
    return "skip", "The rail check gave no answer for it"


def rail_work(rail, wait=12.0, sleep=time.sleep, clock=time.monotonic):
    """Look until the device turns up: a USB one takes a second or more to appear after its rail comes on."""
    def work():
        end = clock() + wait
        while True:
            found = rail_line(reports._run(["aiov2_ctl", "--rail-check"], 45), rail)
            if found[0] == "pass" or clock() >= end:
                return found
            sleep(1.0)
    return work


def look_power(overlay):
    power = (overlay.win.snap or {}).get("power") or {}
    if power.get("capacity") is None:
        return None
    return "pass", f"battery {power['capacity']}%, {power.get('status') or 'state unknown'}"


MOVES = ("down", "down", "right", "left", "up")
MOVE_S = 0.9


def own_keys(path="/proc/bus/input/devices"):
    """Whether the uConsole's own keyboard, which the D-pad is part of, is connected."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return "uConsole" in handle.read()
    except OSError:
        return False


def in_front(win):
    from PyQt6.QtWidgets import QApplication
    return QApplication.activeWindow() is win


def come_forward(win):
    """The test is there to be watched, so the app shows itself when something else is on top. The desktop refuses
    a plain request while another window has the keyboard, but always puts a window that has just opened in front."""
    if in_front(win) or getattr(win, "_closing", False) or win.tour_overlay is None:
        return
    full = win.isFullScreen()
    win.hide()
    win.showFullScreen() if full else win.show()


def look_keys(overlay):
    """Move the highlight round Home by itself, one step at a time, as the D-pad would."""
    win, demo = overlay.win, overlay.demo
    if win.current_name() != "Home":
        return None
    now = overlay.clock()
    if not in_front(win):                       # the highlight only shows in the window that has the keyboard
        return None if now - overlay.since < 5 else ("skip", "another window is in front of the Ops app. Close it "
                                                     "and run this again")
    if not demo:
        target = win.nav_into_page(win.nav_widgets())
        if target is None:
            return "fail", "there was nothing on the page to highlight"
        win.nav_to(target)
        demo.update(step=0, at=now, moved=0, place=win.nav_ring_rect())
        overlay.doing = "This is the highlight."
        return None
    if now - demo["at"] < MOVE_S:
        return None
    if demo["step"] < len(MOVES):
        way = MOVES[demo["step"]]
        win.nav(way)
        place = win.nav_ring_rect()
        demo.update(step=demo["step"] + 1, at=now, moved=demo["moved"] + (place != demo["place"]), place=place)
        overlay.doing = f"Pressing {way}."
        return None
    win.nav_drop()
    if not demo["moved"]:
        return "fail", "the highlight did not move"
    if not own_keys():
        return "skip", "the highlight moved, but the uConsole's own keyboard was not found"
    return "pass", "the highlight moves and the uConsole's keys are connected" + (
        ", and a real press was felt" if overlay.presses else "")


# ---- LoRa without the mesh


def mesh_running(text):
    """Whether `aiov2_ctl --lora-owner` shows a mesh program running."""
    return any(line.startswith("  ") and line.split()[-1:] == ["running"] for line in (text or "").splitlines())


def quiet_lora(on, ctl=None):
    """Power the LoRa radio directly. The normal switch would also start the mesh service, which transmits."""
    from . import battery_guard
    ctl = ctl or battery_guard.controller()
    pin = (getattr(ctl, "GPIO_MAP", None) or {}).get("LORA")
    if pin is None:
        return False, "The LoRa rail could not be found"
    ok = ctl.GpioController.set_gpio(pin, bool(on)) == 0
    return ok, "" if ok else "The LoRa rail could not be switched"


def lora_work(probe=None, sleep=time.sleep):
    if mesh_running(reports._run(["aiov2_ctl", "--lora-owner"], 20)):
        # The radio belongs to that program, so it is not touched. Its own log says how it is getting on.
        return rail_line(reports._run(["aiov2_ctl", "--rail-check"], 30), "LORA")
    from ops_agent import lora_probe
    with lora_probe.out_of_reset(reports._run):
        sleep(0.6)
        found, words = (probe or lora_probe.probe)()
    return {True: "pass", False: "fail"}.get(found, "skip"), words


def look_wifi(overlay):
    names = overlay.win.names
    return ("pass", "the Wi-Fi page is available" + (", Bluetooth too" if "Bluetooth" in names else ""))


def look_sdr(overlay):
    page = overlay.win.pages.get("SDR")
    frames = getattr(page, "frames", None)          # what the page really drew, whichever way the engine is reading
    if getattr(page, "sdr", None) is not None and getattr(frames, "current", False) and frames.last_frame_at is not None:
        return "pass", "samples are arriving from the receiver"
    return None


POWER = Check("power", "Battery and power", "Home shows the charge, the draw and the time left. The switches below it power "
              "each radio.", look=look_power)
KEYS = Check("keys", "D-pad and keys", "The D-pad moves the highlight round every page, and A presses what it is on. "
             "Watch it move by itself.", look=look_keys, seconds=8, limit=25)
SPEED = Check("speed", "Speed", "Timing the processor and the storage. A slow card is a common cause of a slow "
              "uConsole.", speed_work)
DECODERS = Check("decoders", "Decoders", "Feeding stored signals to the decoders to see that they read them correctly. No "
                 "radio is used.", decoder_work)
WIFI = Check("wifi", "Wi-Fi", "The Wi-Fi page finds networks and shows which channels are busy.", look=look_wifi, tab="Wi-Fi")
GPS = Check("gps", "GPS", "The GPS rail powers the receiver. It talks straight away. A position takes longer and needs a view "
            "of the sky.", rail_work("GPS", wait=5.0), tab="GPS", rail="GPS", seconds=8, limit=70)
SDR = Check("sdr", "Software radio", "The SDR rail powers the receiver. The page starts listening and draws the signals it "
            "finds. It only receives.", rail_work("SDR"), look_sdr, tab="SDR", rail="SDR", seconds=10, limit=80)
LORA = Check("lora", "LoRa", "The LoRa radio carries the mesh. This powers it with the mesh kept off, asks the radio "
             "whether it is there, and sends nothing.", lora_work, tab="LoRa", rail="LORA", seconds=8, limit=60)
USB = Check("usb", "Internal USB", "This rail powers the internal Wi-Fi and Bluetooth card and the USB sockets.",
            rail_work("USB"), rail="USB", seconds=14, limit=70)     # its driver needs about 8 s: do not cut it off

TOGETHER = together_check.checks(Check)

GROUPS = {
    "quick": ("Quick check", "Battery, D-pad, speed, decoders and Wi-Fi. Switches nothing.", (POWER, KEYS, SPEED, DECODERS, WIFI)),
    "GPS": ("GPS", "Powers the receiver and listens for it.", (GPS,)),
    "SDR": ("Software radio", "Powers the receiver and checks that signals arrive.", (SDR,)),
    "LORA": ("LoRa", "Powers the radio with the mesh off and asks if it is there.", (LORA,)),
    "USB": ("Internal USB", "Powers the internal card and looks for it.", (USB,)),
    "TOGETHER": ("Together", "Opens each part of the Together tab. Looks up London and Sheffield, and sends nothing "
                 "of yours.", TOGETHER),
    "all": ("Everything", "All of the above, one after another. Together only when its tab is on.",
            (POWER, KEYS, SPEED, DECODERS, WIFI, *TOGETHER, GPS, SDR, LORA, USB)),
    **device_check.groups(Check),
}
DEVICES = ("FLIPPER", "IPHONE", "ANDROID", "DEVICES")


def checks_for(win, group):
    """A group's checks. Without the Together tab, Everything leaves its steps out and its own button says why once."""
    checks = GROUPS[group][2]
    if group in DEVICES:                                    # with nothing plugged in, the first step says so once
        return checks if device_check.is_there(win, group) else checks[:1]
    if together_check.is_on(win):
        return checks
    return checks[:1] if group == "TOGETHER" else tuple(c for c in checks if c.tab != together_check.TAB)


def cannot_run(check, rails, power, affected=False, sdr_ready=False):
    """Why a check must be skipped before it starts, or ''."""
    if not check.rail or rails.get(check.rail) == "on" or (check.rail == "SDR" and sdr_ready):
        return ""
    if check.rail not in rails:
        return "This uConsole has no such rail"
    if check.rail == "USB" and affected:
        return "This unit is marked as affected by the USB brown-out, so the rail was left alone"
    pct = (power or {}).get("capacity")
    if isinstance(pct, (int, float)) and pct <= LOW_BATTERY and str((power or {}).get("status")).lower() != "charging":
        return "The battery is too low to switch a rail on"
    return ""


# ---- the results

def path():
    return os.path.join(reports.state_dir(), FILE)


def save(results, group, ended=False):
    from ops_agent.persistence import atomic_write_text
    reports._private_dir(reports.state_dir())
    atomic_write_text(path(), json.dumps({"when": time.strftime("%Y-%m-%d %H:%M"), "group": group, "ended_early": ended,
                                          "results": results}, indent=1), mode=0o600)


def tally(results):
    count = {state: sum(1 for r in results if r["state"] == state) for state in WORDS}
    return f"{count['pass']} passed, {count['fail']} failed, {count['skip']} skipped"


def report_text():
    """The report's section, from the last test."""
    try:
        with open(path(), encoding="utf-8") as handle:
            held = json.load(handle)
        lines = [f"{WORDS[r['state']]}: {r['title']}: {r['detail']}" + (" (done by hand)" if r.get("hand") else "")
                 for r in held["results"]]
        head = f"{held['when']}, {held['group']}: {tally(held['results'])}" + (", ended early" if held["ended_early"] else "")
    except (OSError, ValueError, KeyError, TypeError):
        return "(not run)"
    return "\n".join([head, *lines])


# ---- the window

def make_overlay():
    from PyQt6.QtCore import QRect, Qt, QTimer
    from PyQt6.QtGui import QRegion
    from PyQt6.QtWidgets import QApplication, QProgressBar
    from . import focusnav, style
    from .tour import Step, TourOverlay

    class KitTest(TourOverlay):
        TICK_MS = 200
        follows_tabs = True

        def __init__(self, win, group, clock=time.monotonic, voice=None, hands=False):
            super().__init__(win, "kit test")
            self.voice, self.told = voice, False        # reads the test aloud; None is a silent test
            self.group, self.clock = GROUPS[group][0], clock
            self.checks = checks_for(win, group)
            self.steps = [Step(c.title, c.text, "page") for c in self.checks]
            self.back_tab = self.original_tab
            self.results, self.switched = [], []
            self.sdr_held = (getattr(win, "res_held", None) or {}).get("sdr")       # ours to stop only if nobody had it
            self.presses = 0
            self.demo, self.doing = {}, ""              # the D-pad's own show, and what is happening right now
            self.phase = "test"                         # then "restore", then "done"
            self.ended = None                           # the results, once there are some
            self.hands = hands                          # the person does the switching and the opening
            self.hands_on = False                       # it is their turn, so keys and clicks go to the app
            self.turn, self.turns, self.by_hand = "", [], False
            self.pool = ThreadPoolExecutor(max_workers=1)      # one at a time, so rails never cross
            self.job = None
            self.skip_button.hide()
            self.dismiss_button.setAccessibleName("End the kit test")
            self.back_button.setText("End")
            self.next_button.setText("Skip")
            for b, fn in ((self.back_button, self.press_left), (self.next_button, self.press_right)):
                b.clicked.disconnect()
                b.clicked.connect(fn)
            self.bar = QProgressBar()
            self.bar.setTextVisible(False)
            self.bar.setFixedHeight(8)
            self.bar.setRange(0, 1000)
            self.card.layout().insertWidget(2, self.bar)
            if self.voice is not None or (getattr(win, "settings", None) or {}).get("squelch_on"):
                self.face = kit_face.build(self.card, self.mood)
                self.card.layout().insertWidget(0, self.face)
            self.timer = QTimer(self)
            self.timer.setInterval(self.TICK_MS)
            self.timer.timeout.connect(self.tick)
            QApplication.instance().aboutToQuit.connect(self.quitting)

        def start(self):
            self.show()
            self.begin()
            self.timer.start()

        def mood(self):
            if self.voice is not None and self.voice.busy():
                return kit_face.TALKING
            return kit_face.LISTENING if self.hands_on else kit_face.IDLE

        # ---- the person's turn
        def turns_for(self, check):
            rails, names = (self.win.snap or {}).get("rails") or {}, self.win.names
            turns = []
            if check.rail and check.rail != "LORA" and rails.get(check.rail) == "off" and self.win.radio_rails().get(check.rail) != "on":
                turns.append("on")                      # LoRa's own switch would start the mesh, which sends
            if self.win.current_name() != check.tab and (check.tab in names or "on" in turns) and \
                    (check.tab != "Home" or check is KEYS):
                turns.append("tab")
            return turns + (["keys"] if check is KEYS else [])

        def say_turn(self):
            check = self.checks[self.index]
            rail = data.RAIL_LABEL.get(check.rail, check.rail)
            return {"on": f"Your turn: switch {rail} on. Its switch is on the Home tab.",
                    "off": f"Your turn: switch {rail} back off. Its switch is on the Home tab.",
                    "tab": f"Your turn: open the {check.tab} tab.",
                    "keys": "Your turn: move the highlight round the page with the D-pad."}[self.turn]

        def start_turn(self, turn):
            self.turn, self.turn_at, self.hands_on = turn, self.clock(), True
            self.demo = {"moved": 0, "place": None} if turn == "keys" else {}
            self.next_button.setText("Do it for me")
            self.tell(self.say_turn())
            self.draw()
            self.win.setFocus()

        def end_turn(self):
            self.turn, self.hands_on = "", False
            self.next_button.setText("Skip")
            self.draw()

        def turn_done(self):
            check = self.checks[self.index]
            if self.turn in ("on", "off"):
                return not self.win.rail_busy and ((self.win.snap or {}).get("rails") or {}).get(check.rail) == self.turn
            if self.turn == "tab":
                return self.win.current_name() == check.tab
            place = self.win.nav_ring_rect() if self.win.nav_on else None
            if place is not None and place != self.demo["place"]:
                self.demo.update(place=place, moved=self.demo["moved"] + 1)
            return self.demo["moved"] >= HAND_MOVES

        def wait_turn(self):
            if QApplication.activeModalWidget() is not None:            # the app is asking them something
                self.turn_at = self.clock()
            elif self.turn_done():
                self.did_turn()
            elif self.clock() - self.turn_at >= HANDS_S:
                self.do_it()
            else:
                self.bar.setValue(int(1000 * (self.clock() - self.turn_at) / HANDS_S))
                self.describe()

        def did_turn(self):
            check, turn = self.checks[self.index], self.turn
            self.by_hand = True
            self.end_turn()
            if turn == "on":
                self.switched.append(check.rail)        # still put back at the end if they do not do it themselves
            if turn == "off":
                if check.rail in self.switched:
                    self.switched.remove(check.rail)
                self.settle(*self.verdict)
            elif self.turns:
                self.start_turn(self.turns.pop(0))
            elif turn == "keys":
                self.win.nav_drop()
                self.demo, self.since = {}, self.clock()
                self.verdict = ("pass", "you moved the highlight with the D-pad") if own_keys() else (
                    "skip", "the highlight moved, but the uConsole's own keyboard was not found")
                self.draw()
            else:
                self.launch(check)

        def do_it(self):
            """The app does the rest of this step."""
            turn, self.turns = self.turn, []
            self.end_turn()
            if turn == "off":
                self.settle(*self.verdict)              # it is on the list to put back at the end
            else:
                self.demo = {}
                self.launch(self.checks[self.index])

        # ---- one check
        def begin(self):
            check = self.checks[self.index]
            self.since, self.verdict, self.at_tab, self.told = self.clock(), None, False, False
            if self.index == 0:
                self.tell(f"Kit test. {self.group}. {len(self.checks)} check{'s' if len(self.checks) != 1 else ''}.")
            self.tell(f"{self.index + 1} of {len(self.checks)}. {check.title}. {check.text}")
            self.demo, self.doing, self.by_hand, self.turns = {}, "", False, []
            rails = dict((self.win.snap or {}).get("rails") or {})
            from . import usb_guard
            ready = self.win.radio_rails().get("SDR") == "on"
            why = cannot_run(check, rails, (self.win.snap or {}).get("power"), usb_guard.is_affected(), ready)
            held = (getattr(self.win, "res_held", None) or {}).get("sdr")
            if check.rail == "SDR" and held not in (None, "SDR"):
                why = f"{held} is using the receiver"
            if check.tab == together_check.TAB and not together_check.is_on(self.win):
                why = together_check.OFF
            if why:
                self.verdict = ("skip", why)
                self.job = None
                self.draw()
                return
            self.turns = self.turns_for(check) if self.hands else []
            if self.turns:
                self.start_turn(self.turns.pop(0))
            else:
                self.launch(check)

        def launch(self, check):
            """The app's part of a check."""
            self.since = self.clock()
            rails = (self.win.snap or {}).get("rails") or {}
            ready = self.win.radio_rails().get("SDR") == "on"
            if check.rail and rails.get(check.rail) == "off" and not (check.rail == "SDR" and ready):
                self.switched.append(check.rail)
                self.doing = f"Switching the {data.RAIL_LABEL.get(check.rail, check.rail)} rail on."
                self.job = self.pool.submit(self.power_then, check)
            elif check.rail == "SDR" and rails.get("SDR") != "on":
                self.job = self.pool.submit(lambda: ("pass", "a USB receiver is connected"))
            elif check.work:
                self.job = self.pool.submit(check.work)
            else:
                self.job = None
            self.draw()

        def tell(self, text):
            if self.voice is not None:
                self.voice.say(text)

        def talking(self, spent, whole):
            """Hold the step until its words are out, but never for long: a stuck voice must not stop the test."""
            return self.voice is not None and self.voice.busy() and spent < whole + VOICE_WAIT

        def power_then(self, check):
            self.win.rail_busy = True
            try:
                if check.rail == "LORA":
                    if mesh_running(reports._run(["aiov2_ctl", "--lora-owner"], 20)):
                        return "skip", "a mesh program is running with the rail off, so powering it could make it send"
                    ok, note = quiet_lora(True)
                else:
                    ok, note = data.set_rail(check.rail, True)
            finally:
                self.win.rail_busy = False
            self.doing = "The rail is on. Looking for the device."
            self.win.bridge.railop.emit(note)
            return check.work() if ok else ("fail", note or "The rail did not switch on")

        def open_tab(self, check):
            """Show the page once it exists: a radio's tab only appears after its rail is on."""
            if self.at_tab or check.tab not in self.win.names:
                return
            if check.rail and check.tab != "Home" and self.win.radio_rails().get(check.rail) != "on":
                return                                  # opening it now would ask to switch the rail on again
            self.at_tab = True
            if self.win.current_name() != check.tab:
                self.win.goto(self.win.names.index(check.tab))
            self.draw()

        def tick(self):
            if self.phase == "restore":
                if self.job.done():
                    self.finish()
                return
            if self.phase != "test":
                return
            if self.turn:
                self.wait_turn()
                return
            check, spent = self.checks[self.index], self.clock() - self.since
            self.open_tab(check)
            if self.verdict is None and self.job is not None and self.job.done():
                try:
                    found = self.job.result()
                except Exception as exc:                # one check must not end the test
                    found = ("fail", f"{type(exc).__name__} while checking")
                self.job = None
                if found[0] != "pass" or check.look is None:
                    self.verdict = found
            if self.verdict is None and self.job is None and check.look is not None:
                self.verdict = check.look(self)
            if self.verdict is None and spent >= check.limit:
                self.verdict = ("fail", "No answer in time")
            whole = check.seconds if self.verdict else max(check.seconds, check.limit)
            self.bar.setValue(int(1000 * min(1.0, spent / whole)))
            self.describe()
            if self.verdict is not None and not self.told:
                self.told = True
                self.tell(f"{WORDS[self.verdict[0]]}. {self.verdict[1]}")
            if self.verdict is not None and not self.talking(spent, whole) and \
                    spent >= (4 if self.verdict[0] == "skip" and check.rail not in self.switched else check.seconds):
                if self.by_hand and check.rail in self.switched:
                    self.start_turn("off")
                else:
                    self.settle(*self.verdict)

        def settle(self, state, detail):
            check = self.checks[self.index]
            self.results.append({"key": check.key, "title": check.title, "state": state, "detail": str(detail)[:200],
                                 "hand": self.by_hand})
            if self.demo:
                self.win.nav_drop()
            if self.index + 1 < len(self.checks):
                self.index += 1
                self.begin()
            else:
                self.end(False)

        # ---- the end
        def end(self, early=True):
            if self.phase != "test":
                return
            self.turn, self.turns, self.hands_on = "", [], False
            if early:
                self.results += [{"key": c.key, "title": c.title, "state": "skip", "detail": "The test was ended"}
                                 for c in self.checks[len(self.results):]]
            if early and self.voice is not None:
                self.voice.hush()
            self.tell("Test ended." if early else "Putting the rails back as they were." if self.switched else "")
            together_check.put_back(self.win)
            self.early, self.phase = early, "leaving"         # not "restore" until there is a job to wait for
            if self.back_tab in self.win.names and self.win.current_name() != self.back_tab:
                self.win.goto(self.win.names.index(self.back_tab))
            self.job = self.put_back()
            self.phase = "restore"
            self.draw()

        def put_back(self):
            """Queue every rail switched on here to go off again. Safe to call twice, and while quitting."""
            rails, self.switched = self.switched[::-1], []
            if "SDR" in rails or (self.sdr_held is None and any(r["key"] == "sdr" for r in self.results)):
                # give the receiver back before its power goes, and do not leave it listening
                getattr(self.win, "res_held", {}).pop("sdr", None)
                self.win.sdr_off()

            def work():
                notes = []
                for rail in rails:
                    self.win.rail_busy = True
                    try:
                        ok, _note = quiet_lora(False) if rail == "LORA" else data.set_rail(rail, False)
                    except Exception:
                        ok = False
                    finally:
                        self.win.rail_busy = False
                    if not ok:
                        notes.append(rail)
                return rails, notes
            return self.pool.submit(work)

        def window_closing(self):
            """Put the rails back without showing anything more. quitting() then waits for them."""
            self.timer.stop()
            if self.voice is not None:
                self.voice.close()
            self.phase = "closed"
            self.put_back()
            self.win.tour_overlay = None
            self.hide()

        def quitting(self):
            """The app is closing: wait for the rails, or they would be left on."""
            self.put_back().result(90)

        def finish(self):
            rails, stuck = self.job.result()
            self.phase = "done"
            self.timer.stop()
            if stuck:
                self.results.append({"key": "restore", "title": "Rails", "state": "fail",
                                     "detail": f"Could not switch {', '.join(stuck)} back off. Check the Home switches"})
            if rails:
                self.win.bridge.railop.emit("Rails put back as they were.")
            try:
                save(self.results, self.group, self.early)
                self.saved = True
            except OSError:
                self.saved = False
            self.tell(f"Finished. {tally(self.results)}.")
            for r in self.results:
                if r["state"] == "fail":
                    self.tell(f"Failed: {r['title']}. {r['detail']}")
            self.show_results()
            self.draw()

        def show_results(self):
            """Swap the small card for the results, in the middle of the window."""
            from .kit_results import Results
            for widget in (self.title, self.skip_button, self.dismiss_button, self.description, self.bar, self.nav):
                widget.hide()
            self.ended = Results(self.card, self.results, tally(self.results), self.early, self.saved, self.close_up, self.report,
                                 self.works)
            self.card.layout().addWidget(self.ended)
            self.ended.show()                               # a layout gives no room to what has not been shown
            if getattr(self, "face", None) is not None:
                self.card.layout().setAlignment(self.face, Qt.AlignmentFlag.AlignHCenter)
            self.buttons, self.next_button = self.ended.buttons, self.ended.primary
            self.ended.primary.setFocus()

        def press_left(self):
            self.dismiss()

        def press_right(self):
            if self.turn:
                if self.voice is not None:
                    self.voice.hush()
                self.do_it()
            elif self.phase == "test":
                if self.voice is not None:
                    self.voice.hush()
                self.tell("Skipped.")
                self.settle("skip", "Skipped by hand")

        def report(self):
            self.close_up()
            self.win.goto_settings("Debug")
            prepare = getattr(self.win, "prepare_report", None)
            if callable(prepare):
                prepare()

        def works(self):
            from . import kit_works_page
            self.close_up()
            kit_works_page.open(self.win)

        def dismiss(self):
            """The close key, End and Escape: the first one ends the test, the next closes the results."""
            if self.phase == "test":
                self.end()
            elif self.phase == "done":
                self.close_up()

        def close_up(self):
            QApplication.instance().aboutToQuit.disconnect(self.quitting)
            self.pool.shutdown(wait=False)
            if self.voice is not None:
                self.voice.close()
            self.section = "kit test"
            super().dismiss()

        # ---- what it says
        def describe(self):
            if self.phase in ("leaving", "restore"):
                title, text = "Finishing", "Putting the rails back as they were."
            else:
                check = self.checks[self.index]
                title = f"{self.index + 1}/{len(self.checks)}  {check.title}"
                now = self.say_turn() if self.turn else (self.doing or "Checking...") if self.verdict is None else f"{WORDS[self.verdict[0]]}: {self.verdict[1].rstrip(chr(46))}."
                text = f"{check.text}\n{now}"
            if (title, text) != (self.title.text(), self.description.text()):
                self.title.setText(title)
                self.description.setText(text)
                self.refresh_geometry()

        def refresh_geometry(self):
            """Sit in the bottom corner, tall enough for every line, so the page being shown stays in view. The results
            come to the middle."""
            if self.ended is not None:
                return self.centre()
            self.description.setMinimumHeight(0)
            super().refresh_geometry()
            room = self.card.layout().contentsMargins()
            wide = self.card.width() - room.left() - room.right()
            self.description.setMinimumHeight(self.description.heightForWidth(wide))
            self.card.adjustSize()
            self.card.move(max(0, self.width() - self.card.width() - 16), max(0, self.height() - self.card.height() - 40))
            if self.hands_on:
                self.setMask(QRegion(self.card.geometry()))             # only the card is in the way of a click
            else:
                self.clearMask()

        def centre(self):
            from . import kit_results
            self.setGeometry(self.win.rect())
            self.clearMask()
            self.spotlight = QRect()                        # the whole page is behind it now
            t = style.TOKENS[style.theme()]
            self.card.setStyleSheet(
                f"QFrame#tourCard {{ background: {t['card']}; border: 2px solid {t['accent']}; }}"
                f"QLabel {{ color: {t['text']}; background: transparent; border: none; }}")
            room = self.card.layout().contentsMargins()
            wide = min(kit_results.WIDTH, self.width() - 24)
            face = getattr(self, "face", None)
            if face is not None:                            # a short window has no height to spare for him
                face.setVisible(self.height() >= 600)
            spare = room.top() + room.bottom() + (face.height() + 6 if face is not None and self.height() >= 600 else 0)
            self.card.setFixedWidth(wide)
            self.ended.lay_out(wide - room.left() - room.right(), self.height() - 24 - spare)
            self.card.layout().activate()
            self.card.adjustSize()
            self.card.move((self.width() - self.card.width()) // 2, max(0, (self.height() - self.card.height()) // 2))
            self.raise_()
            self.update()

        def draw(self):
            if self.ended is not None:
                self.refresh_geometry()
                return
            busy = self.phase in ("leaving", "restore")
            self.bar.setVisible(self.phase == "test")
            for b in (self.back_button, self.next_button, self.dismiss_button):
                b.setEnabled(not busy)
            self.describe()
            self.refresh_geometry()
            if not busy and not self.hands_on:
                self.next_button.setFocus()

        def act(self, action):
            if action in focusnav.DIRECTIONS:
                self.presses += 1
                if self.phase == "test" and self.checks[self.index] is KEYS:
                    return                              # being counted, not moving the focus
            super().act(action)

    return KitTest


def choose(win, group, ask):
    """Who does the pressing: AUTO, GUIDE, or None for neither."""
    from . import dialogs
    text = (ask.removesuffix(" Start?") + "\n\n" if ask else "") + (
        "Do it for me: watch while the app does every step.\nGuide me: it tells you what to press and waits for you. It can "
        "take over any step.")
    return dialogs.menu(win, [("Do it for me", AUTO), ("Guide me", GUIDE)], GROUPS[group][0], text)


def question(group, rails):
    """The one question before rails are switched, or '' when none will be."""
    need = [c.rail for c in GROUPS[group][2] if c.rail and rails.get(c.rail) == "off"]
    if not need:
        return ""
    names = ", ".join(data.RAIL_LABEL.get(r, r) for r in need)
    return (f"This switches on power for {names}, one at a time, and switches each back off at the end. "
            "Nothing transmits. Fit the antennas you want to test first. Start?")


REQUEST = "kit-test"
HANDS_S = 90                                                # then the app does a guided step itself
HAND_MOVES = 4
AUTO, GUIDE = "auto", "guide"
VOICE_WAIT = 25                                             # seconds a step may wait for its words
SPEAK, QUIET = "speak", "quiet"
OLD_APP = "The running app does not know this command. Restart it with: aiov2_ctl --app restart"
BUSY_APP = "no: The Ops app is too busy to answer. Look at its screen, then try again in a moment."
CLOSED_APP = "The Ops app is not running. Open it first, then try again."


def in_the_way(win):
    """A guide or a test that is still going. The results card of a finished test is not: a new test may close it."""
    return win.tour_overlay is not None and getattr(win.tour_overlay, "phase", "") != "done"


def request(win, message):
    """A message on the app's private socket. Returns the reply, or None when it is not for the kit test.
    The test starts just after the reply, because the question it may ask waits for an answer."""
    words = message.split()
    if words[:1] != [REQUEST]:
        return None
    extra = words[2:]
    if len(words) < 2 or words[1] not in GROUPS or len(set(extra)) != len(extra) or set(extra) - {"yes", SPEAK, QUIET, GUIDE} or \
            {SPEAK, QUIET} <= set(extra):
        return "no: unknown test"
    if win is None or getattr(win, "_closing", False):
        return "no: the app is still opening or closing"
    if in_the_way(win) or win.rail_busy:
        return "no: a guide, a test or a rail change is already running"
    from PyQt6.QtCore import QTimer
    speak = True if SPEAK in extra else False if QUIET in extra else None
    if speak and not narrate.tool():
        return "no: " + narrate.MISSING
    QTimer.singleShot(0, lambda: start(win, words[1], agreed="yes" in extra, speak=speak,
                                       hands=True if GUIDE in extra else None))
    return "ok"


def send(message, name=None, wait_s=20, most=400):
    """Ask the running app. Its reply, '' when it gave none, BUSY_APP when it was too slow, or None when it is not running. A plain socket and not
    Qt's: the python3 first on a person's PATH may be another environment's, with no Qt in it."""
    import socket
    from . import single_instance
    for where in single_instance.places(name or single_instance.server_name()):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(wait_s)
        try:
            sock.connect(where)
            if single_instance.peer_uid(sock) == os.getuid():   # the old place is one that anybody can put a socket in
                break
        except OSError:
            pass
        sock.close()
    else:
        return None
    with sock:
        try:
            sock.sendall(message.encode() + b"\n")
            got = b""
            while len(got) < most and b"\n" not in got:
                part = sock.recv(most - len(got))
                if not part:
                    break
                got += part
            return got.decode("utf-8", "replace").strip()
        except TimeoutError:                                # it has only just opened, say
            return BUSY_APP
        except OSError:
            return ""


def _stamp():
    try:
        return os.stat(path()).st_mtime_ns
    except OSError:
        return None


def command(args, say=print, ask=send, sleep=time.sleep, limit=600):
    """`aiov2_ctl --kit-test [GROUP] [--yes] [--guide] [--speak|--quiet]`: 0 nothing failed, 1 something did, 2 it did not run."""
    names = {key.lower(): key for key in GROUPS}
    flags = [word for word in ("yes", SPEAK, QUIET, GUIDE) if "--" + word in args]
    rest = [a for a in args if a not in ("--yes", "--" + SPEAK, "--" + QUIET, "--" + GUIDE)]
    if len(rest) > 1 or (rest and rest[0].lower() not in names) or {SPEAK, QUIET} <= set(flags):
        say(f"Usage: aiov2_ctl --kit-test [{'|'.join(names)}] [--yes] [--guide] [--speak|--quiet]")
        return 2
    group = names[rest[0].lower()] if rest else "quick"
    before = _stamp()
    reply = ask(" ".join([REQUEST, group, *flags]))
    if reply != "ok":
        say(CLOSED_APP if reply is None else OLD_APP if not reply else reply.partition(": ")[2] or reply)
        return 2
    say(f"{GROUPS[group][0]} has started in the Ops app." + ("" if "--yes" in args else " Answer its question there if it asks one."))
    for _ in range(limit):
        if _stamp() != before:
            text = report_text()
            say(text)
            return 1 if "\nFailed: " in text else 0
        sleep(1)
    say("No result yet. Look at the Ops app.")
    return 2


def start(win, group, agreed=False, speak=None, hands=None):
    """Run a group from its button. False when it cannot start or the question was answered no. `speak` reads this test
    aloud or keeps it quiet, whatever the setting says; None follows the setting. `hands` is True to be guided through
    the pressing, False to watch, and None to ask. `agreed` is for
    `--kit-test --yes`, where the owner said yes on the command line."""
    if in_the_way(win) or getattr(win, "_closing", False) or win.rail_busy:
        return False
    ask = question(group, (win.snap or {}).get("rails") or {})
    if agreed:
        hands = bool(hands)
    elif hands is None:
        who = choose(win, group, ask)
        if who not in (AUTO, GUIDE):
            return False
        hands = who == GUIDE
    elif ask and not win.ask(ask):
        return False
    if in_the_way(win) or win.rail_busy:                    # the question runs a nested event loop
        return False
    if win.tour_overlay is not None:
        win.tour_overlay.dismiss()                          # the last test's results, which are saved
    win.nav_drop()
    if speak is None:
        speak = bool((getattr(win, "settings", None) or {}).get("narration"))
    voice = narrate.Narrator() if speak else None
    win.tour_overlay = make_overlay()(win, group, voice=voice if voice is not None and voice.ready else None,
                                      hands=hands)
    win.tour_overlay.start()
    from PyQt6.QtCore import QTimer
    QTimer.singleShot(600, lambda: come_forward(win))       # after the ordinary request has had its chance
    return True
