"""Reads short lines aloud with espeak-ng, on this device and with no network. One voice, one line at a time.

Nothing here needs a screen. Text goes to the program on its standard input, never on its command line, so other
users' process lists do not show it."""
import queue
import re
import shutil
import subprocess
import threading

PACKAGE = "espeak-ng"
MISSING = "The voice is not installed. Install it with: sudo apt install espeak-ng"
VOICE = ("-v", "en-gb", "-s", "160", "-p", "30", "-g", "2")      # a low, even, plainly robotic voice
LONGEST = 400                                                       # characters in one line
LINE_LIMIT = 60                                                     # seconds before a stuck line is stopped
SAID_AS = (                                                         # what the voice would otherwise mangle
    (r"\bMB/s", "megabytes a second"), (r"\bGB\b", "gigabytes"), (r"\bMHz\b", "megahertz"),
    (r"\bkHz\b", "kilohertz"), (r"\bdBm\b", "d B m"), (r"\bGPS\b", "G P S"), (r"\bUSB\b", "U S B"),
    (r"\bSDR\b", "S D R"), (r"\bLoRa\b", "Lora"), (r"\bWi-Fi\b", "why fi"), (r"\bgpsd\b", "G P S D"),
    (r"/dev/\S+", "its port"), (r"%", " percent"),
)


def tool(which=shutil.which):
    return which("espeak-ng") or which("espeak")


def spoken(text):
    """One line as it should be said: no markup, no line breaks, short names spelled out."""
    text = re.sub(r"<[^>]*>", " ", str(text)).replace("`", "")
    text = re.sub(r"\s*\n\s*", ". ", text.strip())
    for pattern, words in SAID_AS:
        text = re.sub(pattern, words, text)
    text = re.sub(r"[^\w\s.,:;'?!()/+-]", " ", text)
    text = re.sub(r"\.(?:\s*\.)+", ".", text)
    return re.sub(r"\s+", " ", text).strip()[:LONGEST]


class Narrator:
    """Says lines in order on its own thread. `say` never waits and never raises: a test must not fail for its voice."""

    def __init__(self, which=shutil.which, popen=subprocess.Popen):
        self.tool, self.popen = tool(which), popen
        self.lines, self.lock = queue.Queue(), threading.Lock()
        self.waiting, self.proc, self.closed, self.fault = 0, None, False, ""
        self.turn = 0                                               # goes up at each hush, so older lines are dropped
        self.thread = None

    @property
    def ready(self):
        return bool(self.tool) and not self.closed

    def busy(self):
        with self.lock:
            return self.waiting > 0

    def say(self, text):
        line = spoken(text)
        if not line or not self.ready:
            return False
        with self.lock:
            self.waiting += 1
            turn = self.turn
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="narrator", daemon=True)
                self.thread.start()
        self.lines.put((turn, line))
        return True

    def hush(self):
        """Stop the line being said and drop the ones behind it."""
        with self.lock:
            self.turn += 1
            proc = self.proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass

    def close(self):
        self.closed = True
        self.hush()
        self.lines.put(None)

    def _run(self):
        while True:
            item = self.lines.get()
            if item is None:
                return
            try:
                self._speak(*item)
            except (OSError, subprocess.SubprocessError) as exc:
                self.fault = type(exc).__name__
            finally:
                with self.lock:
                    self.waiting -= 1
                    self.proc = None

    def _speak(self, turn, line):
        with self.lock:                                             # so a hush cannot slip between the check and the start
            if turn != self.turn:
                return
            self.proc = proc = self.popen([self.tool, *VOICE, "--stdin"], stdin=subprocess.PIPE,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            proc.communicate(line.encode(), timeout=LINE_LIMIT)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            self.fault = "TimeoutExpired"
            return
        if proc.returncode and turn == self.turn:
            self.fault = f"exit {proc.returncode}"
