"""Squelch's choice of voices: what each one is, whether it can be used now, and how it says a line.

espeak-ng is always the usual voice, and the one that speaks when another fails. An engine that was added runs as a warm
program of its own (ops_agent/voice_worker.py), kept for a short while so that a model is not loaded for every line. A voice
on a network is used only after the person picked it in Settings. Needs no Qt."""
import atexit
import ipaddress
import json
import os
import queue
import re
import stat
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from xml.sax.saxutils import escape, quoteattr

from . import voice_setup, voice_synth

SETTING, SERVICES = "squelch_voice_id", "squelch_voice_services"    # settings keys: the voice, and what is set up for the online ones
USUAL = "espeak"
DEVICE, NETWORK, ONLINE = "On this device", "Your network", "Online"
ALL_SLIDERS = ("volume", "pitch", "speed", "tone", "expression")
UNOFFICIAL = "Unofficial. It can stop working without warning, and using it may be against the service's terms."
IDLE_S = 90                                                 # a worker with nothing to say ends after this
FIRST_S, LINE_S = 40, 20                                    # how long a model may take to load, and a sentence to be made
ONLINE_S = 10
REST_S = 60                                                 # after a failure, the usual voice speaks this long before a new try
CONNECT_S = 6
LARGEST = 20 * 1024 ** 2                                    # bytes of sound for one sentence
LONGEST_PIECE = 160
SERVER_VOICE, AZURE_VOICE = "alloy", "en-GB-RyanNeural"


class Failed(Exception):
    """A sentence for the person. It never holds a key, an address or the words that were to be said."""


class Hushed(Exception):
    """The line is no longer wanted. Not a fault."""


@dataclass(frozen=True)
class Voice:
    id: str
    name: str
    kind: str                                               # "espeak", "package", "server" or "azure"
    where: str
    maker: str
    licence: str
    about: str
    sliders: tuple = ("volume", "speed", "tone")
    group: str = "On this device"
    sends_to: str = ""                                      # who gets the words of an online voice

    def installed(self, saved=None):
        """Whether it can be used now, without asking or fetching anything."""
        if self.kind == "espeak":
            return True
        if self.kind == "package":
            return voice_setup.installed(self.id)
        return bool(server_address(saved)) if self.kind == "server" else bool(azure_region(saved) and has_key("azure"))

    def size(self):
        """Bytes still to download, or 0."""
        return voice_setup.size(self.id) if self.kind == "package" else 0

    def make(self, text, settings, stop=lambda: False):
        """(rate, mouth, samples) for one sentence, with the app's saved settings. An empty mouth moves in a general way.
        Raises Failed or Hushed."""
        if self.kind == "espeak":
            return _espeak(text, settings)
        rate, samples = MAKERS[self.kind](self, text, settings or {}, stop)
        samples = samples[:len(samples) // 2 * 2]
        if not samples or not 4000 <= rate <= 96000:
            raise Failed("it sent back no sound")
        return rate, [], voice_synth.finish(samples, rate, level(settings, "tone"), level(settings, "volume"))


VOICES = {voice.id: voice for voice in (
    Voice(USUAL, "The usual voice", "espeak", DEVICE, "espeak-ng", "GPL-3.0-or-later",
          "Small, quick and plainly a robot. His mouth follows every sound.", ALL_SLIDERS),
    Voice("piper-cori", "Cori", "package", DEVICE, "Piper, from the Open Home Foundation. Voice of Cori Samuel",
          "Engine GPL-3.0-or-later. Voice trained on Hi-Fi TTS, CC BY 4.0",
          "A clear English woman's voice."),
    Voice("piper-alba", "Alba", "package", DEVICE, "Piper, from the Open Home Foundation. Alba corpus, University of Edinburgh",
          "Engine GPL-3.0-or-later. Voice trained on the Alba corpus, CC BY 4.0",
          "A Scottish woman's voice."),
    Voice("kitten", "Kitten", "package", DEVICE, "KittenTTS nano 0.8 by KittenML, run by sherpa-onnx",
          "Voice and engine Apache-2.0. The engine holds espeak-ng, GPL-3.0-or-later",
          "A small model with an American voice, Jasper."),
    Voice("server", "My own speech server", "server", NETWORK, "Yours", "Whatever your server uses",
          "Any server with an OpenAI-style /v1/audio/speech address, such as Kokoro-FastAPI on a computer at home.",
          group=NETWORK, sends_to="your server"),
    Voice("azure", "Azure Speech", "azure", ONLINE, "Microsoft", "A Microsoft service, under its own terms",
          "Uses your own key. Microsoft's free tier is 500,000 characters a month, and Microsoft may change that.",
          ("volume", "pitch", "speed", "tone"), group=ONLINE, sends_to="Microsoft"),
    Voice("edge", "Microsoft Edge read-aloud", "package", ONLINE, "Microsoft, through the edge-tts program",
          "Program LGPL-3.0-only and MIT. The service has its own terms",
          UNOFFICIAL, ("volume", "pitch", "speed", "tone"), group="Online, unofficial", sends_to="Microsoft"),
    Voice("google", "Google Translate", "package", ONLINE, "Google, through the gTTS program",
          "Program MIT. The service has its own terms",
          UNOFFICIAL, ("volume", "tone"), group="Online, unofficial", sends_to="Google"),
    Voice("supertonic", "Supertonic 3", "package", DEVICE, "Supertone, run by sherpa-onnx",
          "Voice OpenRAIL-M, which forbids some uses. Engine Apache-2.0, and it holds espeak-ng, GPL-3.0-or-later",
          "A larger, newer model. Not yet tried on a uConsole, and it may be slow on a CM4.", group="Experimental"),
)}


# ---- settings

def level(saved, name):
    value = (saved or {}).get("squelch_" + name)
    usual = voice_synth.SETTINGS[name]
    return min(100, max(0, value)) if type(value) is int else usual


def pace(saved):
    """The speed slider as a factor: 1 where the slider starts, about half to twice at its ends."""
    return round(2 ** ((level(saved, "speed") - voice_synth.SETTINGS["speed"]) / 55), 3)


def service(saved, name):
    """What is set up for "server" or "azure", as short plain strings."""
    held = (saved or {}).get(SERVICES)
    held = held.get(name) if isinstance(held, dict) else None
    return {key: value.strip()[:300] for key, value in held.items() if isinstance(value, str)} if isinstance(held, dict) else {}


def with_service(saved, name, **values):
    """A new value for settings[SERVICES]. The caller saves it."""
    held = (saved or {}).get(SERVICES)
    return dict(held if isinstance(held, dict) else {}, **{name: dict(service(saved, name), **values)})


def private(host):
    """Whether a host is on the person's own network, going by its name or number alone."""
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".home", ".internal", ".home.arpa"))


def address(text):
    """The full address of a speech server from what was typed, or ''. The open internet needs https."""
    text = str(text or "").strip()
    if not text or not text.isprintable() or " " in text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text if "://" in text else "http://" + text)
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not re.fullmatch(r"[A-Za-z0-9.:_-]+", host) or parts.username is not None or \
            parts.query or parts.fragment or (parts.scheme == "http" and not private(host)):
        return ""
    path = parts.path.rstrip("/")
    if not path.endswith("/v1/audio/speech"):
        path += "/audio/speech" if path.endswith("/v1") else "/v1/audio/speech"
    host = f"[{host}]" if ":" in host else host
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{path}"


def server_address(saved):
    return address(service(saved, "server").get("url"))


def azure_region(saved):
    region = service(saved, "azure").get("region", "").lower().replace(" ", "")
    return region if re.fullmatch(r"[a-z0-9]{3,30}", region) else ""


def place(voice, saved):
    """Where the voice is made. A server of one's own can be out on the internet."""
    url = server_address(saved) if voice.kind == "server" else ""
    return ONLINE if url and not private(urllib.parse.urlsplit(url).hostname) else voice.where


def leaves(voice, saved):
    """One sentence on what leaves the device with this voice, or ''."""
    if not voice.sends_to:
        return ""
    where = place(voice, saved)
    return f"{'Online, sends' if where == ONLINE else 'Your network: sends'} what he says to {voice.sends_to}. Everything he " \
           "says aloud goes, answers with private details included. Offline, the usual voice speaks."


def installed(saved):
    """The voices that can be used now, in display order."""
    return [voice for voice in VOICES.values() if voice.installed(saved)]


def saved_id(saved):
    value = (saved or {}).get(SETTING)
    return value if isinstance(value, str) and value in VOICES else USUAL


def chosen(saved):
    """The voice that was picked and can be used, or None for the usual one."""
    voice = VOICES[saved_id(saved)]
    return None if voice.id == USUAL or not voice.installed(saved) else voice


# ---- keys: in a file of their own that only this person can read

def keys_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "ops_gui", "voice-keys.json")


def _keys():
    try:
        fd = os.open(keys_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            told = os.fstat(file.fileno())
            if not stat.S_ISREG(told.st_mode) or told.st_mode & 0o077 or told.st_uid != os.getuid():
                return {}                                   # other people can read it: not used
            held = json.loads(file.read(20000))
        return {k: v for k, v in held.items() if k in ("server", "azure") and isinstance(v, str)} if isinstance(held, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def has_key(name):
    return bool(_keys().get(name))


def save_key(name, key):
    """Keep one key, or forget it when empty. False when it could not be kept, or could not be a key at all."""
    from .persistence import atomic_write_text
    key = str(key or "").strip()
    if len(key) > 500 or not re.fullmatch(r"[\x21-\x7e]*", key):
        return False
    held = dict(_keys(), **{name: key})
    if not key:
        del held[name]
    try:
        path = keys_path()
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        atomic_write_text(path, json.dumps(held), mode=0o600)
        return True
    except OSError:
        return False


# ---- faults: shown in the settings card

FAULTS = {}                                                 # voice id: (what went wrong, when)


def failed(voice, why):
    FAULTS[voice.id] = (why, time.monotonic())


def worked(voice):
    FAULTS.pop(voice.id, None)


def resting(voice, now=None):
    """Whether it failed a moment ago, so that the usual voice speaks at once instead of waiting for it again."""
    told = FAULTS.get(voice.id)
    return bool(told) and (time.monotonic() if now is None else now) - told[1] < REST_S


def fault(voice):
    told = FAULTS.get(voice.id)
    return f"{voice.name} did not speak: {told[0]}. The usual voice spoke instead." if told else ""


# ---- one warm worker

class Worker:
    """A voice engine in a program of its own. Replies are read on a thread, so one that hangs can be left."""

    def __init__(self, argv, popen=subprocess.Popen):
        self.proc = popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.replies, self.count, self.ended, self.answered = queue.Queue(), 0, False, False
        threading.Thread(target=self._read, name="voice-worker", daemon=True).start()

    def _read(self):
        try:
            while line := self.proc.stdout.readline(4096):
                told = json.loads(line)
                size = told.get("bytes", 0)
                if type(size) is not int or not 0 <= size <= LARGEST:
                    break
                samples = self.proc.stdout.read(size)
                if len(samples) != size:
                    break
                self.replies.put((told, samples))
        except (OSError, ValueError, AttributeError):
            pass
        self.replies.put(None)

    def ask(self, request, first_s, line_s, stop):
        """(rate, samples). A line hushed while it is made is left to finish, and its reply is passed over later."""
        self.count += 1
        number, until = self.count, time.monotonic() + (line_s if self.answered else first_s)
        try:
            self.proc.stdin.write(json.dumps(dict(request, id=number)).encode() + b"\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise Hushed() if self.ended else Failed("its program stopped")
        while True:
            if stop() or self.ended:
                raise Hushed()
            try:
                got = self.replies.get(timeout=.05)
            except queue.Empty:
                if time.monotonic() > until:
                    raise Failed("it took too long")
                continue
            if got is None:
                raise Hushed() if self.ended else Failed("its program stopped")
            told, samples = got
            self.answered = True
            if told.get("id") != number:
                continue
            if "error" in told or type(told.get("rate")) is not int:
                raise Failed("it could not make the sound")
            return told["rate"], samples

    def end(self):
        self.ended = True
        try:
            self.proc.kill()
        except OSError:
            pass
        threading.Thread(target=self.proc.wait, name="voice-worker-end", daemon=True).start()


class Keeper:
    """Holds the one worker: started on first use, ended when idle, when the voice changes and when the app closes."""

    def __init__(self, idle_s=None, popen=subprocess.Popen):
        self.idle_s, self.popen = idle_s, popen
        self.asking, self.lock = threading.Lock(), threading.Lock()
        self.worker, self.argv, self.timer, self.uses = None, None, None, 0

    def ask(self, argv, request, first_s=None, line_s=None, stop=lambda: False):
        with self.asking:
            with self.lock:
                self.uses += 1
                self._still()
                if self.worker is not None and (self.argv != argv or self.worker.proc.poll() is not None):
                    self._drop()
                if self.worker is None:
                    try:
                        self.worker, self.argv = Worker(argv, self.popen), argv
                    except OSError:
                        raise Failed("its program did not start")
                worker = self.worker
            try:
                return worker.ask(request, first_s or FIRST_S, line_s or LINE_S, stop)
            except Failed:
                with self.lock:
                    if self.worker is worker:
                        self._drop()
                raise
            finally:
                with self.lock:
                    if self.worker is worker:
                        self.timer = threading.Timer(self.idle_s or IDLE_S, self._idle, (self.uses,))
                        self.timer.daemon = True
                        self.timer.start()

    def _still(self):
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def _drop(self):
        self._still()
        worker, self.worker, self.argv = self.worker, None, None
        if worker is not None:
            worker.end()

    def _idle(self, uses):
        with self.lock:
            if uses == self.uses:
                self._drop()

    def end(self):
        """Let the worker go now. Safe from any thread, and does not wait for a line being made."""
        with self.lock:
            self._drop()


KEEPER = Keeper()
atexit.register(KEEPER.end)


# ---- making the sound

def _package(voice, text, saved, stop):
    argv = voice_setup.command(voice.id)
    if argv is None:
        raise Failed("it is not installed")
    request = {"text": text, "speed": pace(saved)}
    if voice.id == "edge":
        request["pitch"] = level(saved, "pitch") - voice_synth.SETTINGS["pitch"]
    return KEEPER.ask(argv, request, *((ONLINE_S + 5, ONLINE_S) if voice.sends_to else (None, None)), stop=stop)


class _Stay(urllib.request.HTTPRedirectHandler):
    """A key and the words go to the address that was given and nowhere else."""

    def redirect_request(self, *_args):
        return None


def _open(request):
    return urllib.request.build_opener(_Stay).open(request, timeout=CONNECT_S)


def fetch(url, body, headers, stop=lambda: False):
    """The answer to one POST. Raises Failed with plain words: never the address, a header or what was sent."""
    until, parts, size = time.monotonic() + ONLINE_S, [], 0
    request = urllib.request.Request(url, data=body, headers={"User-Agent": "Squelch", **headers}, method="POST")
    try:
        with _open(request) as answer:
            while chunk := answer.read(65536):
                parts.append(chunk)
                size += len(chunk)
                if stop():
                    raise Hushed()
                if size > LARGEST:
                    raise Failed("it sent back too much")
                if time.monotonic() > until:
                    raise Failed("it took too long")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise Failed({401: "the key was refused", 403: "the key was refused", 404: "nothing answers at that address",
                      429: "its limit has been reached"}.get(exc.code, f"it answered with error {exc.code}")) from None
    except (OSError, ValueError, urllib.error.URLError) as exc:
        slow = isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError)
        raise Failed("it took too long" if slow else "it could not be reached") from None
    except Exception as exc:                                # http.client's own errors, which can quote what was sent
        if isinstance(exc, (Failed, Hushed)):
            raise
        raise Failed("it could not be reached") from None
    return b"".join(parts)


def from_wav(data):
    """(rate, samples) from a WAV of 16 bit samples. A streamed one gives no true length, so what is there is taken."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise Failed("it did not send WAV sound")
    at, shape = 12, None
    while at + 8 <= len(data):
        name, size = data[at:at + 4], struct.unpack_from("<I", data, at + 4)[0]
        if name == b"fmt " and at + 24 <= len(data):
            shape = struct.unpack_from("<HHIIHH", data, at + 8)
        elif name == b"data":
            if shape is None or shape[5] != 16 or shape[1] not in (1, 2):
                break
            samples = data[at + 8:at + 8 + size]
            if shape[1] == 2:
                whole = samples[:len(samples) // 4 * 4]
                samples = b"".join(whole[i:i + 2] for i in range(0, len(whole), 4))
            return shape[2], samples
        at += 8 + size + size % 2
    raise Failed("it did not send WAV sound")


def _server(_voice, text, saved, stop):
    url, held, key = server_address(saved), service(saved, "server"), _keys().get("server")
    if not url:
        raise Failed("it has no address")
    asked = {"model": "tts-1", "input": text, "voice": held.get("voice") or SERVER_VOICE, "response_format": "wav", "speed": pace(saved)}
    headers = {"Content-Type": "application/json", **({"Authorization": "Bearer " + key} if key else {})}
    return from_wav(fetch(url, json.dumps(asked).encode(), headers, stop))


def ssml(text, name, saved):
    rate, pitch = round(pace(saved) * 100 - 100), round((level(saved, "pitch") - voice_synth.SETTINGS["pitch"]) * .6)
    return (f"<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-GB'><voice name={quoteattr(name)}>"
            f"<prosody rate='{rate:+d}%' pitch='{pitch:+d}%'>{escape(text)}</prosody></voice></speak>").encode()


def _azure(_voice, text, saved, stop):
    region, key, name = azure_region(saved), _keys().get("azure"), service(saved, "azure").get("voice") or AZURE_VOICE
    if not region or not key:
        raise Failed("it needs a key and a region")
    return 24000, fetch(f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1", ssml(text, name, saved),
                        {"Ocp-Apim-Subscription-Key": key, "Content-Type": "application/ssml+xml",
                         "X-Microsoft-OutputFormat": "raw-24khz-16bit-mono-pcm"}, stop)


def _espeak(text, saved):
    from . import voice
    made = voice.make(text, voice.settings(saved))
    if made is None:
        raise Failed("espeak-ng is not installed")
    return made


MAKERS = {"package": _package, "server": _server, "azure": _azure}


def sentences(line):
    """A line in pieces short enough that the first is heard quickly. A very short one joins the next."""
    pieces = []
    for part in re.split(r"(?<=[.!?;:])\s+", line.strip()):
        while len(part) > LONGEST_PIECE:
            at = max(part.rfind(", ", 40, LONGEST_PIECE), 0) or max(part.rfind(" ", 40, LONGEST_PIECE), 0) or LONGEST_PIECE
            pieces.append(part[:at + 1].strip())
            part = part[at + 1:].strip()
        if pieces and len(pieces[-1]) < 12:
            pieces[-1] += " " + part
        elif part:
            pieces.append(part)
    return pieces


# ---- what an assistant may do: list and switch among the voices on the device

def listing(saved):
    now = VOICES[saved_id(saved)] if chosen(saved) else VOICES[USUAL]
    on_device = [voice for voice in installed(saved) if not voice.sends_to]
    rows = [f"{voice.id}: {voice.name}. {voice.where}.{' In use now.' if voice is now else ''}" for voice in on_device]
    if now not in on_device:
        rows.append(f"In use now: {now.name}, {place(now, saved).lower()}.")
    return "\n".join(rows + ["More voices, and the online ones, are only for the person to add or pick in Settings, Accessibility, Squelch."])


def switchable(saved, name):
    """The voice an assistant asked for by id or name, or None. Never one that needs a download or sends words away."""
    wanted = str(name).strip().lower()
    return next((voice for voice in installed(saved) if not voice.sends_to and wanted in (voice.id, voice.name.lower())), None)
