import fcntl
import errno
import json
import os
import pwd
import re
import select
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import termios
import time
import tty
from datetime import datetime
from pathlib import Path
from statistics import mean
from types import ModuleType
from typing import BinaryIO, NoReturn, NotRequired
from typing import Callable, Iterable, Iterator, Literal, Mapping, Self, Sequence, TypedDict
from .common import call_command
from .config import GPIO_MAP, load_config
from .gpio import GpioController


# ==============================
# Status (snapshot)
# ==============================
# ==============================
# Companion devices (Flipper Zero, ESP32 boards)
# ==============================
# Detection only for now: nothing is opened, written to or reset.
USB_SYSFS_BASE = "/sys/bus/usb/devices"

# (vendor, product) -> (kind, label)
COMPANION_IDS = {
    ("0483", "5740"): ("flipper", "Flipper Zero"),
    ("303a", "0002"): ("esp32", "ESP32-S2 (native USB)"),
    ("303a", "1001"): ("esp32", "ESP32 (USB serial/JTAG)"),
}
# Generic USB-serial chips found on many ESP32 boards. Only a hint: plenty of
# other things use these, so they are reported as "possible".
GENERIC_SERIAL_IDS = {
    ("10c4", "ea60"): "CP210x USB-serial",
    ("1a86", "7523"): "CH340 USB-serial",
}

COMPANION_UDEV_PATH = "/etc/udev/rules.d/99-aiov2-companions.rules"
# uaccess gives the logged in user access to the port (no world writable
# nodes), and ID_MM_DEVICE_IGNORE stops ModemManager grabbing it.
COMPANION_UDEV_RULES = """# Managed by aiov2_ctl --install
# Flipper Zero
SUBSYSTEM=="tty", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5740", TAG+="uaccess", ENV{ID_MM_DEVICE_IGNORE}="1", SYMLINK+="aiov2-flipper"
# Espressif native USB (ESP32-S2 and friends)
SUBSYSTEM=="tty", ATTRS{idVendor}=="303a", TAG+="uaccess", ENV{ID_MM_DEVICE_IGNORE}="1", SYMLINK+="aiov2-esp32"
"""


class CompanionDevice(TypedDict):
    kind: Literal["flipper", "esp32", "possible-esp32"]
    name: str
    label: str
    vid: str
    pid: str
    tty: str | None
    serial: str | None


def usb_rail_state() -> Literal["on", "off"] | None:
    """'on', 'off' or None when it cannot be read (not a uConsole, no pinctrl)."""
    pin = GPIO_MAP.get("USB")
    if pin is None:
        return None
    try:
        level = GpioController.get_gpio(pin)
    except Exception:
        return None
    if level is None:
        return None
    return "on" if level else "off"


def usb_rail_hint() -> str:
    """A sentence to add to 'not found' errors, or '' if the rail looks fine."""
    if usb_rail_state() == "off":
        return " The USB rail is OFF, so turn it on with: aiov2_ctl USB on."
    return ""


def _tty_nodes(dev_path: str | os.PathLike[str]) -> list[str]:
    """tty names (ttyACM0, ttyUSB0...) belonging to a USB device, if any."""
    names = []
    try:
        for iface in Path(dev_path).iterdir():
            tty_dir = iface / "tty"
            if tty_dir.is_dir():
                names.extend(sorted(node.name for node in tty_dir.iterdir()))
    except OSError:
        pass
    return names


def detect_companions() -> list[CompanionDevice]:
    """
    Look for a Flipper Zero or ESP32 style board on the USB bus.

    Returns a list of dicts: kind ('flipper', 'esp32', 'possible-esp32'),
    name, vid, pid, tty (e.g. '/dev/ttyACM0' or None), serial.
    """
    from .install import read_sysfs
    found = []
    try:
        devices = sorted(Path(USB_SYSFS_BASE).iterdir())
    except OSError:
        return found

    for dev in devices:
        # Skip interfaces such as "1-1:1.0"; we want whole devices.
        if ":" in dev.name:
            continue
        vid = read_sysfs(dev / "idVendor")
        pid = read_sysfs(dev / "idProduct")
        if not vid or not pid:
            continue

        key = (vid.lower(), pid.lower())
        if key in COMPANION_IDS:
            kind, label = COMPANION_IDS[key]
        elif key in GENERIC_SERIAL_IDS:
            kind, label = "possible-esp32", GENERIC_SERIAL_IDS[key]
        else:
            continue

        product = read_sysfs(dev / "product")
        serial = read_sysfs(dev / "serial")
        # Other STM32 boards share this USB ID. Never probe those serial ports.
        if kind == "flipper" and not ((product or "").lower().startswith("flipper")
                                      or (serial or "").lower().startswith("flip_")):
            continue
        ttys = _tty_nodes(dev)
        found.append({
            "kind": kind,
            "name": product or label,
            "label": label,
            "vid": key[0],
            "pid": key[1],
            "tty": f"/dev/{ttys[0]}" if ttys else None,
            "serial": serial,
        })
    return found


def companions_summary_line(devices: Sequence[CompanionDevice]) -> str:
    if not devices:
        return "Companions: none"
    parts = []
    for d in devices:
        tag = d["label"] + (" (possible)" if d["kind"] == "possible-esp32" else "")
        parts.append(f"{tag}" + (f" @ {d['tty']}" if d["tty"] else ""))
    return "Companions: " + ", ".join(parts)


def show_companions(as_json: bool = False) -> int:
    devices = detect_companions()
    if as_json:
        import json
        print(json.dumps({"usb_rail": usb_rail_state(), "devices": devices}, indent=2))
        return 0
    print("Companion devices")
    print("-----------------")
    if not devices:
        print("None found.")
        hint = usb_rail_hint()
        if hint:
            print(hint.strip())
        print("Plug the device in and check the cable carries data, not just power.")
        return 0

    for d in devices:
        print(f"{d['label']}" + (" (possible, generic USB-serial chip)" if d["kind"] == "possible-esp32" else ""))
        print(f"  USB ID : {d['vid']}:{d['pid']}")
        print(f"  Product: {d['name']}")
        print(f"  Serial : {d['serial'] or 'n/a'}")
        tty = d["tty"]
        print(f"  Port   : {tty or 'no serial port found'}")
        if d["kind"] == "flipper":
            print("  Next   : aiov2_ctl --flipper status   (battery, SD card, apps, Wi-Fi board, tips)")
        if tty and not os.access(tty, os.R_OK | os.W_OK):
            print("  Access : no permission. Run 'sudo aiov2_ctl --install' to add the udev rule, "
                  "then replug the device.")
    return 0


def ensure_companion_udev_rules() -> None:
    """Install the udev rule so a logged in user can open the serial port."""
    path = Path(COMPANION_UDEV_PATH)
    try:
        if path.read_text() == COMPANION_UDEV_RULES:
            return
    except OSError:
        pass

    print(f"Installing companion device udev rules → {COMPANION_UDEV_PATH}\n")
    path.write_text(COMPANION_UDEV_RULES)
    path.chmod(0o644)
    call_command(["udevadm", "control", "--reload-rules"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    call_command(["udevadm", "trigger", "--subsystem-match=tty"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ==============================
# Flipper Zero (phase 2: read only basics over the text CLI)
# ==============================
# Uses the Flipper's own serial CLI with the standard library only, so there
# is nothing extra to install. File transfer needs the RPC protocol and is a
# later phase. The CLI details below follow Flipper's published CLI docs but
# have not been checked on real hardware yet.
FLIPPER_PROMPT = ">: "
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
# Anything that reaches the Flipper CLI goes through this, so a path or app
# name can never smuggle in a second command.
_FLIPPER_ARG_RE = re.compile(r"^[A-Za-z0-9_./ +()\-]{1,200}$")


class DeviceBusy(Exception):
    """Another aiov2_ctl process held the device for the whole wait."""


def _device_directory(path: Path) -> bool:
    """Missing and inaccessible sysfs and runtime directories both count as absent."""
    try:
        return path.is_dir()
    except (OSError, ValueError):
        return False


def _lock_dir() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base and _device_directory(Path(base)):
        return base
    fallback = Path(tempfile.gettempdir()) / f"aiov2_ctl-{os.getuid()}"
    fallback.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = fallback.lstat()
    if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        raise DeviceBusy(f"Unsafe lock directory {fallback}")
    return str(fallback)


def acquire_device_lock(path: str | os.PathLike[str], wait: float = 15.0) -> int:
    """Queue behind other aiov2_ctl processes using the same serial device.

    The Flipper and the Marauder board only allow one opener, so two callers at
    once used to make one of them fail or miss the board. Returns a file
    descriptor to pass to release_device_lock.
    """
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.basename(path)) or "device"
    lock_path = Path(_lock_dir()) / f"aiov2_ctl-{name}.lock"
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                raise DeviceBusy(f"{path} is in use by another aiov2_ctl command. Try again in a moment.")
            time.sleep(0.1)


def release_device_lock(fd: int | None) -> None:
    if fd is not None:
        try:
            os.close(fd)      # closing the descriptor drops the flock
        except OSError:
            pass


class FlipperError(Exception):
    pass


def flipper_safe_arg(value: str) -> str:
    if not _FLIPPER_ARG_RE.match(value or "") or ".." in value.split("/"):
        raise FlipperError(f"Refusing unusual argument: {value!r}")
    return value


class FlipperCli:
    """Minimal client for the Flipper's serial CLI. One command at a time."""

    def __init__(self, path: str | os.PathLike[str], timeout: float = 3.0, lock_wait: float = 15.0) -> None:
        self.path = path
        self.timeout = timeout
        self.lock_wait = lock_wait
        self.fd = None
        self.lock_fd = None

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def open(self) -> None:
        try:
            self.lock_fd = acquire_device_lock(self.path, wait=self.lock_wait)
        except (DeviceBusy, OSError) as exc:
            raise FlipperError(str(exc))
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise FlipperError(
                f"No permission to open {self.path}. Run 'sudo aiov2_ctl --install' "
                "to add the udev rule, then replug the Flipper."
            )
        except OSError as exc:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise FlipperError(f"Could not open {self.path}: {exc}")

        try:
            tty.setraw(self.fd)
            # Exclusive: refuse to share the port with qFlipper and friends.
            fcntl.ioctl(self.fd, termios.TIOCEXCL)
        except (OSError, termios.error) as exc:
            self.close()
            raise FlipperError(f"Could not set up {self.path}: {exc}")

        # Wake the CLI and wait for its prompt.
        os.write(self.fd, b"\r")
        try:
            self._read_until_prompt()
        except FlipperError:
            self.close()
            raise FlipperError(
                "No CLI prompt from the Flipper. Is another app using it "
                "(qFlipper, the USB-UART Bridge app), or is it locked?"
            )

    def close(self) -> None:
        if self.fd is not None:
            try:
                # Give the port back explicitly so the next run can open it.
                fcntl.ioctl(self.fd, termios.TIOCNXCL)
            except (OSError, termios.error):
                pass
            try:
                os.close(self.fd)
            finally:
                self.fd = None
        release_device_lock(getattr(self, "lock_fd", None))
        self.lock_fd = None

    def _read_until_prompt(self) -> str:
        buf = b""
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FlipperError("Timed out waiting for the Flipper.")
            ready, _, _ = select.select([self.fd], [], [], remaining)
            if not ready:
                continue
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise FlipperError(f"Lost the Flipper: {exc}")
            if not chunk:
                raise FlipperError("The Flipper closed the connection.")
            buf += chunk
            text = _ANSI_RE.sub("", buf.decode("utf-8", "replace"))
            if text.rstrip(" ").endswith(FLIPPER_PROMPT.rstrip(" ")) or text.endswith(FLIPPER_PROMPT):
                return text

    def run(self, command: str) -> str:
        if "\r" in command or "\n" in command:
            raise FlipperError("Command may not contain line breaks.")
        os.write(self.fd, command.encode() + b"\r")
        return self._reply(self._read_until_prompt(), command)

    @staticmethod
    def _reply(text: str, command: str) -> str:
        lines = text.replace("\r", "").split("\n")
        # Drop the echo of what we typed and the trailing prompt.
        while lines and (not lines[0].strip() or command in lines[0]):
            lines.pop(0)
        while lines and (not lines[-1].strip() or lines[-1].strip().startswith(">:")):
            lines.pop()
        return "\n".join(lines)

    def run_for(self, command: str, seconds: float) -> tuple[str, bool]:
        """For a command that keeps going until Ctrl+C: collect what it prints for `seconds`, send Ctrl+C,
        then wait for the prompt. Returns (text, kept_going). kept_going is False when the command came back
        to the prompt by itself before the time was up, which is how a refusal or a usage message looks.
        Ctrl+C is sent whenever the command may still be going, including after an error."""
        if "\r" in command or "\n" in command:
            raise FlipperError("Command may not contain line breaks.")
        os.write(self.fd, command.encode() + b"\r")
        buf = b""
        end = time.monotonic() + seconds
        going = True
        try:
            while True:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    break
                ready, _, _ = select.select([self.fd], [], [], remaining)
                if not ready:
                    continue
                try:
                    chunk = os.read(self.fd, 4096)
                except BlockingIOError:
                    continue
                except OSError as exc:
                    raise FlipperError(f"Lost the Flipper: {exc}")
                if not chunk:
                    raise FlipperError("The Flipper closed the connection.")
                buf += chunk
                text = _ANSI_RE.sub("", buf.decode("utf-8", "replace"))
                if text.rstrip(" ").endswith(FLIPPER_PROMPT.rstrip(" ")):
                    going = False
                    return self._reply(text, command), False
        finally:
            if going:
                try:
                    os.write(self.fd, b"\x03")
                except OSError:
                    pass
        text = _ANSI_RE.sub("", buf.decode("utf-8", "replace")) + self._read_until_prompt()
        return self._reply(text, command), True


def parse_flipper_kv(text: str) -> dict[str, str]:
    """'key : value' lines to a dict."""
    out = {}
    for line in text.splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            if key.strip():
                out[key.strip()] = value.strip()
    return out


def parse_flipper_storage_list(text: str) -> list[tuple[str, str, str]]:
    """Lines like '[D] apps' and '[F] notes.txt 123b' to (kind, name, size)."""
    if "storage error" in text.lower():
        raise FlipperError(text.strip().splitlines()[0])
    entries = []
    for line in text.splitlines():
        m = re.match(r"^\s*\[([DF])\]\s+(.*?)(?:\s+(\d+\s*\w*))?$", line)
        if m:
            kind = "dir" if m.group(1) == "D" else "file"
            entries.append((kind, m.group(2), (m.group(3) or "").strip()))
    return entries


def _flipper_port(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    for dev in detect_companions():
        if dev["kind"] == "flipper" and dev["tty"]:
            return dev["tty"]
    raise FlipperError(
        "No Flipper found. Plug it in, or pass --port /dev/ttyACMx. "
        "'aiov2_ctl --companions' shows what is detected." + usb_rail_hint()
    )


# ---- RPC (protobuf) for file transfer -------------------------------------
# A small hand written client for the few storage messages needed, so there is
# no protobuf dependency. Field numbers come from flipperdevices/flipperzero-protobuf
# (flipper.proto, storage.proto).
RPC_MAX_FRAME = 4096          # a hostile device cannot make us allocate more
RPC_CHUNK = 512               # File.data max_size in storage.options
MAX_TRANSFER_BYTES = 64 * 1024 * 1024

_RPC_STATUS = {
    1: "unknown error", 2: "decode error", 3: "not implemented", 4: "busy",
    5: "storage not ready (is the SD card in?)", 6: "already exists",
    7: "does not exist", 8: "invalid parameter", 9: "access denied",
    10: "invalid name", 11: "internal storage error", 13: "already open",
    14: "transfer interrupted", 15: "invalid parameters", 17: "another app is running",
    18: "directory not empty",
}
RPC_NOT_EXIST = 7


class FlipperRpcError(FlipperError):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"Flipper replied: {_RPC_STATUS.get(status, f'error {status}')}")


FlipperMessage = dict[int, list[int | bytes]]
FlipperProgress = Callable[[int, int | None], None]


def pb_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def pb_read_varint(buf: bytes | bytearray, pos: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        if pos >= len(buf) or shift > 63:
            raise FlipperError("Malformed reply from the Flipper.")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def pb_varint_field(num: int, value: int) -> bytes:
    return pb_varint(num << 3) + pb_varint(value) if value else b""


def pb_bytes_field(num: int, data: bytes | str) -> bytes:
    if isinstance(data, str):
        data = data.encode()
    return pb_varint((num << 3) | 2) + pb_varint(len(data)) + data


def pb_parse(buf: bytes | bytearray) -> FlipperMessage:
    """Message to {field_number: [int or bytes]}. Varint and length-delimited only."""
    out, pos = {}, 0
    while pos < len(buf):
        tag, pos = pb_read_varint(buf, pos)
        num, wire = tag >> 3, tag & 7
        if wire == 0:
            value, pos = pb_read_varint(buf, pos)
        elif wire == 2:
            length, pos = pb_read_varint(buf, pos)
            if pos + length > len(buf):
                raise FlipperError("Malformed reply from the Flipper.")
            value, pos = bytes(buf[pos:pos + length]), pos + length
        else:
            raise FlipperError("Unexpected data in the Flipper's reply.")
        out.setdefault(num, []).append(value)
    return out


def pb_main(command_id: int, content_field: int, content: bytes, has_next: bool = False) -> bytes:
    """Encode a PB.Main message with a length prefix, ready to send."""
    body = (pb_varint_field(1, command_id) + pb_varint_field(3, 1 if has_next else 0)
            + pb_bytes_field(content_field, content))
    return pb_varint(len(body)) + body


class FlipperRpc:
    """Storage RPC over an already open FlipperCli. Always ends the session."""

    def __init__(self, cli: FlipperCli) -> None:
        self.cli = cli
        self.next_id = 1
        self.active = False

    def __enter__(self) -> Self:
        fd = self.cli.fd
        os.write(fd, b"start_rpc_session\r")
        # The CLI echoes the command line; after that it is protobuf only.
        deadline = time.monotonic() + self.cli.timeout
        seen = b""
        while b"\n" not in seen:
            seen += self._read(1, deadline)
        self.active = True
        return self

    def __exit__(self, *exc: object) -> None:
        if self.active:
            try:
                os.write(self.cli.fd, pb_main(self._id(), 19, b""))  # StopSession
                time.sleep(0.2)
            except OSError:
                pass
            self.active = False

    def _id(self) -> int:
        self.next_id += 1
        return self.next_id

    def _read(self, count: int, deadline: float) -> bytes:
        buf = b""
        while len(buf) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FlipperError("Timed out waiting for the Flipper.")
            ready, _, _ = select.select([self.cli.fd], [], [], remaining)
            if not ready:
                continue
            try:
                chunk = os.read(self.cli.fd, count - len(buf))
            except BlockingIOError:
                continue
            except OSError as exc:
                raise FlipperError(f"Lost the Flipper: {exc}")
            if not chunk:
                raise FlipperError("The Flipper closed the connection.")
            buf += chunk
        return buf

    def _frame(self, timeout: float) -> FlipperMessage:
        deadline = time.monotonic() + timeout
        length = shift = 0
        while True:
            b = self._read(1, deadline)[0]
            length |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
            if shift > 28:
                raise FlipperError("Malformed reply from the Flipper.")
        if length > RPC_MAX_FRAME:
            raise FlipperError("The Flipper sent an oversized message. Aborting.")
        return pb_parse(self._read(length, deadline))

    def request(self, command_id: int, field: int, content: bytes, timeout: float | None = None) -> list[FlipperMessage]:
        """Send one request; return the list of reply Main dicts until has_next is clear."""
        timeout = timeout or self.cli.timeout
        os.write(self.cli.fd, pb_main(command_id, field, content))
        return self.replies(command_id, timeout)

    def replies(self, command_id: int, timeout: float | None = None) -> list[FlipperMessage]:
        timeout = timeout or self.cli.timeout
        out = []
        while True:
            msg = self._frame(timeout)
            if msg.get(1, [0])[0] != command_id:
                continue
            status = msg.get(2, [0])[0]
            if status:
                raise FlipperRpcError(status)
            out.append(msg)
            if not msg.get(3, [0])[0]:
                return out

    def alert(self) -> None:
        # PB_System.PlayAudiovisualAlertRequest (flipper.proto field 38), empty body.
        self.request(self._id(), 38, b"")

    # -- storage operations --
    def exists(self, path: str) -> bool:
        try:
            self.request(self._id(), 24, pb_bytes_field(1, path))  # StatRequest
            return True
        except FlipperRpcError as exc:
            if exc.status == RPC_NOT_EXIST:
                return False
            raise

    def mkdir(self, path: str) -> None:
        self.request(self._id(), 13, pb_bytes_field(1, path))

    def md5(self, path: str) -> str:
        reply = self.request(self._id(), 14, pb_bytes_field(1, path))[0]
        return pb_parse(reply[15][0]).get(1, [b""])[0].decode()

    def write(self, path: str, data: bytes, progress: FlipperProgress | None = None) -> None:
        cid = self._id()
        chunks = [data[i:i + RPC_CHUNK] for i in range(0, len(data), RPC_CHUNK)] or [b""]
        for n, chunk in enumerate(chunks):
            last = n == len(chunks) - 1
            file_msg = pb_bytes_field(4, chunk)
            req = pb_bytes_field(1, path) + pb_bytes_field(2, file_msg)
            os.write(self.cli.fd, pb_main(cid, 11, req, has_next=not last))
            if progress:
                progress(min(len(data), (n + 1) * RPC_CHUNK), len(data))
        self.replies(cid, timeout=10)

    def read(self, path: str, progress: FlipperProgress | None = None) -> bytes:
        cid = self._id()
        os.write(self.cli.fd, pb_main(cid, 9, pb_bytes_field(1, path)))
        data = bytearray()
        for msg in self.replies(cid, timeout=10):
            if 10 in msg:
                file_msg = pb_parse(pb_parse(msg[10][0]).get(1, [b""])[0])
                data += file_msg.get(4, [b""])[0]
                if len(data) > MAX_TRANSFER_BYTES:
                    raise FlipperError("File is bigger than the transfer limit.")
                if progress:
                    progress(len(data), None)
        return bytes(data)

    def screen_frames(self, seconds: float) -> Iterator[tuple[bytes, int]]:
        """
        Yield (data, orientation) screen frames for `seconds`. Read only: this
        only watches the display, it never sends button presses. The stream is
        always stopped again, even on Ctrl+C or an error.
        """
        cid = self._id()
        os.write(self.cli.fd, pb_main(cid, FLIPPER_START_SCREEN, b""))
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                msg = self._frame(max(0.5, end - time.monotonic() + 1.0))
                if FLIPPER_SCREEN_FRAME in msg:
                    frame = pb_parse(msg[FLIPPER_SCREEN_FRAME][0])
                    data = frame.get(1, [b""])[0]
                    if len(data) == FLIPPER_SCREEN_BYTES:
                        yield data, frame.get(2, [0])[0]
        finally:
            try:
                os.write(self.cli.fd, pb_main(self._id(), FLIPPER_STOP_SCREEN, b""))
                time.sleep(0.2)
            except OSError:
                pass


# ---- Live screen -------------------------------------------------------------
# Field numbers follow flipperdevices/flipperzero-protobuf (gui.proto).
FLIPPER_START_SCREEN = 20
FLIPPER_STOP_SCREEN = 21
FLIPPER_SCREEN_FRAME = 22
FLIPPER_SCREEN_W, FLIPPER_SCREEN_H = 128, 64
FLIPPER_SCREEN_BYTES = FLIPPER_SCREEN_W * FLIPPER_SCREEN_H // 8


def decode_flipper_frame(data: bytes | bytearray, orientation: int = 0) -> list[list[bool]]:
    """1024 bytes to 64 rows of 128 booleans (True = pixel on). Bytes are 8 pixel
    tall columns: byte i is x = i % 128, page = i // 128, bit 0 is the top."""
    if len(data) != FLIPPER_SCREEN_BYTES:
        raise FlipperError("Unexpected screen frame size.")
    rows = [[False] * FLIPPER_SCREEN_W for _ in range(FLIPPER_SCREEN_H)]
    for i, byte in enumerate(data):
        x, page = i % FLIPPER_SCREEN_W, i // FLIPPER_SCREEN_W
        for bit in range(8):
            if byte >> bit & 1:
                rows[page * 8 + bit][x] = True
    if orientation == 1:  # horizontal, flipped: turn it back the right way up
        rows = [row[::-1] for row in rows[::-1]]
    return rows


def frame_to_braille(rows: Sequence[Sequence[bool]]) -> str:
    """Two by four pixels per character, so the 128x64 screen fits in 64x16."""
    dots = ((0, 0, 0x01), (0, 1, 0x02), (0, 2, 0x04), (1, 0, 0x08),
            (1, 1, 0x10), (1, 2, 0x20), (0, 3, 0x40), (1, 3, 0x80))
    lines = []
    for y in range(0, len(rows), 4):
        line = ""
        for x in range(0, len(rows[0]), 2):
            code = 0
            for dx, dy, bit in dots:
                if rows[y + dy][x + dx]:
                    code |= bit
            line += chr(0x2800 + code)
        lines.append(line)
    return "\n".join(lines)


def frame_to_png(rows: Sequence[Sequence[bool]], scale: int = 4) -> bytes:
    """A plain black on white PNG using only the standard library."""
    import struct
    import zlib
    w, h = len(rows[0]) * scale, len(rows) * scale
    raw = bytearray()
    for row in rows:
        line = bytearray([0])
        bits = [0 if px else 1 for px in row for _ in range(scale)]
        for i in range(0, w, 8):
            chunk = bits[i:i + 8] + [1] * (8 - len(bits[i:i + 8]))
            line.append(int("".join(map(str, chunk)), 2))
        raw += bytes(line) * scale

    def chunk(kind: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(kind + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 1, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def flipper_screen(cli: FlipperCli, seconds: float, live: bool, png_path: str | os.PathLike[str] | None) -> None:
    """Show the Flipper's screen: one frame, live for `seconds`, or saved as a PNG."""
    first = True
    last = None
    with FlipperRpc(cli) as rpc:
        for data, orientation in rpc.screen_frames(seconds):
            last = decode_flipper_frame(data, orientation)
            if png_path:
                break
            if live:
                print(("" if first else "\x1b[H") + frame_to_braille(last), end="\n", flush=True)
                first = False
            else:
                break
    if last is None:
        raise FlipperError("No screen frames arrived. Is the Flipper awake and not in the bridge app?")
    if png_path:
        fd = os.open(png_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(frame_to_png(last))
        print(f"Saved the Flipper screen to {png_path}")
    elif not live:
        print(frame_to_braille(last))


# One process that keeps the display stream open and writes each changed frame to its standard output, so a
# viewer does not have to start a new process, open the port and start a new RPC session for every frame.
# Each record is FLIPPER_STREAM_MAGIC followed by FLIPPER_SCREEN_BYTES bytes: the picture row by row, 16 bytes
# a row, the leftmost pixel in the top bit, a set bit meaning the pixel is on, already the right way up.
# Watch only, like `screen`: it sends nothing but the start and stop of the stream.
FLIPPER_STREAM_MAGIC = b"FZS1"


def flipper_frame_bitmap(data: bytes | bytearray, orientation: int = 0) -> bytes:
    """A screen frame as row by row bits (see FLIPPER_STREAM_MAGIC). The same picture decode_flipper_frame gives."""
    if len(data) != FLIPPER_SCREEN_BYTES:
        raise FlipperError("Unexpected screen frame size.")
    out = bytearray(FLIPPER_SCREEN_BYTES)
    row_bytes = FLIPPER_SCREEN_W // 8
    flipped = orientation == 1
    for i, byte in enumerate(data):
        if not byte:
            continue
        x, top = i % FLIPPER_SCREEN_W, (i // FLIPPER_SCREEN_W) * 8
        for bit in range(8):
            if byte >> bit & 1:
                px, py = x, top + bit
                if flipped:
                    px, py = FLIPPER_SCREEN_W - 1 - px, FLIPPER_SCREEN_H - 1 - py
                out[py * row_bytes + px // 8] |= 0x80 >> (px % 8)
    return bytes(out)


def flipper_screen_stream(cli: FlipperCli, seconds: float, out: BinaryIO | None = None) -> int:
    """Write the Flipper's screen frames to `out` (standard output) for `seconds`. Returns how many were written.

    A frame the same as the one before is not written again. Ctrl+C or SIGTERM ends it early and cleanly: the
    stream and the RPC session are stopped as usual, so the Flipper's command line comes back."""
    import signal
    out = sys.stdout.buffer if out is None else out
    handled = (signal.SIGTERM, signal.SIGINT)

    def stop(*_: object) -> None:
        for sig in handled:                       # a second signal must not interrupt the tidy stop
            signal.signal(sig, signal.SIG_IGN)
        raise KeyboardInterrupt

    try:
        before = [signal.signal(sig, stop) for sig in handled]
    except ValueError:                            # not the main thread: the caller stops it another way
        before = []
    count = 0
    last = None
    try:
        with FlipperRpc(cli) as rpc:
            frames = rpc.screen_frames(seconds)
            try:
                for data, orientation in frames:
                    bitmap = flipper_frame_bitmap(data, orientation)
                    if bitmap != last:
                        out.write(FLIPPER_STREAM_MAGIC + bitmap)
                        out.flush()
                        last = bitmap
                        count += 1
            except FlipperError:
                if not count:                     # nothing at all arrived: say so
                    raise
            finally:
                frames.close()
    except (KeyboardInterrupt, BrokenPipeError):
        pass
    finally:
        for sig, handler in zip(handled, before):
            signal.signal(sig, handler)
    return count


# ---- Listening with the Flipper's own radio (receive only) -----------------------------------------------
# `subghz rx` is the Flipper's own receive command: it listens on one frequency and prints what it decodes
# until Ctrl+C. Only that command is ever built here, on a frequency inside the bands the Flipper's radio
# covers, and Ctrl+C always follows it. There is no way to send a transmit command from here.
FLIPPER_SUBGHZ_BANDS = ((300_000_000, 348_000_000), (387_000_000, 464_000_000), (779_000_000, 928_000_000))


def flipper_subghz_frequency(text: str) -> int:
    """A frequency in Hz inside the Flipper's sub-GHz bands, or FlipperError."""
    if not re.fullmatch(r"[0-9]{9}", text or ""):
        raise FlipperError("The frequency is a whole number of Hz, such as 433920000.")
    hz = int(text)
    if not any(low <= hz <= high for low, high in FLIPPER_SUBGHZ_BANDS):
        raise FlipperError("That frequency is outside the Flipper's bands (300-348, 387-464 and 779-928 MHz).")
    return hz


def flipper_listen(cli: FlipperCli, rest: Sequence[str], seconds: float) -> None:
    """`listen subghz HZ`: receive on one frequency for `seconds` and print what the Flipper decoded."""
    if len(rest) != 2 or rest[0] != "subghz":
        raise FlipperError("Usage: --flipper listen subghz FREQUENCY_HZ [--seconds N]")
    hz = flipper_subghz_frequency(rest[1])
    out, kept_going = cli.run_for(f"subghz rx {hz} 0", seconds)     # 0 is the Flipper's built-in radio
    if FLIPPER_BUSY_TEXT in out:
        raise FlipperError("Close the app on the Flipper (go to its home screen) before listening.")
    if not kept_going:
        first = next((line.strip() for line in out.splitlines() if line.strip()), "no reason given")
        raise FlipperError(f"The Flipper did not start listening: {first[:120]}")
    if out:
        print(out)
    print(f"Listened on {hz} Hz for {seconds:g} s. Receive only: nothing was sent.")


def flipper_sd_path(value: str) -> str:
    """Transfers only touch the SD card, never the Flipper's internal storage."""
    path = flipper_safe_arg(value)
    if path != "/ext" and not path.startswith("/ext/"):
        raise FlipperError("Remote paths must be on the SD card (start with /ext/).")
    return path


def _progress_printer(label: str) -> FlipperProgress:
    last = [-1]

    def show(done: int, total: int | None) -> None:
        pct = int(done * 100 / total) if total else None
        step = pct // 10 if pct is not None else done // (64 * 1024)
        if step != last[0]:
            last[0] = step
            print(f"  {label} {pct}%" if pct is not None else f"  {label} {done} bytes")
    return show


def flipper_transfer(cli: FlipperCli, sub: str, rest: Sequence[str], force: bool) -> None:
    import hashlib
    with FlipperRpc(cli) as rpc:
        if sub == "mkdir":
            rpc.mkdir(flipper_sd_path(rest[0]))
            print(f"Created {rest[0]}")
        elif sub == "put":
            local, remote = rest[0], flipper_sd_path(rest[1])
            if not os.path.isfile(local):
                raise FlipperError(f"{local} is not a file.")
            size = os.path.getsize(local)
            if size > MAX_TRANSFER_BYTES:
                raise FlipperError("File is bigger than the 64 MiB transfer limit.")
            if rpc.exists(remote) and not force:
                raise FlipperError(f"{remote} already exists. Use --force to overwrite.")
            with open(local, "rb") as f:
                data = f.read()
            print(f"Sending {local} ({size} bytes) to {remote}")
            rpc.write(remote, data, _progress_printer("sent"))
            if rpc.md5(remote) != hashlib.md5(data).hexdigest():
                raise FlipperError("Checksum mismatch after sending. The copy on the Flipper is not trusted.")
            print("Done. Checksum verified.")
        elif sub == "get":
            remote = flipper_sd_path(rest[0])
            if len(rest) > 1:
                local = rest[1]
            else:
                # No destination given: keep it in the private captures folder.
                folder = os.path.join(CAPTURES_DIR, "flipper")
                os.makedirs(folder, mode=0o700, exist_ok=True)
                local = os.path.join(folder, os.path.basename(remote))
            if os.path.exists(local):
                raise FlipperError(f"{local} already exists. Choose a new name.")
            data = rpc.read(remote, _progress_printer("received"))
            fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            print(f"Saved {len(data)} bytes to {local}")


# ---- Status, module detection and suggestions -------------------------------
# Read only. The Flipper cannot say what is on its GPIO header, so the Wi-Fi
# dev board is only confirmed when the USB-UART Bridge app is running and the
# board answers Marauder's "info". Otherwise it is reported as unchecked.
FLIPPER_KNOWN_MODULES = ("wifi-devboard", "nrf24", "gps", "cc1101", "other")
FLIPPER_APP_HINTS = (
    ("marauder", "ESP32 Marauder"),
    ("uart_terminal", "UART Terminal"),
    ("nrf24", "NRF24 tools"),
    ("gps", "GPS"),
)


def flipper_declared_modules(config: Mapping[str, object] | None = None) -> list[str]:
    """Modules the user says are fitted ('flipper_modules' in the config)."""
    config = load_config() if config is None else config
    raw = config.get("flipper_modules", [])
    if not isinstance(raw, list):
        return []
    return [m for m in raw if isinstance(m, str) and m in FLIPPER_KNOWN_MODULES]


class FlipperStatus(TypedDict):
    mode: str
    device: dict[str, str]
    battery: dict[str, str]
    sd_card: str
    apps: list[str]
    declared_modules: list[str]
    wifi_board: NotRequired[Literal["unchecked", "present", "not-detected"]]
    port: NotRequired[str]
    suggestions: NotRequired[list[str]]


def gather_flipper_status(cli: FlipperCli, declared: Iterable[str] = ()) -> FlipperStatus:
    """Facts from a Flipper whose CLI is open. Each part fails on its own."""
    status = {"mode": "cli", "device": {}, "battery": {}, "sd_card": "unknown",
              "apps": [], "declared_modules": list(declared)}
    try:
        status["device"] = parse_flipper_kv(cli.run("device_info"))
    except FlipperError:
        pass
    try:
        pwr = parse_flipper_kv(cli.run("info power"))
        if not any(k.startswith(("charge", "battery")) for k in pwr):
            pwr = parse_flipper_kv(cli.run("power info"))
        status["battery"] = {k: v for k, v in pwr.items()
                             if k.startswith(("charge", "battery", "gauge", "capacity"))}
    except FlipperError:
        pass
    try:
        parse_flipper_storage_list(cli.run("storage list /ext"))
        status["sd_card"] = "present"
    except FlipperError:
        status["sd_card"] = "missing"
    if status["sd_card"] == "present":
        try:
            cats = [n for k, n, _ in parse_flipper_storage_list(cli.run("storage list /ext/apps"))
                    if k == "dir"]
            for cat in cats[:20]:
                for kind, name, _ in parse_flipper_storage_list(
                        cli.run(f"storage list /ext/apps/{flipper_safe_arg(cat)}")):
                    if kind == "file" and name.lower().endswith(".fap"):
                        status["apps"].append(name[:-4])
        except FlipperError:
            pass
    return status


def probe_wifi_board(path: str, attempts: int = 2) -> Literal["present", "not-detected"]:
    """'present' or 'not-detected' for a Marauder board behind the bridge app.

    The board can miss one "info" if it is still busy from an earlier command, so
    it gets one more try before it is reported as not detected."""
    for attempt in range(attempts):
        try:
            with MarauderSerial(path) as ser:
                lines = ser.collect("info", idle=1.0, limit=4.0)
        except MarauderError:
            lines = []
        blob = " ".join(lines).lower()
        if "marauder" in blob or "esp32" in blob:
            return "present"
        if attempt + 1 < attempts:
            time.sleep(0.5)
    return "not-detected"


def flipper_suggestions(status: FlipperStatus) -> list[str]:
    """Plain sentences with the exact command to run. Pure, so it is easy to test."""
    tips = []
    mode = status.get("mode")
    if mode == "bridge":
        tips.append("The Flipper looks to be in USB-UART Bridge mode. Press Back on it to get the "
                    "CLI back for 'aiov2_ctl --flipper info' and file transfers.")
        if status.get("wifi_board") == "present":
            tips.append("The Wi-Fi dev board answers. Try: aiov2_ctl --marauder scan")
        return tips
    if status.get("sd_card") == "missing":
        tips.append("No SD card was found. Apps and captures need one.")
    apps = " ".join(a.lower() for a in status.get("apps", []))
    if status.get("sd_card") == "present":
        if "marauder" not in apps and "wifi-devboard" in status.get("declared_modules", []):
            tips.append("You say a Wi-Fi dev board is fitted but no Marauder app is on the SD card. "
                        "Install it from the Flipper's own app catalogue, then flash the board.")
        tips.append("Copy a file over with: aiov2_ctl --flipper put LOCAL /ext/NAME")
    if status.get("wifi_board") in (None, "unchecked"):
        tips.append("Wi-Fi dev board: not checked. Open GPIO > USB-UART Bridge on the Flipper, "
                    "then run: aiov2_ctl --flipper status")
    return tips


def flipper_status(port: str | None = None, as_json: bool = False) -> FlipperStatus:
    declared = flipper_declared_modules()
    path = _flipper_port(port)
    try:
        with FlipperCli(path) as cli:
            status = gather_flipper_status(cli, declared)
        status["wifi_board"] = "unchecked"
    except FlipperError as exc:
        if "No CLI prompt" not in str(exc):
            raise
        status = {"mode": "bridge", "device": {}, "battery": {}, "sd_card": "unknown",
                  "apps": [], "declared_modules": list(declared),
                  "wifi_board": probe_wifi_board(path)}
    status["port"] = path
    status["suggestions"] = flipper_suggestions(status)
    if as_json:
        print(json.dumps(status, indent=2))
        return status
    print("Flipper status")
    print("--------------")
    dev = status["device"]
    if dev:
        print(f"Firmware : {dev.get('firmware_version', 'n/a')} ({dev.get('firmware_origin_fork', 'n/a')})")
    print(f"Mode     : {'USB-UART Bridge' if status['mode'] == 'bridge' else 'CLI'}")
    if status["battery"].get("charge.level"):
        print(f"Battery  : {status['battery']['charge.level']}% ({status['battery'].get('charge.state', 'n/a')})")
    print(f"SD card  : {status['sd_card']}")
    print(f"Apps     : {', '.join(status['apps']) if status['apps'] else 'none seen'}")
    print(f"Wi-Fi board: {status['wifi_board']}")
    if status["declared_modules"]:
        print(f"Declared modules: {', '.join(status['declared_modules'])}")
    for tip in status["suggestions"]:
        print(f"Tip: {tip}")
    return status


# ---- Installing apps and the header pins (phase: Flipper as an extension) ---------------------------
# Apps are .fap files, which are ELF programs that run on the Flipper. They are only ever written to
# /ext/apps/<Category>/ on the SD card, only when the file really is an ELF, and never over an existing
# file without --force. The header pins are limited to the ones on the Flipper's GPIO connector, and
# driving one needs --yes because it puts a voltage on whatever is attached (the Wi-Fi board included).
FLIPPER_APP_CATEGORIES = ("Bluetooth", "GPIO", "Games", "Infrared", "Media", "NFC", "RFID", "Sub-GHz",
                          "Tools", "USB", "iButton", "Misc")
FLIPPER_MAX_APP_BYTES = 8 * 1024 * 1024
FLIPPER_GPIO_PINS = ("PA7", "PA6", "PA4", "PB3", "PB2", "PC3", "PC1", "PC0")
FLIPPER_GPIO_HEADER = {"PA7": 2, "PA6": 3, "PA4": 4, "PB3": 5, "PB2": 6, "PC3": 7, "PC1": 15, "PC0": 16}
FLIPPER_BUSY_TEXT = "cannot be run while an application is open"


def flipper_check_app(local: str, category: str) -> tuple[str, bytes]:
    """(remote path, bytes) for a .fap about to be installed, or FlipperError."""
    if category not in FLIPPER_APP_CATEGORIES:
        raise FlipperError(f"Category must be one of: {', '.join(FLIPPER_APP_CATEGORIES)}.")
    if not local.lower().endswith(".fap") or not os.path.isfile(local):
        raise FlipperError(f"{local} is not a .fap file.")
    if os.path.getsize(local) > FLIPPER_MAX_APP_BYTES:
        raise FlipperError("That app is bigger than the 8 MiB limit.")
    with open(local, "rb") as f:
        data = f.read()
    if data[:4] != b"\x7fELF":
        raise FlipperError("That file is not a Flipper app (it is not an ELF program).")
    name = flipper_safe_arg(os.path.basename(local))
    return f"/ext/apps/{category}/{name}", data


def flipper_install(cli: FlipperCli, local: str, category: str = "Tools", force: bool = False,
                    checked: tuple[str, bytes] | None = None) -> str:
    """`checked` is what flipper_check_app gave, so the bytes looked at are the ones sent."""
    import hashlib
    remote, data = checked or flipper_check_app(local, category)
    folder = remote.rsplit("/", 1)[0]
    with FlipperRpc(cli) as rpc:
        if not rpc.exists(folder):
            rpc.mkdir(folder)
        if rpc.exists(remote) and not force:
            raise FlipperError(f"{remote} is already there. Use --force to replace it.")
        print(f"Installing {os.path.basename(local)} ({len(data)} bytes) to {remote}")
        rpc.write(remote, data, _progress_printer("sent"))
        if rpc.md5(remote) != hashlib.md5(data).hexdigest():
            raise FlipperError("Checksum mismatch after sending. The copy on the Flipper is not trusted.")
    print("Done. Open it on the Flipper under Apps > " + category + ".")
    return remote


def parse_flipper_gpio(text: str | None) -> int | None:
    """0 or 1 from the Flipper's answer to 'gpio read', or None when it is not recognisable."""
    for line in reversed([l.strip() for l in (text or "").splitlines() if l.strip()]):
        m = re.search(r"(?:=|<=|:)\s*([01])\s*$", line) or re.search(r"(?<![\w.])([01])$", line)
        if m:
            return int(m.group(1))
    return None


def flipper_gpio(cli: FlipperCli, rest: Sequence[str], yes: bool = False) -> None:
    if rest and rest[0] == "list":
        for pin in FLIPPER_GPIO_PINS:
            print(f"{pin}  header pin {FLIPPER_GPIO_HEADER[pin]}")
        return
    if len(rest) < 2 or rest[1] not in FLIPPER_GPIO_PINS or rest[0] not in ("read", "set"):
        raise FlipperError("Usage: --flipper gpio list | read PIN | set PIN 0|1 --yes. "
                           f"Pins: {', '.join(FLIPPER_GPIO_PINS)}.")
    pin = rest[1]
    if rest[0] == "read":
        out = cli.run(f"gpio mode {pin} 0")          # make it an input first, so reading is harmless
        if FLIPPER_BUSY_TEXT in out:
            raise FlipperError("Close the app on the Flipper (go to its home screen) before using the pins.")
        out = cli.run(f"gpio read {pin}")
        value = parse_flipper_gpio(out)
        print(f"{pin} reads {value}" if value is not None else out or f"No answer for {pin}.")
        return
    if len(rest) != 3 or rest[2] not in ("0", "1"):
        raise FlipperError("Usage: --flipper gpio set PIN 0|1 --yes")
    if not yes:
        raise FlipperError(f"Driving {pin} puts a voltage on whatever is plugged into that pin. "
                           "Add --yes if you are sure.")
    out = cli.run(f"gpio mode {pin} 1")
    if FLIPPER_BUSY_TEXT in out:
        raise FlipperError("Close the app on the Flipper (go to its home screen) before using the pins.")
    cli.run(f"gpio set {pin} {rest[2]}")
    print(f"{pin} is now an output set to {rest[2]}. Use 'gpio read {pin}' to turn it back into an input.")


# ---- The Flipper's clock ----------------------------------------------------------------------------------
# The Flipper's real-time clock keeps local wall-clock time with no time zone, so it is read and set in this
# computer's local time. Reading is `date`; setting is one `date YYYY-MM-DD HH:MM:SS W` command (W is the
# ISO weekday, Monday 1), which only runs with --yes and is followed by a fresh read to check it took.
def flipper_date_command(when: datetime) -> str:
    """The single command that sets the Flipper's clock to `when` (a naive local datetime)."""
    return f"date {when:%Y-%m-%d %H:%M:%S} {when.isoweekday()}"


def flipper_date_refused(text: str | None) -> bool:
    """True when the Flipper's answer to a date-setting command says it did not take it."""
    return bool(re.search(r"invalid|usage|error|wrong", text or "", re.IGNORECASE))


def flipper_clock(cli: FlipperCli, rest: list[str], yes: bool = False) -> None:
    import datetime as _dt
    if rest and rest != ["set"]:
        raise FlipperError("Usage: --flipper clock [set --yes]")
    if rest:
        if not yes:
            raise FlipperError("Setting the Flipper's clock needs --yes.")
        command = flipper_date_command(_dt.datetime.now())
        out = cli.run(command)
        if flipper_date_refused(out):
            raise FlipperError("The Flipper did not take the new time: " + out.strip().splitlines()[0])
        print(f"Sent: {command}")
    reading = cli.run("date").strip()
    now = _dt.datetime.now()
    print(f"Flipper clock: {reading.splitlines()[0] if reading else '(no answer)'}")
    print(f"This computer: {now:%Y-%m-%d %H:%M:%S}")


def flipper_command(args: Iterable[str]) -> int:
    usage = (
        "Usage: aiov2_ctl --flipper <command> [--port /dev/ttyACMx]\n"
        "  status [--json]       mode, battery, SD card, apps, Wi-Fi board and next steps\n"
        "  screen [--live] [--seconds N] [--png FILE]   show the Flipper's screen (watch only)\n"
        "  screen --stream [--seconds N]   write changed frames to standard output for a viewer (watch only)\n"
        "  listen subghz HZ [--seconds N]  receive on one sub-GHz frequency and print what was decoded\n"
        "  alert --yes           play the device audiovisual notification\n"
        "  info                  name, firmware and battery\n"
        "  ls [PATH]             list files (default /ext, the SD card)\n"
        "  apps                  list apps the Flipper can launch\n"
        "  open APP              launch an app on the Flipper\n"
        "  put LOCAL REMOTE [--force]   send a file to the SD card (checksum verified)\n"
        "  get REMOTE [LOCAL]    copy a file from the SD card (default: ~/aiov2-captures/flipper/)\n"
        "  mkdir REMOTE          make a folder on the SD card\n"
        "  install APP.fap [--category Tools] [--force]   put an app in /ext/apps/<Category>\n"
        "  gpio list | read PIN | set PIN 0|1 --yes       the Flipper's header pins (home screen only)\n"
        "  clock [set --yes]     read the Flipper's clock; 'set' copies this computer's local time to it\n"
        "Transfers only touch /ext (the SD card), never overwrite without --force "
        "and never overwrite local files."
    )
    args = list(args)
    port = None
    if "--port" in args:
        i = args.index("--port")
        if i + 1 >= len(args):
            print(usage)
            return 1
        port = args[i + 1]
        del args[i:i + 2]
    force = "--force" in args
    if force:
        args.remove("--force")
    yes = "--yes" in args
    if yes:
        args.remove("--yes")
    category = "Tools"
    if "--category" in args:
        i = args.index("--category")
        if i + 1 >= len(args):
            print(usage)
            return 1
        category = args[i + 1]
        del args[i:i + 2]

    as_json = "--json" in args
    if as_json:
        args.remove("--json")
    live = "--live" in args
    if live:
        args.remove("--live")
    stream = "--stream" in args
    if stream:
        args.remove("--stream")
    png_path = None
    if "--png" in args:
        i = args.index("--png")
        if i + 1 >= len(args):
            print(usage)
            return 1
        png_path = args[i + 1]
        del args[i:i + 2]
    seconds = 10.0
    if "--seconds" in args:
        i = args.index("--seconds")
        try:
            seconds = float(args[i + 1])
            if not 1 <= seconds <= 600:
                raise ValueError
        except (IndexError, ValueError):
            print("--seconds needs a number between 1 and 600.")
            return 1
        del args[i:i + 2]
    arity = {"screen": (0, 0), "status": (0, 0), "info": (0, 0), "apps": (0, 0), "ls": (0, 1), "open": (1, 1),
             "put": (2, 2), "get": (1, 2), "mkdir": (1, 1), "install": (1, 1), "gpio": (1, 3),
             "clock": (0, 1), "alert": (0, 0), "listen": (2, 2)}
    if not args or args[0] not in arity or (stream and (args[0] != "screen" or live or png_path)):
        print(usage)
        return 1
    sub, rest = args[0], args[1:]
    low, high = arity[sub]
    if not low <= len(rest) <= high:
        print(usage)
        return 1

    if sub == "alert" and not yes:
        print("Playing an alert needs --yes.")
        return 1
    if sub == "status":
        try:
            flipper_status(port, as_json)
        except FlipperError as exc:
            print(f"Error: {exc}")
            return 1
        return 0
    try:
        device = _flipper_port(port)
        with (FlipperCli(device, lock_wait=0) if sub == "alert" else FlipperCli(device)) as cli:
            if sub in ("put", "get", "mkdir"):
                flipper_transfer(cli, sub, rest, force)
                return 0
            if sub == "install":
                flipper_install(cli, rest[0], category, force)
                return 0
            if sub == "gpio":
                flipper_gpio(cli, rest, yes)
                return 0
            if sub == "clock":
                flipper_clock(cli, rest, yes)
                return 0
            if sub == "alert":
                with FlipperRpc(cli) as rpc:
                    rpc.alert()
                print("Flipper accepted the alert.")
                return 0
            if sub == "screen" and stream:
                flipper_screen_stream(cli, seconds)
                return 0
            if sub == "screen":
                flipper_screen(cli, seconds if live else 5.0, live, png_path)
                return 0
            if sub == "listen":
                flipper_listen(cli, rest, seconds)
                return 0
            if sub == "info":
                dev = parse_flipper_kv(cli.run("device_info"))
                # Newer firmware (checked on Unleashed unlshd-095) uses "info power".
                # Older firmware used "power info", which newer builds answer with a usage message.
                pwr = parse_flipper_kv(cli.run("info power"))
                if not any(k.startswith(("charge", "battery")) for k in pwr):
                    pwr = parse_flipper_kv(cli.run("power info"))
                print("Flipper Zero")
                print("------------")
                for key in ("hardware_name", "hardware_ver", "firmware_version",
                            "firmware_origin_fork", "firmware_commit"):
                    if key in dev:
                        print(f"{key:<22}: {dev[key]}")
                shown = [k for k in pwr if k.startswith(("charge", "battery", "gauge", "capacity"))]
                if shown:
                    print("Battery")
                    for key in shown:
                        print(f"  {key:<20}: {pwr[key]}")
            elif sub == "ls":
                path = flipper_safe_arg(rest[0] if rest else "/ext")
                entries = parse_flipper_storage_list(cli.run(f"storage list {path}"))
                if not entries:
                    print("(empty)")
                for kind, name, size in entries:
                    print(f"{'d' if kind == 'dir' else '-'}  {name}" + (f"  {size}" if size else ""))
            elif sub == "apps":
                print(cli.run("loader list") or "(none)")
            elif sub == "open":
                app = flipper_safe_arg(rest[0])
                out = cli.run(f"loader open {app}")
                print(out or f"Asked the Flipper to open {app}.")
    except (FlipperError, OSError) as exc:
        print(f"Error: {exc}")
        return 1
    return 0


# ==============================
# ESP32 Marauder (phase 3: passive scanning and logging only)
# ==============================
# Talks to Marauder's serial command line (documented as 115200 baud) on an
# ESP32 board, either plugged in directly or through the Flipper's USB-UART
# Bridge app. Only a short allow list of passive commands is built in. There
# is deliberately no way to send attack, spoofing or portal commands from
# here: anything that transmits frames is a separate, explicit decision.
#
# The Marauder wiki does not document the line ending or the output format.
# Checked on a Flipper WiFi dev board running v1.21.0: "\n" works, and the
# output is streamed as raw lines, so the exact format does not matter here.
MARAUDER_BAUD = termios.B115200
MARAUDER_EOL = b"\n"
CAPTURES_DIR = os.path.expanduser("~/aiov2-captures")
MARAUDER_LOG_DIR = CAPTURES_DIR
# Every scan the tool will start, all of them listen only. mode -> (firmware command, what it listens for).
MARAUDER_MODE_INFO = {
    "all": ("scanall", "Everything: access points and the stations talking to them"),
    "ap": ("scanap", "Access points only"),
    "stations": ("scansta", "Stations (phones, laptops) and which access point they are with"),
    "beacon": ("sniffbeacon", "Beacon frames: networks announcing themselves"),
    "probe": ("sniffprobe", "Probe requests: devices asking for networks by name"),
    "deauthwatch": ("sniffdeauth", "Deauthentication frames in the air (detects someone else attacking, sends nothing)"),
    "pwn": ("sniffpwn", "Pwnagotchi devices nearby"),
    "esp": ("sniffesp", "Other ESP32 and ESP8266 devices nearby"),
    "bt": ("sniffbt", "Bluetooth devices nearby"),
    "skimmer": ("sniffskim", "Bluetooth card skimmers (by their usual names)"),
    "packets": ("packetcount", "Packet counts by type, a busy-ness meter"),
    "pineapple": ("sniffpinescan", "Wi-Fi Pineapple devices nearby (detects them, sends nothing)"),
    "multissid": ("sniffmultissid", "One device announcing many network names (detects beacon spam)"),
    "remoteid": ("remoteid scan", "Drone Remote ID broadcasts"),
    "raw": ("sniffraw", "Every raw frame, unfiltered"),
}
MARAUDER_SCAN_MODES = {mode: cmd for mode, (cmd, _d) in MARAUDER_MODE_INFO.items()}
MARAUDER_LISTS = {"aps": "list -a", "stations": "list -c", "ssids": "list -s"}
# Firmware commands that transmit, spoof, capture handshakes or attack. They are never sent, and asking for one says so.
MARAUDER_REFUSED = frozenset({
    "attack", "deauth", "beaconspam", "beacon-spam", "rickroll", "probeflood", "karma", "evilportal", "evil-portal",
    "sniffpmkid", "sniffeapol", "handshake", "pmkid", "blespam", "sourapple", "swiftpair", "spoof", "join", "ping",
    "portscan", "arpscan", "sendpacket", "ssid", "update", "reboot", "sniffsae", "sae", "wardrive-attack",
})


class MarauderError(Exception):
    pass


class MarauderSerial:
    """Raw line oriented serial client. One command at a time."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.fd = None
        self.lock_fd = None
        self._partial = b""

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def open(self) -> None:
        try:
            self.lock_fd = acquire_device_lock(self.path)
        except (DeviceBusy, OSError) as exc:
            raise MarauderError(str(exc))
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise MarauderError(
                f"No permission to open {self.path}. Run 'sudo aiov2_ctl --install' "
                "to add the udev rule, then replug the device."
            )
        except OSError as exc:
            release_device_lock(self.lock_fd)
            self.lock_fd = None
            raise MarauderError(f"Could not open {self.path}: {exc}")
        try:
            # TCSANOW: the default (TCSAFLUSH) waits for queued output to drain and can block
            # forever when the board is not reading, which hung --wifi radios.
            tty.setraw(self.fd, termios.TCSANOW)
            attrs = termios.tcgetattr(self.fd)
            attrs[4] = attrs[5] = MARAUDER_BAUD  # ispeed, ospeed
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            fcntl.ioctl(self.fd, termios.TIOCEXCL)
        except (OSError, termios.error) as exc:
            self.close()
            raise MarauderError(f"Could not set up {self.path}: {exc}")

    def close(self) -> None:
        if self.fd is not None:
            try:
                fcntl.ioctl(self.fd, termios.TIOCNXCL)
            except (OSError, termios.error):
                pass
            try:
                os.close(self.fd)
            finally:
                self.fd = None
        release_device_lock(getattr(self, "lock_fd", None))
        self.lock_fd = None

    def send(self, command: str) -> None:
        if "\r" in command or "\n" in command:
            raise MarauderError("Command may not contain line breaks.")
        os.write(self.fd, command.encode() + MARAUDER_EOL)

    def read_lines(self, wait: float) -> list[str]:
        """Lines that arrive within `wait` seconds (may be empty)."""
        lines = []
        ready, _, _ = select.select([self.fd], [], [], wait)
        while ready:
            try:
                chunk = os.read(self.fd, 4096)
            except BlockingIOError:
                break
            except OSError as exc:
                raise MarauderError(f"Lost the device: {exc}")
            if not chunk:
                raise MarauderError("The device closed the connection.")
            self._partial += chunk
            ready, _, _ = select.select([self.fd], [], [], 0)
        *complete, self._partial = self._partial.split(b"\n")
        for raw in complete:
            text = _ANSI_RE.sub("", raw.decode("utf-8", "replace")).strip("\r ")
            if text:
                lines.append(text)
        return lines

    def collect(self, command: str, idle: float = 1.0, limit: float = 8.0) -> list[str]:
        """Send a command and gather output until it goes quiet."""
        self.send(command)
        out = []
        end = time.monotonic() + limit
        while time.monotonic() < end:
            got = self.read_lines(idle)
            if not got:
                break
            out += got
        return out


class MarauderLog:
    """Capture log. Output can contain SSIDs and MAC addresses, so keep it private."""

    def __init__(self, directory: str | os.PathLike[str] | None = None) -> None:
        directory = directory or MARAUDER_LOG_DIR
        os.makedirs(directory, mode=0o700, exist_ok=True)
        self.path = str(Path(directory) / time.strftime("marauder-%Y%m%d-%H%M%S.log"))
        self.fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    def write(self, line: str) -> None:
        os.write(self.fd, (line + "\n").encode())

    def close(self) -> None:
        os.close(self.fd)


def _marauder_port(explicit: str | None = None) -> tuple[str, str | None]:
    if explicit:
        return explicit, None
    devices = [d for d in detect_companions() if d["tty"]]
    for kind in ("esp32", "possible-esp32"):
        for dev in devices:
            if dev["kind"] == kind:
                return dev["tty"], None
    for dev in devices:
        if dev["kind"] == "flipper":
            return dev["tty"], (
                "Using the Flipper's port. This only works with the Flipper's "
                "USB-UART Bridge app running (channel 0, 115200 baud)."
            )
    raise MarauderError(
        "No Marauder board found. Plug it in, or pass --port /dev/ttyXXX. "
        "'aiov2_ctl --companions' shows what is detected." + usb_rail_hint()
    )


def marauder_scan(ser: MarauderSerial, mode: str, seconds: float, log: "MarauderLog | _NullLog",
                  say: Callable[[str], object] = print) -> None:
    """Run a passive scan, stream and log what comes back, always stop it."""
    command = MARAUDER_SCAN_MODES[mode]
    ser.send(command)
    log.write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} started: {command} for {seconds}s")
    end = time.monotonic() + seconds
    unsupported = False
    try:
        while time.monotonic() < end and not unsupported:
            for line in ser.read_lines(min(0.5, max(0.0, end - time.monotonic()))):
                say(line)
                log.write(line)
                if "not supported" in line.lower():
                    unsupported = True
    except KeyboardInterrupt:
        say("\nStopping…")
    finally:
        # Never leave the board scanning, even on Ctrl+C or an error.
        try:
            ser.send("stopscan")
        except (OSError, MarauderError):
            pass
        time.sleep(0.3)
    log.write(f"# {time.strftime('%Y-%m-%d %H:%M:%S')} stopped")
    if unsupported:
        raise MarauderError(f"This board cannot do '{mode}' (it said: not supported). The Flipper Wi-Fi board has no Bluetooth.")


def marauder_command(args: Iterable[str]) -> int:
    args = list(args)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    usage = (
        "Usage: aiov2_ctl --marauder <command> [--port /dev/ttyXXX]\n"
        "  info                       board and firmware info\n"
        "  help                       list the firmware's own commands\n"
        "  scan [MODE] [--seconds N]  (default all and 30 seconds; under about 15 may hear nothing)\n"
        "                             passive scan, streamed and saved to ~/aiov2-captures\n"
        "  modes [--json]             every scan mode and what it listens for\n"
        "  list [aps|stations|ssids]  show what the board has found\n"
        "  channel [N]                show or set the Wi-Fi channel (1-14)\n"
        "  stop                       stop any running scan\n"
        "Passive commands only. Attack, spoofing and portal commands are not available."
    )
    args = list(args)
    port = None
    if "--port" in args:
        i = args.index("--port")
        if i + 1 >= len(args):
            print(usage)
            return 1
        port = args[i + 1]
        del args[i:i + 2]

    seconds = 30.0
    if "--seconds" in args:
        i = args.index("--seconds")
        try:
            seconds = float(args[i + 1])
            if not 1 <= seconds <= 3600:
                raise ValueError
        except (IndexError, ValueError):
            print("--seconds needs a number between 1 and 3600.")
            return 1
        del args[i:i + 2]

    if not args:
        print(usage)
        return 1
    sub, rest = args[0], args[1:]
    if sub in MARAUDER_REFUSED or (sub == "scan" and rest and rest[0] in MARAUDER_REFUSED):
        name = rest[0] if sub == "scan" and rest else sub
        print(f"'{name}' is not available: it transmits, spoofs or captures handshakes. "
              "This tool only listens. 'aiov2_ctl --marauder modes' shows what it can do.")
        return 1
    if sub == "modes" and not rest:
        if as_json:
            print(json.dumps([{"mode": m, "command": c, "listens_for": d} for m, (c, d) in MARAUDER_MODE_INFO.items()], indent=2))
        else:
            for m, (c, d) in MARAUDER_MODE_INFO.items():
                print(f"  {m:<9} {d}")
        return 0

    # Work out the exact device commands up front and refuse anything else
    # before a port is even opened.
    simple = {"info": "info", "help": "help", "stop": "stopscan"}
    if sub in simple and not rest:
        plan = ("simple", simple[sub])
    elif sub == "scan" and len(rest) <= 1 and (not rest or rest[0] in MARAUDER_SCAN_MODES):
        plan = ("scan", rest[0] if rest else "all")
    elif sub == "list" and len(rest) <= 1 and (not rest or rest[0] in MARAUDER_LISTS):
        plan = ("simple", MARAUDER_LISTS[rest[0] if rest else "aps"])
    elif sub == "channel" and len(rest) <= 1:
        if rest:
            if not rest[0].isdigit() or not 1 <= int(rest[0]) <= 14:
                print("Channel must be a number from 1 to 14.")
                return 1
            plan = ("simple", f"channel -s {int(rest[0])}")
        else:
            plan = ("simple", "channel")
    else:
        print(usage)
        return 1

    try:
        path, note = _marauder_port(port)
        if note:
            print(note)
        with MarauderSerial(path) as ser:
            if plan[0] == "scan":
                log = MarauderLog()
                try:
                    print(f"Scanning ({plan[1]}) for {seconds:g}s on {path}. Ctrl+C stops early.")
                    marauder_scan(ser, plan[1], seconds, log)
                    # Show what the board collected, and keep it in the log.
                    for cmd in MARAUDER_LISTS.values():
                        log.write(f"# {cmd}")
                        for line in ser.collect(cmd):
                            print(line)
                            log.write(line)
                finally:
                    log.close()
                print(f"\nSaved to {log.path} (private, mode 600).")
            else:
                for line in ser.collect(plan[1]):
                    print(line)
    except MarauderError as exc:
        print(f"Error: {exc}")
        return 1
    return 0


# ---- Wi-Fi radios and passive scanning ---------------------------------------
# Read only and passive. Radios are found from sysfs (and 'iw dev' when it is
# installed). Scanning uses NetworkManager (nmcli), which a normal user may do
# without root, so no sudoers rule is needed. Nothing here transmits anything
# other than the ordinary probe requests of a managed mode scan. The Flipper
# Wi-Fi dev board is a third source, but only when a Flipper is plugged in AND
# the board answers; with no Flipper on the bus its port is never opened.
SYS_NET = "/sys/class/net"
FLIPPER_RADIO = "flipper-marauder"
MT7921_USB_ID = ("0e8d", "7961")
WIFI_SCAN_SECONDS = 8.0
_IFACE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,15}$")
_MARAUDER_AP_RE = re.compile(r"^\[\d+\]\s*\[CH:\s*(\d+)\]\s*(.*?)\s*(-\d+)?\s*$")


class WifiRadioInfo(TypedDict):
    name: str
    kind: str
    driver: str
    up: bool


class WifiNetwork(TypedDict):
    ssid: str
    bssid: str
    channel: int
    freq_mhz: int
    signal_dbm: int
    security: str
    radio: str


class WifiScan(TypedDict):
    radios: list[WifiRadioInfo]
    networks: list[WifiNetwork]
    scanned_at: str


def _wifi_driver_info(iface: str, base: str | os.PathLike[str] = SYS_NET) -> tuple[str, str, tuple[str, str] | None]:
    """(driver, bus, usb_id) for a network interface, from sysfs only."""
    from .install import read_sysfs
    dev = Path(base) / iface / "device"
    driver, bus = "", ""
    try:
        driver = (dev / "driver").readlink().name
    except OSError:
        pass
    try:
        bus = (dev / "subsystem").readlink().name
    except OSError:
        pass
    uevent = read_sysfs(dev / "uevent") or ""
    fields = dict(line.split("=", 1) for line in uevent.splitlines() if "=" in line)
    driver = driver or fields.get("DRIVER", "")
    usb_id = None
    if "PRODUCT" in fields:  # USB: vendor/product/bcd, hex without leading zeros
        parts = fields["PRODUCT"].split("/")
        if len(parts) >= 2:
            try:
                usb_id = (f"{int(parts[0], 16):04x}", f"{int(parts[1], 16):04x}")
            except ValueError:
                pass
        bus = bus or "usb"
    elif "SDIO_ID" in fields:
        bus = bus or "sdio"
    return driver, bus, usb_id


def classify_wifi_radio(bus: str, usb_id: tuple[str, str] | None) -> Literal["onboard", "internal-usb", "external-usb"]:
    """'onboard', 'internal-usb' or 'external-usb' from the bus and USB id."""
    if bus == "usb":
        return "internal-usb" if usb_id == MT7921_USB_ID else "external-usb"
    return "onboard"


def parse_iw_dev(text: str | None) -> list[str]:
    """Interface names from 'iw dev' output."""
    return [m.group(1) for m in re.finditer(r"^\s*Interface\s+(\S+)", text or "", re.M)]


def _iw_dev_names() -> list[str]:
    iw = shutil.which("iw") or next(
        (p for p in ("/usr/sbin/iw", "/sbin/iw") if os.access(p, os.X_OK)), None)
    if not iw:
        return []
    try:
        out = subprocess.run([iw, "dev"], capture_output=True, text=True, check=False, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_iw_dev(out.stdout) if out.returncode == 0 else []


def detect_wifi_radios(base: str | os.PathLike[str] = SYS_NET,
                       iw_names: Iterable[str] | None = None) -> list[WifiRadioInfo]:
    """Wi-Fi radios as [{name, kind, driver, up}], without touching the Flipper."""
    from .install import read_sysfs
    try:
        names = [path.name for path in sorted(Path(base).iterdir())
                 if _device_directory(path / "wireless")] if os.fspath(base) else []
    except OSError:
        names = []
    for n in (_iw_dev_names() if iw_names is None else iw_names):
        if n not in names and _device_directory(Path(base) / n):
            names.append(n)
    radios = []
    for name in sorted(names):
        driver, bus, usb_id = _wifi_driver_info(name, base)
        flags = read_sysfs(Path(base) / name / "flags") or "0"
        try:
            up = bool(int(flags, 16) & 1)  # IFF_UP
        except ValueError:
            up = False
        radios.append({"name": name, "kind": classify_wifi_radio(bus, usb_id),
                       "driver": driver, "up": up})
    return radios


def _nmcli_split(line: str) -> list[str]:
    """Split one nmcli terse line on unescaped colons."""
    fields, cur, i = [], [], 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            cur.append(line[i + 1])
            i += 2
            continue
        if ch == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    fields.append("".join(cur))
    return fields


def wifi_security_label(raw: str | None) -> str:
    raw = (raw or "").strip()
    if raw in ("", "--"):
        return "Open"
    return "/".join(raw.split())


def parse_nmcli_wifi_list(text: str | None, radio: str) -> list[WifiNetwork]:
    """Parse 'nmcli -t -f BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY dev wifi list'.

    NetworkManager reports signal as 0-100, not dBm. It derives that figure
    as 2 * (dBm + 100), so the inverse is used to get an approximate dBm.
    """
    networks = []
    for line in (text or "").splitlines():
        f = _nmcli_split(line)
        if len(f) != 6 or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", f[0]):
            continue
        try:
            channel = int(f[2])
            freq = int(f[3].split()[0])
            pct = max(0, min(100, int(f[4])))
        except (ValueError, IndexError):
            continue
        networks.append({
            "ssid": f[1], "bssid": f[0].lower(), "channel": channel,
            "freq_mhz": freq, "signal_dbm": round(pct / 2 - 100),
            "security": wifi_security_label(f[5]), "radio": radio,
        })
    return networks


def parse_marauder_aps(lines: Iterable[str], radio: str = FLIPPER_RADIO) -> list[WifiNetwork]:
    """Parse Marauder 'list -a' lines such as '[0][CH:6] HomeNet -50'.

    The list carries no BSSID, so that field is empty, and no frequency is
    known for 2.4 GHz channels outside 1-14, so it is derived only for those.
    """
    networks = []
    for line in lines:
        m = _MARAUDER_AP_RE.match(line)
        if not m:
            continue
        channel = int(m.group(1))
        freq = 2407 + 5 * channel if 1 <= channel <= 13 else (2484 if channel == 14 else 0)
        networks.append({
            "ssid": m.group(2), "bssid": "", "channel": channel, "freq_mhz": freq,
            "signal_dbm": int(m.group(3)) if m.group(3) else 0,
            "security": "unknown", "radio": radio,
        })
    return networks


def dedupe_wifi_networks(networks: Iterable[WifiNetwork]) -> list[WifiNetwork]:
    """One entry per (network, radio) pair, keeping the strongest reading."""
    best = {}
    for n in networks:
        key = (n["radio"], n["bssid"] or f"{n['ssid']}|{n['channel']}")
        if key not in best or n["signal_dbm"] > best[key]["signal_dbm"]:
            best[key] = n
    return sorted(best.values(), key=lambda n: n["signal_dbm"], reverse=True)


def scan_wifi_nmcli(iface: str) -> tuple[list[WifiNetwork], str | None]:
    """Managed mode scan via NetworkManager. Returns (networks, error or None)."""
    nmcli = shutil.which("nmcli")
    if not nmcli:
        return [], "nmcli is not installed"
    cmd = [nmcli, "-t", "-f", "BSSID,SSID,CHAN,FREQ,SIGNAL,SECURITY",
           "dev", "wifi", "list", "ifname", iface, "--rescan"]
    err = None
    for rescan in ("yes", "no"):  # NM refuses back to back rescans; fall back to its cache
        try:
            out = subprocess.run(cmd + [rescan], capture_output=True, text=True, check=False, timeout=40)
        except (OSError, subprocess.SubprocessError) as exc:
            return [], str(exc)
        if out.returncode == 0:
            return parse_nmcli_wifi_list(out.stdout, iface), None
        err = (out.stderr or out.stdout).strip() or f"nmcli exited {out.returncode}"
    return [], err


class _NullLog:
    def write(self, line: str) -> None:
        pass


def scan_wifi_flipper(seconds: float = WIFI_SCAN_SECONDS) -> list[WifiNetwork] | None:
    """Access points from a Flipper's Wi-Fi dev board, or None to skip silently.

    Never opens a port unless a Flipper is on the USB bus and the board answers.
    """
    flippers = [d for d in detect_companions() if d["kind"] == "flipper" and d["tty"]]
    if not flippers:
        return None
    path = flippers[0]["tty"]
    if probe_wifi_board(path) != "present":
        return None
    try:
        with MarauderSerial(path) as ser:
            marauder_scan(ser, "all", seconds, _NullLog(), say=lambda _l: None)
            lines = ser.collect(MARAUDER_LISTS["aps"])
    except (MarauderError, OSError):
        return None
    return parse_marauder_aps(lines)


def flipper_board_radio() -> WifiRadioInfo | None:
    """The Flipper's Wi-Fi dev board as a radio entry, or None.

    Like the scan, this never opens a port unless a Flipper is plugged in and
    the board answers, so people without one see no change at all.
    """
    flippers = [d for d in detect_companions() if d["kind"] == "flipper" and d["tty"]]
    if not flippers or probe_wifi_board(flippers[0]["tty"]) != "present":
        return None
    return {"name": FLIPPER_RADIO, "kind": FLIPPER_RADIO, "driver": "marauder", "up": True}


def collect_wifi_scan(iface: str | None = None, say: Callable[[str], object] | None = None) -> WifiScan:
    """Scan every available radio. Returns the documented JSON structure."""
    radios = detect_wifi_radios()
    networks = []
    for r in radios:
        if iface and r["name"] != iface:
            continue
        found, err = scan_wifi_nmcli(r["name"])
        if err and say:
            say(f"{r['name']}: could not scan ({err})")
        networks += found
    if iface in (None, FLIPPER_RADIO):
        flipper = scan_wifi_flipper()
        if flipper is not None:
            radios.append({"name": FLIPPER_RADIO, "kind": FLIPPER_RADIO,
                           "driver": "marauder", "up": True})
            networks += flipper
    if iface:
        radios = [r for r in radios if r["name"] == iface]
    return {"radios": radios, "networks": dedupe_wifi_networks(networks),
            "scanned_at": time.strftime("%Y-%m-%dT%H:%M:%S")}


def format_wifi_radios(radios: Sequence[WifiRadioInfo]) -> str:
    if not radios:
        return "No Wi-Fi radios found."
    rows = [f"{'RADIO':<18}{'KIND':<18}{'DRIVER':<12}STATE"]
    for r in radios:
        rows.append(f"{r['name']:<18}{r['kind']:<18}{r['driver'] or '-':<12}"
                    f"{'up' if r['up'] else 'down'}")
    return "\n".join(rows)


def format_wifi_networks(networks: Sequence[WifiNetwork]) -> str:
    if not networks:
        return "No networks found."
    rows = [f"{'SIGNAL':>6}  {'CH':>3}  {'RADIO':<9} {'SECURITY':<14} SSID"]
    for n in sorted(networks, key=lambda n: n["signal_dbm"], reverse=True):
        rows.append(f"{n['signal_dbm']:>6}  {n['channel']:>3}  {n['radio'][:9]:<9} "
                    f"{n['security'][:14]:<14} {n['ssid'] or '(hidden)'}")
    return "\n".join(rows)


def save_wifi_scan(data: WifiScan, directory: str | None = None) -> str:
    """Write a scan as JSON. Folder 0700, file 0600, never overwrites."""
    directory = directory or CAPTURES_DIR
    os.makedirs(directory, mode=0o700, exist_ok=True)
    stamp = time.strftime("wifi-scan-%Y%m%d-%H%M%S")
    for n in range(100):
        path = str(Path(directory) / (stamp + (f"-{n}" if n else "") + ".json"))
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        return path
    raise OSError("Could not find a free file name in " + directory)


def wifi_command(args: Iterable[str]) -> int:
    usage = (
        "Usage: aiov2_ctl --wifi radios [--json]\n"
        "       aiov2_ctl --wifi scan [--iface wlan0|wlan1] [--json] [--save]\n"
        "Passive only: lists Wi-Fi radios and does a normal managed mode scan.\n"
        "No root needed. --save keeps the scan in ~/aiov2-captures (private)."
    )
    args = list(args)
    as_json = "--json" in args
    save = "--save" in args
    args = [a for a in args if a not in ("--json", "--save")]
    iface = None
    if "--iface" in args:
        i = args.index("--iface")
        if i + 1 >= len(args) or not (
                _IFACE_RE.match(args[i + 1]) or args[i + 1] == FLIPPER_RADIO):
            print(usage)
            return 1
        iface = args[i + 1]
        del args[i:i + 2]
    if len(args) != 1 or args[0] not in ("radios", "scan") or (
            args[0] == "radios" and (iface or save)):
        print(usage)
        return 1

    if args[0] == "radios":
        radios = detect_wifi_radios()
        board = flipper_board_radio()
        if board:
            radios.append(board)
        if as_json:
            print(json.dumps({"radios": radios}, indent=2))
        else:
            print(format_wifi_radios(radios))
        return 0

    known = [r["name"] for r in detect_wifi_radios()]
    if iface and iface not in known + [FLIPPER_RADIO]:
        print(f"No such Wi-Fi radio: {iface}. Found: {', '.join(known) or 'none'}.",
              file=sys.stderr)
        return 1
    data = collect_wifi_scan(iface, say=lambda m: print(m, file=sys.stderr))
    if as_json:
        print(json.dumps(data, indent=2))
    else:
        print(format_wifi_radios(data["radios"]))
        print()
        print(format_wifi_networks(data["networks"]))
    if save:
        try:
            path = save_wifi_scan(data)
        except OSError as exc:
            print(f"Could not save: {exc}", file=sys.stderr)
            return 1
        print(f"Saved to {path} (private, mode 600).", file=sys.stderr if as_json else sys.stdout)
    return 0


# ---- Wired network: link, neighbours, passive listening, and an opt-in look around your own LAN ------------------
# Passive first. `status` and `neighbors` only read. `listen` opens a raw socket and just listens for the
# announcements hosts make on their own (ARP, mDNS, DHCP, LLDP), so it needs root but sends nothing.
# `sweep` and `ports` are active (they send ARP requests or open TCP connections), so they need --yes, only
# work on private address ranges of an interface this machine is on, and are rate limited. Nothing here attacks,
# spoofs, guesses passwords or goes beyond your own subnet.
import ipaddress
import struct

NET_PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")]
NET_SWEEP_LIMIT = 1024            # hosts: a /22 at most
NET_SWEEP_RATE = 100              # ARP requests per second
NET_PORT_LIMIT = 200
NET_COMMON_PORTS = (21, 22, 23, 25, 53, 80, 110, 139, 143, 443, 445, 554, 631, 1883, 3389, 5900, 8000, 8080, 8443, 9100)
OUI_PATH = "/usr/share/ieee-data/oui.txt"
_OUI = {}


MAKERS_PATH = None                # the bundled maker list; None means ops_agent/data/macmakers.tsv.gz


_MACMAKERS = {}


def is_private_ip(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in NET_PRIVATE)


def ethernet_interfaces(base: str | os.PathLike[str] = SYS_NET) -> list[str]:
    """Names of real wired interfaces: ethernet type, not wireless, not virtual (docker, bridges, tunnels)."""
    from .install import read_sysfs
    out = []
    try:
        paths = sorted(Path(base).iterdir()) if os.fspath(base) else []
    except OSError:
        return out
    for path in paths:
        if read_sysfs(path / "type") != "1" or _device_directory(path / "wireless"):
            continue
        try:
            target = path.resolve()
        except (OSError, RuntimeError):
            continue
        if "/devices/virtual/" in str(target):
            continue
        out.append(path.name)
    return out


class WiredLinkInfo(TypedDict):
    name: str
    state: str
    carrier: bool
    speed_mbps: int | None
    duplex: str | None
    mac: str
    driver: str


class WiredStatus(WiredLinkInfo):
    addresses: list[str]
    hint: str


class WiredHost(TypedDict):
    mac: str
    ip: str
    name: str
    via: str
    packets: int
    vendor: str


def link_info(name: str, base: str | os.PathLike[str] = SYS_NET) -> WiredLinkInfo:
    """Link facts for one interface from sysfs: up or down, carrier, speed, duplex, address and driver."""
    from .install import read_sysfs
    path = Path(base) / name
    carrier = read_sysfs(path / "carrier") == "1"
    raw_speed = read_sysfs(path / "speed")
    try:
        speed = int(raw_speed) if raw_speed and int(raw_speed) > 0 else None
    except ValueError:
        speed = None
    driver = ""
    try:
        driver = (path / "device" / "driver").readlink().name
    except OSError:
        pass
    return {"name": name, "state": read_sysfs(path / "operstate") or "unknown", "carrier": carrier,
            "speed_mbps": speed if carrier else None, "duplex": read_sysfs(path / "duplex") if carrier else None,
            "mac": read_sysfs(path / "address") or "", "driver": driver}


def parse_ip_addr4(text: str | None) -> list[tuple[str, int]]:
    """[(address, prefix length)] from `ip -4 -o addr show dev X`."""
    out = []
    for line in (text or "").splitlines():
        m = re.search(r"\binet (\d+\.\d+\.\d+\.\d+)/(\d+)", line)
        if m:
            out.append((m.group(1), int(m.group(2))))
    return out


def parse_ip_neigh(text: str | None) -> list[dict[str, str]]:
    """[{ip, mac, state, dev}] from `ip -4 neigh`, skipping entries with no address."""
    out = []
    for line in (text or "").splitlines():
        parts = line.split()
        if not parts or not re.match(r"^\d+\.\d+\.\d+\.\d+$", parts[0]):
            continue
        mac = parts[parts.index("lladdr") + 1] if "lladdr" in parts and parts.index("lladdr") + 1 < len(parts) else ""
        dev = parts[parts.index("dev") + 1] if "dev" in parts and parts.index("dev") + 1 < len(parts) else ""
        if mac:
            out.append({"ip": parts[0], "mac": mac.lower(), "state": parts[-1], "dev": dev})
    return out


def _macmakers() -> ModuleType | None:
    """The ops_agent maker list module (whole IEEE blocks: MA-L, MA-M, MA-S), or None if it cannot be found."""
    if "mod" not in _MACMAKERS:
        from .status import _ops_agent_module
        _MACMAKERS["mod"] = _ops_agent_module("macmakers")
    return _MACMAKERS["mod"]


def oui_vendor(mac: object, path: str | os.PathLike[str] = OUI_PATH) -> str:
    """The maker of a network card from its address, or ''. Tries the bundled IEEE list's 36, 28 and then
    24-bit blocks (falling back to the system list on a miss); a non-default path reads that
    oui.txt alone."""
    mk = _macmakers() if path == OUI_PATH else None
    if mk is not None:
        try:
            return mk.lookup(mac, path=MAKERS_PATH or mk.MAKERS)
        except Exception:
            pass
    if not isinstance(mac, str):
        return ""
    key = re.sub(r"[:.-]", "", mac.strip().lower())
    if not re.fullmatch(r"[0-9a-f]{12}", key) or int(key[:2], 16) & 3 or key == "000000000000":
        return ""
    if path not in _OUI:
        table = {}
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = re.match(r"^([0-9A-F]{2})-([0-9A-F]{2})-([0-9A-F]{2})\s+\(hex\)\s+(.+)$", line)
                    if m:
                        table["".join(m.groups()[:3]).lower()] = m.group(4).strip()
        except OSError:
            pass
        _OUI[path] = table
    name = _OUI[path].get(key[:6], "")
    return "" if name == "IEEE Registration Authority" else name


def _mac(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def _dns_name(data: bytes, off: int, depth: int = 0) -> tuple[str, int]:
    """A DNS name starting at `off`, following compression pointers a few times. (name, next offset)."""
    labels, jumped, end = [], False, off
    for _ in range(40):
        if off >= len(data):
            return ".".join(labels), end
        n = data[off]
        if n == 0:
            return ".".join(labels), (end if jumped else off + 1)
        if n & 0xC0 == 0xC0 and off + 1 < len(data) and depth < 4:
            ptr = ((n & 0x3F) << 8) | data[off + 1]
            if not jumped:
                end = off + 2
            jumped = True
            off = ptr
            depth += 1
            continue
        labels.append(data[off + 1:off + 1 + n].decode("ascii", "replace"))
        off += 1 + n
    return ".".join(labels), end


def parse_frame(raw: bytes) -> dict[str, str] | None:
    """What a captured Ethernet frame tells us about a host, as {mac, ip, name, proto}, or None.

    Understands ARP, LLDP, mDNS (names the host announces) and DHCP (the host's own name for itself)."""
    if len(raw) < 14:
        return None
    src, ethertype = _mac(raw[6:12]), struct.unpack("!H", raw[12:14])[0]
    body = raw[14:]
    if ethertype == 0x0806 and len(body) >= 28:
        op = struct.unpack("!H", body[6:8])[0]
        sip = ".".join(str(b) for b in body[14:18])
        if sip != "0.0.0.0":
            return {"mac": _mac(body[8:14]), "ip": sip, "name": "", "proto": "arp" if op in (1, 2) else "arp?"}
        return None
    if ethertype == 0x88CC:
        name, pos = "", 0
        while pos + 2 <= len(body):
            head = struct.unpack("!H", body[pos:pos + 2])[0]
            kind, length = head >> 9, head & 0x1FF
            if kind == 0:
                break
            if kind == 5:
                name = body[pos + 2:pos + 2 + length].decode("ascii", "replace")
            pos += 2 + length
        return {"mac": src, "ip": "", "name": name, "proto": "lldp"}
    if ethertype == 0x0800 and len(body) >= 20:
        ihl = (body[0] & 0x0F) * 4
        proto, sip = body[9], ".".join(str(b) for b in body[12:16])
        if proto == 17 and len(body) >= ihl + 8:
            sport, dport = struct.unpack("!HH", body[ihl:ihl + 4])
            payload = body[ihl + 8:]
            if 5353 in (sport, dport) and len(payload) >= 12:
                qd, an = struct.unpack("!HH", payload[4:8])
                off = 12
                name = ""
                for _ in range(qd):
                    name, off = _dns_name(payload, off)
                    off += 4
                if an and not name:
                    name, off = _dns_name(payload, off)
                if an:
                    n2, _off = _dns_name(payload, 12) if qd == 0 else (name, off)
                    name = n2 or name
                return {"mac": src, "ip": sip, "name": name if an else "", "proto": "mdns"}
            if 68 in (sport, dport) and len(payload) >= 240 and payload[236:240] == b"\x63\x82\x53\x63":
                opts, pos, host = payload[240:], 0, ""
                while pos + 2 <= len(opts) and opts[pos] != 255:
                    if opts[pos] == 0:
                        pos += 1
                        continue
                    code, length = opts[pos], opts[pos + 1]
                    if code == 12:
                        host = opts[pos + 2:pos + 2 + length].decode("ascii", "replace")
                    pos += 2 + length
                return {"mac": src, "ip": sip if sip != "0.0.0.0" else "", "name": host, "proto": "dhcp"}
        if sip != "0.0.0.0":
            return {"mac": src, "ip": sip, "name": "", "proto": "ip"}
    return None


class HostTable:
    """Hosts seen on the wire, one per MAC address, with everything learned about each."""

    def __init__(self, own_macs: Iterable[str] = ()) -> None:
        self.hosts, self.own = {}, {m.lower() for m in own_macs}

    def see(self, obs: Mapping[str, str] | None, now: float | None = None) -> None:
        if not obs or not obs.get("mac") or obs["mac"] in self.own or obs["mac"] == "ff:ff:ff:ff:ff:ff":
            return
        h = self.hosts.setdefault(obs["mac"], {"mac": obs["mac"], "ips": [], "names": [], "protos": [], "count": 0})
        h["count"] += 1
        h["seen"] = now if now is not None else time.time()
        for key, field in (("ip", "ips"), ("name", "names"), ("proto", "protos")):
            val = obs.get(key)
            if val and val not in h[field]:
                h[field].append(val)

    def rows(self) -> list[WiredHost]:
        out = []
        for h in self.hosts.values():
            out.append({"mac": h["mac"], "ip": ", ".join(h["ips"]), "name": ", ".join(h["names"]),
                        "via": ", ".join(h["protos"]), "packets": h["count"], "vendor": oui_vendor(h["mac"])})
        return sorted(out, key=lambda r: (ipaddress.ip_address(r["ip"].split(", ")[0]) if r["ip"] else ipaddress.ip_address("255.255.255.255"), r["mac"]))


def sweep_targets(address: str, prefix: int, limit: int = NET_SWEEP_LIMIT) -> list[str]:
    """The host addresses an ARP sweep of this subnet would ask about, or [] when it is not allowed:
    only private ranges, at most `limit` hosts, never our own address."""
    if not is_private_ip(address):
        return []
    net = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
    if net.num_addresses - 2 > limit or net.prefixlen < 16:
        return []
    return [str(h) for h in net.hosts() if str(h) != address]


def arp_request(src_mac: str, src_ip: str, target_ip: str) -> bytes:
    """A raw ARP 'who has' frame, the same thing any computer sends before talking to a neighbour."""
    mac = bytes(int(x, 16) for x in src_mac.split(":"))
    return (b"\xff" * 6 + mac + b"\x08\x06" + struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + mac +
            socket.inet_aton(src_ip) + b"\x00" * 6 + socket.inet_aton(target_ip))


def parse_ports(text: str | None) -> list[int] | None:
    """A sorted list of ports from '22,80,8000-8010', or None when it is not valid or too long."""
    ports = set()
    try:
        for part in (text or "").split(","):
            part = part.strip()
            if "-" in part:
                a, b = (int(x) for x in part.split("-", 1))
                ports.update(range(a, b + 1))
            elif part:
                ports.add(int(part))
    except ValueError:
        return None
    if not ports or min(ports) < 1 or max(ports) > 65535 or len(ports) > NET_PORT_LIMIT:
        return None
    return sorted(ports)


def host_in_our_subnets(host: str, subnets: Iterable[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    """True only when `host` is a private address inside one of our own interface subnets."""
    if not is_private_ip(host):
        return False
    ip = ipaddress.ip_address(host)
    return any(ip in net for net in subnets)


def _net_iface_addrs(name: str) -> list[tuple[str, int]]:
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", name], capture_output=True, text=True, check=False, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_ip_addr4(out)


def net_status() -> list[WiredStatus]:
    """Every wired interface: link, speed, addresses, and a plain next step when there is no cable."""
    rows = []
    for name in ethernet_interfaces():
        info = link_info(name)
        info["addresses"] = [f"{a}/{p}" for a, p in _net_iface_addrs(name)]
        info["hint"] = "" if info["carrier"] else "No link. Plug a cable into the port and check the switch or router is on."
        rows.append(info)
    return rows


def net_neighbors(dev: str | None = None) -> list[dict[str, str]]:
    try:
        out = subprocess.run(["ip", "-4", "neigh"], capture_output=True, text=True, check=False, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = parse_ip_neigh(out)
    for r in rows:
        r["vendor"] = oui_vendor(r["mac"])
    return [r for r in rows if not dev or r["dev"] == dev]


def _pick_iface(iface: str | None) -> str:
    names = ethernet_interfaces()
    if iface:
        if iface not in names:
            raise OSError(f"{iface} is not a wired interface. Found: {', '.join(names) or 'none'}.")
        return iface
    for name in names:
        if link_info(name)["carrier"]:
            return name
    raise OSError("No wired interface has a link. Plug in a cable (or pass --iface).")


def net_listen(iface: str, seconds: float, say: Callable[[str], object] = print) -> list[WiredHost]:
    """Listen without sending anything and return the hosts that announced themselves. Needs root."""
    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    except PermissionError:
        raise OSError("Listening needs root: run it as 'sudo aiov2_ctl --net listen'.")
    own = [link_info(iface)["mac"]]
    table = HostTable(own)
    try:
        sock.bind((iface, 0))
        sock.settimeout(0.5)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                raw = sock.recv(2048)
            except socket.timeout:
                continue
            table.see(parse_frame(raw))
    finally:
        sock.close()
    return table.rows()


def net_sweep(iface: str, say: Callable[[str], object] = print) -> list[WiredHost]:
    """Ask every address on our own subnet 'who has it?' with ARP, at a gentle rate, and return who answers."""
    addrs = _net_iface_addrs(iface)
    if not addrs:
        raise OSError(f"{iface} has no IPv4 address yet, so there is nothing to sweep.")
    address, prefix = addrs[0]
    targets = sweep_targets(address, prefix)
    if not targets:
        raise OSError(f"{address}/{prefix} is not a private subnet of 1022 hosts or fewer, so it is not swept.")
    mac = link_info(iface)["mac"]
    try:
        sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    except PermissionError:
        raise OSError("Sweeping needs root: run it as 'sudo aiov2_ctl --net sweep --yes'.")
    table = HostTable([mac])
    try:
        sock.bind((iface, 0))
        sock.settimeout(0.05)
        for i, target in enumerate(targets):
            sock.send(arp_request(mac, address, target))
            deadline = time.monotonic() + 1.0 / NET_SWEEP_RATE
            while time.monotonic() < deadline:
                try:
                    obs = parse_frame(sock.recv(2048))
                except socket.timeout:
                    break
                if obs and obs["proto"] == "arp" and obs["ip"] in targets:
                    table.see(obs)
        end = time.monotonic() + 2.0                      # let the stragglers answer
        while time.monotonic() < end:
            try:
                obs = parse_frame(sock.recv(2048))
            except socket.timeout:
                continue
            if obs and obs["proto"] == "arp" and obs["ip"] in targets:
                table.see(obs)
    finally:
        sock.close()
    return table.rows()


def net_ports(host: str, ports: Iterable[int]) -> list[int]:
    """Which of `ports` accept a normal TCP connection on a host in our own subnet. Needs no root."""
    from concurrent.futures import ThreadPoolExecutor

    def probe(port: int) -> int | None:
        try:
            with socket.create_connection((host, port), timeout=0.6):
                return port
        except OSError:
            return None
    with ThreadPoolExecutor(max_workers=16) as pool:
        return [p for p in pool.map(probe, ports) if p]


def net_command(args: Iterable[str]) -> int:
    usage = (
        "Usage: aiov2_ctl --net status [--json]\n"
        "       aiov2_ctl --net neighbors [--json]\n"
        "       aiov2_ctl --net listen [--iface eth0] [--seconds 30] [--json]   (passive, needs root)\n"
        "       aiov2_ctl --net sweep [--iface eth0] --yes [--json]             (active ARP sweep of your own subnet, needs root)\n"
        "       aiov2_ctl --net ports HOST [--ports 22,80,443] --yes [--json]  (TCP connect check of one host on your subnet)\n"
        "Passive by default. sweep and ports send traffic, so they need --yes and only work on private addresses\n"
        "of a network this machine is on. Nothing here attacks, spoofs or guesses passwords."
    )
    args = list(args)
    as_json = "--json" in args
    yes = "--yes" in args
    args = [a for a in args if a not in ("--json", "--yes")]

    def take(flag: str, default: str | None = None) -> str | None:
        if flag in args:
            i = args.index(flag)
            if i + 1 >= len(args):
                raise ValueError(flag)
            value = args[i + 1]
            del args[i:i + 2]
            return value
        return default
    try:
        iface, seconds, port_text = take("--iface"), take("--seconds", "30"), take("--ports")
        seconds = float(seconds)
    except ValueError:
        print(usage)
        return 1
    if not args or args[0] not in ("status", "neighbors", "listen", "sweep", "ports") or not 1 <= seconds <= 600:
        print(usage)
        return 1
    sub, rest = args[0], args[1:]

    def show(rows: Sequence[Mapping[str, object]], header: str, empty: str) -> None:
        if as_json:
            print(json.dumps(rows, indent=2))
        elif not rows:
            print(empty)
        else:
            print(header)
            for r in rows:
                print("  " + "  ".join(f"{v}" for v in r.values() if v not in ("", None)))

    try:
        if sub == "status" and not rest:
            rows = net_status()
            if as_json:
                print(json.dumps({"interfaces": rows}, indent=2))
            elif not rows:
                print("No wired network interface found.")
            for r in ([] if as_json else rows):
                speed = f", {r['speed_mbps']} Mbit/s {r['duplex'] or ''}".rstrip() if r["speed_mbps"] else ""
                print(f"{r['name']}: {'link up' if r['carrier'] else 'no link'}{speed}  {', '.join(r['addresses']) or 'no address'}  ({r['driver'] or 'unknown driver'})")
                if r["hint"]:
                    print(f"  {r['hint']}")
            return 0
        if sub == "neighbors" and not rest:
            show(net_neighbors(), "Neighbours the system already knows (nothing was sent):", "No neighbours known yet.")
            return 0
        if sub == "listen" and not rest:
            name = _pick_iface(iface)
            print(f"Listening on {name} for {seconds:g}s. Nothing is sent.", file=sys.stderr if as_json else sys.stdout)
            show(net_listen(name, seconds), "Hosts that announced themselves:", "Nobody announced themselves in that time.")
            return 0
        if sub == "sweep" and not rest:
            if not yes:
                print("A sweep asks every address on your subnet who it is. Add --yes if this is your own network.")
                return 1
            name = _pick_iface(iface)
            print(f"Sweeping the subnet on {name} (about {NET_SWEEP_RATE} requests a second)...", file=sys.stderr if as_json else sys.stdout)
            show(net_sweep(name), "Hosts that answered:", "Nobody answered.")
            return 0
        if sub == "ports" and len(rest) == 1:
            if not yes:
                print("A port check opens a TCP connection to each port. Add --yes if this is your own network.")
                return 1
            ports = parse_ports(port_text) if port_text else list(NET_COMMON_PORTS)
            if ports is None:
                print(f"--ports must be numbers from 1 to 65535, at most {NET_PORT_LIMIT} of them.")
                return 1
            subnets = [ipaddress.ip_network(f"{a}/{p}", strict=False) for n in ethernet_interfaces() for a, p in _net_iface_addrs(n)]
            if not host_in_our_subnets(rest[0], subnets):
                print(f"{rest[0]} is not a private address on a wired network this machine is on, so it is not checked.")
                return 1
            found = net_ports(rest[0], ports)
            if as_json:
                print(json.dumps({"host": rest[0], "open": found, "checked": len(ports)}, indent=2))
            else:
                print(f"{rest[0]}: {len(found)} of {len(ports)} ports open" + (": " + ", ".join(map(str, found)) if found else ""))
            return 0
    except OSError as exc:
        print(f"Error: {exc}")
        return 1
    print(usage)
    return 1


# ---- Wi-Fi monitor mode, for Sense -------------------------------------------
# Passive only: the radio is put in monitor mode, every frame it hears is read
# for its signal strength and who sent it, and nothing is ever transmitted.
# The radio is always put back (managed, NetworkManager in charge again) when
# this stops, however it stops. Needs root and the 'iw' package.
MONITOR_IFACE = "wlan1"
MONITOR_CHANNELS = tuple(range(1, 14)) + (36, 40, 44, 48, 149, 153, 157, 161, 165)
MONITOR_SECONDS = 3600
MONITOR_LINKS_PER_SECOND = 8          # senders reported in full (every reading) each second: the busiest
MONITOR_BRIEF_LINKS = 56              # further senders reported as just [frames, average], so none simply vanishes
_MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
SYSTEM_PACKAGES = {"iw": "/usr/sbin/iw"}      # apt package -> a file it provides


def radiotap_info(raw: bytes) -> tuple[int | None, bool, int] | None:
    """(signal_dbm or None, bad_checksum, header_length) from a radiotap header, or None if it is not one."""
    got = radiotap_fields(raw)
    return got[:3] if got else None


def radiotap_fields(raw: bytes) -> tuple[int | None, bool, int, int | None] | None:
    """(signal_dbm or None, bad_checksum, header_length, freq_mhz or None) from a radiotap header, or None."""
    if len(raw) < 8 or raw[0] != 0:
        return None
    length = struct.unpack_from("<H", raw, 2)[0]
    if length < 8 or length > len(raw):
        return None
    present = struct.unpack_from("<I", raw, 4)[0]
    pos, word = 8, present
    while word & 0x80000000:
        if pos + 4 > length:
            return None
        word = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
    flags, signal, freq = 0, None, None
    for bit, (align, size) in enumerate(((8, 8), (1, 1), (1, 1), (2, 4), (2, 2), (1, 1))):
        if not present & (1 << bit):
            continue
        pos = (pos + align - 1) // align * align
        if pos + size > length:
            return None
        if bit == 1:
            flags = raw[pos]
        elif bit == 3:
            freq = struct.unpack_from("<H", raw, pos)[0]
        elif bit == 5:
            signal = struct.unpack_from("<b", raw, pos)[0]
        pos += size
    return signal, bool(flags & 0x40), length, freq


def monitor_frame(raw: bytes) -> tuple[str, int] | None:
    """(transmitter MAC, signal dBm) for a good frame that carries both, else None."""
    info = radiotap_info(raw)
    if not info or info[0] is None or info[1]:
        return None
    signal, _bad, off = info
    if not -120 <= signal < 0 or len(raw) < off + 16:
        return None
    if (raw[off] >> 2) & 3 == 1:               # control frames mostly lack a transmitter address
        return None
    mac = raw[off + 10:off + 16]
    if mac[0] & 1:                             # a transmitter is never a group address
        return None
    return ":".join(f"{b:02x}" for b in mac), signal


MONITOR_READINGS_PER_LINK = 40


class MonitorRecord(TypedDict):
    t: float
    frames: int
    rssi: float | None
    links: dict[str, list[float | list[list[float]]]]  # sender -> [frames, average dBm, [[seconds, dBm], ...]]


def monitor_summary(seen: Sequence[tuple[str, int] | tuple[str, int, float]], now: float,
                    only: str | None = None) -> MonitorRecord:
    """One second of readings as a record the Sense page can read.

    `seen` holds (mac, dbm) pairs, or (mac, dbm, time) triples. With times, each sender also gets its individual
    readings as [seconds before the end of the record, dbm], so Sense can follow the signal frame by frame.

    The busiest senders are reported in full. A quiet one used to be left out altogether, so an access point
    chosen to be watched could seem not to be heard while it was. Now the next busiest are still listed, as
    frames and average only, and `only` (one sender's address) is always reported in full when it was heard."""
    per, timed = {}, {}
    for item in seen:
        mac, dbm = item[0], item[1]
        per.setdefault(mac, []).append(dbm)
        if len(item) > 2:
            timed.setdefault(mac, []).append([round(item[2] - now, 2), dbm])
    ranked = sorted(per.items(), key=lambda kv: -len(kv[1]))
    links = ranked[:MONITOR_LINKS_PER_SECOND + MONITOR_BRIEF_LINKS]
    full = {m for m, _v in ranked[:MONITOR_LINKS_PER_SECOND]}
    if only and only in per:
        full.add(only)
        if only not in dict(links):
            links.append((only, per[only]))
    out = {}
    for m, v in links:
        entry = [len(v), round(mean(v), 1)]
        if m in timed and m in full:
            readings = timed[m]
            step = max(1, len(readings) // MONITOR_READINGS_PER_LINK)
            entry.append(readings[::step][:MONITOR_READINGS_PER_LINK])
        out[m] = entry
    return {
        "t": round(now, 2),
        "frames": len(seen),
        "rssi": round(mean(item[1] for item in seen), 1) if seen else None,
        "links": out,
    }


def _tool(name: str) -> str | None:
    return shutil.which(name) or shutil.which(name, path="/usr/sbin:/sbin:/usr/bin:/bin")


def _monitor_cmd(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(cmd), check=check, capture_output=True, text=True, timeout=15)


def monitor_restore(iface: str) -> None:
    """Put the radio back the way NetworkManager expects it. Safe to run any time."""
    ip, iw = _tool("ip"), _tool("iw")
    if iw and ip:
        _monitor_cmd(ip, "link", "set", iface, "down", check=False)
        _monitor_cmd(iw, "dev", iface, "set", "type", "managed", check=False)
        _monitor_cmd(ip, "link", "set", iface, "up", check=False)
    if _tool("nmcli"):
        _monitor_cmd("nmcli", "device", "set", iface, "managed", "yes", check=False)


_RADIO_OWNED = {}                    # iface -> lock held by this process for as long as it listens


def own_radio(iface: str, acquire: Callable[..., int] | None = None) -> int:
    """Make this process the one listener on a radio, or refuse. Survey and Sense both put the internal radio
    into monitor mode; two at once fought over its channel and one's clean-up pulled the radio from under the
    other. The claim is a lock held until this process ends, however it ends, so a crash never leaves the radio
    claimed."""
    if iface in _RADIO_OWNED:
        return _RADIO_OWNED[iface]
    try:
        _RADIO_OWNED[iface] = (acquire or acquire_device_lock)(f"radio-{iface}", wait=0)
    except DeviceBusy:
        raise OSError(f"{iface} is already listening for something else (Survey or Sense). Stop that first.")
    return _RADIO_OWNED[iface]


def monitor_check(iface: str) -> None:
    """Refuse before touching anything: needs iw, a real Wi-Fi interface, one that is not connected, and one
    that nothing else is already listening on."""
    iw, ip = _tool("iw"), _tool("ip")
    if not iw or not ip:
        raise OSError("'iw' is not installed. Run: sudo aiov2_ctl --install   (or: sudo apt install iw)")
    if not _IFACE_RE.match(iface) or not os.path.isdir(os.path.join(SYS_NET, iface, "wireless")):
        raise OSError(f"{iface} is not a Wi-Fi interface on this machine.")
    link = _monitor_cmd(iw, "dev", iface, "link", check=False).stdout
    if "Connected to" in link:
        raise OSError(f"{iface} is connected to a network. Disconnect it first; monitor mode would drop that connection.")
    own_radio(iface)


def monitor_setup(iface: str, channel: int) -> socket.socket:
    """Put the radio in monitor mode on a channel and return a raw socket reading it. The caller must restore."""
    iw, ip = _tool("iw"), _tool("ip")
    if _tool("nmcli"):
        _monitor_cmd("nmcli", "device", "set", iface, "managed", "no", check=False)
    _monitor_cmd(ip, "link", "set", iface, "down")
    _monitor_cmd(iw, "dev", iface, "set", "type", "monitor")
    _monitor_cmd(ip, "link", "set", iface, "up")
    _monitor_cmd(iw, "dev", iface, "set", "channel", str(channel))
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(0x0003))
    sock.bind((iface, 0))
    sock.settimeout(0.25)
    return sock


def monitor_run(iface: str, channel: int, seconds: float, emit: Callable[[MonitorRecord], object],
                only: str | None = None) -> None:
    """Listen on one channel for `seconds`, calling emit(record) every second. Restores the radio afterwards.
    `only` is one sender's address that is always reported in full when heard."""
    import signal
    if os.geteuid() != 0:
        raise OSError("Monitor mode needs root: run it as 'sudo aiov2_ctl --wifi-listen'.")
    monitor_check(iface)

    def stop(_sig: int, _frm: object) -> NoReturn:
        raise KeyboardInterrupt
    old = signal.signal(signal.SIGTERM, stop)
    sock = None
    try:
        sock = monitor_setup(iface, channel)
        end = time.monotonic() + seconds
        bucket_end, seen = time.monotonic() + 1.0, []
        while time.monotonic() < end:
            try:
                got = monitor_frame(sock.recv(4096))
                if got:
                    seen.append(got + (time.time(),))
            except socket.timeout:
                pass
            if time.monotonic() >= bucket_end:
                emit(monitor_summary(seen, time.time(), only))
                bucket_end, seen = bucket_end + 1.0, []
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        raise OSError(f"Could not set {iface} up for monitoring: {(exc.stderr or '').strip() or exc}")
    finally:
        if sock:
            sock.close()
        monitor_restore(iface)
        signal.signal(signal.SIGTERM, old)


def monitor_command(args: Iterable[str]) -> int:
    usage = (
        "Usage: aiov2_ctl --wifi-listen [--iface wlan1] [--channel 6] [--seconds 3600] [--only aa:bb:cc:dd:ee:ff|-] [--json]   (passive, needs root)\n"
        "       aiov2_ctl --wifi-listen --restore [--iface wlan1]                                  (put the radio back to normal)\n"
        "Listens to the Wi-Fi traffic in the air on one channel and reports its signal strength once a second.\n"
        "--only names one sender that is always reported in full; '--only -' reads that address from standard input.\n"
        "Never transmits. The radio is returned to normal mode when it stops."
    )
    args = list(args)
    as_json, restore = "--json" in args, "--restore" in args
    args = [a for a in args if a not in ("--json", "--restore")]
    opts = {"--iface": MONITOR_IFACE, "--channel": "6", "--seconds": str(MONITOR_SECONDS), "--only": ""}
    while args:
        if args[0] not in opts or len(args) < 2:
            print(usage)
            return 1
        opts[args[0]] = args[1]
        del args[:2]
    try:
        channel, seconds = int(opts["--channel"]), float(opts["--seconds"])
    except ValueError:
        print(usage)
        return 1
    iface = opts["--iface"]
    if channel not in MONITOR_CHANNELS or not 1 <= seconds <= MONITOR_SECONDS or not _IFACE_RE.match(iface):
        print(usage)
        return 1
    only = opts["--only"]
    if only == "-" and not restore:
        # The address comes on standard input, not as an argument: the password-free sudo rules list every allowed
        # command word for word, and an address cannot be one of a fixed list. It is only ever compared with the
        # addresses heard, and anything that is not exactly an address is refused.
        only = sys.stdin.readline(64).strip()
        if not only:
            print(usage)
            return 1
    only = only.lower() if only != "-" else ""
    if only and not _MAC_RE.match(only):
        print(usage)
        return 1
    try:
        if restore:
            if os.geteuid() != 0:
                raise OSError("Restoring needs root: run it as 'sudo aiov2_ctl --wifi-listen --restore'.")
            monitor_restore(iface)
            print(f"{iface} put back to normal.")
            return 0

        def emit(rec: MonitorRecord) -> None:
            if as_json:
                print(json.dumps(rec), flush=True)
            else:
                print(f"{rec['frames']:4d} frames  {rec['rssi'] if rec['rssi'] is not None else '--':>6} dBm  {len(rec['links'])} senders", flush=True)
        if only:
            monitor_run(iface, channel, seconds, emit, only=only)
        else:
            monitor_run(iface, channel, seconds, emit)
        return 0
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


# ---- Passive survey: access points, stations, probes, deauth floods and channel use ---------------------------
# Listens only. Hops between channels, reads the 802.11 headers of what it hears and keeps tables. The optional
# capture file holds radiotap frames with the payload of data frames cut off (headers only), private to the user.
SURVEY_BANDS = {"2g": tuple(range(1, 14)), "5g": (36, 40, 44, 48, 149, 153, 157, 161, 165),
                "all": tuple(range(1, 14)) + (36, 40, 44, 48, 149, 153, 157, 161, 165)}
SURVEY_DWELL = 0.5
SURVEY_EVERY = 2.0
SURVEY_ROWS = 150
DEAUTH_WINDOW, DEAUTH_ALERT = 5.0, 10
_SURVEY_SUBTYPES = {8: "beacon", 5: "proberesp", 4: "probereq", 12: "deauth", 10: "disassoc"}


class Dot11Info(TypedDict, total=False):
    kind: str
    tx: str
    bssid: str
    sta: str
    ssid: str
    channel: int | None
    security: str
    wps: bool
    rcoi: list[str]
    a: str
    b: str
    src: str
    dst: str


class ChannelActivity(TypedDict):
    frames: int
    bytes: int
    seconds: float
    per_second: float | None
    note: NotRequired[str]


class SurveyAccessPoint(TypedDict):
    bssid: str
    ssid: str
    channel: int | None
    security: str
    rssi: float
    beacons: int
    first: float
    last: float
    rcoi: NotRequired[list[str]]


class SurveyStation(TypedDict):
    mac: str
    bssid: str
    rssi: float | None
    frames: int
    last: float


class SurveyProbe(TypedDict):
    mac: str
    ssids: list[str]
    count: int
    rssi: float
    last: float


class SurveyDeauth(TypedDict):
    bssid: str
    frames: int
    total: int


class SurveyRemoteId(TypedDict):
    addr: str
    elements: str
    rssi: int
    last: float


class SurveySnapshot(TypedDict):
    t: float
    channel: int | None
    aps: list[SurveyAccessPoint]
    stations: list[SurveyStation]
    probes: list[SurveyProbe]
    deauth: list[SurveyDeauth]
    remote_id: list[SurveyRemoteId]
    channels: dict[str, ChannelActivity]


def freq_to_channel(freq: int | None) -> int | None:
    if not freq:
        return None
    if freq == 2484:
        return 14
    if 2412 <= freq <= 2472:
        return (freq - 2407) // 5
    if 5000 <= freq <= 5900:
        return (freq - 5000) // 5
    return None


def _mac(b: bytes) -> str:
    return ":".join(f"{x:02x}" for x in b)


def _ies(buf: bytes) -> dict[int | str, bytes | bool]:
    """{element id: first body} for a run of information elements (stops quietly at anything malformed)."""
    out, pos = {}, 0
    while pos + 2 <= len(buf):
        eid, n = buf[pos], buf[pos + 1]
        if pos + 2 + n > len(buf):
            break
        out.setdefault(eid, buf[pos + 2:pos + 2 + n])
        if eid == 221 and n >= 4 and buf[pos + 2:pos + 6] == b"\x00\x50\xf2\x01":
            out.setdefault("wpa", True)
        if eid == 221 and n >= 4 and buf[pos + 2:pos + 6] == b"\x00\x50\xf2\x04":
            out.setdefault("wps", True)     # Wi-Fi Protected Setup information element
        pos += 2 + n
    return out


def roaming_consortiums(body: bytes) -> list[str]:
    """The organisation identifiers in a Roaming Consortium element (ID 111), as upper case hex: a count of the
    ones only ANQP lists, the lengths of the first two in one byte, then up to three identifiers. Laid out as
    hostapd writes it (hostapd_eid_roaming_consortium). Ones that are not 3 or 5 bytes long are left out."""
    if len(body) < 2:
        return []
    one, two, rest = body[1] & 15, body[1] >> 4, body[2:]
    if one + two > len(rest):
        return []
    return [oi.hex().upper() for oi in (rest[:one], rest[one:one + two], rest[one + two:]) if len(oi) in (3, 5)]


# Drone Remote ID over Wi-Fi, from the Open Drone ID reference receiver (opendroneid-core-c, libopendroneid/wifi.c
# and odid_wifi.h): a vendor element in a beacon, or a NAN service discovery action frame.
_RID_ELEMENT = b"\xfa\x0b\xbc\x0d"
_NAN_ADDRESS = b"\x51\x6f\x9a\x01\x00\x00"
_NAN_DISCOVERY = b"\x04\x09\x50\x6f\x9a\x13"        # public action, vendor specific, Wi-Fi Alliance, NAN
_NAN_RID_SERVICE = b"\x88\x69\x19\x9d\x92\x09"      # the hash of "org.opendroneid.remoteid"
REMOTE_ID_KEEP, REMOTE_ID_ROWS = 120.0, 64


def remote_id_elements(raw: bytes, off: int) -> bytes:
    """The Remote ID vendor elements in one 802.11 frame, or b"" when it has none. A NAN frame carries the same
    counter and message pack in another wrapper, so it is handed back in the beacon's form and one parser
    (ops_agent.remoteid) reads both. Only these bytes are kept: nothing else in the frame is passed on."""
    fc0 = raw[off] if len(raw) >= off + 24 else 0
    if fc0 not in (0x80, 0x50, 0xD0) or raw[off + 10] & 1:
        return b""
    if fc0 != 0xD0:
        pos, out = off + 36, b""
        while pos + 2 <= len(raw) and pos + 2 + raw[pos + 1] <= len(raw):
            end = pos + 2 + raw[pos + 1]
            if raw[pos] == 221 and raw[pos + 2:pos + 6] == _RID_ELEMENT:
                out += raw[pos:end]
            pos = end
        return out
    pos = off + 30
    if raw[off + 4:off + 10] != _NAN_ADDRESS or raw[off + 24:pos] != _NAN_DISCOVERY:
        return b""
    while pos + 3 <= len(raw):
        end = pos + 3 + struct.unpack_from("<H", raw, pos + 1)[0]
        if end > len(raw):
            break
        body = raw[pos + 3:end]
        # Service id, instance, requestor, control (0x10: a follow-up with service info), info length, the info.
        if raw[pos] == 3 and len(body) >= 10 and body[:6] == _NAN_RID_SERVICE and body[8] == 0x10:
            info = body[10:10 + body[9]]
            if len(info) == body[9] and 0 < len(info) <= 255 - len(_RID_ELEMENT):
                return bytes([221, len(_RID_ELEMENT) + len(info)]) + _RID_ELEMENT + info
        pos = end
    return b""


def security_of(capability: int, ies: dict[int | str, bytes | bool]) -> str:
    rsn = ies.get(48)
    if rsn is not None:
        akms = set()
        try:
            pos = 2 + 4
            pairs = struct.unpack_from("<H", rsn, pos)[0]
            pos += 2 + 4 * pairs
            count = struct.unpack_from("<H", rsn, pos)[0]
            pos += 2
            for _ in range(count):
                if rsn[pos:pos + 3] == b"\x00\x0f\xac":
                    akms.add(rsn[pos + 3])
                pos += 4
        except (struct.error, IndexError):
            pass
        if akms & {1, 5, 11, 12}:
            return "WPA3-Enterprise" if 8 in akms else "WPA2-Enterprise"
        if 18 in akms and not akms & {2, 8}:
            return "OWE"
        if 8 in akms:
            return "WPA3" if not akms & {2, 6} else "WPA2/WPA3"
        return "WPA2"
    if ies.get("wpa"):
        return "WPA"
    return "WEP" if capability & 0x10 else "Open"


def parse_dot11(raw: bytes, off: int) -> Dot11Info | None:
    """What a frame says about who is around, or None. Never reads past the header unless it must.

    Every result that names a sender carries "tx", the transmitter address (address 2). The signal strength in
    the radiotap header was measured on that transmitter's frame, so it belongs to "tx" and to nobody else: an
    access point's frame to a station says nothing about how strongly the station is heard."""
    if len(raw) < off + 16:
        return None
    fc0, fc1 = raw[off], raw[off + 1]
    ftype, sub = (fc0 >> 2) & 3, fc0 >> 4
    a1, a2 = raw[off + 4:off + 10], raw[off + 10:off + 16]
    if ftype == 1:
        # Request to send, block ack and block ack request name both ends. Which one is the access point is
        # decided later, from the access points already heard.
        if sub in (8, 9, 11) and not a1[0] & 1 and not a2[0] & 1:
            return {"kind": "pair", "a": _mac(a1), "b": _mac(a2), "tx": _mac(a2)}
        return None
    if len(raw) < off + 24:
        return None
    a3 = raw[off + 16:off + 22]
    if ftype == 0:
        kind = _SURVEY_SUBTYPES.get(sub)
        if kind in ("beacon", "proberesp"):
            if len(raw) < off + 36 or a2[0] & 1:
                return None
            cap = struct.unpack_from("<H", raw, off + 34)[0]
            ies = _ies(raw[off + 36:])
            ssid = ies.get(0, b"")
            ssid = "" if ssid and not any(ssid) else ssid.decode("utf-8", "replace")
            ch = ies.get(3)[0] if ies.get(3) else (ies.get(61)[0] if ies.get(61) else None)
            rcoi = roaming_consortiums(ies.get(111, b""))
            return {"kind": kind, "bssid": _mac(a3), "ssid": ssid, "channel": ch, "security": security_of(cap, ies),
                    "wps": bool(ies.get("wps")), "tx": _mac(a2), **({"rcoi": rcoi} if rcoi else {})}
        if kind == "probereq":
            if a2[0] & 1:
                return None
            ssid = _ies(raw[off + 24:]).get(0, b"")
            return {"kind": kind, "sta": _mac(a2), "ssid": ssid.decode("utf-8", "replace") if ssid and any(ssid) else "",
                    "tx": _mac(a2)}
        if kind in ("deauth", "disassoc"):
            return {"kind": kind, "src": _mac(a2), "dst": _mac(a1), "bssid": _mac(a3)}
        if sub in (0, 1, 2, 3, 11, 13) and not a1[0] & 1 and not a2[0] & 1 and not a3[0] & 1:
            # Association, reassociation, authentication and action frames: whichever end is the BSSID is the
            # access point, the other is a device talking to it.
            if a3 == a2:
                return {"kind": "data", "bssid": _mac(a3), "sta": _mac(a1), "tx": _mac(a2)}
            if a3 == a1:
                return {"kind": "data", "bssid": _mac(a3), "sta": _mac(a2), "tx": _mac(a2)}
        return None
    if ftype == 2:
        # To DS only: a1 = BSSID, a2 = station (the transmitter). From DS only: a1 = station, a2 = BSSID (the
        # transmitter). Neither (a direct or ad hoc link) and both (a bridge between access points) do not say
        # which end is a station of which network, so they name nobody.
        to_ds, from_ds = bool(fc1 & 1), bool(fc1 & 2)
        if to_ds == from_ds:
            return None
        bssid, sta = (a1, a2) if to_ds else (a2, a1)
        if sta[0] & 1 or bssid[0] & 1 or sta == bssid:
            return None
        return {"kind": "data", "bssid": _mac(bssid), "sta": _mac(sta), "tx": _mac(a2)}
    return None


def channel_activity(counts: Mapping[int, Mapping[str, int]], dwell: Mapping[int, float]) -> dict[int, ChannelActivity]:
    """{channel: activity} from frame counts and the seconds each channel was actually listened to.

    Channels are listened to for different lengths of time (a failed channel change, or the report cycle, can
    leave one tuned longer), so raw counts are not comparable. Each entry keeps the raw "frames" and "bytes",
    adds "seconds" listened and "per_second" (frames per second of listening: a frame rate, not airtime), and
    a channel never listened to has "per_second" None and "note" "not listened to" rather than a zero."""
    out = {}
    for ch in sorted(set(counts) | set(dwell)):
        got = counts.get(ch, {})
        frames, seconds = got.get("frames", 0), max(0.0, float(dwell.get(ch, 0.0)))
        entry = {"frames": frames, "bytes": got.get("bytes", 0), "seconds": round(seconds, 2)}
        if seconds > 0:
            entry["per_second"] = round(frames / seconds, 2)
        else:
            entry["per_second"], entry["note"] = None, "not listened to"
        out[ch] = entry
    return out


class Survey:
    """The tables a survey fills in. Feed it frames with see(); say how long each channel was listened to with
    listened(); read it with snapshot()."""

    def __init__(self) -> None:
        self.aps, self.stations, self.probes, self.deauth, self.channels = {}, {}, {}, {}, {}
        self.dwell, self.remote_id = {}, {}

    def listened(self, channel: int | None, seconds: float) -> None:
        """Add `seconds` of actual listening on `channel` (only time the radio was really tuned there)."""
        if channel is not None and seconds > 0:
            self.dwell[channel] = self.dwell.get(channel, 0.0) + seconds

    def see(self, raw: bytes, now: float) -> Dot11Info | None:
        fields = radiotap_fields(raw)
        if not fields or fields[1]:
            return None
        signal, _bad, off, freq = fields
        ch = freq_to_channel(freq)
        if ch:
            slot = self.channels.setdefault(ch, {"frames": 0, "bytes": 0})
            slot["frames"] += 1
            slot["bytes"] += max(0, len(raw) - off)
        info = parse_dot11(raw, off)
        if signal is not None and -120 <= signal < 0:
            elements = remote_id_elements(raw, off)
            if elements:
                self.remote_id[_mac(raw[off + 10:off + 16])] = {"elements": elements.hex(), "rssi": signal, "last": now}
                if len(self.remote_id) > REMOTE_ID_ROWS:
                    del self.remote_id[min(self.remote_id, key=lambda m: self.remote_id[m]["last"])]
        if not info or signal is None or not -120 <= signal < 0:
            return info
        kind = info["kind"]
        tx = info.get("tx")
        if kind == "pair":
            if info["a"] in self.aps:
                info = {"kind": "data", "bssid": info["a"], "sta": info["b"], "tx": tx}
            elif info["b"] in self.aps:
                info = {"kind": "data", "bssid": info["b"], "sta": info["a"], "tx": tx}
            else:
                return info
            kind = "data"
        if kind in ("beacon", "proberesp"):
            if tx != info["bssid"] and info["bssid"] not in self.aps:
                return info                      # sent by someone other than the access point it names
            ap = self.aps.setdefault(info["bssid"], {"first": now, "beacons": 0, "ssid": "", "rssi": float(signal)})
            if tx == info["bssid"]:
                ap["rssi"] = 0.7 * ap["rssi"] + 0.3 * signal
            ap["last"], ap["security"] = now, info["security"]
            ap["channel"] = info["channel"] or ch or ap.get("channel")
            if info["ssid"]:
                ap["ssid"] = info["ssid"]
            if info.get("rcoi"):
                ap["rcoi"] = info["rcoi"]
            if kind == "beacon":
                ap["beacons"] += 1
        elif kind == "data":
            # The frame counts towards the station either way, but its signal goes to whichever end sent it.
            sta = self.stations.setdefault(info["sta"], {"frames": 0, "rssi": None})
            sta.update(bssid=info["bssid"], last=now)
            sta["frames"] += 1
            if tx == info["sta"]:
                sta["rssi"] = float(signal) if sta["rssi"] is None else 0.7 * sta["rssi"] + 0.3 * signal
            elif tx == info["bssid"] and info["bssid"] in self.aps:
                ap = self.aps[info["bssid"]]
                ap["rssi"] = 0.7 * ap["rssi"] + 0.3 * signal
        elif kind == "probereq":
            pr = self.probes.setdefault(info["sta"], {"ssids": [], "count": 0, "rssi": float(signal)})
            pr["count"] += 1
            pr["last"], pr["rssi"] = now, 0.7 * pr["rssi"] + 0.3 * signal
            if info["ssid"] and info["ssid"] not in pr["ssids"] and len(pr["ssids"]) < 8:
                pr["ssids"].append(info["ssid"])
        elif kind in ("deauth", "disassoc"):
            d = self.deauth.setdefault(info["bssid"], {"total": 0, "recent": []})
            d["total"] += 1
            d["recent"] = [x for x in d["recent"] if now - x < DEAUTH_WINDOW] + [now]
            d["last"] = now
        return info

    def snapshot(self, now: float, channel: int | None = None) -> SurveySnapshot:
        aps = sorted(self.aps.items(), key=lambda kv: -kv[1]["rssi"])[:SURVEY_ROWS]
        stas = sorted(self.stations.items(), key=lambda kv: -kv[1]["last"])[:SURVEY_ROWS]
        probes = sorted(self.probes.items(), key=lambda kv: -kv[1]["last"])[:SURVEY_ROWS]
        floods = []
        for bssid, d in self.deauth.items():
            recent = len([x for x in d["recent"] if now - x < DEAUTH_WINDOW])
            if recent >= DEAUTH_ALERT:
                floods.append({"bssid": bssid, "frames": recent, "total": d["total"]})
        return {
            "t": round(now, 2), "channel": channel,
            "aps": [{"bssid": b, "ssid": a["ssid"], "channel": a.get("channel"), "security": a.get("security", ""),
                     "rssi": round(a["rssi"], 1), "beacons": a["beacons"], "first": round(a["first"], 1),
                     "last": round(a["last"], 1), **({"rcoi": a["rcoi"]} if a.get("rcoi") else {})} for b, a in aps],
            "stations": [{"mac": m, "bssid": s["bssid"],
                          "rssi": None if s["rssi"] is None else round(s["rssi"], 1), "frames": s["frames"],
                          "last": round(s["last"], 1)} for m, s in stas],
            "probes": [{"mac": m, "ssids": p["ssids"], "count": p["count"], "rssi": round(p["rssi"], 1),
                        "last": round(p["last"], 1)} for m, p in probes],
            "deauth": sorted(floods, key=lambda f: -f["frames"]),
            "remote_id": [{"addr": m, "elements": r["elements"], "rssi": r["rssi"], "last": round(r["last"], 2)}
                          for m, r in self.remote_id.items() if now - r["last"] <= REMOTE_ID_KEEP],
            "channels": {str(c): v for c, v in channel_activity(self.channels, self.dwell).items()},
        }


_KEEP_WHOLE = (4, 5, 8)            # probe request, probe response, beacon: what lists networks and devices
_KEEP_REASON = (10, 12)            # disassociation, deauthentication: the header and the two-byte reason code
_EAPOL_SNAP = b"\xaa\xaa\x03\x00\x00\x00\x88\x8e"


def _mesh_control_len(frame: bytes, at: int) -> int | None:
    """The length of the 802.11s mesh control field starting at `at` (6, 12 or 18 bytes), or None when it cannot
    be read or uses the reserved address-extension value."""
    if len(frame) <= at or frame[at] & 3 == 3:
        return None
    return 6 + 6 * (frame[at] & 3)


def _carries_eapol(frame: bytes, hdr: int, amsdu: bool, mesh: bool) -> bool:
    """Whether the unprotected data frame body after `hdr` carries EAPOL, or might: in doubt, True.

    A plain body starts with its LLC/SNAP. An 802.11s mesh data frame has a mesh control field first. An A-MSDU
    is a series of subframes, each a 14-byte header then its own LLC/SNAP; only the first is looked at. In a mesh
    A-MSDU the mesh control may come before the subframe or inside it, so both places are checked."""
    if not amsdu and not mesh:
        body = frame[hdr:hdr + 8]
        return body == _EAPOL_SNAP or (len(body) < 8 and _EAPOL_SNAP.startswith(body) and bool(body))
    places = []
    if mesh:
        mc = _mesh_control_len(frame, hdr)
        if mc is None:
            return True
        places.append(hdr + mc + (14 if amsdu else 0))
        if amsdu:
            inner = _mesh_control_len(frame, hdr + 14)
            if inner is None:
                return True
            places.append(hdr + 14 + inner)
    else:
        places.append(hdr + 14)
    for at in places:
        snap = frame[at:at + 8]
        if len(snap) < 8 or snap == _EAPOL_SNAP:
            return True
    return False


def capture_keep(frame: bytes) -> bytes | None:
    """The part of one 802.11 frame (without radiotap) that may be written to a capture file, or None to drop it.

    Beacons, probe requests and probe responses are kept whole, as they are what lists networks and devices.
    Deauthentication and disassociation frames keep their header and reason code. Every other management frame,
    authentication and association included, keeps its header only, so no authentication body reaches the file.
    Control frames carry no body and are kept. Data frames keep their header only, and a data frame carrying
    EAPOL (the key exchange, where the PMKID and handshake live) is dropped entirely, A-MSDU and 802.11s mesh
    data frames included; one too short to tell is dropped too. Anything malformed, or of
    the reserved or extension type, is dropped."""
    if len(frame) < 10:
        return None
    fc0, fc1 = frame[0], frame[1]
    if fc0 & 3:
        return None
    ftype, sub = (fc0 >> 2) & 3, fc0 >> 4
    if ftype == 1:
        return bytes(frame)
    if ftype == 0:
        if len(frame) < 24:
            return None
        if sub in _KEEP_WHOLE:
            return bytes(frame)
        if sub in _KEEP_REASON:
            return bytes(frame[:26])
        return bytes(frame[:24])
    if ftype == 2:
        qos = bool(sub & 8)
        qos_at = 24 + (6 if fc1 & 3 == 3 else 0)
        hdr = qos_at + (2 if qos else 0) + (4 if qos and fc1 & 0x80 else 0)
        if len(frame) < hdr:
            return None
        amsdu = qos and bool(frame[qos_at] & 0x80)              # A-MSDU present
        mesh = qos and bool(frame[qos_at + 1] & 0x01)           # 802.11s mesh control present
        if not fc1 & 0x40 and _carries_eapol(frame, hdr, amsdu, mesh):
            return None
        return bytes(frame[:hdr])
    return None


PCAP_FILE_CAP = 512 * 1024 * 1024        # a single survey capture stops growing here
PCAP_FREE_RESERVE = 200 * 1024 * 1024    # and stops while the disk's free space would fall below this


def capture_room(written: int, add: int, free: int | None, cap: int | None = PCAP_FILE_CAP,
                 reserve: int = PCAP_FREE_RESERVE) -> bool:
    """True when `add` more bytes may be written to a capture: it stays within the byte `cap`, and the disk keeps
    at least `reserve` free afterwards. `free` None means the free space is unknown, so only the cap is checked;
    `cap` None means no byte cap. This is how a timed survey stops recording cleanly, keeping the valid capture
    already written, rather than filling the card."""
    if cap is not None and written + add > cap:
        return False
    if free is not None and reserve and free - add < reserve:
        return False
    return True


class PcapWriter:
    """A classic pcap file of radiotap frames, created private to the user (mode 0600). What is kept of each frame
    is decided by capture_keep: no data payload, no EAPOL frame and no authentication body is ever written.

    The capture is bounded: once it reaches its byte cap, or the disk's free space would fall below the reserve,
    nothing more is written and the file already on disk stays a whole, valid capture (`full` is then True)."""

    SNAPLEN = 4096

    def __init__(self, path: str | os.PathLike[str], owner: pwd.struct_passwd | None = None, dir_fd: int | None = None,
                 cap: int | None = PCAP_FILE_CAP, reserve: int = PCAP_FREE_RESERVE) -> None:
        self.fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
        if owner:
            try:
                os.chown(self.fd, owner.pw_uid, owner.pw_gid)
            except OSError:
                pass
        header = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, self.SNAPLEN, 127)
        os.write(self.fd, header)
        self.cap, self.reserve, self.written, self.full = cap, reserve, len(header), False

    def _free(self) -> int | None:
        """Bytes free on the filesystem this capture is on, or None when it cannot be read."""
        try:
            st = os.fstatvfs(self.fd)
            return st.f_bavail * st.f_frsize
        except OSError:
            return None

    def write(self, raw: bytes, now: float) -> bool:
        """Write what capture_keep allows of one radiotap frame. A frame whose radiotap header cannot be read is
        not written at all, and nothing is written once the capture is full. Returns True if anything was
        written."""
        if self.full:
            return False
        fields = radiotap_fields(raw)
        if not fields:
            return False
        kept = capture_keep(raw[fields[2]:])
        if kept is None:
            return False
        out = (bytes(raw[:fields[2]]) + kept)[:self.SNAPLEN]
        packet = struct.pack("<IIII", int(now), int((now % 1) * 1e6), len(out), len(raw)) + out
        if not capture_room(self.written, len(packet), self._free(), self.cap, self.reserve):
            self.full = True                 # stop cleanly: the frames already written stay a valid capture
            return False
        os.write(self.fd, packet)
        self.written += len(packet)
        return True

    def close(self) -> None:
        os.close(self.fd)


def _survey_owner() -> pwd.struct_passwd | None:
    """The user who ran sudo, so a capture file ends up in their own folder and belongs to them."""
    name = os.environ.get("SUDO_USER")
    if not name or os.geteuid() != 0:
        return None
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def capture_folder_fd(folder: str | os.PathLike[str], owner: pwd.struct_passwd | None = None) -> int:
    """Open the capture folder, making it if need be, and return it as an open folder for files to be created in.

    Root makes this folder inside the calling user's home. Changing its owner by name would follow a link put
    there in its place and hand some other folder to that user, so the folder is opened without following links,
    must be a real folder, and its owner is changed through the open folder: only when root has just made it.
    A folder that belongs to anyone else is refused."""
    made = False
    try:
        os.mkdir(folder, 0o700)
        made = True
    except FileExistsError:
        pass
    dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        st = os.fstat(dfd)
        want = owner.pw_uid if owner else os.geteuid()
        if owner and made and st.st_uid == os.geteuid() and st.st_uid != want:
            os.fchown(dfd, owner.pw_uid, owner.pw_gid)
            st = os.fstat(dfd)
        if st.st_uid != want or stat.S_IMODE(st.st_mode) & 0o022:
            raise OSError(f"{folder} is not a private folder of the user, so no capture is saved there.")
    except BaseException:
        os.close(dfd)
        raise
    return dfd


def survey_run(iface: str, band: str, seconds: float, emit: Callable[[SurveySnapshot], object], pcap: bool = False) -> None:
    import signal
    if os.geteuid() != 0:
        raise OSError("Surveying needs root: run it as 'sudo aiov2_ctl --wifi-survey'.")
    monitor_check(iface)
    channels = list(SURVEY_BANDS[band])
    owner = _survey_owner()
    writer, survey = None, Survey()
    if pcap:
        home = owner.pw_dir if owner else os.path.expanduser("~")
        folder = str(Path(home) / "aiov2-captures")
        dfd = capture_folder_fd(folder, owner)
        try:
            writer = PcapWriter(time.strftime("survey-%Y%m%d-%H%M%S.pcap"), owner, dir_fd=dfd)
        finally:
            os.close(dfd)

    def stop(_sig: int, _frm: object) -> NoReturn:
        raise KeyboardInterrupt
    old = signal.signal(signal.SIGTERM, stop)
    sock = None
    try:
        sock = monitor_setup(iface, channels[0])
        iw = _tool("iw")
        # The channel the radio is really on, and since when. Time is credited to it only: a channel change
        # that fails leaves the radio where it was, so that time belongs to the old channel.
        tuned, tuned_at = channels[0], time.monotonic()
        index, hop_at, report_at = 0, time.monotonic() + SURVEY_DWELL, time.monotonic() + SURVEY_EVERY
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                raw = sock.recv(4096)
                survey.see(raw, time.time())
                if writer:
                    was_full = writer.full
                    writer.write(raw, time.time())
                    if writer.full and not was_full:
                        print("Capture full: the file reached its limit or the disk is low; recording stopped, "
                              "the survey keeps running.", file=sys.stderr, flush=True)
            except socket.timeout:
                pass
            now = time.monotonic()
            if now >= hop_at and len(channels) > 1:
                survey.listened(tuned, now - tuned_at)
                tuned_at = now
                for _ in range(len(channels)):
                    index = (index + 1) % len(channels)
                    try:
                        _monitor_cmd(iw, "dev", iface, "set", "channel", str(channels[index]))
                        tuned, tuned_at = channels[index], time.monotonic()
                        break
                    except subprocess.CalledProcessError:
                        channels.pop(index)         # this radio or region cannot use it: it gets no time
                        if not channels:
                            raise OSError("The radio accepted none of the channels.")
                        # step back one, so the next pass tries the channel that followed it rather than skipping it
                        index = (index - 1) % len(channels)
                hop_at = now + SURVEY_DWELL
            if now >= report_at:
                now = time.monotonic()
                survey.listened(tuned, now - tuned_at)
                tuned_at = now
                emit(survey.snapshot(time.time(), channels[index] if channels else None))
                report_at = now + SURVEY_EVERY
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        raise OSError(f"Could not set {iface} up for surveying: {(exc.stderr or '').strip() or exc}")
    finally:
        if sock:
            sock.close()
        if writer:
            writer.close()
        monitor_restore(iface)
        signal.signal(signal.SIGTERM, old)


def survey_command(args: Iterable[str]) -> int:
    usage = (
        "Usage: aiov2_ctl --wifi-survey [--iface wlan1] [--band 2g|5g|all] [--seconds 3600] [--pcap] [--json]   (passive, needs root)\n"
        "Hops between channels and lists the access points, stations, probe requests, deauthentication floods and\n"
        "channel use it hears. --pcap also saves a capture (data frames header only, no EAPOL or authentication bodies) under ~/aiov2-captures.\n"
        "Never transmits; the radio is returned to normal when it stops."
    )
    args = list(args)
    as_json, pcap = "--json" in args, "--pcap" in args
    args = [a for a in args if a not in ("--json", "--pcap")]
    opts = {"--iface": MONITOR_IFACE, "--band": "all", "--seconds": str(MONITOR_SECONDS)}
    while args:
        if args[0] not in opts or len(args) < 2:
            print(usage)
            return 1
        opts[args[0]] = args[1]
        del args[:2]
    try:
        seconds = float(opts["--seconds"])
    except ValueError:
        print(usage)
        return 1
    if opts["--band"] not in SURVEY_BANDS or not 1 <= seconds <= MONITOR_SECONDS or not _IFACE_RE.match(opts["--iface"]):
        print(usage)
        return 1

    def emit(snap: SurveySnapshot) -> None:
        if as_json:
            print(json.dumps(snap), flush=True)
        else:
            print(f"ch {snap['channel']}: {len(snap['aps'])} access points, {len(snap['stations'])} stations, "
                  f"{len(snap['probes'])} probing, {len(snap['deauth'])} deauth floods", flush=True)
    try:
        survey_run(opts["--iface"], opts["--band"], seconds, emit, pcap)
        return 0
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


# ---- Passive Bluetooth scan ------------------------------------------------------------------------------------
# Lists the Bluetooth Low Energy devices advertising nearby. The controller is put into PASSIVE scanning: it only
# receives the advertisements devices broadcast anyway. It never sends a scan request, never connects, never pairs
# and never advertises. Needs root for the raw HCI socket; scanning is always switched off again when it stops.
BT_ADAPTER = "hci1"                      # the internal USB card's Bluetooth radio
BT_SECONDS = 600
_BT_ADAPTER_RE = re.compile(r"^hci[0-9]$")
BT_OP_SCAN_PARAMS, BT_OP_SCAN_ENABLE = 0x200B, 0x200C                # legacy LE scanning
BT_OP_EXT_SCAN_PARAMS, BT_OP_EXT_SCAN_ENABLE = 0x2041, 0x2042        # extended (Bluetooth 5) LE scanning
BT_SCAN_PASSIVE = 0x00                   # the scan type that sends nothing. 0x01 (active) is never used here.
BT_INTERVAL, BT_WINDOW = 0x0060, 0x0030  # listen 30 ms in every 60: the card shares its antenna time with Wi-Fi
BT_STATUS_DISALLOWED = 0x0C
BT_KEEP_BYTES = 27                       # at most this much of manufacturer or service data is kept, as hex


BT_ADV_HISTORY = 8                       # newest distinct passive reports per device


BT_ADV_BYTES = 229                       # 255 HCI event bytes less subevent, count and 24-byte extended header

# Company identifiers from the Bluetooth SIG's assigned numbers: only well known ones, the rest show as a number.
BT_COMPANIES = {
    0x0002: "Intel", 0x0003: "IBM", 0x0006: "Microsoft", 0x000A: "Qualcomm (CSR)", 0x000D: "Texas Instruments",
    0x000F: "Broadcom", 0x001D: "Qualcomm", 0x0030: "STMicroelectronics", 0x0046: "MediaTek", 0x004C: "Apple",
    0x0059: "Nordic Semiconductor", 0x0075: "Samsung", 0x0087: "Garmin", 0x009E: "Bose", 0x00C4: "LG Electronics",
    0x00E0: "Google", 0x012D: "Sony", 0x0131: "Cypress", 0x0157: "Huami", 0x0171: "Amazon", 0x02E5: "Espressif",
    0x038F: "Xiaomi", 0x0499: "Ruuvi",
}
# 16 bit service numbers a device may list, again only well known ones.
BT_SERVICES = {
    0x1802: "immediate alert", 0x1803: "link loss", 0x1805: "current time", 0x1809: "thermometer",
    0x180A: "device information", 0x180D: "heart rate", 0x180F: "battery", 0x1810: "blood pressure",
    0x1812: "keyboard or mouse", 0x1816: "cycling speed", 0x1818: "cycling power", 0x181A: "environment sensor",
    0x181D: "weight scale", 0x1826: "fitness machine", 0xFD6F: "exposure notification", 0xFE2C: "Google Fast Pair",
    0xFEAA: "Eddystone beacon", 0xFEED: "Tile tracker",
}


def bt_cmd(opcode: int, params: bytes = b"") -> bytes:
    """One HCI command packet."""
    return struct.pack("<BHB", 0x01, opcode, len(params)) + params


def bt_scan_commands(extended: bool, enable: bool) -> list[bytes]:
    """The (parameters, enable) command packets for passive scanning, or just the one that switches it off."""
    if extended:
        on = bt_cmd(BT_OP_EXT_SCAN_ENABLE, struct.pack("<BBHH", 1 if enable else 0, 0, 0, 0))
        params = bt_cmd(BT_OP_EXT_SCAN_PARAMS,
                        struct.pack("<BBB", 0x00, 0x00, 0x01) + struct.pack("<BHH", BT_SCAN_PASSIVE, BT_INTERVAL, BT_WINDOW))
    else:
        on = bt_cmd(BT_OP_SCAN_ENABLE, struct.pack("<BB", 1 if enable else 0, 0))
        params = bt_cmd(BT_OP_SCAN_PARAMS, struct.pack("<BHHBB", BT_SCAN_PASSIVE, BT_INTERVAL, BT_WINDOW, 0x00, 0x00))
    return [params, on] if enable else [on]


def bt_addr(raw: bytes | bytearray) -> str:
    """A Bluetooth address as text. On the wire it is sent last byte first."""
    return ":".join(f"{b:02x}" for b in reversed(raw))


def bt_addr_kind(addr_type: int, addr: str) -> str:
    """What sort of address this is. Most phones and wearables use a private address that changes every few
    minutes, so the same device shows up again under a new one; only a public address names its maker."""
    if addr_type in (0x00, 0x02):
        return "public"
    top = int(addr[:2], 16) >> 6
    return {0b11: "random (fixed)", 0b01: "private (changes)", 0b00: "private (changes)"}.get(top, "random")


class BtAdvertisement(TypedDict, total=False):
    name: str
    company: int
    mfr_data: dict[str, str]
    services: list[int]
    service_data: dict[str, str]
    broadcast_name: str
    tx_power: int
    flags: int


class BtReport(BtAdvertisement):
    addr: str
    kind: str
    connectable: NotRequired[bool]
    rssi: NotRequired[int | None]
    raw: NotRequired[str]
    advert_hex: NotRequired[str]
    scan_rsp: NotRequired[bool]


def bt_parse_ad(data: bytes | bytearray) -> BtAdvertisement:
    """The fields of one advertisement: {'name', 'company', 'mfr_data', 'services', 'service_data', 'tx_power',
    'flags'}; only what was sent. mfr_data and service_data keep the bytes that were already received (as hex,
    keyed by company or service number as 4 hex digits) so the app can recognise known kinds of device."""
    out, i = {}, 0
    while i + 1 < len(data):
        length = data[i]
        if length == 0 or i + 1 + length > len(data):
            break
        kind, body = data[i + 1], data[i + 2:i + 1 + length]
        if kind in (0x08, 0x09):                                          # shortened or complete local name
            name = body.decode("utf-8", "replace").strip("\x00").strip()
            if name and (kind == 0x09 or "name" not in out):
                out["name"] = "".join(c for c in name if c.isprintable())[:40]
        elif kind == 0xFF and len(body) >= 2:                             # manufacturer data: who made it
            out["company"] = struct.unpack_from("<H", body)[0]
            out.setdefault("mfr_data", {})[f"{out['company']:04x}"] = body[2:2 + BT_KEEP_BYTES].hex()
        elif kind in (0x02, 0x03):                                        # 16 bit service numbers
            out.setdefault("services", [])
            out["services"] += [struct.unpack_from("<H", body, j)[0] for j in range(0, len(body) - 1, 2)]
        elif kind == 0x16 and len(body) >= 2:                             # service data starts with its service
            number = struct.unpack_from("<H", body)[0]
            out.setdefault("services", []).append(number)
            # Audio announcements (BASE and public metadata) often outgrow the legacy 27-byte field.
            limit = BT_ADV_BYTES if number in (0x1851, 0x1856) else BT_KEEP_BYTES
            out.setdefault("service_data", {})[f"{number:04x}"] = body[2:2 + limit].hex()
        elif kind == 0x30 and body:
            out["broadcast_name"] = "".join(c for c in body.decode("utf-8", "replace") if c.isprintable())
        elif kind == 0x0A and len(body) == 1:
            out["tx_power"] = struct.unpack("<b", body)[0]
        elif kind == 0x01 and body:
            out["flags"] = body[0]
        i += 1 + length
    if "services" in out:
        out["services"] = sorted(set(out["services"]))
    return out


def _bt_rssi(value: int) -> int | None:
    return value if -127 <= value <= 20 else None                        # 127 means "no reading"


def bt_legacy_reports(params: bytes | bytearray) -> list[BtReport]:
    """The reports in an LE Advertising Report event (everything after its subevent byte)."""
    out, i = [], 1
    for _ in range(params[0] if params else 0):
        if i + 9 > len(params):
            break
        event_type, addr_type, raw = params[i], params[i + 1], params[i + 2:i + 8]
        n = params[i + 8]
        if i + 9 + n + 1 > len(params):
            break
        data = params[i + 9:i + 9 + n]
        rssi = struct.unpack_from("<b", params, i + 9 + n)[0]
        addr = bt_addr(raw)
        out.append({"addr": addr, "kind": bt_addr_kind(addr_type, addr), "connectable": event_type in (0x00, 0x01),
                    "rssi": _bt_rssi(rssi), "raw": bytes(data[:BT_ADV_BYTES]).hex(), "scan_rsp": event_type == 0x04,
                    **bt_parse_ad(data)})
        i += 10 + n
    return out


def bt_ext_reports(params: bytes | bytearray) -> list[BtReport]:
    """The reports in an LE Extended Advertising Report event (everything after its subevent byte)."""
    out, i = [], 1
    for _ in range(params[0] if params else 0):
        if i + 24 > len(params):
            break
        event_type = struct.unpack_from("<H", params, i)[0]
        addr_type, raw = params[i + 2], params[i + 3:i + 9]
        rssi = struct.unpack_from("<b", params, i + 13)[0]
        n = params[i + 23]
        if i + 24 + n > len(params):
            break
        data = params[i + 24:i + 24 + n]
        addr = bt_addr(raw)
        out.append({"addr": addr, "kind": bt_addr_kind(addr_type, addr), "connectable": bool(event_type & 0x01),
                    "rssi": _bt_rssi(rssi), "raw": bytes(data[:BT_ADV_BYTES]).hex(), "scan_rsp": bool(event_type & 0x08),
                    **bt_parse_ad(data)})
        i += 24 + n
    return out


BtEvent = tuple[Literal["reports"], list[BtReport]] | tuple[Literal["done"], int, int]


def bt_event(packet: bytes | bytearray) -> BtEvent | None:
    """What one packet from the controller says: ('reports', [...]), ('done', opcode, status) or None."""
    if len(packet) < 3 or packet[0] != 0x04:
        return None
    code, body = packet[1], packet[3:3 + packet[2]]
    if code == 0x3E and body:                                             # LE meta event
        if body[0] == 0x02:
            return ("reports", bt_legacy_reports(body[1:]))
        if body[0] == 0x0D:
            return ("reports", bt_ext_reports(body[1:]))
    elif code == 0x0E and len(body) >= 4:                                 # command complete
        return ("done", struct.unpack_from("<H", body, 1)[0], body[3])
    elif code == 0x0F and len(body) >= 4:                                 # command status
        return ("done", struct.unpack_from("<H", body, 2)[0], body[0])
    return None


class BtDeviceRow(TypedDict):
    addr: str
    kind: str
    name: str
    maker: str
    services: list[str]
    mfr_data: dict[str, str]
    service_uuids: list[str]
    service_data: dict[str, str]
    connectable: bool
    rssi: int | None
    best: int | None
    count: int
    first: float
    last: float
    rssi_at: NotRequired[float]
    broadcast_name: NotRequired[str]
    advertisements: NotRequired[list[str]]
    adv: NotRequired[str]
    adv_len: NotRequired[int]


class BtSnapshot(TypedDict):
    t: float
    adapter: str
    mode: str
    devices: list[BtDeviceRow]


class BtNameTables(TypedDict):
    about: str
    co: dict[str, str]
    svc: dict[str, str]
    svc128: dict[str, str]


BtNames = tuple[ModuleType, BtNameTables]


class BtScan:
    """Every device heard so far, by address."""

    def __init__(self, vendor: Callable[[str], str] | None = None, names: BtNames | Literal[False] | None = None) -> None:
        self.devices = {}
        self._raw = {}                                                    # addr -> [latest advert hex, latest scan response hex]
        self.vendor = vendor or (lambda mac: "")
        self._names = names            # (btnames module, its loaded tables), or False when unavailable

    def names(self) -> BtNames | None:
        """The bundled SIG name tables, loaded once per scan on first use; None when ops_agent.btnames or its
        data cannot be had, so the short BT_COMPANIES and BT_SERVICES lists name what they can."""
        if self._names is None:
            self._names = False
            try:
                from .status import _ops_agent_module
                mod = _ops_agent_module("btnames")
                if mod is not None:
                    tables = mod.load()
                    if tables.get("co") or tables.get("svc"):
                        self._names = (mod, tables)
            except Exception:
                self._names = False
        return self._names or None

    def maker_name(self, cid: int) -> str:
        nt = self.names()
        if nt:
            try:
                mod, tables = nt
                return (mod.short_company(cid, overrides=BT_COMPANIES, tables=tables)
                        or mod.company(cid, overrides=BT_COMPANIES, tables=tables))
            except Exception:
                pass
        return BT_COMPANIES.get(cid, f"company 0x{cid:04x}")

    def service_name(self, number: int) -> str:
        nt = self.names()
        if nt:
            try:
                mod, tables = nt
                return mod.service(number, overrides=BT_SERVICES, tables=tables)
            except Exception:
                pass
        return BT_SERVICES.get(number, f"0x{number:04x}")

    def add(self, report: BtReport, now: float) -> BtDeviceRow:
        dev = self.devices.setdefault(report["addr"], {
            "addr": report["addr"], "kind": report["kind"], "name": "", "maker": "", "services": [],
            "mfr_data": {}, "service_uuids": [], "service_data": {}, "connectable": False, "rssi": None, "best": None, "count": 0, "first": now, "last": now})
        dev["count"] += 1
        dev["last"] = now
        dev["connectable"] = dev["connectable"] or bool(report.get("connectable"))
        if report.get("name"):
            dev["name"] = report["name"]
        if report.get("rssi") is not None:
            dev["rssi_at"] = now
            dev["rssi"] = report["rssi"]
            dev["best"] = report["rssi"] if dev["best"] is None else max(dev["best"], report["rssi"])
        if report.get("company") is not None:  # an explicit ID supersedes the address vendor
            dev["maker"] = self.maker_name(report["company"])
        if not dev["maker"] and dev["kind"] == "public":
            dev["maker"] = self.vendor(dev["addr"])
        for number in report.get("services", []):
            label = self.service_name(number)
            if label not in dev["services"]:
                dev["services"].append(label)
            if f"{number:04x}" not in dev["service_uuids"]:
                dev["service_uuids"].append(f"{number:04x}")
        dev["mfr_data"].update(report.get("mfr_data") or {})            # the latest bytes each company sent
        data = dict(report.get("service_data") or {})
        # Names, encryption and quality belong to a single announcement, not to the address.
        if "1852" in data or "1851" in data:
            for uuid in ("1851", "1852", "1856"):
                dev["service_data"].pop(uuid, None)
            dev.pop("broadcast_name", None)
            if report.get("broadcast_name"):
                dev["broadcast_name"] = report["broadcast_name"]
        else:
            data.pop("1856", None)  # no broadcast ID to associate with the metadata
        dev["service_data"].update(data)
        raw = report.get("raw", report.get("advert_hex"))
        if isinstance(raw, str):                                          # the latest raw AD bytes, overwritten each report
            parts = self._raw.setdefault(report["addr"], ["", ""])
            parts[1 if report.get("scan_rsp") else 0] = raw[:2 * BT_ADV_BYTES]
            packet = parts[1 if report.get("scan_rsp") else 0]
            if packet:
                recent = dev.setdefault("advertisements", [])
                if packet in recent:
                    recent.remove(packet)
                recent.insert(0, packet)
                del recent[BT_ADV_HISTORY:]
            dev["adv"] = parts[0] + parts[1]
            dev["adv_len"] = len(parts[0]) // 2  # never parse an AD structure across the response boundary
        return dev

    def snapshot(self, now: float, adapter: str, mode: str) -> BtSnapshot:
        rows = sorted(self.devices.values(), key=lambda d: (-(d["rssi"] if d["rssi"] is not None else -999), d["addr"]))
        return {"t": round(now, 1), "adapter": adapter, "mode": mode, "devices": [dict(d, services=list(d["services"]), mfr_data=dict(d["mfr_data"]),
                                          service_uuids=list(d["service_uuids"]),
                                          service_data=dict(d["service_data"]),
                                          advertisements=list(d.get("advertisements", ()))) for d in rows]}


def _bt_wait(sock: socket.socket, opcode: int, timeout: float = 2.0) -> int | None:
    """The status the controller gives for one command, feeding nothing else on. None if it never answers."""
    import select
    end = time.time() + timeout
    while time.time() < end:
        ready, _, _ = select.select([sock], [], [], max(0.0, end - time.time()))
        if not ready:
            break
        ev = bt_event(sock.recv(1024))
        if ev and ev[0] == "done" and ev[1] == opcode:
            return ev[2]
    return None


def _bt_send(sock: socket.socket, packet: bytes) -> int | None:
    sock.send(packet)
    return _bt_wait(sock, struct.unpack_from("<H", packet, 1)[0])


BT_PHONE_LOCK = "/run/digitalis/phone-bluetooth.lock"


BT_SCAN_BUSY_PATH = "/run/digitalis/bt-scan.busy"


class BtScanBusy:
    """While a scan runs, a marker on tmpfs holding our pid: the iPhone tether keeper (ops_agent.phone_link)
    sees it and leaves the radio alone. Removed when the scan ends; a crash leaves a pid that is gone, which
    the keeper ignores, and a reboot clears it anyway."""

    def __init__(self, path: str | os.PathLike[str] = BT_SCAN_BUSY_PATH) -> None:
        self.path = path
        self.made = False

    def __enter__(self) -> Self:
        try:
            # A bare filename used to fail before creation. Never put a marker in the cwd by accident.
            if not os.path.dirname(self.path) or os.fspath(self.path).endswith(os.sep):
                return self
            marker = Path(self.path)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(f"{os.getpid()}\n")
            self.made = True
        except OSError:
            pass                                    # a scan still runs without the marker; the keeper just won't yield
        return self

    def __exit__(self, *_exc: object) -> Literal[False]:
        if self.made:
            try:
                Path(self.path).unlink()
            except OSError:
                pass
        return False


def bt_scan_run(adapter: str, seconds: float, emit: Callable[[BtSnapshot], object]) -> None:
    if os.geteuid() != 0:
        raise OSError("Bluetooth scanning needs root: run it as 'sudo aiov2_ctl --bt-scan'.")
    import fcntl
    Path(BT_PHONE_LOCK).parent.mkdir(parents=True, exist_ok=True)
    with open(BT_PHONE_LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with BtScanBusy():
            return _bt_scan_patient(adapter, seconds, emit)


BT_RESET_ERRORS = (errno.EPIPE, errno.ENODEV, errno.ENETDOWN, errno.ENETRESET)
BT_RESET_WAITS = (4, 3, 4)      # seconds. The internal card takes about three to come back


def _bt_scan_patient(adapter: str, seconds: float, emit: Callable[[BtSnapshot], object]) -> None:
    """After a long rest the internal card (MT7921) can miss its first command, and the kernel then resets it. A scan
    that ends that way before it has reported anything is started again once the card is back."""
    import signal

    def stop(_sig: int, _frm: object) -> NoReturn:
        raise KeyboardInterrupt
    heard = False

    def passed_on(snap: BtSnapshot) -> object:
        nonlocal heard
        heard = True
        return emit(snap)
    old = signal.signal(signal.SIGTERM, stop)
    try:
        for wait in (*BT_RESET_WAITS, None):
            try:
                return _bt_scan_run(adapter, seconds, passed_on)
            except OSError as exc:
                if heard or wait is None or exc.errno not in BT_RESET_ERRORS:
                    raise
            time.sleep(wait)
            for _ in range(10):
                if os.path.isdir(f"/sys/class/bluetooth/{adapter}"):
                    break
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, old)


def _bt_scan_run(adapter: str, seconds: float, emit: Callable[[BtSnapshot], object]) -> None:
    import select
    import signal
    import socket
    if not all(hasattr(socket, name) for name in ("AF_BLUETOOTH", "BTPROTO_HCI", "SOL_HCI", "HCI_FILTER")):
        raise OSError("This Python has no Bluetooth socket support.")
    if not os.path.isdir(f"/sys/class/bluetooth/{adapter}"):
        raise OSError(f"No Bluetooth adapter {adapter}. The internal card needs the USB rail on.")

    def stop(_sig: int, _frm: object) -> NoReturn:
        raise KeyboardInterrupt
    old = signal.signal(signal.SIGTERM, stop)
    sock, mode = None, None
    scan = BtScan(oui_vendor)
    try:
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        sock.bind((int(adapter[3:]),))
        # every event packet, nothing else. The kernel wants the whole 16 byte filter, padding included.
        sock.setsockopt(socket.SOL_HCI, socket.HCI_FILTER, struct.pack("<IIIHH", 1 << 0x04, 0xFFFFFFFF, 0xFFFFFFFF, 0, 0))
        status = None
        for extended in (True, False):                                    # Bluetooth 5 cards want the extended form
            status = None
            for packet in bt_scan_commands(extended, True):
                status = _bt_send(sock, packet)
                if status != 0:
                    break
            if status == 0:
                mode = "extended" if extended else "legacy"
                break
        if mode is None:
            if status == BT_STATUS_DISALLOWED:
                raise OSError(f"{adapter} is busy: something else is scanning or connecting with it. Stop that and try again.")
            raise OSError(f"{adapter} would not start a passive scan" + (f" (status 0x{status:02x})." if status is not None
                                                                         else ": no answer. Is Bluetooth switched on?"))
        end, last = time.time() + seconds, 0.0
        while time.time() < end:
            ready, _, _ = select.select([sock], [], [], 0.5)
            now = time.time()
            if ready:
                ev = bt_event(sock.recv(2048))
                if ev and ev[0] == "reports":
                    for report in ev[1]:
                        scan.add(report, now)
            if now - last >= 2.0:
                last = now
                emit(scan.snapshot(now, adapter, mode))
        emit(scan.snapshot(time.time(), adapter, mode))
    except KeyboardInterrupt:
        pass
    finally:
        if sock is not None:
            if mode is not None:
                try:                                                      # always leave the radio not scanning
                    for packet in bt_scan_commands(mode == "extended", False):
                        _bt_send(sock, packet)
                except OSError:
                    pass
            sock.close()
        signal.signal(signal.SIGTERM, old)


def bt_command(args: Iterable[str]) -> int:
    usage = (
        "Usage: aiov2_ctl --bt-scan [--adapter hci1] [--seconds 30] [--json]   (passive, needs root)\n"
        "Lists the Bluetooth Low Energy devices advertising nearby: name, address, maker and signal strength.\n"
        "Passive scanning only: it listens to what devices broadcast and never sends a scan request, connects, pairs\n"
        "or advertises. Scanning is switched off again when it stops."
    )
    args = list(args)
    as_json = "--json" in args
    args = [a for a in args if a != "--json"]
    opts = {"--adapter": BT_ADAPTER, "--seconds": "30"}
    while args:
        if args[0] not in opts or len(args) < 2:
            print(usage)
            return 1
        opts[args[0]] = args[1]
        del args[:2]
    try:
        seconds = float(opts["--seconds"])
    except ValueError:
        print(usage)
        return 1
    if not _BT_ADAPTER_RE.match(opts["--adapter"]) or not 1 <= seconds <= BT_SECONDS:
        print(usage)
        return 1
    final = {}

    def emit(snap: BtSnapshot) -> None:
        final.clear()
        final.update(snap)
        if as_json:
            print(json.dumps(snap), flush=True)
    try:
        bt_scan_run(opts["--adapter"], seconds, emit)
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if not as_json:
        devices = final.get("devices", [])
        print(f"{len(devices)} Bluetooth devices heard on {opts['--adapter']} ({final.get('mode', 'no')} passive scan):")
        for d in devices:
            signal_text = f"{d['rssi']} dBm" if d["rssi"] is not None else "-"
            print(f"  {d['addr']}  {signal_text:>8}  {d['kind']:<17}  {d['name'] or '-'}"
                  + (f"  [{d['maker']}]" if d["maker"] else "") + (f"  {', '.join(d['services'])}" if d["services"] else ""))
    return 0
