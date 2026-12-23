"""Squelch's voice: the narrator's queue, with a brighter character and a mouth that follows every sound.

ops_agent/voice_synth.py makes the sound and says which mouth shape goes with each moment. This plays it and keeps time.
Where that cannot run, the narrator's plain voice is used and the mouth just moves."""
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import narrate

SYNTH = Path(__file__).with_name("voice_synth.py")
LAG = 0.09                                                  # seconds between handing sound over and hearing it
PIECE = 0.05                                                # seconds of sound handed over at once, so a hush is quick
# The desktop remembers a volume for each program by name, and one left at nothing silenced him. So he has a name of his
# own and always starts at full: his own slider and the uConsole's volume set how loud he is.
PLAYERS = (("paplay", ("--client-name=AIO v2 Squelch voice", "--volume=65536", "--raw", "--channels=1", "--format=s16le", "--latency-msec=60", "--rate={}")),
           ("pw-play", ("--volume", "1.0", "--raw", "--channels", "1", "--format", "s16", "--latency", "60ms", "--rate", "{}", "-")))
SLIDERS = {"volume": 80, "pitch": 45, "speed": 45, "tone": 40, "expression": 40}      # the same as voice_synth's own
PLAIN = ("mid", "open", "narrow", "closed", "round", "narrow")


def player(rate, which=shutil.which):
    for name, options in PLAYERS:
        path = which(name)
        if path:
            return [path, *(o.format(rate) for o in options)]
    return None


def make(line, sound=None, run=subprocess.run):
    """(rate, mouth, samples) for one line, or None."""
    try:
        done = run([sys.executable, "-I", str(SYNTH)], input=json.dumps({**(sound or {}), "text": line}).encode(), stdout=subprocess.PIPE,
                   stderr=subprocess.DEVNULL, timeout=20)
        head, _, samples = done.stdout.partition(b"\n")
        told = json.loads(head)
        rate, mouth = int(told["rate"]), [(float(at), str(name)) for at, name in told["mouth"]]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None
    return (rate, mouth, samples) if done.returncode == 0 and samples and 4000 <= rate <= 96000 else None


def settings(saved):
    """The voice settings to use, from the app's saved ones. voice_synth fills in what is missing."""
    found = {name: (saved or {}).get("squelch_" + name) for name in SLIDERS}
    return {name: value for name, value in found.items() if isinstance(value, int) and not isinstance(value, bool)}


class Voice(narrate.Narrator):
    def __init__(self, which=shutil.which, popen=subprocess.Popen, make=make, sound=dict):
        super().__init__(which, popen)
        self.which, self.make, self.sound = which, make, sound  # sound(): the settings for the next line
        self.playing = None                                 # (when it began, mouth) while a line is being heard
        self.words = ""                                     # the line being said

    def mouth(self, now=None):
        """The mouth shape for this moment: "rest" when nothing is being said."""
        playing = self.playing
        if playing is None:
            return "rest"
        began, mouth = playing
        at = (time.monotonic() if now is None else now) - began
        if not mouth:
            return PLAIN[int(at * 8) % len(PLAIN)] if at >= 0 else "rest"
        shape = "rest"
        for when, name in mouth:
            if when > at:
                break
            shape = name
        return shape

    def _speak(self, turn, line):
        made = self.make(line, self.sound())
        argv = player(made[0], self.which) if made else None
        try:
            self.words = line
            if argv is None:
                self.playing = (time.monotonic() + LAG, [])
                super()._speak(turn, line)
            else:
                self._play(turn, argv, *made)
        finally:
            self.playing, self.words = None, ""

    def _play(self, turn, argv, rate, mouth, samples):
        with self.lock:
            if turn != self.turn:
                return
            self.proc = proc = self.popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        length = len(samples) / 2 / rate
        guard = threading.Timer(length + 10, proc.kill)     # a player that never finishes must not hold the voice
        guard.daemon = True
        guard.start()
        try:
            began = time.monotonic()
            self.playing = (began + LAG, mouth)
            step = int(rate * PIECE) * 2
            for at in range(0, len(samples), step):
                if turn != self.turn:
                    break
                proc.stdin.write(samples[at:at + step])
                proc.stdin.flush()
                ahead = (at + step) / 2 / rate - (time.monotonic() - began)
                if ahead > 0.15:
                    time.sleep(ahead - 0.15)
            proc.stdin.close()
            proc.wait()
        except (OSError, ValueError):
            pass
        finally:
            guard.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        if proc.returncode and turn == self.turn:
            self.fault = f"exit {proc.returncode}"

