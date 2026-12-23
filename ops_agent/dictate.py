"""Press to talk: record the microphone, turn it into text on this device, and hand the text over.

Nothing is sent anywhere. The recording sits in a private folder and is deleted as soon as it has been read. The text
never holds a line break, so putting it in a terminal or a chat box cannot press Enter for you.

`aiov2_ctl --dictate` is one press: the first starts listening, the next stops and types the words where the cursor is,
in any window. Nothing here needs Qt."""
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import wave

LOWEST, MOST_GAIN, GOOD_PEAK = 90, 30.0, 14000.0           # Hz, and how a quiet voice is brought up
LONGEST = 120                                               # seconds; it stops by itself after this
RECORDER_MISSING = "Recording needs pw-record. Install it with: sudo apt install pipewire-bin"
SPEECH_MISSING = ("Offline speech is not set up. In Media, choose a recording and press Transcribe to set it up, or run: "
                  "aiov2_ctl --dictate setup")
TYPER_MISSING = "Typing into other windows needs wtype. Install it with: sudo apt install wtype"
HINTS = ("Squelch, what is the battery level? Turn on GPS, LoRa, SDR or USB. Tune to 98.8 megahertz. CB channel 19. Play some jazz. "
         "Find a radio station. What is an antenna for? Open the map.")
NOTHING = "Nothing was heard. Check the microphone and try again."


class DictateError(Exception):
    """The message is fit to show the user."""


def engine():
    """(tool, model) of the speech engine set up here, or None."""
    from . import speech_setup, transcribe
    pair = speech_setup.installed()
    if pair:
        return pair
    tool, model = transcribe.find_tool(), transcribe.find_model()
    return (tool, model) if tool and model else None


def quicker(wav):
    """Options that let the engine look at 15 seconds instead of its usual 30, which more than halves the wait."""
    try:
        with wave.open(wav, "rb") as sound:
            seconds = sound.getnframes() / sound.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return []
    return ["-ac", "768", "-bs", "1", "-bo", "1"] if seconds <= 14 else []


def clean(segments):
    """The words of [(start, end, text)] on one line, without the engine's notes such as [BLANK_AUDIO] or (music)."""
    text = " ".join(part for _start, _end, part in segments)
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", " ", text)
    text = "".join(c if c.isprintable() else " " for c in text)
    return re.sub(r"\s+", " ", text).strip()


def louder(path):
    """Even out a recording in place: no rumble or steady offset, and a quiet voice brought up to a good level."""
    try:
        import numpy as np
        with wave.open(path, "rb") as sound:
            kind, raw = sound.getparams(), sound.readframes(sound.getnframes())
        if kind.nchannels != 1 or kind.sampwidth != 2 or len(raw) < 3200:
            return
        samples = np.frombuffer(raw, "<i2").astype(np.float64)
        parts = np.fft.rfft(samples - samples.mean())
        parts[:int(LOWEST * len(samples) / kind.framerate)] = 0
        samples = np.fft.irfft(parts, len(samples))
        peak = float(np.percentile(np.abs(samples), 99.5))
        if peak < 1:
            return
        samples = np.clip(samples * min(MOST_GAIN, GOOD_PEAK / peak), -32000, 32000).astype("<i2")
        with wave.open(path, "wb") as sound:
            sound.setparams(kind)
            sound.writeframes(samples.tobytes())
    except (ImportError, OSError, EOFError, wave.Error, ValueError):
        return                                              # read it as it is


class Recorder:
    """One recording of the default microphone, in a private folder of its own."""

    def __init__(self, which=shutil.which, popen=subprocess.Popen):
        self.tool, self.popen = which("pw-record"), popen
        self.folder, self.path, self.proc = None, None, None

    def start(self):
        if not self.tool:
            raise DictateError(RECORDER_MISSING)
        self.folder = tempfile.mkdtemp(prefix="aio-dictate-")          # only this user can open it
        self.path = os.path.join(self.folder, "speech.wav")
        try:
            self.proc = self.popen([self.tool, "--rate", "16000", "--channels", "1", "--format", "s16", self.path],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            self.discard()
            raise DictateError(f"The microphone could not be opened: {type(exc).__name__}") from exc

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        """End the recording; an interrupt lets the program finish the file."""
        if self.alive():
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def discard(self):
        self.stop()
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
        self.folder = self.path = None

    def text(self, pair=None, run=subprocess.run, hints=""):
        """What was said. Stops the recording first and always deletes it. `hints` are words that are likely."""
        from . import transcribe
        try:
            self.stop()
            pair = pair or engine()
            if not pair:
                raise DictateError(SPEECH_MISSING)
            if not self.path or not os.path.exists(self.path):
                raise DictateError("The microphone gave no recording. Check that one is connected.")
            louder(self.path)
            wav = os.path.join(self.folder, "ready.wav")
            try:
                transcribe.prepare_wav(self.path, wav)
                said = clean(transcribe._recognise([*transcribe.build_command(*pair, wav), *quicker(wav),
                                                          *(["--prompt", hints] if hints else [])], run, benchmark_only=True))
            except transcribe.TranscribeError as exc:
                raise DictateError(NOTHING if "no timestamped speech" in str(exc) or "empty" in str(exc)
                                   else str(exc)) from exc
            if not said:
                raise DictateError(NOTHING)
            return said
        finally:
            self.discard()


def type_out(text, which=shutil.which, run=subprocess.run):
    """Type into whichever window has the cursor. The words go in on standard input, never on a command line."""
    tool = which("wtype")
    if not tool:
        raise DictateError(TYPER_MISSING)
    try:
        done = run([tool, "-"], input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DictateError(f"The words could not be typed: {type(exc).__name__}") from exc
    if done.returncode:
        raise DictateError("The words could not be typed. This desktop may not allow it.")


def tell(text):
    """A desktop notice, because a key press has no terminal to print to."""
    print(text, flush=True)
    tool = shutil.which("notify-send")
    if tool:
        try:
            subprocess.run([tool, "-a", "AIO v2", "-t", "3000", "Dictation", text], timeout=5,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def _lock_path():
    return os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), f"aio-dictate-{os.getuid()}.lock")


def press(recorder=None, say=tell, typer=type_out, path=None, limit=LONGEST, clock=time.monotonic, sleep=time.sleep):
    """One press of the key. The first press listens until the second, which only signals the first and returns."""
    import fcntl
    fd = os.open(path or _lock_path(), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            pid = lock.read().strip()
            if pid.isdigit():
                os.kill(int(pid), signal.SIGUSR1)               # the holder of the lock, so it is still that process
            return 0
        stopped = []
        before = signal.signal(signal.SIGUSR1, lambda *_: stopped.append(True))
        recorder = recorder or Recorder()
        try:
            lock.seek(0)
            lock.truncate()
            lock.write(str(os.getpid()))
            lock.flush()
            if not engine():
                raise DictateError(SPEECH_MISSING)
            recorder.start()
            say("Listening. Press the key again to stop.")
            end = clock() + limit
            while not stopped and recorder.alive() and clock() < end:
                sleep(0.05)
            typer(recorder.text())
            return 0
        except DictateError as exc:
            say(str(exc))
            return 1
        finally:
            recorder.discard()
            lock.seek(0)
            lock.truncate()
            signal.signal(signal.SIGUSR1, before)


def command(args, ask=input):
    """`aiov2_ctl --dictate [setup]`"""
    if not args:
        return press()
    if args != ["setup"]:
        print("Usage: aiov2_ctl --dictate [setup]")
        return 2
    from . import speech_setup
    if engine():
        print("Offline speech is already set up.")
        return 0
    missing = speech_setup.missing_packages()
    if missing:
        print("Install these first: sudo apt install " + " ".join(missing))
        return 1
    print("This downloads whisper.cpp from GitHub and its Tiny English model from Hugging Face, about 81 MiB, checks "
          "both and builds it here. It can take several minutes. Your speech never leaves this device.")
    try:
        if ask("Go on? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
        speech_setup.install()
    except (EOFError, KeyboardInterrupt):
        return 1
    except Exception as exc:
        print(f"Speech could not be set up: {exc}", file=sys.stderr)
        return 1
    print("Offline speech is ready.")
    return 0
