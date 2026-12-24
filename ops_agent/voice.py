"""Squelch's voice: the narrator's queue, with a brighter character and a mouth that follows every sound.

ops_agent/voice_synth.py makes the sound and says which mouth shape goes with each moment. This plays it and keeps time.
Where that cannot run, the narrator's plain voice is used and the mouth just moves. Another voice picked in Settings
(ops_agent/voices.py) is said sentence by sentence, and gives way to this one the moment it fails."""
import json
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import narrate, voices

SYNTH = Path(__file__).with_name("voice_synth.py")
LAG = 0.09                                                  # seconds between handing sound over and hearing it
PIECE = 0.05                                                # seconds of sound handed over at once, so a hush is quick
# The desktop remembers a volume for each program by name, and one left at nothing silenced him. So he has a name of his
# own and always starts at full: his own slider and the uConsole's volume set how loud he is.
PLAYERS = (("paplay", ("--client-name=AIO v2 Squelch voice", "--volume=65536", "--raw", "--channels=1", "--format=s16le", "--latency-msec=60", "--rate={}")),
           ("pw-play", ("--volume", "1.0", "--raw", "--channels", "1", "--format", "s16", "--latency", "60ms", "--rate", "{}", "-")))
SLIDERS = {"volume": 80, "pitch": 45, "speed": 45, "tone": 40, "expression": 40}      # the same as voice_synth's own
PLAIN = ("mid", "open", "narrow", "closed", "round", "narrow")


def players(rate, which=shutil.which):
    """The command for each player that is installed, the preferred one first."""
    found = ((which(name), options) for name, options in PLAYERS)
    return [[path, *(o.format(rate) for o in options)] for path, options in found if path]


def player(rate, which=shutil.which):
    return next(iter(players(rate, which)), None)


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
        self.saved = dict                                   # saved(): the app's settings, which say whose voice it is
        self.playing = None                                 # (when it began, mouth) while a line is being heard
        self.words = ""                                     # the line being said

    @property
    def ready(self):
        return not self.closed and (bool(self.tool) or voices.chosen(self.saved()) is not None)

    def close(self):
        super().close()
        voices.KEEPER.end()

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
        saved = self.saved()
        picked = voices.chosen(saved)
        try:
            self.words = line
            if picked is None:
                self._say(turn, line, self.make(line, self.sound()))
            elif voices.resting(picked):
                self._usual(turn, line)
            else:
                self._sentences(turn, line, picked, saved)
        finally:
            self.playing, self.words = None, ""

    def _usual(self, turn, line):
        """The usual voice in place of another. Without espeak-ng there is nothing to fall back to."""
        if not self.tool:
            self.fault = "The chosen voice failed and espeak-ng is not installed, so nothing was said."
            return
        self._say(turn, line, self.make(line, self.sound()))

    def _sentences(self, turn, line, picked, saved):
        """Say a line with another voice. The next sentence is made while one is heard, so there is no long gap."""
        pieces, ready = voices.sentences(line), queue.Queue()

        def over():
            return turn != self.turn or self.closed

        def work():
            for at, piece in enumerate(pieces):
                try:
                    made = picked.make(piece, saved, over)
                except voices.Hushed:
                    break
                except Exception as exc:                    # whatever went wrong, the rest is still said
                    voices.failed(picked, str(exc) if isinstance(exc, voices.Failed) else "something went wrong")
                    ready.put(" ".join(pieces[at:]))
                    break
                voices.worked(picked)
                ready.put((piece, made))
            ready.put(None)
        threading.Thread(target=work, name="voice-sentences", daemon=True).start()
        while not over():
            try:
                got = ready.get(timeout=.05)                # so a hush does not wait for a slow voice
            except queue.Empty:
                continue
            if got is None:
                return
            if isinstance(got, str):
                self._usual(turn, got)
            else:
                self._say(turn, *got)

    def _say(self, turn, line, made):
        """Play one made line, or let the narrator's plain voice say it when it could not be made or played."""
        ways = players(made[0], self.which) if made else []
        if not ways and not self.tool:
            self.fault = "No sound player was found." if made else narrate.MISSING
            return
        try:
            if not ways:
                self.playing = (time.monotonic() + LAG, [])
                super()._speak(turn, line)
                return
            tried = []
            for argv in ways[:2]:                           # one that fails gives way to the next, once
                tried.append(Path(argv[0]).name)
                heard = self._play(turn, argv, *made)
                if heard is None:                           # it hung: too late to say the line again
                    self.fault = f"{tried[-1]} stopped answering while the voice was playing. Check the sound output."
                    return
                if heard:
                    self.fault = ""
                    return
            self.fault = f"The voice could not be played with {' or '.join(tried)}. Check the sound output."
        finally:
            self.playing = None

    def _play(self, turn, argv, rate, mouth, samples):
        """Play one line. False when the player failed, so another may be tried, None when it had to be stopped
        because it never finished. A hush is not a failure."""
        with self.lock:
            if turn != self.turn:
                return True
            try:
                self.proc = proc = self.popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                return False
        length = len(samples) / 2 / rate
        late = threading.Event()

        def stop():
            late.set()
            proc.kill()
        guard = threading.Timer(length + 10, stop)          # a player that never finishes must not hold the voice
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
        if turn != self.turn or not proc.returncode:
            return True
        return None if late.is_set() else False


def squelch(saved):
    """Squelch's own voice. `saved()` gives the app's settings, read again for each line."""
    made = Voice(sound=lambda: settings(saved()))
    made.saved = saved
    return made
