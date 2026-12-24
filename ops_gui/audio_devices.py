"""The sound devices as the app shows them: the last reading, the way to change it, and the person's own choice kept.

The commands run on a thread of their own (see ops_agent.sound_devices). The output's volume is not here: volume.py has it."""
import shutil
import threading
import time

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from ops_agent import sound_devices as sound
from ops_agent.sound_devices import INPUT, OUTPUT

from . import volume

SAVED = {OUTPUT: "audio_output", INPUT: "audio_input"}      # settings keys: the lasting name of the device last chosen here
SEEN = {OUTPUT: "audio_output_seen", INPUT: "audio_input_seen"}      # and the one the system used when the app last looked
EVERY_MS = 3000                                             # while the page shows, for things plugged in and out
WATCH_MS = 60000                                            # while a choice is kept, to notice one made somewhere else
QUIET_S = 5                                                 # after a choice of ours, before a different default counts as somebody else's


class Devices(QObject):
    """`found` is the last reading, or None before the first. `changed` is sent whenever it is different, `read` after
    every reading, and `done` when what was asked for has reached the sound server."""
    changed, read, done = pyqtSignal(), pyqtSignal(), pyqtSignal()

    def __init__(self, run=sound.run_command, which=shutil.which, start=volume.on_a_thread, clock=time.monotonic, wait=sound.wait_for):
        super().__init__()
        self.run, self.which, self.start, self.clock, self.wait = run, which, start, clock, wait
        self.found, self.reads, self.chose_at = None, 0, {}
        self.lock, self.busy, self.wanted = threading.Lock(), False, {}

    @property
    def ready(self):
        return self.found is not None and bool(self.found.tool)

    def of(self, kind):
        return self.found.of(kind) if self.ready else ()

    def current(self, kind):
        return self.found.current(kind) if self.ready else None

    def refresh(self):
        self._work()

    def choose(self, kind, name):
        """Use this device from now on. False when it is not here."""
        device = self.found.named(kind, name) if self.ready else None
        if device is None:
            return False
        self.chose_at[kind] = self.clock()
        self._want(kind, device, self.found.having(kind, name, default=True))
        return True

    def settling(self, kind):
        """Whether a choice of ours is so new that the system may still be moving to it."""
        at = self.chose_at.get(kind)
        return at is not None and self.clock() - at <= QUIET_S

    def gain(self, level):
        """Set how loud the microphone in use is taken, 0 to 150 percent. That also takes its mute off."""
        device = self.current(INPUT)
        if device is not None:
            level = max(0, min(sound.MOST_GAIN, round(level)))
            if device.muted and level > 0:
                self.mute(False)
            self._want("gain", (device, level), self.found.having(INPUT, device.name, level=level))

    def mute(self, on):
        device = self.current(INPUT)
        if device is not None:
            self._want("mute", (device, bool(on)), self.found.having(INPUT, device.name, muted=bool(on)))

    def _want(self, what, value, shown):
        with self.lock:
            self.wanted[what] = value                       # a later press replaces an earlier one
        self._show(shown)
        self._work()

    def _show(self, found):
        if found != self.found:
            self.found = found
            self.changed.emit()

    def _work(self):
        with self.lock:
            if self.busy:
                return                                      # the thread that is running sees to it
            self.busy = True
        self.start(self._loop)

    def _do(self, wanted):
        now = self.found
        for kind in (OUTPUT, INPUT):
            device = wanted.get(kind)
            if device is not None and sound.choose(now, kind, device, self.run):
                self.wait(lambda kind=kind, device=device: getattr(sound.look(self.run, self.which).current(kind), "name", "") == device.name)
        if "mute" in wanted:
            sound.mute_input(now, *wanted["mute"], self.run)
        if "gain" in wanted:
            sound.set_gain(now, *wanted["gain"], self.run)

    def _loop(self):
        worked = False
        while True:
            with self.lock:
                wanted, self.wanted = self.wanted, {}
            if wanted:
                self._do(wanted)
                worked = True
            found = sound.look(self.run, self.which)
            with self.lock:
                if self.wanted:
                    continue                                # pressed again meanwhile, so that reading is already old
                self.busy = False
                break
        self.reads += 1
        try:
            self._show(found)
            self.read.emit()
            if worked:
                self.done.emit()
        except RuntimeError:
            pass                                            # the app has closed


class InputGain(QObject):
    """The microphone in use, in the shape that volume_ui's bar works with."""
    changed = pyqtSignal()
    most = sound.MOST_GAIN

    def __init__(self, devices):
        super().__init__()
        self.devices = devices
        devices.changed.connect(self.changed)

    @property
    def ready(self):
        return self.devices.current(INPUT) is not None

    @property
    def level(self):
        device = self.devices.current(INPUT)
        return None if device is None else min(self.most, device.level)

    @property
    def muted(self):
        device = self.devices.current(INPUT)
        return device is not None and device.muted

    def words(self):
        return "None" if not self.ready else "Muted" if self.muted else f"{self.level}%"

    def refresh(self):
        pass                                                # the page reads the devices, and this with them

    def set(self, level):
        self.devices.gain(level)

    def step(self, way):
        if self.ready:
            self.set(volume.stepped(self.level, way, self.most))

    def mute(self, on=None):
        if self.ready:
            self.devices.mute(not self.muted if on is None else on)


class Keeper(QObject):
    """Keeps the person's choice of devices, and never argues with the system. A different default while the last one is
    still here was chosen somewhere else, so it becomes the choice, even if that happened while the app was closed. Our
    choice is put back only when it was unplugged, has come back, and nobody has chosen another since."""

    def __init__(self, win, devices):
        super().__init__(win)
        self.win, self.devices, self.output = win, devices, None
        devices.read.connect(self.look)
        devices.done.connect(self.read_volume)
        self.timer = QTimer(self)
        self.timer.setInterval(WATCH_MS)
        self.timer.timeout.connect(devices.refresh)

    def saved(self, kind, where=SAVED):
        value = self.win.settings.get(where[kind])
        return value if isinstance(value, str) else ""

    def start(self):
        if any(map(self.saved, SAVED)):
            self.timer.start()
            self.devices.refresh()

    def read_volume(self):
        volume.system().refresh(True)                       # the volume is that of the output in use

    def look(self):
        now = self.devices.current(OUTPUT)
        if now is not None and now.name != self.output:
            self.output = now.name
            self.read_volume()
        for kind in SAVED:
            self.settle(kind)

    def settle(self, kind):
        """Compare the system's default with our choice and with what the system used last time."""
        name, seen, now = self.saved(kind), self.saved(kind, SEEN), self.devices.current(kind)
        if not name or now is None or self.devices.settling(kind):
            return
        def here(device):
            return self.devices.found.named(kind, device) is not None
        if now.name == name:
            self.remember(kind, name, name)
        elif now.name == seen and here(name):
            self.remember(kind, name, name)                 # if the system will not have it, the next reading adopts the system's
            self.devices.choose(kind, name)
        elif now.name != seen and (here(name) or here(seen)):
            self.remember(kind, now.name, now.name)
        else:
            self.remember(kind, name, now.name)             # ours is unplugged, and the system fell back to this one

    def remember(self, kind, name, seen):
        keep(self.win, SAVED[kind], name)
        keep(self.win, SEEN[kind], seen)

    def choose(self, kind, name):
        """The person's own choice. True when that device is here."""
        if not self.devices.choose(kind, name):
            return False
        self.remember(kind, name, name)
        self.timer.start()
        return True


def keep(win, key, value):
    from . import squelch_view
    if win.settings.get(key) != value:
        squelch_view.save(win, key, value)


_shared = None


def shared():
    """The one list of devices that every part of the app shares."""
    global _shared
    if _shared is None:
        _shared = Devices()
    return _shared


def how_loud():
    """The volume of the output in use, in words, or '' when it is not known."""
    now = volume.system()
    return now.words() if now.ready else ""


def keeper(win):
    """The window's keeper of the person's choice, made once."""
    made = getattr(win, "audio_keeper", None)
    if made is None:
        made = win.audio_keeper = Keeper(win, shared())
    return made
