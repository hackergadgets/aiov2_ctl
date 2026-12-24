"""Listens hands-free: hears where each thing said begins and ends, and can hear a person over its own voice.

It listens to the sound server's default microphone, the one chosen in Settings > Audio. The canceller names none, so it
follows the same choice.

The microphone goes through PipeWire's echo canceller when there is one, in a private program of its own, so the desktop's
sound settings are never changed. What comes out of it says when a person is talking. It also garbles the words while a
radio plays, so the words are read from the plain microphone, with the radio turned down (squelch_control.duck).

What counts as a voice also depends on how loud the kit itself is playing, so a radio alone does not count as a person.
Sound stays in memory and is dropped once it has been read. Nothing here needs Qt."""
import collections
import os
import queue
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import wave

import numpy as np

from . import dictate

RATE, FRAME = 16000, 320                                    # 20 ms at a time
GAP, LONGEST, BEFORE = 45, 1500, 20                         # frames: the pause that ends a turn, the most, kept from before
START, OVER = (6, 10), (12, 20)                             # loud frames out of the last so many, and the same while it talks
QUIETEST, ABOVE = 55.0, 3.2                                 # the least that counts as speech, and how far over the room
OVER_QUIETEST = 240.0                                       # over his own voice, of which the canceller leaves a trace
# How loud the kit's own sound may be in the microphone. `played` is 0 to 1 of full scale at the speaker, and the
# microphone's levels go up to 32767. Tune these on the device: higher if a radio sets it off, lower if it misses people.
LEAK, PLAIN_LEAK = 2000.0, 8000.0                           # that much of `played`, with the echo canceller and without it
OVER_MARGIN = 1.6                                           # and this many times more to talk over his own voice
LEAK_MOST = 1200.0                                          # never ask a person to be louder than this because of a radio
PLAYED_FADE = 0.95                                          # each frame, as the end of a sound comes back late
SOFTEST, RISE_MOST = 0.004, 4.0                             # played less than this tells nothing, and the most a rise may lift the room
CANCEL_WAIT_S = 2                                           # for the echo canceller to be ready, before going on without it
SOURCE = "aio-squelch-mic"
MISSING = "Conversation needs parecord. Install it with: sudo apt install pulseaudio-utils"
TAIL, LONGEST_TURN, LEAST_TURN = 10, dictate.LONGEST * 50, 15      # frames: kept after the key comes up, the most, and too short to be words
CONFIG = """context.properties = { log.level = 0 }
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }
context.modules = [
  { name = libpipewire-module-rt flags = [ ifexists nofail ] }
  { name = libpipewire-module-protocol-native }
  { name = libpipewire-module-client-node }
  { name = libpipewire-module-adapter }
  { name = libpipewire-module-echo-cancel args = {
      library.name = aec/libspa-aec-webrtc
      monitor.mode = true
      aec.args = { webrtc.gain_control = true }
      audio.rate = 48000
      audio.channels = 1
      capture.props = { node.name = "aio-squelch-in" node.passive = true }
      source.props = { node.name = "%s" node.description = "Squelch" priority.session = 0 }
      sink.props = { node.name = "aio-squelch-ref" node.passive = true }
  } }
]
"""


def loudness(frame):
    """(level, looks like speech) of 20 ms. Speech keeps most of its energy between 150 and 4000 Hz."""
    samples = frame.astype(np.float64)
    level = float(np.sqrt(np.mean(samples * samples)))
    if level < 1:
        return level, False
    power = np.abs(np.fft.rfft(samples * np.hanning(len(samples)))) ** 2
    whole = float(power[1:].sum()) or 1.0
    return level, float(power[3:81].sum()) / whole > 0.55


def leaked(played, leak):
    """The most the kit's own sound should reach in the microphone."""
    return min(LEAK_MOST, played * leak)


class Turns:
    """Finds each thing said in a run of 20 ms frames. `feed` gives None, "start" or the finished samples.

    `played` is how loud the kit itself is playing, 0 to 1. A sound has to be well above what that leaves in the microphone."""

    def __init__(self):
        self.room, self.level = 20.0, 0.0
        self.recent = collections.deque(maxlen=OVER[1])
        self.before = collections.deque(maxlen=BEFORE + OVER[1])
        self.said, self.quiet, self.loud = None, 0, 0
        self.played, self.leak = 0.0, LEAK

    def _hear_played(self, played):
        """Follow the kit's own sound: up at once, down slowly. The room gets louder by as much as the sound does."""
        before, self.played = self.played, max(float(played), self.played * PLAYED_FADE)
        if self.said is None and before > SOFTEST and self.played > before:
            self.room *= min(RISE_MOST, self.played / before)

    def line(self, talking=False):
        """How loud a voice has to be now."""
        own = leaked(self.played, self.leak)
        if talking:
            return max(OVER_QUIETEST, self.room * ABOVE * OVER_MARGIN, own * OVER_MARGIN)
        return max(QUIETEST, self.room * ABOVE, own)

    def feed(self, frame, talking=False, played=0.0):
        self._hear_played(played)
        level, speechy = loudness(frame)
        self.level = level
        line = self.line(talking)
        loud = speechy and level > line
        if self.said is None:
            # The room is learned only while nobody talks: quickly down, slowly up.
            # One sudden sound can only nudge it, or the first word would hide the rest of the sentence.
            change = level - self.room
            self.room += change * 0.2 if change < 0 else min(change, self.room / 2) * (0.01 if loud else 0.04)
            self.recent.append(loud)
            self.before.append(frame)
            need, among = OVER if talking else START
            if sum(list(self.recent)[-among:]) < need:
                return None
            self.said, self.quiet, self.loud = list(self.before), 0, need
            self.recent.clear()
            self.before.clear()
            return "start"
        self.said.append(frame)
        self.loud += loud
        self.quiet = 0 if level > line * 0.6 and speechy else self.quiet + 1
        if self.quiet < GAP and len(self.said) < LONGEST:
            return None
        said, self.said = np.concatenate(self.said), None
        return said

    def drop(self):
        self.said = None
        self.recent.clear()
        self.before.clear()


def words(samples, pair=None):
    """What was said, or "" when it was only a noise."""
    recorder = dictate.Recorder()
    recorder.folder = tempfile.mkdtemp(prefix="aio-dictate-")
    recorder.path = os.path.join(recorder.folder, "speech.wav")
    with wave.open(recorder.path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples.astype("<i2").tobytes())
    try:
        return recorder.text(pair, hints=dictate.HINTS)                          # which also deletes it
    except dictate.DictateError as exc:
        if str(exc) == dictate.NOTHING:
            return ""
        raise


def recording(tool):
    """The command that gives the microphone in use as raw sound."""
    return [tool, "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=20", "--client-name=AIO v2 Squelch"]


class Ears:
    """The open microphone. Puts ("start", None), ("said", samples) and ("lost", why) on `heard`.

    `talking()` says whether the kit is speaking. Without the echo canceller it does not listen while that is so.
    `playing()` says how loud everything the kit plays is, 0 to 1. Both are called from the listening thread."""

    by_turns, open = False, True                            # it is on all the time

    def __init__(self, talking=lambda: False, which=shutil.which, popen=subprocess.Popen, playing=lambda: 0.0, run=subprocess.run):
        self.talking, self.which, self.popen, self.playing, self.run = talking, which, popen, playing, run
        self.heard, self.turns = queue.Queue(), Turns()
        self.proc = self.filter = self.folder = None
        self.closed, self.clear = False, False              # clear: it can hear a person over its own voice
        self.level = 0.0
        self.plain = None                                   # the last frames of the microphone itself
        self.second, self.over_him, self.since = None, False, 0     # since: frames since he last made a sound

    def start(self):
        if not self.which("parecord"):
            raise dictate.DictateError(MISSING)
        threading.Thread(target=self._listen, name="squelch-ears", daemon=True).start()

    def _cancel_echo(self):
        """Start the canceller. False when this system has none or it is not ready in time.

        It follows what the speaker plays (monitor.mode), so nobody's sound is sent anywhere else. PulseAudio's own
        module-echo-cancel cannot do that: it hears only what is played into a new output of its own."""
        tool = self.which("pipewire")
        if not tool:
            return False
        self.folder = tempfile.mkdtemp(prefix="aio-ears-")
        path = os.path.join(self.folder, "ears.conf")
        with open(path, "w", encoding="utf-8") as out:
            out.write(CONFIG % SOURCE)
        self.filter = self.popen([tool, "-c", path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        end = time.monotonic() + CANCEL_WAIT_S
        while time.monotonic() < end and not self.closed and self.filter.poll() is None:
            try:
                seen = self.run([self.which("pactl") or "pactl", "list", "short", "sources"], stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=max(.1, end - time.monotonic()), check=False).stdout
            except (OSError, subprocess.SubprocessError):
                return False
            if SOURCE.encode() in seen:
                return True
            time.sleep(0.1)
        return False

    def _listen(self):
        try:
            try:
                self.clear = self._cancel_echo()
            except OSError:
                self.clear = False                          # it could not be started: the plain microphone will do
            if not self.clear:
                self._finish(self.filter)
            self.turns.leak = LEAK if self.clear else PLAIN_LEAK
            argv = recording(self.which("parecord"))
            if self.closed:
                return
            if self.clear:
                self.plain = collections.deque(maxlen=LONGEST + BEFORE + OVER[1])
                self.second = self.popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                threading.Thread(target=self._keep, args=(self.second,), name="squelch-ears-plain", daemon=True).start()
                argv = [*argv, "--device=" + SOURCE]
            self.proc = self.popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            settle = 15                                     # the first moments are clicks and an unsettled canceller
            while not self.closed:
                raw = self.proc.stdout.read(FRAME * 2)
                if len(raw) < FRAME * 2:
                    break
                if settle:
                    settle -= 1
                    continue
                self._take(np.frombuffer(raw, "<i2"))
            if not self.closed:
                self.heard.put(("lost", "The microphone stopped. Check that one is connected."))
        except OSError as exc:
            self.heard.put(("lost", f"The microphone could not be opened: {type(exc).__name__}"))
        finally:
            self._end()

    def _keep(self, proc):
        while not self.closed:
            raw = proc.stdout.read(FRAME * 2)
            if len(raw) < FRAME * 2:
                self.plain.clear()                          # then the cancelled sound is read instead
                return
            self.plain.append(np.frombuffer(raw, "<i2"))

    def _best(self, samples):
        """The same moments from the plain microphone, unless his own voice is in them."""
        frames = len(samples) // FRAME
        if not self.plain or len(self.plain) < frames:
            return samples
        kept = list(self.plain)[-frames:]
        if self.over_him:                                   # only what came once he had stopped, if that holds any words
            kept = kept[max(0, frames - self.since - 5):]
            line = max(QUIETEST, leaked(self.turns.played, PLAIN_LEAK))
            loud = sum(speechy and level > line for level, speechy in map(loudness, kept))
            if loud < START[0] or self.since >= frames:
                return samples
        return np.concatenate(kept)

    def speaking(self):
        """Whether somebody is in the middle of saying something."""
        return self.turns.said is not None

    def _take(self, frame):
        talking = bool(self.talking())
        self.since = 0 if talking else self.since + 1
        if talking and not self.clear:
            self.turns.drop()
            self.level = 0.0
            return
        found = self.turns.feed(frame, talking, self.playing())
        self.level = self.turns.level
        if isinstance(found, str):
            self.over_him = talking
            self.heard.put(("start", None))
        elif found is not None:
            self.heard.put(("said", self._best(found)))

    def loud(self):
        """0 to 1, for a meter."""
        return min(1.0, max(0.0, (self.level - self.turns.room) / 1500) ** 0.5)

    def close(self):
        self.closed = True
        self._end()

    @staticmethod
    def _finish(proc):
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signal.SIGTERM)
                proc.wait(2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            except OSError:
                pass

    def _end(self):
        for proc in (self.proc, self.second, self.filter):
            self._finish(proc)
        folder, self.folder = self.folder, None
        if folder:
            shutil.rmtree(folder, ignore_errors=True)


class ByTurns:
    """A conversation in which the microphone is on only between begin() and end(). The same `heard` as Ears.

    He stops talking and the radio drops when a turn begins, so nothing has to be cancelled out of it."""
    by_turns = True

    def __init__(self, which=shutil.which, popen=subprocess.Popen):
        self.which, self.popen, self.heard = which, popen, queue.Queue()
        self.closed, self.level, self.turn = False, 0.0, None

    @property
    def open(self):
        return self.turn is not None

    def speaking(self):
        return self.open                                    # whoever holds the key is talking

    def start(self):
        if not self.which("parecord"):
            raise dictate.DictateError(MISSING)

    def begin(self):
        if self.closed or self.turn is not None:
            return
        turn = self.turn = {"over": False, "keep": True, "proc": None}
        self.heard.put(("start", None))
        threading.Thread(target=self._record, args=(turn,), name="squelch-turn", daemon=True).start()

    def end(self, keep=True):
        turn, self.turn = self.turn, None
        self.level = 0.0
        if turn is not None:
            turn["keep"], turn["over"] = keep, True
            late = threading.Timer(1.0, lambda: Ears._finish(turn["proc"]))      # one that has gone quiet never ends by itself
            late.daemon = True
            late.start()

    def _record(self, turn):
        frames, after = [], 0
        try:
            proc = turn["proc"] = self.popen(recording(self.which("parecord")), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL)
            while turn["keep"] and not self.closed and len(frames) < LONGEST_TURN and (not turn["over"] or after < TAIL):
                raw = proc.stdout.read(FRAME * 2)
                if len(raw) < FRAME * 2:
                    if not turn["over"]:
                        self.heard.put(("lost", "The microphone stopped. Check that one is connected."))
                        turn["keep"] = False
                    break
                after += turn["over"]
                frames.append(np.frombuffer(raw, "<i2"))
                if self.turn is turn:
                    self.level = loudness(frames[-1])[0]
        except OSError as exc:
            turn["keep"] = False
            self.heard.put(("lost", f"The microphone could not be opened: {type(exc).__name__}"))
        finally:
            Ears._finish(turn["proc"])
            if self.turn is turn:
                self.turn, self.level = None, 0.0
        if turn["keep"] and not self.closed and len(frames) >= LEAST_TURN:
            self.heard.put(("said", np.concatenate(frames)))

    def loud(self):
        """0 to 1, for a meter."""
        return min(1.0, (self.level / 1500) ** 0.5)

    def close(self):
        self.closed = True
        self.end(False)
