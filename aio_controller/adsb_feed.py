from collections.abc import Callable
from pathlib import Path
import collections
import fcntl
import os
import re
import selectors
import shlex
import shutil
import signal
import socket
import subprocess
import time
from . import asset
from .common import call_command


# ==============================
# ADS-B when readsb cannot read the dongle
# ==============================
# Debian 13 builds readsb without RTL-SDR support, so its service dies at once with the stock settings (#549).
# rtl_sdr reads the dongle instead, a second readsb decodes what it hears, and the messages go to the service over
# the raw input port it already listens on. The second one's own clock stands still when it reads from a pipe, so
# nothing but its raw messages is used.
ADSB_FEED_SERVICE = "aiov2-adsb-feed.service"
ADSB_FEED_PATH = f"/etc/systemd/system/{ADSB_FEED_SERVICE}"
ADSB_FEED_DROPIN_PATH = "/etc/systemd/system/readsb.service.d/30-aiov2-adsb-feed.conf"
ADSB_FEED_BIASTEE_PATH = f"/etc/systemd/system/{ADSB_FEED_SERVICE}.d/20-aiov2-sdr-biastee.conf"
# Read after the person's own /etc/default/readsb, which is never edited.
ADSB_FEED_ENV_PATH = "/etc/default/aiov2-adsb-feed"
READSB_DEFAULTS_PATH = "/etc/default/readsb"
ADSB_FEED_UNIT = asset("aiov2-adsb-feed.service")
ADSB_FEED_DROPIN = asset("30-aiov2-adsb-feed.conf")
ADSB_FEED_ENV = ('# Installed by aiov2_ctl. This readsb cannot read the dongle, so aiov2-adsb-feed.service does it.\n'
                 'RECEIVER_OPTIONS="--net-only"\n')
ADSB_FEED_FIX = "sudo aiov2_ctl --install --only sdr"
READSB_OPTION_NAMES = ("RECEIVER_OPTIONS", "DECODER_OPTIONS", "NET_OPTIONS", "JSON_OPTIONS")

# How the feed ends. Only a lost dongle may lead to the SDR rail being power cycled; the unit never retries a bad
# option.
FEED_BAD_OPTION, FEED_FAILED, FEED_NO_DONGLE = 2, 3, 4
FEED_STALL_S = 90                   # no samples for this long is a stuck tuner
# Names a folder when an ordinary user's timed decode or Decoders card runs the feed: it then brings its own readsb,
# which writes aircraft.json there, and it goes when the program that started it goes.
ADSB_PRIVATE_ENV = "AIOV2_ADSB_PRIVATE"
ADSB_STARTER_ENV = "AIOV2_ADSB_STARTER"
FEED_MESSAGE = re.compile(rb"\*(?:[0-9a-f]{14}|[0-9a-f]{28});")


def readsb_reads_rtlsdr() -> bool:
    """Whether the installed readsb was built with RTL-SDR support. Any doubt counts as yes, which changes nothing."""
    try:
        r = subprocess.run(["readsb", "--device-type", "aiov2-check"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return True
    _, listed, types = r.stdout.decode(errors="replace").partition("supported SDR types are:")
    names = types.split()
    return not listed or not names or "rtlsdr" in names


def readsb_default_options(path: str | Path | None = None) -> list[str]:
    """Every option in the person's /etc/default/readsb, in the order the service passes them."""
    found = {}
    try:
        for line in Path(path or READSB_DEFAULTS_PATH).read_text(errors="replace").splitlines():
            name, equals, value = line.strip().partition("=")
            if equals and name in READSB_OPTION_NAMES:
                found[name] = " ".join(shlex.split(value))
        return shlex.split(" ".join(found.get(name, "") for name in READSB_OPTION_NAMES))
    except (OSError, ValueError):
        return []


def adsb_feed_present() -> bool:
    return any(os.path.lexists(p) for p in (ADSB_FEED_PATH, ADSB_FEED_DROPIN_PATH))


def adsb_feed_wanted() -> bool:
    """readsb is here, is set to use the dongle, and cannot."""
    from .install import readsb_uses_rtlsdr
    return bool(shutil.which("readsb") and readsb_uses_rtlsdr(readsb_default_options())
                and not readsb_reads_rtlsdr())


def biastee_dropin_path() -> str:
    """The bias tee goes on in front of whichever service opens the dongle."""
    from .install import SDR_BIASTEE_DROPIN_PATH
    return ADSB_FEED_BIASTEE_PATH if adsb_feed_present() else SDR_BIASTEE_DROPIN_PATH


def _move_biastee(old: str, new: str) -> None:
    from .install import _write_system_file
    try:
        text = Path(old).read_text()
    except FileNotFoundError:
        return
    _write_system_file(new, text)
    os.unlink(old)


def _feed_systemctl(*args: str) -> int:
    return call_command(["systemctl", *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def remove_adsb_feed(restart: bool = True) -> bool:
    """Take the feed away again. True when there was one. A stopped readsb is never started."""
    from .install import SDR_BIASTEE_DROPIN_PATH
    if not adsb_feed_present():
        return False
    _feed_systemctl("stop", ADSB_FEED_SERVICE)
    for path in (ADSB_FEED_DROPIN_PATH, ADSB_FEED_PATH, ADSB_FEED_ENV_PATH):
        Path(path).unlink(missing_ok=True)
    _move_biastee(ADSB_FEED_BIASTEE_PATH, SDR_BIASTEE_DROPIN_PATH)
    try:
        Path(ADSB_FEED_BIASTEE_PATH).parent.rmdir()
    except OSError:
        pass
    _feed_systemctl("daemon-reload")
    if restart:
        _feed_systemctl("try-restart", "readsb.service")
    return True


def sync_adsb_feed() -> tuple[str, str]:
    """Set the feed up when this readsb needs it and take it away when it does not: (status, words)."""
    from .install import SDR_BIASTEE_DROPIN_PATH, _write_system_file, verify_unit
    if not adsb_feed_wanted():
        return ("done", "the ADS-B feed is no longer needed and was removed") if remove_adsb_feed() else ("already", "")
    for content, kind in ((ADSB_FEED_UNIT, "service"), (ADSB_FEED_DROPIN, "dropin")):
        ok, reason = verify_unit(content, kind=kind)
        if not ok:
            return "failed", f"the ADS-B feed was not written ({reason})"
    changed = False
    # The drop-in goes last: until then readsb is exactly as it was.
    for path, content in ((ADSB_FEED_PATH, ADSB_FEED_UNIT), (ADSB_FEED_ENV_PATH, ADSB_FEED_ENV),
                          (ADSB_FEED_DROPIN_PATH, ADSB_FEED_DROPIN)):
        changed = _write_system_file(path, content) or changed
    _move_biastee(SDR_BIASTEE_DROPIN_PATH, ADSB_FEED_BIASTEE_PATH)
    if not changed:
        return "already", ""
    if _feed_systemctl("daemon-reload"):
        return "failed", "the ADS-B feed was written but systemd did not read it. Try: sudo systemctl daemon-reload"
    _feed_systemctl("try-restart", "readsb.service")        # only one that is already running
    return "done", "this readsb cannot read the dongle, so aiov2-adsb-feed.service does it"


def check_adsb_feed() -> list[tuple[str, str]]:
    """Doctor lines. Nothing at all when readsb is not here or needs no help."""
    if not shutil.which("readsb"):
        return []
    wanted, present = adsb_feed_wanted(), adsb_feed_present()
    if wanted and not present:
        return [("warn", "ADS-B: this readsb was built without RTL-SDR support, as Debian 13's is, so it cannot read "
                         f"the dongle. Set up the feed that does it for readsb: {ADSB_FEED_FIX}")]
    if present and not wanted:
        return [("warn", "ADS-B: the feed that reads the dongle for readsb is set up but no longer needed, or your "
                         f"readsb settings use another receiver. Take it away with: {ADSB_FEED_FIX}")]
    if present and not shutil.which("rtl_sdr"):
        return [("warn", "ADS-B: the feed needs rtl_sdr, which is not installed. Add it with: "
                         "sudo apt install rtl-sdr")]
    return [("ok", "ADS-B: this readsb cannot read the dongle, and the feed that does it is set up.")] if present else []


def adsb_problem() -> str:
    """Why giving readsb the dongle cannot work, or ""."""
    return next((words for level, words in check_adsb_feed() if level == "warn"), "")


# ---- the feed itself (aiov2_ctl --adsb-feed), run by its service as the readsb user

def _option(args: list[str], name: str, default: str = "") -> str:
    """The last value given for an option, as `--name value` or `--name=value`."""
    value = default
    for index, arg in enumerate(args):
        if arg == name:
            value = args[index + 1] if index + 1 < len(args) else ""
        elif arg.startswith(name + "="):
            value = arg.partition("=")[2]
    return value


def adsb_feed_plan(args: list[str]) -> dict:
    """The two commands and where the messages go, from readsb's own options. ValueError on a bad one. Pure."""
    from .install import readsb_uses_rtlsdr
    if not readsb_uses_rtlsdr(args):
        raise ValueError("the readsb settings do not use the RTL-SDR, so there is nothing to feed")
    receiver = ["rtl_sdr", "-d", _option(args, "--device") or "0", "-f", "1090000000", "-s", "2400000"]
    gain = _option(args, "--gain", "auto")
    if not gain.startswith("auto"):
        try:
            level = float(gain)
        except ValueError:
            raise ValueError(f"--gain {gain} is not a number or auto") from None
        if level >= 0:                              # readsb takes a negative gain as automatic
            receiver += ["-g", f"{max(level, 0.1):g}"]      # and rtl_sdr takes 0 as automatic
    ppm = _option(args, "--ppm", "0")
    try:
        if int(float(ppm)):
            receiver += ["-p", str(int(float(ppm)))]
    except (ValueError, OverflowError):
        raise ValueError(f"--ppm {ppm} is not a number") from None
    decoder = ["readsb", "--device-type", "ifile", "--ifile", "-", "--iformat", "UC8", "--raw"]
    decoder += [flag for flag in ("--fix", "--no-fix", "--aggressive") if flag in args]
    if threshold := _option(args, "--preamble-threshold"):
        decoder += ["--preamble-threshold", threshold]
    ports = _option(args, "--net-ri-port", "30001").split(",")
    try:
        port = next(p for p in map(int, ports) if 0 < p < 65536)
    except (ValueError, StopIteration):
        raise ValueError("--net-ri-port leaves readsb no raw input port. Set it to 30001") from None
    host = _option(args, "--net-bind-address")
    return {"receiver": [*receiver, "-"], "decoder": decoder, "port": port,
            "host": "127.0.0.1" if host in ("", "0.0.0.0", "::") else host}


def private_readsb(folder: str) -> tuple[list[str], int]:
    """A readsb with no receiver, heard only on this machine, and the free port it takes raw messages on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    closed = [word for name in ("ro", "sbs", "bi", "bo") for word in (f"--net-{name}-port", "0")]
    return ["readsb", "--net-only", "--quiet", "--net-bind-address", "127.0.0.1", "--net-ri-port", str(port), *closed,
            "--write-json", folder, "--write-json-every", "1"], port


class LineSplitter:
    """Whole lines from a stream, holding no more than one short one."""
    def __init__(self, limit: int = 4096) -> None:
        self.limit, self.part, self.skipping = limit, b"", False

    def feed(self, data: bytes) -> list[bytes]:
        *lines, self.part = (self.part + data).split(b"\n")
        if self.skipping:
            if not lines:
                self.part = b""
                return []
            lines.pop(0)
            self.skipping = False
        if len(self.part) > self.limit:
            self.part, self.skipping = b"", True
        return lines


class FeedLink:
    """The connection to readsb. Messages are dropped, never kept, while there is none."""
    def __init__(self, host: str, port: int, say: Callable[[str], object] = print) -> None:
        self.address, self.say, self.retry_s = (host, port), say, 2.0
        self.sock: socket.socket | None = None
        self.retry_at, self.told = 0.0, False

    def tick(self) -> None:
        if self.sock is not None:
            try:                                    # readsb says nothing here: only an end of file matters
                self.sock.setblocking(False)        # with a timeout set, recv would wait whatever its flags say
                if self.sock.recv(4096):
                    return
                self.close()
            except BlockingIOError:
                return
            except OSError:
                self.close()
        if self.sock is None and time.monotonic() >= self.retry_at:
            self.retry_at = time.monotonic() + self.retry_s
            try:
                self.sock = socket.create_connection(self.address, timeout=1)
            except OSError:
                if not self.told:
                    self.told = True
                    self.say(f"readsb is not taking raw messages on port {self.address[1]} yet. Trying until it does.")
                return
            self.told = False
            self.say(f"Passing ADS-B messages to readsb on port {self.address[1]}.")

    def send(self, data: bytes) -> None:
        if self.sock is not None and data:
            try:
                self.sock.settimeout(1)
                self.sock.sendall(data)
            except OSError:                         # includes a readsb that took nothing for a second
                self.close()

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None


def _bytes_written(pid: int) -> int | None:
    try:
        found = re.search(r"^wchar: (\d+)", Path(f"/proc/{pid}/io").read_text(), re.M)
    except OSError:
        return None
    return int(found.group(1)) if found else None


def _end_process(process: subprocess.Popen, seconds: float) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def feed_receiver_verdict(code: int | None, text: str) -> tuple[int, str]:
    """What rtl_sdr's end means: (how the feed ends, words)."""
    if "No matching devices found" in text:
        return FEED_FAILED, "rtl_sdr did not find the dongle named by --device."
    if "usb_open error -3" in text:
        return FEED_FAILED, "The readsb user may not open the dongle. Check the rtl-sdr udev rules and plugdev group."
    if "usb_claim_interface error" in text:
        return FEED_FAILED, "Another program has the dongle."
    if code == -signal.SIGPIPE or "Short write" in text or "Signal caught" in text:
        return FEED_FAILED, "The decoding readsb stopped."
    return FEED_NO_DONGLE, "rtl_sdr lost the dongle or could not open it."


def adsb_feed_command() -> int:
    """--adsb-feed: read the dongle for a readsb that cannot. Runs until it is stopped or something breaks."""
    def say(words: str) -> None:
        print(words, flush=True)

    try:
        plan = adsb_feed_plan(shlex.split(" ".join(os.environ.get(name, "") for name in READSB_OPTION_NAMES)))
    except ValueError as exc:
        say(f"The ADS-B feed cannot start: {exc}.")
        return FEED_BAD_OPTION
    folder, starter = os.environ.get(ADSB_PRIVATE_ENV, ""), os.getppid()
    if folder and os.environ.get(ADSB_STARTER_ENV, str(starter)) != str(starter):
        return 0                                    # killed while this was still loading, so nobody would end it
    server: subprocess.Popen | None = None
    stopping: list[int] = []
    previous = {s: signal.signal(s, lambda number, frame: stopping.append(number))
                for s in (signal.SIGTERM, signal.SIGINT)}
    children: list[subprocess.Popen] = []
    # Both programs talk on standard error. It is read so it cannot block them, and only the end is ever shown.
    tails = [collections.deque(maxlen=20), collections.deque(maxlen=20)]
    link = FeedLink(plan["host"], plan["port"], say)
    selector = selectors.DefaultSelector()
    messages = LineSplitter()

    def drain(timeout: float) -> bool:
        ready = selector.select(timeout)
        for key, _ in ready:
            try:
                data = os.read(key.fd, 65536)
            except BlockingIOError:
                continue
            if not data:
                selector.unregister(key.fileobj)
            elif key.data is None:
                lines = [line.strip() for line in messages.feed(data)]
                link.send(b"".join(line + b"\n" for line in lines if FEED_MESSAGE.fullmatch(line)))
            else:
                splitter, tail = key.data
                tail.extend(line.decode(errors="replace").strip()[:200] for line in splitter.feed(data))
        return bool(ready)

    try:
        try:
            receiver = subprocess.Popen(plan["receiver"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
            children.append(receiver)
            try:
                fcntl.fcntl(receiver.stdout, fcntl.F_SETPIPE_SZ, 1 << 20)       # 0.2 s of samples
            except OSError:
                pass
            decoder = subprocess.Popen(plan["decoder"], stdin=receiver.stdout, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE)
            children.append(decoder)
            if folder:
                command, port = private_readsb(folder)
                server = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL)
                children.append(server)
                link.address, link.retry_s = ("127.0.0.1", port), 0.3
        except OSError as exc:
            name = plan["receiver" if not children else "decoder"][0]
            say(f"The ADS-B feed cannot start {name}: {exc.strerror}."
                + (" Install it with: sudo apt install rtl-sdr" if name == "rtl_sdr" else ""))
            return FEED_BAD_OPTION
        receiver.stdout.close()                     # the decoder's end is the only one, so either sees the other go
        for stream, data in ((decoder.stdout, None), (receiver.stderr, (LineSplitter(), tails[0])),
                             (decoder.stderr, (LineSplitter(), tails[1]))):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, data)
        say("Listening on 1090 MHz with rtl_sdr.")
        written, moved_at, look_at = _bytes_written(receiver.pid), time.monotonic(), 0.0
        while True:
            link.tick()
            if not selector.get_map():
                time.sleep(0.2)
            else:
                drain(0.2 if folder else 1.0)
            if stopping or folder and os.getppid() != starter:
                return 0
            if server is not None and server.poll() is not None:
                say("The readsb that lists the aircraft stopped.")
                return FEED_FAILED
            if any(p.poll() is not None for p in children):
                break
            if any("No supported tuner found" in line for line in tails[0]):
                say("The dongle answers but its tuner does not.")
                return FEED_NO_DONGLE
            now = time.monotonic()
            if now >= look_at:
                look_at, count = now + FEED_STALL_S / 9, _bytes_written(receiver.pid)
                if count is None or count != written:
                    written, moved_at = count, now
                elif now - moved_at >= FEED_STALL_S:
                    say(f"The dongle has sent nothing for {FEED_STALL_S} seconds.")
                    return FEED_NO_DONGLE
        # One going takes the other with it. Give it a moment, so the first to fail is the one that is blamed.
        until = time.monotonic() + 3
        while time.monotonic() < until and any(p.poll() is None for p in children) and not stopping:
            drain(0.1) if selector.get_map() else time.sleep(0.1)
        if stopping:
            return 0
        while selector.get_map() and drain(0):
            pass
        if receiver.poll() is None:
            result, words = FEED_FAILED, "The decoding readsb stopped."
        else:
            result, words = feed_receiver_verdict(receiver.poll(), "\n".join(tails[0]))
        say(words)
        for line in list(tails[1 if words.startswith("The decoding") else 0])[-6:]:
            if line and "SN:" not in line:          # a serial number has no place in the journal
                say("  " + line)
        return result
    finally:
        for process, seconds in zip(children, (5, 3, 3)):      # the dongle first, so it is let go of tidily
            _end_process(process, seconds)
        link.close()
        selector.close()
        for process in children:
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
        if folder and os.getppid() != starter:              # nobody is left to clear it away
            shutil.rmtree(folder, ignore_errors=True)
        for number, handler in previous.items():
            signal.signal(number, handler)