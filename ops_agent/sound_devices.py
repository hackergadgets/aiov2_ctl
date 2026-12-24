"""What can play and what can listen here: read from the sound server, chosen there, and a microphone to test with.

Everything goes through `pactl`, which talks to PipeWire and to PulseAudio, or through PipeWire's own `wpctl` without it.
A device is known by the sound server's own name for it, which stays the same when it is unplugged and put back.
What the microphone hears here is only ever kept in memory. Needs no Qt, NumPy or app."""
import array
import math
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, replace

LIMIT_S = 2                                                 # the longest one command may take
MOST_GAIN = 150                                             # percent, for a microphone
OUTPUT, INPUT = "output", "input"
OWN = "aio-squelch"                                         # the start of the names of Squelch's own echo canceller (ears.py)
NOTHING = ("auto_null",)                                    # what a sound server shows when it has no output at all
SETTLE_S = 1.0                                              # for a new choice to show in the sound server's own list
RATE, BLOCK = 16000, 1600                                   # 50 ms of 16-bit sound at a time
TOOLS_MISSING = "This needs parecord and pacat. Install them with: sudo apt install pulseaudio-utils"


def run_command(argv):
    """The command's output, or None when it could not be run or did not work."""
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=LIMIT_S, stdin=subprocess.DEVNULL,
                              env=dict(os.environ, LC_ALL="C"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


@dataclass(frozen=True)
class Device:
    name: str                                               # the sound server's own, which stays the same
    label: str                                              # for people
    number: str                                             # changes each time it is plugged in
    level: int = 0                                          # percent
    muted: bool = False
    default: bool = False

    @property
    def bluetooth(self):
        return self.name.startswith("bluez")


@dataclass(frozen=True)
class Found:
    outputs: tuple = ()
    inputs: tuple = ()
    tool: str = ""                                          # "pactl", "wpctl", or "" when no sound server answers

    def of(self, kind):
        return self.outputs if kind == OUTPUT else self.inputs

    def current(self, kind):
        return next((device for device in self.of(kind) if device.default), None)

    def named(self, kind, name):
        return next((device for device in self.of(kind) if device.name == name), None)

    def having(self, kind, name, **values):
        """The same, with one device changed. A new default takes the place of the old one."""
        changed = tuple(replace(device, **values) if device.name == name else
                        replace(device, default=False) if values.get("default") else device for device in self.of(kind))
        return replace(self, **{"outputs" if kind == OUTPUT else "inputs": changed})


# ---- reading

def told_apart(devices):
    """Two devices with one label get a number each."""
    seen, labels = {}, [device.label for device in devices]
    out = []
    for device in devices:
        seen[device.label] = seen.get(device.label, 0) + 1
        out.append(replace(device, label=f"{device.label} {seen[device.label]}") if labels.count(device.label) > 1 else device)
    return tuple(out)


def from_pactl(text, default):
    """The devices in `pactl list sinks` or `pactl list sources`. The copy of what an output plays is not a microphone."""
    found = []
    for block in re.split(r"^(?=(?:Sink|Source) #\d+)", text or "", flags=re.M):
        number = re.match(r"(?:Sink|Source) #(\d+)", block)
        if not number:
            continue
        fields = {key: value.strip() for key, value in re.findall(r"^\t([A-Z][\w ]*): ?(.*)$", block, re.M)}
        kind = re.search(r'^\t\tdevice\.class = "([^"]*)"', block, re.M)
        name = fields.get("Name", "")
        if not name or name in NOTHING or name.startswith(OWN) or name.endswith(".monitor") or \
                fields.get("Monitor of Sink", "n/a") != "n/a" or kind and kind[1] == "monitor":
            continue
        shares = re.findall(r"(\d+)%", fields.get("Volume", ""))
        label = " ".join(fields.get("Description", "").split())
        found.append(Device(name, label if label and label != "(null)" else name, number[1], max(map(int, shares), default=0),
                            fields.get("Mute") == "yes", name == default))
    return told_apart(found)


def from_wpctl(text, run):
    """(outputs, inputs) in `wpctl status`. Its list has no lasting names, so each device is asked for its own."""
    found, part, kind = {OUTPUT: [], INPUT: []}, "", None
    for line in (text or "").splitlines():
        if line[:1].isalpha():
            part, kind = line.strip(), None
            continue
        head = re.search(r"[├└]─ ([\w ]+):", line)
        if head:
            kind = {"Sinks": OUTPUT, "Sources": INPUT}.get(head[1]) if part == "Audio" else None
            continue
        row = re.match(r"[ │]*(\*?)\s*(\d+)\. (.*?)\s*\[vol: ([\d.]+)( MUTED)?\]", line)
        if not kind or not row:
            continue
        name = re.search(r'node\.name = "([^"]+)"', run(["wpctl", "inspect", row[2]]) or "")
        name = name[1] if name else row[3]
        if name not in NOTHING and not name.startswith(OWN):
            found[kind].append(Device(name, row[3], row[2], round(float(row[4]) * 100), bool(row[5]), bool(row[1])))
    return told_apart(found[OUTPUT]), told_apart(found[INPUT])


def look(run=run_command, which=shutil.which):
    """Every output and microphone there is now."""
    if which("pactl"):
        info = run(["pactl", "info"])
        if info:
            defaults = dict(re.findall(r"^Default (Sink|Source): (.*)$", info, re.M))
            return Found(from_pactl(run(["pactl", "list", "sinks"]), defaults.get("Sink", "").strip()),
                         from_pactl(run(["pactl", "list", "sources"]), defaults.get("Source", "").strip()), "pactl")
    if which("wpctl"):
        status = run(["wpctl", "status"])
        if status:
            return Found(*from_wpctl(status, run), "wpctl")
    return Found()


# ---- changing

def choose(found, kind, device, run=run_command):
    """Make this the sound server's own choice. What is playing moves with it. True when it was taken."""
    if found.tool == "wpctl":
        return run(["wpctl", "set-default", device.number]) is not None         # which moves what plays by itself
    word = "sink" if kind == OUTPUT else "source"
    if run(["pactl", f"set-default-{word}", device.name]) is None:
        return False
    if kind == OUTPUT:
        for line in (run(["pactl", "list", "short", "sink-inputs"]) or "").splitlines():
            stream, _, rest = line.partition("\t")
            if stream.isdigit() and rest.split("\t")[0] != device.number:
                run(["pactl", "move-sink-input", stream, device.name])
    return True


def set_gain(found, device, level, run=run_command):
    level = max(0, min(MOST_GAIN, round(level)))
    if found.tool == "wpctl":
        return run(["wpctl", "set-volume", "-l", f"{MOST_GAIN / 100:.1f}", device.number, f"{level / 100:.2f}"]) is not None
    return run(["pactl", "set-source-volume", device.name, f"{level}%"]) is not None


def mute_input(found, device, on, run=run_command):
    if found.tool == "wpctl":
        return run(["wpctl", "set-mute", device.number, str(int(on))]) is not None
    return run(["pactl", "set-source-mute", device.name, str(int(on))]) is not None


# ---- for an assistant

def public_label(found, kind, device):
    """What may leave this device: a Bluetooth name is often a person's own, so it is only said to be Bluetooth."""
    if not device.bluetooth:
        return device.label
    wireless = [other.name for other in found.of(kind) if other.bluetooth]
    return "Bluetooth " + ("output" if kind == OUTPUT else "microphone") + (f" {wireless.index(device.name) + 1}" if wireless[1:] else "")


def matching(found, kind, words):
    """The one device these words mean, or None when none or several do."""
    words = " ".join(str(words).split()).casefold()
    names = [(device, {device.label.casefold(), public_label(found, kind, device).casefold()}) for device in found.of(kind)]
    for fits in (lambda name: name == words, lambda name: words in name):
        good = [device for device, known in names if any(map(fits, known))]
        if len(good) == 1:
            return good[0]
    return None


# ---- the microphone while it is being tested

def meter(peak):
    """0 to 1 on a scale the ear agrees with, from a peak of 0 to 1. Nothing shows below -60 dB."""
    return 0.0 if peak <= .001 else min(1.0, 1 + math.log10(peak) / 3)


def _end(proc):
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
        except OSError:
            pass


class Probe:
    """An open microphone that only says how loud it is, and keeps a few seconds in memory when asked to."""

    def __init__(self, which=shutil.which, popen=subprocess.Popen):
        self.tool, self.popen = which("parecord"), popen
        self.proc, self.closed, self.failed = None, False, False
        self.level, self.clip, self.left = 0.0, bytearray(), 0
        self.lock = threading.Lock()

    def start(self):
        threading.Thread(target=self._listen, name="mic-meter", daemon=True).start()

    def _listen(self):
        try:
            self.proc = self.popen([self.tool or "parecord", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=50",
                                    "--client-name=AIO v2 microphone test"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
            while not self.closed:
                raw = self.proc.stdout.read(BLOCK)
                if len(raw) < BLOCK:
                    break
                self._take(raw)
        except (OSError, ValueError):
            pass
        self.failed = not self.closed
        self.level = 0.0
        _end(self.proc)
        if self.proc is not None:
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def _take(self, raw):
        samples = array.array("h", raw)
        self.level = max(max(samples), -min(samples)) / 32768
        with self.lock:
            if self.left > 0:
                part = raw[:self.left]
                self.clip += part
                self.left -= len(part)

    def keep(self, seconds):
        with self.lock:
            self.clip, self.left = bytearray(), int(seconds * RATE) * 2

    def full(self):
        return bool(self.clip) and self.left <= 0

    def take(self):
        """The clip, which is not kept here any more."""
        with self.lock:
            clip, self.clip, self.left = self.clip, bytearray(), 0
        return clip

    def close(self):
        """Stop at once. The listening thread clears up after it."""
        self.closed = True
        self.take()
        _end(self.proc)


class Player:
    """Plays one clip from memory through the output in use, and forgets it."""

    def __init__(self, clip, rate=RATE, which=shutil.which, popen=subprocess.Popen):
        self.clip, self.rate, self.which, self.popen = clip, rate, which, popen
        self.proc, self.stopped, self.done, self.failed = None, False, threading.Event(), False

    def start(self):
        threading.Thread(target=self.play, name="sound-test", daemon=True).start()

    def play(self):
        try:
            if self.which("pacat"):
                argv = ["pacat", "--playback", "--raw", "--format=s16le", f"--rate={self.rate}", "--channels=1", "--client-name=AIO v2 sound test"]
            else:
                argv = ["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(self.rate), "-c", "1", "-"]
            if not self.stopped:
                self.proc = self.popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if self.stopped:
                    _end(self.proc)
                self.proc.communicate(bytes(self.clip))
                self.failed = bool(self.proc.returncode) and not self.stopped
        except (OSError, ValueError):
            self.failed = not self.stopped
        finally:
            self.clip = b""
            self.done.set()

    def stop(self):
        self.stopped = True
        _end(self.proc)


def chime(rate=48000):
    """Two short notes, loud enough to hear and not to startle."""
    out = array.array("h")
    for pitch, seconds in ((660, .18), (880, .32)):
        many = int(rate * seconds)
        for i in range(many):
            edge = min(1.0, i / (rate * .01), (many - i) / (rate * .06))
            out.append(int(8000 * edge * math.sin(2 * math.pi * pitch * i / rate)))
    return out.tobytes()


def wait_for(ready, seconds=SETTLE_S, step=.1, sleep=time.sleep):
    """Ask `ready` now and then until it holds or the time is up. Returns its last answer."""
    for _ in range(int(seconds / step)):
        if ready():
            return True
        sleep(step)
    return ready()
