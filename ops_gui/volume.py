"""The uConsole's own volume: what the sound server is set to, 0 to 100, and whether it is muted.

Everything the app plays goes through the same output, so this one level is what every volume control in the app moves.
The commands run on a thread of their own. The screen shows the last reading, and a change shows at once."""
import os
import re
import shutil
import subprocess
import threading
import time

from PyQt6.QtCore import QObject, pyqtSignal

STEP = 5
LIMIT_S = 2                                                 # the longest one command may take
EVERY_S = 1.5                                               # readings are no closer together than this
SINK, SINK_WP = "@DEFAULT_SINK@", "@DEFAULT_AUDIO_SINK@"


def run_command(argv):
    """The command's output, or None when it could not be run or did not work."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=LIMIT_S, stdin=subprocess.DEVNULL,
                              env=dict(os.environ, LC_ALL="C"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def clamp(level):
    return max(0, min(100, round(level)))


def stepped(level, way):
    """The next step of five up or down. From between two steps it goes to the nearer end first."""
    return clamp((level // STEP + 1) * STEP if way > 0 else -(-level // STEP) * STEP - STEP)


def read(run=run_command, which=shutil.which):
    """(level, muted) of the default output, or None when there is no sound server to ask."""
    if which("pactl"):
        shares = re.findall(r"(\d+)%", run(["pactl", "get-sink-volume", SINK]) or "")
        if shares:
            muted = "yes" in (run(["pactl", "get-sink-mute", SINK]) or "").lower()
            return clamp(max(map(int, shares))), muted
    if which("wpctl"):
        said = run(["wpctl", "get-volume", SINK_WP]) or ""
        found = re.search(r"Volume:\s*([\d.]+)", said)
        if found:
            return clamp(float(found[1]) * 100), "MUTED" in said
    return None


def write(level=None, muted=None, run=run_command, which=shutil.which):
    """Set the level, the mute, or both. True when the sound server took them."""
    good = True
    for tool, volume, mute in (("pactl", lambda v: ["pactl", "set-sink-volume", SINK, f"{v}%"],
                                lambda on: ["pactl", "set-sink-mute", SINK, str(int(on))]),
                               ("wpctl", lambda v: ["wpctl", "set-volume", "-l", "1.0", SINK_WP, f"{v / 100:.2f}"],
                                lambda on: ["wpctl", "set-mute", SINK_WP, str(int(on))])):
        if not which(tool):
            continue
        good = True
        if level is not None:
            good = run(volume(clamp(level))) is not None
        if muted is not None:
            good = run(mute(muted)) is not None and good
        if good:
            return True
    return False


def on_a_thread(work):
    threading.Thread(target=work, name="volume", daemon=True).start()


class SystemVolume(QObject):
    """The last reading, and the way to change it. `changed` is sent whenever the reading does."""
    changed = pyqtSignal()

    def __init__(self, run=run_command, which=shutil.which, start=on_a_thread, clock=time.monotonic):
        super().__init__()
        self.run, self.which, self.start, self.clock = run, which, start, clock
        self.level, self.muted = None, False                # None: no sound server, or not read yet
        self.lock, self.busy, self.asked = threading.Lock(), False, None
        self.wanted = {}                                    # what is still to be set; a later press replaces an earlier one

    @property
    def ready(self):
        return self.level is not None

    def words(self):
        return "No sound" if not self.ready else "Muted" if self.muted else f"{self.level}%"

    def refresh(self, force=False):
        """Read the level again, away from the screen's thread. Cheap to call often."""
        now = self.clock()
        if force or self.asked is None or now - self.asked >= EVERY_S:
            self.asked = now
            self._work()

    def set(self, level):
        """Go to this level. Any level above nothing also takes the mute off."""
        if self.ready:
            self._want(level=clamp(level), **({"muted": False} if self.muted and level > 0 else {}))

    def step(self, way):
        if self.ready:
            self.set(stepped(self.level, way))

    def mute(self, on=None):
        if self.ready:
            self._want(muted=not self.muted if on is None else bool(on))

    def _want(self, **values):
        with self.lock:
            self.wanted.update(values)
        self._show(values.get("level", self.level), values.get("muted", self.muted))
        self._work()

    def _show(self, level, muted):
        if (level, muted) != (self.level, self.muted):
            self.level, self.muted = level, muted
            self.changed.emit()

    def _work(self):
        with self.lock:
            if self.busy:
                return                                      # the thread that is running sees to it
            self.busy = True
        self.start(self._loop)

    def _loop(self):
        while True:
            with self.lock:
                wanted, self.wanted = self.wanted, {}
            if wanted:
                write(**wanted, run=self.run, which=self.which)
            found = read(self.run, self.which)
            with self.lock:
                if self.wanted:
                    continue                                # pressed again meanwhile, so that reading is already old
                self.busy = False
                break
        try:
            self._show(*(found or (None, False)))
        except RuntimeError:
            pass                                            # the app has closed


_shared = None


def system():
    """The one volume every control shares."""
    global _shared
    if _shared is None:
        _shared = SystemVolume()
    return _shared
