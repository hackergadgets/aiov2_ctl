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
import glob
import os
import time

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
STATE = "/run/digitalis/phone-charge.mode"   # the mode the auto rule last sent, so it sends only on a change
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


def clamp_below(value):
    """A threshold forced to a whole number within BELOW_MIN..BELOW_MAX; junk reads as the default."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_BELOW
    return max(BELOW_MIN, min(BELOW_MAX, n))


def load_below(prefs=None):
    """The saved threshold from the preferences dict (loaded when not given), else DEFAULT_BELOW."""
    if prefs is None:
        try:
            from . import preferences
            prefs = preferences.load_preferences()
        except Exception:
            prefs = {}
    value = (prefs or {}).get(PREF_KEY)
    return DEFAULT_BELOW if value is None else clamp_below(value)


def save_below(value):
    """Store the threshold in ops_agent.preferences. Returns the clamped value saved."""
    from . import preferences
    n = clamp_below(value)
    prefs = preferences.load_preferences()
    prefs[PREF_KEY] = n
    preferences.save_preferences(prefs)
    return n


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


def on_mains(root=SYSFS_POWER):
    """True when the kit itself is on a mains or USB charger, read from the power-supply tree."""
    for p in glob.glob(os.path.join(root, "*")):
        kind = _read(os.path.join(p, "type"))
        online = _read(os.path.join(p, "online"))
        if kind in ("Mains", "USB") and online == "1":
            return True
    return False


def battery_pct(root=SYSFS_POWER):
    """The kit battery's charge in per cent from the first Battery supply's capacity, or None."""
    for p in sorted(glob.glob(os.path.join(root, "*"))):
        if _read(os.path.join(p, "type")) != "Battery":
            continue
        text = _read(os.path.join(p, "capacity"))
        try:
            return max(0, min(100, int(text)))
        except (TypeError, ValueError):
            continue
    return None


# ---- the control transfer, through an injectable runner ----

def libusb_request(pid, request_type, request, value, index, timeout=REQUEST_TIMEOUT_MS):
    """Send one Apple accessory power control transfer with libusb. Returns a human-readable result.

    This is the default runner. It opens the phone by vendor/product id (root needed) and sends a zero
    length control transfer. Tests pass their own runner instead and never touch libusb.
    """
    lib = ctypes.CDLL("libusb-1.0.so.0")
    lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    lib.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p
    lib.libusb_open_device_with_vid_pid.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16]
    lib.libusb_control_transfer.argtypes = [
        ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint8, ctypes.c_uint16, ctypes.c_uint16,
        ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint]
    lib.libusb_close.argtypes = [ctypes.c_void_p]
    lib.libusb_exit.argtypes = [ctypes.c_void_p]
    ctx = ctypes.c_void_p()
    if lib.libusb_init(ctypes.byref(ctx)) != 0:
        return "libusb did not start"
    try:
        handle = lib.libusb_open_device_with_vid_pid(ctx, APPLE_VID, pid)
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
                 log_path=LOG, logger=None, state_path=STATE):
        self.runner = runner
        self.state_path = state_path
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
        """The mode the auto rule last sent, or None."""
        mode = _read(self.state_path)
        return mode if mode in ("on", "off") else None

    def _remember(self, mode):
        try:
            if mode is None:
                if os.path.exists(self.state_path):
                    os.remove(self.state_path)
                return
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            with open(self.state_path, "w") as f:
                f.write(mode + "\n")
        except OSError:
            pass

    def apply_rule(self, below):
        """Run the auto rule once. Sends the transfer only when the wanted mode differs from the last one sent.

        Returns a dict: mode, changed, battery_pct, on_mains, below, rc and results. With no phone on USB nothing
        is sent and the remembered mode is cleared, since a phone plugged in again starts at normal power.
        One line is logged per change, with no serial numbers.
        """
        below = clamp_below(below)
        pct, mains, last = self.battery_pct(), self.on_mains(), self.last_mode()
        mode = auto_mode(pct, below, mains, last)
        out = {"mode": mode, "changed": False, "battery_pct": pct, "on_mains": mains, "below": below,
               "rc": 0, "results": []}
        phones = self.phones()
        if not phones:
            self._remember(None)
            out["rc"] = 1
            return out
        if mode == last:
            return out
        value, index = charge_values(mode)
        results, rc = [], 0
        for p in phones:
            res = self.runner(p["pid"], USB_REQUEST_TYPE, USB_REQUEST, value, index)
            results.append(res)
            if res != "ok":
                rc = 1
        self._logger("auto: battery %s%%, %s, below %d%%: charging %s (%s)" % (
            "?" if pct is None else pct, "on charger" if mains else "on battery", below, mode,
            ", ".join(results)))
        if rc == 0:
            self._remember(mode)
        out.update(changed=True, rc=rc, results=results)
        return out

    def status(self):
        """A dict for the CLI: phones (no serials), kit battery, charger, saved threshold, last auto mode."""
        return {"phones": ["%s (product %04x)" % (p["name"], p["pid"]) for p in self.phones()],
                "battery_pct": self.battery_pct(), "on_mains": self.on_mains(), "last_auto_mode": self.last_mode()}

    def status_line(self):
        phones = self.phones()
        names = ", ".join(
            "%s (product %04x, address %d)" % (p["name"], p["pid"], p["address"]) for p in phones)
        return "phone on USB: %s; kit on its charger: %s" % (
            names or "none", "yes" if self.on_mains() else "no")

    def set_charge(self, mode):
        """Apply ``off`` or ``on`` to every Apple device on USB. Returns (return_code, [(name, result)]).

        Return code is 1 when no phone is present or any device refused, else 0, matching the CLI.
        """
        values = charge_values(mode)
        if values is None:
            raise ValueError("mode must be 'off' or 'on'")
        value, index = values
        phones = self.phones()
        if not phones:
            return 1, []
        results, rc = [], 0
        for p in phones:
            res = self.runner(p["pid"], USB_REQUEST_TYPE, USB_REQUEST, value, index)
            self._logger("%s: port power %d mA, extra %d mA, product %04x at %s: %s" % (
                mode, value, index, p["pid"], p["name"], res))
            results.append((p["name"], res))
            if res != "ok":
                rc = 1
        self._remember(mode if rc == 0 else None)
        return rc, results


def main(argv, charger=None):
    """CLI: ``status`` prints a line; ``off``/``on`` set the port power and print each result."""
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
