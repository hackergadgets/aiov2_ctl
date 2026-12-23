"""Which RTL-SDR receiver to use when more than one can be plugged in (#555).

The AIO v2 board has a receiver of its own and people add another, such as a Nooelec NESDR. Every radio program
picks "the first one" when it is not told, and the first one changes with the order they were plugged in. This
module reads what is on USB, remembers the choice, and adds the right option to a program's command line.

Settings that belong to a receiver are kept per receiver: its crystal correction (ops_agent.ppm) and whether an
upconverter such as the Ham It Up is on its lead. Receive only, and nothing here switches power.

With one receiver plugged in a command line is left exactly as it was."""
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass

USB_ROOT = "/sys/bus/usb/devices"
USB_IDS = (("0bda", "2832"), ("0bda", "2838"))
ONBOARD = "onboard"
ONBOARD_NAME = "AIO on-board receiver"
CHOICE_KEY = "sdr_receiver"              # preferences: the chosen receiver's key, absent for automatic
PROFILES_KEY = "sdr_receivers"           # preferences: {key: {"name", "upconverter_mhz", "bias_ok"}}
MAX_OFFSET_MHZ = 1000.0
CACHE_S = 1.5


class DongleError(OSError):
    """The chosen receiver cannot be used. An OSError, so every place that starts a program already reports it."""


@dataclass(frozen=True)
class Receiver:
    port: str
    manufacturer: str = ""
    product: str = ""
    serial: str = ""
    twin: bool = False                   # another one here has the same name and serial

    @property
    def onboard(self):
        return self.manufacturer.lower() == "hackergadgets" or self.product.upper().startswith("AIO_V2")

    @property
    def key(self):
        if self.onboard:
            return ONBOARD
        base = f"{self.product or 'RTL-SDR'}:{self.serial}"
        return f"{base}@{self.port}" if self.twin else base

    @property
    def name(self):
        if self.onboard:
            return ONBOARD_NAME
        maker = "" if self.manufacturer.lower() in ("", "realtek", "generic") else self.manufacturer + " "
        product = self.product or "RTL-SDR"
        return product if product.lower().startswith(maker.strip().lower() or "\0") else maker + product

    @property
    def switchable_bias(self):
        """False for the NESDR family: none has antenna power that software can switch."""
        return "NESDR" not in self.product.upper()


def _read(folder, name):
    try:
        with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as handle:
            return handle.read().strip()
    except OSError:
        return ""


ANSWER_S = 0.4                           # the longest anyone waits for a receiver to say its name
_named, _asking = {}, {}                 # {folder: (USB device number, names)}, {folder: (thread, answer)}


def _names(folder):
    """(maker, product, serial) of what is plugged in at `folder`.

    The kernel holds these three back for as long as it is resetting the device, which is a minute or more when a
    receiver stops answering, and whoever asked is stuck until then. So a thread of its own asks, once for each time
    something is plugged in, and until there is an answer the names last known at that socket stand."""
    number, known = _read(folder, "devnum"), _named.get(folder)
    if known and number and known[0] == number:
        return known[1]
    job = _asking.get(folder)
    fresh = job is None
    if fresh:
        answer = []
        job = (threading.Thread(target=lambda: answer.append(tuple(_read(folder, name) for name in ("manufacturer", "product", "serial"))),
                                name="receiver-name", daemon=True), answer)
        _asking[folder] = job
        job[0].start()
    job[0].join(ANSWER_S if fresh else 0)
    if job[0].is_alive() or not job[1]:
        if not job[0].is_alive():
            _asking.pop(folder, None)
        return known[1] if known else ("", "", "")
    _asking.pop(folder, None)
    names = job[1][0]
    if any(names):
        _named[folder] = (number, names)
    return names


def present(root=None):
    """The receivers on USB, the on-board one first and then by port."""
    root = USB_ROOT if root is None else root
    try:
        ports = sorted(os.listdir(root))
    except OSError:
        return []
    found = []
    for port in ports:
        folder = os.path.join(root, port)
        if (_read(folder, "idVendor"), _read(folder, "idProduct")) in USB_IDS:
            found.append(Receiver(port, *_names(folder)))
    names = [(r.product, r.serial) for r in found]
    found = [Receiver(r.port, r.manufacturer, r.product, r.serial, names.count((r.product, r.serial)) > 1)
             for r in found]
    return sorted(found, key=lambda r: (not r.onboard, r.port))


# ---- the choice and each receiver's own settings

def _prefs():
    from . import preferences
    return preferences.load_preferences()


def load_choice(prefs=None):
    value = (_prefs() if prefs is None else prefs).get(CHOICE_KEY)
    return value if isinstance(value, str) and value else None


def profiles(prefs=None):
    raw = (_prefs() if prefs is None else prefs).get(PROFILES_KEY)
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def _save(changes):
    from .preferences import update_preferences
    return update_preferences(changes)


def save_choice(key):
    """Remember which receiver to use. None goes back to automatic."""
    for r in present():
        if r.key == key:
            save_profile(key, name=r.name)
    return _save({CHOICE_KEY: key or ""})


def save_profile(key, **fields):
    every = profiles()
    every[key] = dict(every.get(key, {}), **fields)
    return _save({PROFILES_KEY: every})


def pick(found, choice):
    """The receiver to use out of those present, or None. A choice that is not plugged in is never swapped."""
    if choice:
        return next((r for r in found if r.key == choice), None)
    return found[0] if found else None


def active_key(found=None):
    """The key settings are read under: the choice, else whatever is plugged in, else None."""
    choice = load_choice()
    if choice:
        return choice
    chosen = pick(present() if found is None else found, None)
    return chosen.key if chosen else None


def name_of(key, found=None):
    if key == ONBOARD:
        return ONBOARD_NAME
    for r in present() if found is None else found:
        if r.key == key:
            return r.name
    return str(profiles().get(key, {}).get("name") or str(key).split(":")[0] or "RTL-SDR")


def known():
    """[(key, name, plugged in)] for the pickers: the on-board one, what is plugged in, and any with settings."""
    found = present()
    here = {r.key for r in found}
    keys = [ONBOARD] + [r.key for r in found] + list(profiles()) + [load_choice()]
    return [(key, name_of(key, found), key in here) for key in dict.fromkeys(k for k in keys if k)]


def shares_old_settings(key):
    """Whether a receiver with nothing saved of its own takes the settings from before there was a choice. An
    extra receiver picked by hand starts clean: the offset and ppm belong to the other one's hardware."""
    return key is None or key == ONBOARD or (load_choice() is None and ONBOARD not in profiles())


def upconverter(key):
    """The saved offset in MHz for this receiver, or None when the old single setting applies."""
    every = profiles()
    own = every.get(ONBOARD if key is None else key, {}).get("upconverter_mhz")
    if isinstance(own, (int, float)) and not isinstance(own, bool) and 0.0 <= own <= MAX_OFFSET_MHZ:
        return float(own)
    return None if shares_old_settings(key) else 0.0


def bias_problem(key, upconverter_mhz, found=None):
    """Why antenna power must stay off for this receiver, or ''. Short: the page shows about 60 characters."""
    if upconverter_mhz == 125.0 and not profiles().get(key or ONBOARD, {}).get("bias_ok"):
        return "the Ham It Up is powered over USB, so this stays off"
    receiver = next((r for r in (present() if found is None else found) if r.key == key), None)
    if receiver is not None and not receiver.switchable_bias:
        return f"the {receiver.product} has no antenna power to switch"
    return ""


# ---- telling a program which one

# These take an index or a serial in one option, and read a small number as an index even when it is a serial.
SEARCH = {"rtl_fm": "-d", "rtl_sdr": "-d", "rtl_power": "-d", "rtl_test": "-d", "rtl_biast": "-d",
          "acarsdec": "-r", "dumpvdl2": "--rtlsdr", "readsb": "--device"}
SERIAL = ("rtl_433", "AIS-catcher", "dumphfdl", "welle-cli")
CANNOT = {"satdump": "SatDump", "dablin": "dablin"}
PROGRAMS = (*SEARCH, *SERIAL, *CANNOT)


def parse_list(text):
    """[(index, 'maker, product', serial)] from the list the rtl tools print."""
    return [(int(m[1]), m[2].strip(), m[3].strip())
            for m in re.finditer(r"^\s*(\d+):\s*(.*?), SN:[ \t]*(.*)$", text or "", re.M)]


def _library_list():
    """Ask librtlsdr for its own numbering. A name nothing has makes rtl_test list them and leave."""
    try:
        done = subprocess.run(["rtl_test", "-d", "no-such-receiver"], capture_output=True, text=True,
                              errors="replace", timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_list(done.stdout + "\n" + done.stderr)


def _search_token(receiver, found, listing):
    unique = receiver.serial and [r.serial for r in found].count(receiver.serial) == 1
    looks_like_index = receiver.serial.isdigit() and int(receiver.serial) < 64
    if unique and not looks_like_index and not any(
            r is not receiver and r.serial.startswith(receiver.serial) for r in found):
        return receiver.serial
    label = f"{receiver.manufacturer}, {receiver.product}"
    hits = [i for i, words, serial in listing() if words == label and serial == receiver.serial]
    if len(hits) != 1:
        raise DongleError(f"Cannot tell the {receiver.name} from the other receiver. Unplug one and try again")
    return str(hits[0])


def _put(argv, at, option, value):
    """argv with the program at `at` given option value, replacing one that is already there."""
    argv = list(argv)
    if option in argv[at + 1:]:
        argv[argv.index(option, at + 1) + 1] = value
        return argv
    return argv[:at + 1] + [option, value] + argv[at + 1:]


def with_device(argv, key=None, found=None, listing=_library_list, env=None):
    """argv told to use the active receiver (or `key`). Programs that use no receiver come back unchanged.

    Raises DongleError when the chosen receiver is not plugged in, or the program cannot be told which to use:
    quietly listening on the wrong one would look like a working radio that hears nothing."""
    argv = list(argv)
    at = next((i for i, word in enumerate(argv) if os.path.basename(str(word)) in PROGRAMS), None)
    if at is None:
        return argv
    program = os.path.basename(str(argv[at]))
    forced = (os.environ if env is None else env).get("RTLSDR_DEVICE", "").strip()
    if forced:
        return _put(argv, at, SEARCH[program], forced) if program in SEARCH else argv
    found = present() if found is None else found
    if not found:
        return argv                                      # the program's own "no device" message is the right one
    key = key or load_choice()
    receiver = pick(found, key)
    if receiver is None:
        raise DongleError(f"{name_of(key, found)} is chosen but not plugged in. "
                          + ("Turn the SDR rail on" if key == ONBOARD else "Plug it in")
                          + ", or choose another in Settings > SDR")
    if len(found) == 1:
        return argv
    if program in CANNOT:
        raise DongleError(f"{CANNOT[program]} cannot be told which receiver to use. Unplug the other one first")
    if program in SEARCH:
        return _put(argv, at, SEARCH[program], _search_token(receiver, found, listing))
    if not receiver.serial or [r.serial for r in found].count(receiver.serial) > 1:
        raise DongleError("Both receivers have the same serial number. Unplug one and try again")
    if program == "rtl_433":
        return _put(argv, at, "-d", ":" + receiver.serial)
    if program == "AIS-catcher":
        rest = [word for word in argv[at + 1:] if not re.fullmatch(r"-d:\d+", str(word))]
        return argv[:at + 1] + ["-d", receiver.serial] + rest
    if program == "dumphfdl":
        return _put(argv, at, "--soapysdr", f"driver=rtlsdr,serial={receiver.serial}")
    return argv[:at + 1] + ["-F", "soapysdr", "-s", f"driver=rtlsdr,serial={receiver.serial}"] + argv[at + 1:]


# ---- the app's rail checks

_cache = {"at": None, "found": []}


def recent(clock=time.monotonic):
    """present(), read at most every CACHE_S: the app asks on every status update."""
    now = clock()
    if _cache["at"] is None or not 0 <= now - _cache["at"] < CACHE_S:
        _cache.update(at=now, found=present())
    return _cache["found"]


def rails_for_radio(rails):
    """The rails as the radio pages should see them. A plugged-in receiver that is not on the board does not need
    the SDR rail, so for them it counts as on. Never use this to show or switch the rail itself."""
    rails = dict(rails or {})
    if rails.get("SDR") == "on":
        return rails
    found = recent()
    receiver = pick(found, load_choice()) if found else None
    if receiver is not None and not receiver.onboard:
        rails["SDR"] = "on"
    return rails


def snapshot_for_radio(snapshot):
    """The snapshot with those rails. A uConsole with no AIO board has none, and a USB receiver works there too."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    rails = snapshot.get("rails")
    return dict(snapshot, rails=rails_for_radio(rails if isinstance(rails, dict) else {}))
