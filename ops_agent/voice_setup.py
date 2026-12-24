"""Fetches the extra voices for Squelch, one at a time and only when asked: pinned files, checked, in the person's own folder.

Each engine gets a private Python environment of its own, so nothing here is imported by the app or touches the system.
Every file has a fixed address, size and SHA-256. A voice is built and tried in a side folder and moved into place at the
end, so a download that is refused, stopped or wrong changes nothing."""
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path.home() / ".local/share/aiov2_ctl/voices"
PACKAGES = Path(__file__).with_name("data") / "voice-packages.json"
WORKER = Path(__file__).with_name("voice_worker.py")
PIPER_VOICES = "https://huggingface.co/rhasspy/piper-voices/resolve/97f2183611472245675bc257b5849a85ad0e853e/en/en_GB/"
SHERPA_MODELS = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
# voice id: (engine, the worker's own word for it, files as (address, bytes, SHA-256)). A .tar.bz2 is unpacked.
VOICES = {
    "piper-cori": ("piper", "piper", (
        (PIPER_VOICES + "cori/medium/en_GB-cori-medium.onnx", 63221984, "2e0a55e140de672aa19b182602b407607bd2e6c35fc6020c0b1516053c02e995"),
        (PIPER_VOICES + "cori/medium/en_GB-cori-medium.onnx.json", 6354, "7204f5ead17759278419129290e51ebb414f09f7ac6cd0e567532592956bbbac"),
        (PIPER_VOICES + "cori/medium/MODEL_CARD", 1171, "b1cdf93d1b0586941518677eb69c4ebd2db65573c57daeb7e45d3a658aae6cb8"))),
    "piper-alba": ("piper", "piper", (
        (PIPER_VOICES + "alba/medium/en_GB-alba-medium.onnx", 63221984, "1f9da809b6da1ef4190bb5dd6cce4f4af803274539e9cf9e0693085150bac3d7"),
        (PIPER_VOICES + "alba/medium/en_GB-alba-medium.onnx.json", 6295, "ed4b1f015a8aae5eb26d4bdeed7b712c660f5698a0dd954aa6df9c8be60b900b"),
        (PIPER_VOICES + "alba/medium/MODEL_CARD", 501, "0190e1016a03c46c23f8e920f395a83fc82705ed1b49ba1ded185d7d8357dd6a"))),
    "kitten": ("sherpa", "kitten", (
        (SHERPA_MODELS + "kitten-nano-en-v0_8-fp32.tar.bz2", 63815222, "16092117bfe591ddcd58d078e1454603b8e1caea46f85653b2c2efae76bd883e"),)),
    "supertonic": ("sherpa", "supertonic", (
        (SHERPA_MODELS + "sherpa-onnx-supertonic-3-tts-int8-2026-05-11.tar.bz2", 128774318,
         "82fa96f91c4ef8abaae3a14a3f4153facf88bed821d1f7331cec2700f432c427"),)),
    "edge": ("edge", "edge", ()),
    "google": ("google", "google", ()),
}
SPARE = 100 * 1024 ** 2                                     # left free beside what a voice needs
UNPACKED = 4                                                # a download, unpacked beside itself, at the very most
LARGEST_PACK = 600 * 1024 ** 2                              # what one archive may hold
ONE_AT_A_TIME = threading.Lock()
NO_VENV = "Python could not make a private folder for this voice. Install it with: sudo apt install python3-venv"


class Stopped(Exception):
    """The person stopped the download."""


def run_key(machine=None, version=None):
    """This computer and Python as the pinned list names them, such as "aarch64-3.13"."""
    version = version or sys.version_info
    return f"{(machine or platform.machine()).replace('arm64', 'aarch64').replace('AMD64', 'x86_64')}-{version[0]}.{version[1]}"


def wheels(engine, key=None):
    """[(address, bytes, SHA-256)] of an engine's packages for this computer. ValueError where one is not offered."""
    key, found = key or run_key(), []
    for package in json.loads(PACKAGES.read_text(encoding="utf-8"))["engines"][engine]:
        wheel = next((w for w in package["wheels"] if key in w["runs"]), None)
        if wheel is None:
            raise ValueError("This voice is not offered for this computer or its version of Python.")
        found.append((wheel["url"], wheel["size"], wheel["sha256"]))
    return found


def unavailable(voice):
    """Why this voice cannot be fetched here, or ''."""
    try:
        wheels(VOICES[voice][0])
    except (OSError, ValueError, KeyError) as exc:
        return str(exc) if type(exc) is ValueError else "The list of voice files could not be read."
    return ""


def _current(name):
    """The folder in use for an engine or a voice, or None. Only a folder of our own is ever followed."""
    try:
        target = (ROOT / name).resolve(strict=True)
        return target if target.parent == ROOT.resolve() and target.is_dir() and (ROOT / name).is_symlink() else None
    except (OSError, RuntimeError):
        return None


def engine_python(engine, folder=None):
    """The private Python of an engine that is in place, or None. One made by another version of Python no longer works."""
    folder = folder or _current("engine-" + engine)
    if folder is None:
        return None
    python = folder / "venv/bin/python"
    packages = folder / f"venv/lib/python{sys.version_info[0]}.{sys.version_info[1]}/site-packages"
    return str(python) if os.access(python, os.X_OK) and packages.is_dir() else None


def command(voice):
    """The command for a voice's worker, or None when it is not all there."""
    engine, word, files = VOICES[voice]
    python, folder = engine_python(engine), _current("voice-" + voice)
    if not python or folder is None:
        return None
    for url, size, _sha in files:
        path = folder / url.rsplit("/", 1)[1]
        try:
            if not url.endswith(".tar.bz2") and path.stat().st_size != size:
                return None
        except OSError:
            return None
    return _argv(python, word, folder)


def _argv(python, word, folder):
    return [python, "-I", str(WORKER), word, str(folder)]


def installed(voice):
    return command(voice) is not None


def _fetches(voice):
    engine, _word, files = VOICES[voice]
    return ([] if engine_python(engine) else wheels(engine)), list(files)


def size(voice):
    """Bytes still to download for this voice, with its engine unless another voice already brought it."""
    packages, files = _fetches(voice)
    return sum(spec[1] for spec in (*packages, *files))


def needs_free(voice):
    return size(voice) * UNPACKED + SPARE


def free():
    """Bytes free where the voices go, whether or not that folder exists yet."""
    place = ROOT
    while not place.exists():
        place = place.parent
    return shutil.disk_usage(place).free


def megabytes(count):
    return f"{count / 1e6:.0f} MB" if count >= 1e7 else f"{max(count, 1e5) / 1e6:.1f} MB"


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise ValueError("The download left HTTPS.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    if not url.startswith("https://"):
        raise ValueError("The download is not HTTPS.")
    return urllib.request.build_opener(_HttpsOnly).open(url, timeout=60)


def _download(spec, destination, moved=lambda count: None, stop=lambda: False):
    """Fetch one pinned file. Anything but the exact bytes expected raises ValueError."""
    url, wanted, expected = spec
    digest, remaining = hashlib.sha256(), wanted
    with _open(url) as response, destination.open("xb") as output:
        while chunk := response.read(min(262144, remaining + 1)):
            if stop():
                raise Stopped()
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("A voice file is larger than it should be.")
            digest.update(chunk)
            output.write(chunk)
            moved(len(chunk))
        if remaining or digest.hexdigest() != expected:
            raise ValueError("A voice file is incomplete or does not match its checksum.")
        output.flush()
        os.fsync(output.fileno())


def _unpack(archive, folder):
    """The ordinary files of a pinned archive, without its outer folder. Links and special files are skipped."""
    total = 0
    with tarfile.open(archive, "r:bz2") as source:
        for member in source:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("Unexpected path in a voice file.")
            parts = [part for part in path.parts if part != "."][1:]
            if not member.isfile() or not parts:
                continue
            total += member.size
            if total > LARGEST_PACK:
                raise ValueError("A voice file unpacks to more than it should.")
            target = folder.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.extractfile(member) as data, target.open("xb") as out:
                shutil.copyfileobj(data, out)


def _run(argv, run, folder, limit=900):
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTHON", "PIP_", "VIRTUAL_ENV"))}
    env.update(PIP_CONFIG_FILE=os.devnull, TMPDIR=str(folder))
    return run(argv, cwd=folder, env=env, capture_output=True, timeout=limit, check=False)


def _build_engine(engine, bundle, work, fetch, run):
    """A private Python holding exactly the pinned packages. They are fetched and checked first, so pip needs no network."""
    specs, lines = wheels(engine), []
    store = work / "wheels"
    store.mkdir()
    for spec in specs:
        path = store / spec[0].rsplit("/", 1)[1]
        fetch(spec, path)
        lines.append(f"./wheels/{path.name} --hash=sha256:{spec[2]}")
    (work / "requirements.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if _run([sys.executable, "-I", "-m", "venv", str(bundle / "venv")], run, work).returncode:
        raise RuntimeError(NO_VENV)
    done = _run([str(bundle / "venv/bin/python"), "-I", "-m", "pip", "install", "--no-index", "--no-deps", "--require-hashes",
                 "--only-binary=:all:", "--no-cache-dir", "--disable-pip-version-check", "-r", "requirements.txt"], run, work)
    if done.returncode:
        raise RuntimeError("The voice engine did not install. " + _tail(done.stderr))
    if engine_python(engine, bundle) is None:
        raise RuntimeError(NO_VENV)


def _tail(text):
    text = text.decode(errors="replace") if isinstance(text, bytes) else str(text or "")
    return re.sub(r"\s+", " ", text)[-300:].strip()


def _try_out(argv, word, run, folder):
    """Say one word with it before it counts as installed. An online voice only has to start: nothing is sent."""
    asked = {"id": 1, "check": True} if word in ("edge", "google") else {"id": 1, "text": "Hello.", "speed": 1.0}
    done = run(argv, input=json.dumps(asked).encode() + b"\n", cwd=folder, capture_output=True, timeout=180, check=False)
    head, _, samples = (done.stdout or b"").partition(b"\n")
    try:
        told = json.loads(head)
    except ValueError:
        told = {"error": "no answer"}
    if "error" in told or not ("check" in asked or len(samples) == told.get("bytes") != 0):
        raise RuntimeError(f"The voice was fetched but did not work here ({told.get('error', 'no sound')}), so it was not kept.")


def _place(bundle, name):
    """Point a name at a finished folder in one step, and clear away the one it replaces."""
    from .persistence import sync_directory
    before = _current(name)
    destination = ROOT / f"{name}-{secrets.token_hex(4)}"
    os.chmod(bundle, 0o700)
    sync_directory(bundle)
    bundle.rename(destination)
    link = ROOT / f".{destination.name}"
    link.symlink_to(destination.name)
    os.replace(link, ROOT / name)
    sync_directory(ROOT)
    if before is not None and before != destination:
        shutil.rmtree(before, ignore_errors=True)


def install(voice, moved=lambda count: None, stop=lambda: False, run=subprocess.run):
    """Fetch one voice, and its engine if that is missing. `moved` hears of bytes as they land; `stop` ends it early.
    Raises with a sentence for the person, and then nothing has changed."""
    if os.geteuid() == 0:
        raise PermissionError("Add voices as your desktop user, not as root.")
    if not ONE_AT_A_TIME.acquire(blocking=False):
        raise RuntimeError("Another voice is being added. Wait for it to finish.")
    try:
        why = unavailable(voice)
        if why:
            raise RuntimeError(why)
        needed = needs_free(voice)
        if free() < needed:
            raise RuntimeError(f"There is not enough free space. This needs {megabytes(needed)} free while it is added.")
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        for left in ROOT.glob(".build-*"):                  # from a download that was cut off by a restart
            shutil.rmtree(left, ignore_errors=True)
        engine, word, files = VOICES[voice]

        def fetch(spec, path):
            if stop():
                raise Stopped()
            _download(spec, path, moved, stop)
        with tempfile.TemporaryDirectory(dir=ROOT, prefix=".build-") as folder:
            work = Path(folder)
            bundle, built = work / "voice", None
            bundle.mkdir()
            for spec in files:
                name = spec[0].rsplit("/", 1)[1]
                if name.endswith(".tar.bz2"):
                    fetch(spec, work / name)
                    _unpack(work / name, bundle)
                    (work / name).unlink()
                else:
                    fetch(spec, bundle / name)
            python = engine_python(engine)
            if python is None:
                built = work / "engine"
                built.mkdir()
                _build_engine(engine, built, work, fetch, run)
                python = engine_python(engine, built)
            if stop():
                raise Stopped()
            _try_out(_argv(python, word, bundle), word, run, work)
            if stop():
                raise Stopped()
            if built is not None:
                _place(built, "engine-" + engine)
            _place(bundle, "voice-" + voice)
    except urllib.error.URLError as exc:
        raise RuntimeError("The voice could not be downloaded. Check the internet connection and try again.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("The voice took too long to set up, so it was not kept.") from exc
    finally:
        ONE_AT_A_TIME.release()


def _drop(name):
    folder = _current(name)
    try:
        (ROOT / name).unlink()
    except FileNotFoundError:
        return
    if folder is not None:
        shutil.rmtree(folder, ignore_errors=True)


def remove(voice):
    """Delete one voice, and its engine when no other voice uses it."""
    if not ONE_AT_A_TIME.acquire(blocking=False):
        raise RuntimeError("Another voice is being added. Wait for it to finish.")
    try:
        engine = VOICES[voice][0]
        _drop("voice-" + voice)
        if not any(row[0] == engine and _current("voice-" + other) for other, row in VOICES.items()):
            _drop("engine-" + engine)
    finally:
        ONE_AT_A_TIME.release()
