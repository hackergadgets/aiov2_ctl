"""The kit test's steps for what a person plugs in: a Flipper, an iPhone, an Android phone, and anything else on the
USB sockets. Also the one-time offer to run them when a kind of device is seen for the first time.

Nothing is paired, mounted or written to, and nothing transmits: the Flipper's listen step only receives. All of it
reads, except that a Flipper with a Marauder board has its USB-UART Bridge started to ask the board. Details hold kinds, sizes and speeds, never a name, serial number or address, because they go into
a report. What was offered is remembered by kind ("flipper"), so one person's phone is never told from another's."""
import os
import re
import subprocess
import time
from pathlib import Path

from . import usb_kind

WAIT = 60                                   # seconds a step waits for the person to do something on the device
SETTING = "device_tests_offered"
SOURCE = "devices"
KEY = "device-test"
POLL_MS = 4000
SETTLED = 4                                 # looks with nothing coming or going, after which there is no need to look closer
OWN = {"flipper": "FLIPPER", "iphone": "IPHONE", "android": "ANDROID"}
OTHERS = ("storage", "camera", "microphone", "headset", "speaker", "audio", "network", "serial", "gamepad", "keyboard",
          "mouse", "input")
PRESSED = ("gamepad", "keyboard", "mouse", "input")


# ---- what is plugged in

def _read(path):
    try:
        return Path(path).read_text(encoding="ascii", errors="ignore").strip()
    except OSError:
        return ""


def _below(folder):
    try:
        return sorted(Path(folder).iterdir())
    except OSError:
        return []


def device(route, root="/sys"):
    return Path(root) / "bus/usb/devices" / route


def routes_of(kind, root="/sys"):
    """Every USB route holding this kind. For a Flipper or a phone, which cannot be mistaken for a built-in part."""
    return [p.name for p in _below(Path(root) / "bus/usb/devices") if usb_kind.classify(p.name, root=Path(root)) == kind]


def in_sockets(settings, root="/sys"):
    """{route: kind} for the sockets on the case, so the built-in keyboard and radios are never counted."""
    from . import port_activity
    saved = (settings or {}).get("edge_glow_usb")
    held = port_activity._routes(saved if isinstance(saved, dict) else {}, Path(root))
    found = {}
    for port in port_activity.USB:
        route = held.get(port)
        kind = usb_kind.classify(route, root=Path(root)) if route else None
        if kind == "hub":                                   # what is on the hub is what they plugged in
            for child in _below(Path(root) / "bus/usb/devices"):
                inner = usb_kind.classify(child.name, root=Path(root)) if child.name.startswith(route + ".") else None
                if inner and inner != "hub":
                    found[child.name] = inner
        elif kind:
            found[route] = kind
    return found


def plugged(settings, root="/sys"):
    """The kinds a test exists for that are plugged in now."""
    kinds = {kind for kind in OWN if routes_of(kind, root)}
    return kinds | {kind for kind in in_sockets(settings, root).values() if kind in OTHERS}


def group_of(kind):
    return OWN.get(kind, "DEVICES")


def is_there(win, group, root="/sys"):
    kinds = plugged(getattr(win, "settings", None), root)
    return any(group_of(kind) == group for kind in kinds)


def speed_text(route, root="/sys"):
    rate = _read(device(route, root) / "speed")
    return f"{rate} Mbit/s" if re.fullmatch(r"[0-9]+(\.[0-9]+)?", rate) else "speed not given"


def on_usb(kind):
    def work():
        found = routes_of(kind)
        if not found:
            return "skip", f"no {usb_kind.label(kind, sentence=True)} is plugged in"
        return "pass", f"{usb_kind.label(kind)} seen, {speed_text(found[0])}"
    return work


def run(argv, timeout=20):
    """(exit code, output). A missing program or no answer is code 127, never an error."""
    try:
        done = subprocess.run(argv, text=True, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


# ---- Flipper

def flipper_talk():
    from ops_agent import flipper
    status = flipper.get_status()
    if not status:
        return "fail", "it did not answer. Unlock it, close anything else using it, then try again"
    firmware = str((status.get("device") or {}).get("firmware_version") or "")[:40]
    level = str((status.get("battery") or {}).get("charge.level") or "")
    card = {"present": "SD card in", "missing": "no SD card"}.get(status.get("sd_card"), "SD card not read")
    said = [f"firmware {firmware}" if firmware else "firmware not given", f"battery {level}%" if level.isdigit() else "", card]
    return "pass", ", ".join(part for part in said if part)


def flipper_clock():
    from . import flipper_session as fs
    offset = fs.clock_offset(*fs.clock_reading(run(fs.clock_args())[1]))
    return ("fail" if offset is None else "pass"), fs.clock_text(offset).rstrip(".")


def flipper_screen():
    from ops_agent import flipper
    return ("pass", "its screen was read") if flipper.get_screen() else ("fail", "its screen could not be read")


def flipper_listen():
    from . import flipper_session as fs
    code, text = run(fs.listen_args(433_920_000, 5), 30)
    if code or not fs._LISTENED_RE.search("\n".join(line for line in text.splitlines() if line.startswith("Listened on"))):
        return "fail", "it did not finish listening"
    return "pass", fs.listen_summary(text).split(". ")[0]


def flipper_json(*args):
    from . import flipper_session as fs
    code, text = run(["aiov2_ctl", "--flipper", *args, "--json"], 60)
    return {} if code else fs.parse_status(text)


def flipper_saved():
    """How many, never the names: this goes into a report."""
    found = flipper_json("saved")
    if not found:
        return "fail", "its saved files could not be counted"
    return "pass", ", ".join(f"{row['label']}: {row['count']}" for row in found.values())


def flipper_logs():
    found = flipper_json("logs")
    if not found:
        return "fail", "its Marauder folder could not be read"
    count = sum(found.values())
    return ("pass", f"{count} Marauder files are there to copy") if count else ("skip", "no Marauder logs are on it")


def flipper_charge():
    """What it does on this port, with the uConsole's own power beside it: try it with the charger in and out."""
    power = flipper_json("power")
    if not power:
        return "fail", "it did not say whether it is charging"
    level, current = power.get("level"), power.get("battery_ma")
    said = [power["state"] + (f" at {level}%" if level is not None else ""),
            f"{abs(current)} mA at its battery" if current else "",
            {True: "the uConsole is on its charger", False: "the uConsole is on battery"}.get(
                power.get("uconsole_on_charger"), "the uConsole's own power is not known")]
    return "pass", ", ".join(part for part in said if part)


def flipper_board():
    from . import flipper_session as fs
    from ops_agent import flipper
    status = flipper.get_status()
    state = status.get("wifi_board")
    fitted = "wifi-devboard" in (status.get("declared_modules") or []) or any(
        "marauder" in str(name).lower() for name in status.get("apps") or [])
    if state == "unchecked" and fitted:
        code, text = run(fs.bridge_args(), 60)
        if code:
            why = next((line[7:] for line in text.splitlines() if line.startswith("Error: ")), "it gave no reason")
            return "fail", f"the bridge could not be started: {why}".rstrip(".")
        end = ". Press Back on the Flipper to end the bridge"
        return ("pass", "the bridge started from here and the Wi-Fi board answered" + end) if "board answered." in text \
            and "No Wi-Fi board" not in text else ("skip", "the bridge started from here, but no Wi-Fi board answered" + end)
    if state == "present":
        return "pass", "the Wi-Fi board answered"
    return "skip", ("no Wi-Fi board answered" if state == "not-detected" else
                    "not checked. Only needed with a Wi-Fi board fitted: the Flipper tab says how")


# ---- phones

def tether(kind, root="/sys"):
    """The phone's own USB link: a row from usb_tether, or None."""
    from . import usb_tether
    rows = [row for row in usb_tether.status(root) if row["kind"] in (kind, "phone")]
    order = {"linked": 0, "joining": 1}
    return min(rows, key=lambda row: order.get(row["state"], 2), default=None)


def look_tether(kind):
    how = {"iphone": "Personal Hotspot was not switched on, or the phone does not trust this computer yet",
           "android": "USB tethering was not switched on"}[kind]

    def look(overlay):
        row = tether(kind)
        if row and row["state"] == "linked":
            return "pass", f"the phone is sharing its connection over USB ({row['mode']})"
        if overlay.clock() - overlay.since < WAIT:
            return None
        if row and row["state"] == "joining":
            return "fail", "the link is there, but the phone gave it no address"
        return "skip", how
    return look


def tether_answer(kind):
    """One small packet to the phone itself, over its own cable."""
    def work():
        row = tether(kind)
        if not row or row["state"] != "linked":
            return "skip", "the phone is not sharing its connection over USB"
        _code, text = run(["ip", "-4", "route", "show", "default", "dev", row["name"]], 5)
        gate = re.search(r"\bvia ([0-9.]+)", text)
        if not gate:
            return "fail", "the phone gave no way out to the internet"
        code, text = run(["ping", "-n", "-c", "2", "-W", "3", "-I", row["name"], gate[1]], 12)
        took = re.search(r"= [0-9.]+/([0-9.]+)/", text)
        if code:
            return "fail", "the phone did not answer over the cable"
        return "pass", "the phone answered" + (f" in {float(took[1]):.0f} ms" if took else "")
    return work


def bluetooth_link(kind):
    def work():
        from ops_agent.phone_link import Net
        net = Net()
        if not net.exists() or net.kind != kind:
            return "skip", "no Bluetooth link is set up for this phone. This test never pairs"
        return ("pass", "the Bluetooth link is up") if net.link() else ("skip", "it is set up, but not connected now")
    return work


def iphone_charge():
    from ops_agent.phone_charge import Charger
    status = Charger().status()
    if not status["phones"]:
        return "fail", "the charge control does not see it"
    asked = {"on": "charging from the uConsole", "off": "asked not to charge", "manual on": "charging, as you chose",
             "manual off": "not charging, as you chose"}.get(status["requests"][0], "charging as normal")
    return "pass", asked + (", with the uConsole on its charger" if status["on_mains"] else ", with the uConsole on battery")


# ---- anything else

def inside(route, root="/sys"):
    """The device's own interfaces, not those of something plugged into it."""
    return [p for p in _below(device(route, root)) if p.name.startswith(route + ":")]


def driver_of(route, root="/sys"):
    names = {os.path.basename(os.path.realpath(p / "driver")) for p in inside(route, root) if (p / "driver").exists()}
    return ", ".join(sorted(names))


def _under(route, folder, root="/sys"):
    """Names in /sys/class/<folder> that belong to this device."""
    home = os.path.realpath(device(route, root)) + os.sep
    return [p.name for p in _below(Path(root) / "class" / folder) if os.path.realpath(p).startswith(home)]


def others(win, root="/sys"):
    return {route: kind for route, kind in in_sockets(getattr(win, "settings", None), root).items() if kind not in OWN}


def storage_line(route, root="/sys"):
    sizes = [(name, _read(Path(root) / "class/block" / name / "size")) for name in _under(route, "block", root)
             if not (Path(root) / "class/block" / name / "partition").exists()]
    disks = [(name, int(size)) for name, size in sizes if size.isdigit() and int(size)]
    if not disks:
        return "skip", "no card or disk is in it"
    name, blocks = disks[0]
    parts = sum((p / "partition").exists() for p in _below(Path(root) / "class/block" / name))
    locked = _read(Path(root) / "class/block" / name / "ro") == "1"
    return "pass", (f"{blocks * 512 / 1e9:.0f} GB, {parts} partition{'s' if parts != 1 else ''}"
                    + (", write protected" if locked else ""))


def sound_line(route, kind, root="/sys", ask=None):
    cards = [m[1] for name in _under(route, "sound", root) if (m := re.fullmatch(r"card([0-9]+)", name))]
    if not cards:
        return "fail", "Linux made no sound device for it"
    if kind not in ("microphone", "headset"):
        return "pass", "it is ready to play sound"
    try:
        done = (ask or subprocess.run)(["arecord", "-q", "-D", f"plughw:{cards[0]}", "-d", "1", "-f", "S16_LE", "-r", "16000",
                                       "-t", "raw"], capture_output=True, timeout=6, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "skip", "it could not be tried, as arecord is missing or did not finish"
    if done.returncode or len(done.stdout) < 2000:
        return "skip", "something else is using its microphone"
    import array
    heard = array.array("h", done.stdout[:len(done.stdout) // 2 * 2])
    loudest = max(abs(v) for v in heard)
    return ("pass", f"its microphone hears sound, loudest {100 * loudest / 32768:.0f}%") if loudest > 3 else (
        "fail", "its microphone gave only silence")


def network_line(route, root="/sys"):
    names = _under(route, "net", root)
    if not names:
        return "fail", "Linux made no network device for it"
    if (Path(root) / "class/net" / names[0] / "phy80211").exists():
        return "pass", "it is a Wi-Fi adapter and it is ready"
    if _read(Path(root) / "class/net" / names[0] / "carrier") != "1":
        return "skip", "no cable or link on it"
    rate = _read(Path(root) / "class/net" / names[0] / "speed")
    return "pass", "it has a link" + (f" at {rate} Mbit/s" if rate.isdigit() else "")


def serial_line(route, root="/sys", dev="/dev"):
    names = _under(route, "tty", root)
    if not names:
        return "fail", "Linux made no serial port for it"
    if not os.access(os.path.join(dev, names[0]), os.R_OK | os.W_OK):
        return "fail", "you may not open its port. Add yourself to the dialout group"
    return "pass", "its port is ready"


def job_line(route, kind, root="/sys"):
    if kind == "storage":
        return storage_line(route, root)
    if kind in ("microphone", "headset", "speaker", "audio"):
        return sound_line(route, kind, root)
    if kind == "network":
        return network_line(route, root)
    if kind == "serial":
        return serial_line(route, root)
    if kind == "camera":
        return ("pass", "it is ready to use") if _under(route, "video4linux", root) else ("fail", "Linux made no camera for it")
    return None


def _worst(found):
    states = [state for state, _ in found]
    return "fail" if "fail" in states else "pass" if "pass" in states else "skip"


def _all(found):
    """One verdict from [(kind, (state, words))]."""
    return _worst([line for _, line in found]), ". ".join(f"{usb_kind.label(kind)}: {words}" for kind, (_, words) in found)


def _off_thread(overlay, work):
    """Run a look's slow part in the test's worker, once. None until it is done."""
    if "job" not in overlay.demo:
        overlay.demo["job"] = overlay.pool.submit(work)
    return overlay.demo["job"].result() if overlay.demo["job"].done() else None


def look_seen(overlay):
    held = others(overlay.win)
    if not held:
        return "skip", "nothing is plugged into the USB sockets"
    return _all([(kind, ("pass", speed_text(route))) for route, kind in held.items()])


def look_driver(overlay):
    held = others(overlay.win)
    if not held:
        return "skip", "nothing is plugged into the USB sockets"
    found = []
    for route, kind in held.items():
        name = driver_of(route)
        found.append((kind, ("pass", f"driver {name}") if name else ("skip", "no driver took it, so a program must drive it")))
    return _all(found)


def look_job(overlay):
    held = {route: kind for route, kind in others(overlay.win).items() if kind not in PRESSED}

    def work():
        found = [(kind, line) for route, kind in held.items() if (line := job_line(route, kind))]
        return _all(found) if found else ("skip", "nothing plugged in needs this step")
    return _off_thread(overlay, work)


def look_press(overlay):
    """Count its reports. An idle key or button sends none, so a rise means it was used."""
    held = {route: kind for route, kind in others(overlay.win).items() if kind in PRESSED}
    if not held:
        return "skip", "no keyboard, mouse or gamepad is plugged in"
    counts = {route: int(value) for route in held if (value := _read(device(route) / "urbnum")).isdigit()}
    first = overlay.demo.setdefault("first", counts)
    moved = [held[route] for route, count in counts.items() if count - first.get(route, count) >= 2]
    if len(moved) == len(held):
        return "pass", ". ".join(f"{usb_kind.label(kind)}: it sent what you did" for kind in moved)
    if overlay.clock() - overlay.since < WAIT:
        return None
    if moved:
        return "pass", ". ".join(f"{usb_kind.label(kind)}: it sent what you did" for kind in moved) + ". The rest were not used"
    return "skip", "nothing was pressed or moved"


# ---- the steps

def groups(Check):
    """{group: (title, about, checks)}, made with the kit test's own Check."""
    def step(group, key, title, text, work=None, look=None, **more):
        return Check(f"{group}-{key}", title, text, work, look, **more)

    def phone(kind, name, switch):
        return (
            step(kind, "bluetooth", "Bluetooth link", "A phone can share its connection over Bluetooth as well. This only looks "
                 "at a link you have already set up.", bluetooth_link(kind)),
            step(kind, "tether", "Sharing over USB", f"{switch} Then this waits for the link. Press Skip if you do not use it.",
                 look=look_tether(kind), limit=WAIT + 10),
            step(kind, "answer", "Does it answer", f"One small message to the {name} over its cable, to see that the link "
                 "carries data.", tether_answer(kind)),
        )
    return {
        "FLIPPER": ("Flipper", "Reads its firmware, battery, clock and screen, and listens for five seconds.", (
            step("flipper", "usb", "On USB", "The Flipper shows as a small picture beside its socket.", on_usb("flipper")),
            step("flipper", "talk", "Talk to it", "Asks the Flipper for its firmware, battery and SD card.", flipper_talk,
                 tab="Flipper", limit=40),
            step("flipper", "charge", "Charging", "Whether it is charging from the uConsole, and what the uConsole runs on. "
                 "Run this again with the uConsole's charger out to compare.", flipper_charge, tab="Flipper", limit=70),
            step("flipper", "clock", "Clock", "Reads its clock beside this one. Nothing is set.", flipper_clock, tab="Flipper", limit=40),
            step("flipper", "screen", "Screen", "The Flipper tab can show the Flipper's own screen here.", flipper_screen,
                 tab="Flipper", limit=40),
            step("flipper", "listen", "Listen", "It listens on 433.92 MHz for five seconds. It only receives.", flipper_listen,
                 tab="Flipper", limit=50),
            step("flipper", "saved", "What is saved", "Counts its NFC, RFID, infrared and sub-GHz files. None is opened.",
                 flipper_saved, tab="Flipper", limit=70),
            step("flipper", "logs", "Marauder logs", "Counts the logs its Marauder app has saved. The Flipper tab can copy "
                 "them here.", flipper_logs, tab="Flipper", limit=70),
            step("flipper", "board", "Wi-Fi board", "An ESP32 board on its header adds the Marauder tab. If its "
                 "Marauder app is installed, I open GPIO on the Flipper and press OK once to start the bridge, then ask the "
                 "board. Press Back on the Flipper afterwards.", flipper_board, tab="Flipper", limit=90),
        )),
        "IPHONE": ("iPhone or iPad", "Checks charging, Personal Hotspot over USB and the Bluetooth link.", (
            step("iphone", "usb", "On USB", "The phone shows as a small picture beside its socket. If it asks, unlock it and "
                 "choose Trust.", on_usb("iphone")),
            step("iphone", "charge", "Charging", "The uConsole can stop a phone charging from its own battery. This only reads "
                 "how it is set.", iphone_charge, tab="Power"),
            *phone("iphone", "phone", "On the phone, unlock it and switch on Settings > Personal Hotspot."),
        )),
        "ANDROID": ("Android phone", "Checks USB tethering and the Bluetooth link.", (
            step("android", "usb", "On USB", "The phone shows as a small picture beside its socket.", on_usb("android")),
            *phone("android", "phone", "On the phone, switch on USB tethering. It is under Hotspot and tethering."),
        )),
        "DEVICES": ("Other devices", "Drives, sound, cameras, network adapters, serial boards, gamepads, keyboards and mice.", (
            step("devices", "seen", "What is plugged in", "Each device on the USB sockets, and how fast it is connected.",
                 look=look_seen),
            step("devices", "driver", "Drivers", "Linux needs a driver for most devices. This says which one each has.",
                 look=look_driver),
            step("devices", "job", "Ready to use", "Looks for the disk, sound, camera, network or serial port each should give. A "
                 "microphone is heard for one second and nothing is kept.", look=look_job),
            step("devices", "press", "Press something", "Now press a button or a key on it, or move the mouse. This waits for "
                 "it to arrive.", look=look_press, limit=WAIT + 10),
        )),
    }


# ---- the offer

def build_offers(win):
    """Watch for a kind of device that has not been offered a test, and offer once."""
    from PyQt6.QtCore import QObject, QTimer
    from PyQt6.QtWidgets import QApplication

    class Offers(QObject):
        def __init__(self):
            super().__init__(win)
            self.last, self.shown = set(), ""
            self.names, self.calm = None, 0
            self.asked = set()                          # this run's, so an ignored offer is not repeated
            self.timer = QTimer(self)
            self.timer.setInterval(POLL_MS)
            self.timer.timeout.connect(self.look)
            self.timer.start()

        def known(self):
            held = win.settings.get(SETTING)
            return {k for k in held if isinstance(k, str)} if isinstance(held, list) else set()

        def busy(self):
            return (getattr(win, "_closing", False) or win.tour_overlay is not None or win.rail_busy or not win.isActiveWindow()
                    or QApplication.activeModalWidget() is not None)

        def kinds(self):
            """What is plugged in. Read again only for a few looks after something came or went."""
            names = [p.name for p in _below("/sys/bus/usb/devices")]
            self.calm = self.calm + 1 if names == self.names else 0
            self.names = names
            return plugged(win.settings) if self.calm < SETTLED else self.last

        def look(self):
            now = self.kinds()
            steady, self.last = now & self.last, now    # there twice running, so a phone has finished settling
            if self.shown:
                if self.shown not in now:
                    win.notifier.withdraw(KEY)
                    self.asked.discard(self.shown)      # it went before they could answer
                    self.shown = ""
                elif win.tour_overlay is not None:
                    win.notifier.withdraw(KEY)          # not over a test or its results; it comes back after
                    self.asked.discard(self.shown)
                    self.shown = ""
                return
            fresh = sorted(steady - self.known() - self.asked, key=lambda kind: kind not in OWN)
            if not fresh or self.busy():
                return
            kind = fresh[0]
            name = usb_kind.label(kind)
            if win.notifier.offer(SOURCE, f"New here: {name}", "Shall I check that it works with the uConsole? It takes about a "
                                  "minute. It is in Settings > Debug whenever you want it.",
                                  (("Test it", lambda: self.answer(kind, True)), ("Not now", lambda: self.answer(kind, False))),
                                  key=KEY):
                self.shown = kind
                self.asked.add(kind)

        def answer(self, kind, test):
            from . import data, kit_test
            self.shown = ""
            held = sorted(self.known() | {kind})
            win.settings[SETTING] = held
            data.save_settings(win.settings)
            if test:
                QTimer.singleShot(0, lambda: kit_test.start(win, group_of(kind)))

    return Offers()
