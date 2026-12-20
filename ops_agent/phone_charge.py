# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""iPhone USB charge control: how much power the kit offers an Apple device on its USB port.

Ported and adapted from Spectral's bin/digi-phone-charge. Three things happen here:

* ``status``   which Apple device is on USB, and whether the kit itself is on its charger;
* ``off``      tell the phone the port gives no charging power (the USB tether keeps working);
* ``on``       the normal USB amount again (500 mA, as when it was first plugged in).

Apple's accessory power request is a USB vendor control transfer to the device: bmRequestType 0x40,
bRequest 0x40, wValue = the port's power in mA (0, 100 or 500), wIndex = extra power in mA. This is the
same request Linux's apple-mfi-fastcharge driver and ipad_charge send. Unplugging the phone also brings
back the normal amount. Opening the phone's USB device needs root.

Everything here is pure logic over a sysfs tree and an injected runner that performs the one control
transfer, so it is testable without a screen, a dongle or a phone. Nothing here opens a radio and nothing
is sent on any network. One line is logged per change, with no serial numbers.
"""

import ctypes
import contextlib
import fcntl
import signal
import stat
import glob
import json
import os
import time
import tempfile

APPLE_VID = 0x05AC                       # Apple's USB vendor id
PHONE_PID_LOW = 0x1200                   # iPhone/iPad product ids sit in this range
PHONE_PID_HIGH = 0x12FF
USB_REQUEST_TYPE = 0x40                  # bmRequestType: vendor request, host to device
USB_REQUEST = 0x40                       # bRequest: the Apple accessory power request
PORT_POWER_OFF_MA = 0                    # wValue for "no charging power"
PORT_POWER_ON_MA = 500                   # wValue for the normal USB amount
EXTRA_POWER_MA = 0                       # wIndex: no extra power beyond the port figure
REQUEST_TIMEOUT_MS = 2000

LOG = "/var/log/digitalis/phone-charge.log"
SYSFS_USB = "/sys/bus/usb/devices"
SYSFS_POWER = "/sys/class/power_supply"

MODES = ("status", "off", "on")
STATE = "/run/digitalis/phone-charge.json"
LOCK = "/run/digitalis/phone-charge.lock"
DEFAULT_BELOW = 30                       # cut charging below this kit battery per cent
HYSTERESIS = 5                           # charging returns only at below + this, so it does not flap
BELOW_MIN, BELOW_MAX = 5, 95
PREF_KEY = "phone_charge_below"          # the threshold's key in ops_agent.preferences


# ---- pure logic ----

def is_apple_phone(vid, pid):
    """True when a USB vendor/product id is an Apple phone or tablet."""
    return vid == APPLE_VID and PHONE_PID_LOW <= pid <= PHONE_PID_HIGH


def charge_values(mode):
    """(wValue, wIndex) for the control transfer, or None when the mode does not set charge.

    ``off`` offers no charging power; ``on`` offers the normal 500 mA. ``status`` sets nothing.
    """
    if mode == "off":
        return PORT_POWER_OFF_MA, EXTRA_POWER_MA
    if mode == "on":
        return PORT_POWER_ON_MA, EXTRA_POWER_MA
    return None


def auto_mode(battery_pct, below_pct, on_mains, current=None):
    """'off' or 'on' for the auto rule. Pure.

    On the charger, or with the battery level unknown, the phone gets its normal power. On battery, charging is
    cut once the level is under ``below_pct`` and only comes back at ``below_pct + HYSTERESIS`` or more, so a
    level sitting on the line does not flip the port every run. ``current`` is the mode last sent (or None).
    """
    if on_mains or battery_pct is None:
        return "on"
    if current == "off":
        return "off" if battery_pct < below_pct + HYSTERESIS else "on"
    return "off" if battery_pct < below_pct else "on"


def clamp_below(value, default=DEFAULT_BELOW):
    """A threshold forced to a whole number within BELOW_MIN..BELOW_MAX; junk reads as the default."""
    # Match the desktop integer schema in the standalone service. A JSON
    # boolean is not a threshold and must not turn into the 5% minimum.
    if isinstance(value, bool):
        return default
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):
        try:
            n = int(float(value))
        except (TypeError, ValueError, OverflowError):
            return default
    return max(BELOW_MIN, min(BELOW_MAX, n))


def load_below(prefs=None):
    if prefs is None:
        try:
            import pwd
            uid = os.getuid()
            if uid == 0 and os.environ.get("SUDO_UID"):
                uid = int(os.environ["SUDO_UID"])
            home = pwd.getpwuid(uid).pw_dir
            config = os.environ.get("XDG_CONFIG_HOME") if uid == os.getuid() else None
            prefs = read_settings(os.path.join(config or os.path.join(home, ".config"), "ops_gui", "settings.json"))
        except (ImportError, KeyError, ValueError, OSError):
            prefs = {}
    legacy = clamp_below(prefs.get(PREF_KEY))
    return clamp_below(prefs.get("iphone_charge_below"), default=legacy)


def _unique_settings(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate setting")
    return values


def read_settings(path):
    """Reject incomplete and ambiguous input before checking desktop opt-ins."""
    limit = 1024 * 1024
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {}
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return {}
        values = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_settings)
        return values if isinstance(values, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def _read(path):
    """The stripped contents of a sysfs file, or None when it cannot be read."""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


# ---- IO over a sysfs tree (root is injectable for tests) ----

def scan_phones(root=SYSFS_USB):
    """Apple phones/tablets on USB, as a list of dicts with name, pid, bus and address.

    Reads idVendor/idProduct from each USB device directory under ``root``. Nothing is opened.
    """
    found = []
    for d in sorted(glob.glob(os.path.join(root, "*"))):
        vid_text = _read(os.path.join(d, "idVendor"))
        pid_text = _read(os.path.join(d, "idProduct"))
        if vid_text is None or pid_text is None:
            continue
        try:
            vid = int(vid_text, 16)
            pid = int(pid_text, 16)
        except ValueError:
            continue
        if not is_apple_phone(vid, pid):
            continue
        bus_text = _read(os.path.join(d, "busnum"))
        dev_text = _read(os.path.join(d, "devnum"))
        try:
            bus = int(bus_text) if bus_text is not None else 0
            address = int(dev_text) if dev_text is not None else 0
        except ValueError:
            bus, address = 0, 0
        found.append({"name": os.path.basename(d), "pid": pid, "bus": bus, "address": address})
    return found


def _kit_supplies(root):
    """Exclude peripherals and absent packs. Some kit drivers omit scope and present."""
    for path in sorted(glob.glob(os.path.join(root, "*"))):
        if _read(os.path.join(path, "scope")) == "Device":
            continue
        if _read(os.path.join(path, "present")) != "0":
            yield path


def on_mains(root=SYSFS_POWER):
    """True when the kit itself is on a mains or USB charger, read from the power-supply tree."""
    for p in _kit_supplies(root):
        kind = _read(os.path.join(p, "type"))
        online = _read(os.path.join(p, "online"))
        if kind in ("Mains", "USB") and online == "1":
            return True
    return False


def battery_pct(root=SYSFS_POWER):
    """The kit battery's charge in per cent from the first Battery supply's capacity, or None."""
    for p in _kit_supplies(root):
        if _read(os.path.join(p, "type")) != "Battery":
            continue
        text = _read(os.path.join(p, "capacity"))
        try:
            pct = int(text)
            if 0 <= pct <= 100:
                return pct
        except (TypeError, ValueError):
            continue
    return None


# ---- the control transfer, through an injectable runner ----

def libusb_request(pid, request_type, request, value, index, timeout=REQUEST_TIMEOUT_MS, *, bus=None, address=None):
    """Send one Apple accessory power control transfer with libusb. Returns a human-readable result.

    This is the default runner. It opens the scanned USB bus/address (root needed), checks the vendor and
    product, and sends a zero-length control transfer. Tests pass their own runner instead and never touch libusb.
    """
    try:
        lib = ctypes.CDLL("libusb-1.0.so.0")
    except OSError:
        return "libusb unavailable; charging unchanged"
    lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p
    lib.libusb_open_device_with_vid_pid.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16]
    lib.libusb_control_transfer.argtypes = [
        ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint16,
        ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint]
    lib.libusb_get_device_list.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))]
    lib.libusb_get_device_list.restype = ctypes.c_ssize_t
    lib.libusb_free_device_list.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
    lib.libusb_get_bus_number.argtypes = [ctypes.c_void_p]
    lib.libusb_get_bus_number.restype = ctypes.c_uint8
    lib.libusb_get_device_address.argtypes = [ctypes.c_void_p]
    lib.libusb_get_device_address.restype = ctypes.c_uint8
    lib.libusb_open.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_close.argtypes = [ctypes.c_void_p]
    lib.libusb_exit.argtypes = [ctypes.c_void_p]
    ctx = ctypes.c_void_p()
    if lib.libusb_init(ctypes.byref(ctx)) != 0:
        return "libusb did not start"
    try:
        if not bus or not address:
            return "USB address unavailable"
        else:
            devices = ctypes.POINTER(ctypes.c_void_p)()
            count = lib.libusb_get_device_list(ctx, ctypes.byref(devices))
            handle = ctypes.c_void_p()
            if count < 0:
                return "could not list USB devices"
            try:
                for i in range(count):
                    device = devices[i]
                    if (lib.libusb_get_bus_number(device), lib.libusb_get_device_address(device)) == (bus, address):
                        # Check the current descriptor in case the phone was unplugged after the scan.
                        descriptor = (ctypes.c_ubyte * 18)()
                        lib.libusb_get_device_descriptor.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                        if lib.libusb_get_device_descriptor(device, descriptor) == 0:
                            vid = descriptor[8] | descriptor[9] << 8
                            product = descriptor[10] | descriptor[11] << 8
                            if (vid, product) == (APPLE_VID, pid):
                                lib.libusb_open(device, ctypes.byref(handle))
                        break
            finally:
                lib.libusb_free_device_list(devices, 1)
        if not handle:
            return "could not open the phone (root needed?)"
        try:
            r = lib.libusb_control_transfer(handle, request_type, request, value, index, None, 0, timeout)
        finally:
            lib.libusb_close(handle)
        return "ok" if r == 0 else "the phone refused (libusb %d)" % r
    finally:
        lib.libusb_exit(ctx)


def log(msg, path=LOG, now=None):
    """Append one timestamped line to the charge log, swallowing any write error."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write("%s %s\n" % (stamp, msg))
    except OSError:
        pass


class Charger:
    """Offers or withdraws USB charging power for the Apple devices on a sysfs tree.

    The one USB control transfer goes through ``runner`` (default libusb_request), which tests replace.
    """

    def __init__(self, runner=libusb_request, usb_root=SYSFS_USB, power_root=SYSFS_POWER,
                 log_path=LOG, logger=None, state_path=None):
        self.runner = runner
        self.state_path = state_path if state_path is not None else (STATE if runner is libusb_request else None)
        self.usb_root = usb_root
        self.power_root = power_root
        self.log_path = log_path
        self._logger = logger if logger is not None else (lambda msg: log(msg, self.log_path))

    def phones(self):
        return scan_phones(self.usb_root)

    def on_mains(self):
        return on_mains(self.power_root)

    def battery_pct(self):
        return battery_pct(self.power_root)

    def last_mode(self):
        return self._last_mode(self.read_state(), self.phones())

    def _last_mode(self, state, phones):
        modes = {state.get(self.device_key(p)) for p in phones}
        if len(modes) == 1:
            mode = (modes.pop() or "").removeprefix("manual ")
            return mode if mode in ("on", "off") else None
        return None

    def status(self):
        state = self.read_state()
        phones = self.phones()
        requests = [state.get(self.device_key(p), "unknown") for p in phones]
        # A manual override replaces the recorded rule decision, even for the same mode.
        common = requests[0] if len(set(requests)) == 1 else None
        return {"phones": ["%s (product %04x)" % (p["name"], p["pid"]) for p in phones],
                "requests": requests, "battery_pct": self.battery_pct(), "on_mains": self.on_mains(),
                "last_auto_mode": common if common in ("on", "off") else None}

    def status_line(self):
        phones = self.phones()
        names = ", ".join(
            "%s (product %04x, address %d)" % (p["name"], p["pid"], p["address"]) for p in phones)
        line = "phone on USB: %s; kit on its charger: %s" % (
            names or "none", "yes" if self.on_mains() else "no")
        state = self.read_state()
        for phone in phones:
            result = state.get(self.device_key(phone))
            line += "; %s: charging request %s" % (phone["name"], result or "unknown")
        return line

    @staticmethod
    def device_key(phone):
        return "%s:%d:%d:%04x" % (phone["name"], phone["bus"], phone["address"], phone["pid"])

    def read_state(self):
        state = read_settings(self.state_path) if self.state_path else {}
        allowed = ("on", "off", "manual on", "manual off", "restore failed", "unknown")
        return {key: value for key, value in state.items() if value in allowed}

    def write_state(self, state):
        if not self.state_path:
            return
        try:
            folder = os.path.dirname(self.state_path) or "."
            os.makedirs(folder, exist_ok=True)
            # This service runs as an isolated script. Keep the status readable
            # by the desktop and avoid sharing a predictable staging file.
            try:
                mode = os.stat(self.state_path, follow_symlinks=False).st_mode & 0o644
            except FileNotFoundError:
                mode = 0o644
            with tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False) as stream:
                tmp = stream.name
                try:
                    json.dump(state, stream)
                    stream.flush()
                    os.fchmod(stream.fileno(), mode)
                    os.fsync(stream.fileno())
                    os.replace(tmp, self.state_path)
                finally:
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(tmp)
        except OSError as exc:
            raise OSError("USB request state could not be saved") from exc

    def apply(self, phone, mode, automatic=False):
        value, index = charge_values(mode)
        kwargs = {"bus": phone["bus"], "address": phone["address"]} if self.runner is libusb_request else {}
        try:
            res = self.runner(phone["pid"], USB_REQUEST_TYPE, USB_REQUEST, value, index, **kwargs)
        except OSError:
            res = "USB control unavailable; charging unchanged"
        self._logger("%s: port power %d mA, extra %d mA, product %04x at %s: %s" % (
            ("auto: charging " if automatic else "") + mode, value, index, phone["pid"], phone["name"], res))
        return res

    @contextlib.contextmanager
    def locked(self):
        if self.state_path != STATE:
            yield
            return
        os.makedirs(os.path.dirname(LOCK), exist_ok=True)
        with open(LOCK, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def policy_step(self, settings):
        with self.locked():
            return self._policy(load_below(settings), settings.get("iphone_charge_control") is True)

    def apply_rule(self, below):
        with self.locked():
            return self._policy(clamp_below(below), True, explicit=True)

    def _policy(self, below, enabled, explicit=False):
        pct, mains = self.battery_pct(), self.on_mains()
        old, state, results = self.read_state(), {}, []
        phones = self.phones()
        modes = set()
        for phone in phones:
            key = self.device_key(phone)
            previous = old.get(key)
            if previous in ("manual on", "manual off") and not explicit:
                state[key] = previous
                continue
            mode = auto_mode(pct, below, mains, previous) if enabled else "on"
            modes.add(mode)
            if previous == mode or (mode == "on" and not explicit and previous not in ("off", "restore failed")):
                if previous:
                    state[key] = previous
                continue
            result = self.apply(phone, mode, automatic=True)
            results.append(result)
            state[key] = mode if result == "ok" else ("restore failed" if mode == "on" else "unknown")
        if state != old:
            self.write_state(state)
        return {"mode": next(iter(modes)) if len(modes) == 1 else "mixed" if modes else None,
                "changed": "ok" in results, "battery_pct": pct, "on_mains": mains, "below": below,
                "rc": int(not phones or any(r != "ok" for r in results)), "results": results}

    def set_charge(self, mode):
        with self.locked():
            return self.apply_manual(mode)

    def apply_manual(self, mode):
        """Apply ``off`` or ``on`` to every Apple device on USB. Returns (return_code, [(name, result)]).

        Return code is 1 when no phone is present or any device refused, else 0, matching the CLI.
        """
        values = charge_values(mode)
        if values is None:
            raise ValueError("mode must be 'off' or 'on'")
        phones = self.phones()
        if not phones:
            return 1, []
        results, rc = [], 0
        state = self.read_state()
        for p in phones:
            res = self.apply(p, mode)
            if res == "ok":
                state[self.device_key(p)] = "manual " + mode
            results.append((p["name"], res))
            if res != "ok":
                rc = 1
        self.write_state(state)
        return rc, results


def main(argv, charger=None):
    """CLI: ``status`` prints a line; ``off``/``on`` set the port power and print each result."""
    if len(argv) == 2 and argv[0] == "--service":
        charger = charger if charger is not None else Charger()
        import threading
        stopped = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stopped.set())
        try:
            while not stopped.is_set():
                charger.policy_step(read_settings(argv[1]))
                stopped.wait(15)
        finally:
            charger.policy_step({})
        return 0
    if not argv or argv[0] not in MODES:
        print(__doc__)
        return 2
    charger = charger if charger is not None else Charger()
    mode = argv[0]
    if mode == "status":
        print(charger.status_line())
        return 0
    rc, results = charger.set_charge(mode)
    if not results:
        print("no iPhone on USB")
        return rc
    for _name, res in results:
        print("%s: %s" % (mode, res))
    return rc


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
