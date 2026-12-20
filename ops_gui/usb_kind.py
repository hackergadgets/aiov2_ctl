"""Name the kind of device on a mapped USB socket from sysfs class codes alone.

Read only. Never open the device, run a command or write to sysfs. Never read a
serial number, a product or manufacturer string, or anything else that tells one
device from another of its kind. The only output is a word from KINDS.

Rules, first match wins:

1. Nothing at the route, or the kernel marks the device ``removable`` = ``fixed``
   (soldered to the board): no kind at all. Only routes the app already maps to a
   socket are ever passed in, so the built-in keyboard and hub are never reached.
2. ``flipper``: vendor and product 0483:5740, the id this project uses for a
   Flipper Zero. It is ST's generic virtual serial port id, so another STM32
   board in serial mode is named the same way.
3. ``iphone``: Apple vendor 05ac with a phone interface (still image 06/01/01,
   the Apple device link ff/fe/02 or Apple tethering ff/fd/01). An iPad matches
   too. An Apple keyboard or drive does not and falls through to rule 5.
4. ``android``: any device with the ADB interface ff/42/01, or a device from a
   known phone vendor (PHONE_VENDORS) with a still image interface (class 06,
   used by MTP and PTP), RNDIS tethering (e0/01/03) or NCM tethering (02/0d). A phone from another
   vendor without ADB is named by rule 5, usually as storage or network.
5. Otherwise the most telling interface, in this order: camera (video 0e),
   microphone, headset, speaker or audio (audio 01, told apart by which ALSA
   capture and playback streams the kernel made), network (CDC ECM, NCM, EEM,
   RNDIS, or any interface with a network device), storage (mass storage 08),
   keyboard (HID 03 boot keyboard), mouse (HID boot mouse), gamepad (an HID or
   Xbox pad interface with a joystick node), input (other HID), serial (CDC ACM
   or any interface with a tty), hub (09), then unknown.
"""

import re
from pathlib import Path

KINDS = ("flipper", "iphone", "android", "camera", "microphone", "headset", "speaker", "audio",
         "network", "storage", "keyboard", "mouse", "gamepad", "input", "serial", "hub", "unknown")
LABELS = {"flipper": "Flipper", "iphone": "iPhone or iPad", "android": "Android phone",
          "camera": "Camera", "microphone": "Microphone", "headset": "Headset", "speaker": "Speaker",
          "audio": "Audio device", "network": "Network adapter", "storage": "Storage drive",
          "keyboard": "Keyboard", "mouse": "Mouse", "gamepad": "Gamepad", "input": "Input device",
          "serial": "Serial device", "hub": "USB hub", "unknown": "Unknown device"}
_PROPER = ("flipper", "iphone", "android", "hub")      # labels that keep their capital mid-sentence

FLIPPER = ("0483", "5740")
APPLE = "05ac"
APPLE_PHONE = {("06", "01", "01"), ("ff", "fe", "02"), ("ff", "fd", "01")}
ADB = ("ff", "42", "01")
RNDIS = ("e0", "01", "03")
NCM = ("02", "0d")                                       # CDC-NCM: USB tethering on newer Android phones
# Google, Samsung, Motorola, Xiaomi, Huawei, OnePlus, Sony, Oppo, HTC, LG, vivo, Nothing, Fairphone.
PHONE_VENDORS = frozenset({"18d1", "04e8", "22b8", "2717", "12d1", "2a70", "0fce", "22d9", "0bb4",
                           "1004", "2d95", "2b0e", "2ae5"})
_NETWORK = {("02", "06"), ("02", "0c"), ("02", "0d")}
_ROUTE = re.compile(r"[0-9]+-[0-9]+(?:\.[0-9]+)*")
_HEX = re.compile(r"[0-9a-f]{1,4}")
_HID_NODE = r"[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}:[0-9A-Fa-f]{4}\.[0-9A-Fa-f]+"

# Eleven by eleven, "#" inked. Plain shapes only, no maker's logo.
SIZE = 11
ICONS = {
    "flipper": ("...........", "...........", ".#########.", "#.........#", "#.#####...#", "#.#...#.#.#",
                "#.#...#...#", "#.#####.#.#", "#.........#", ".#########.", "..........."),
    "iphone": ("...#####...", "..#.###.#..", "..#.....#..", "..#.....#..", "..#.....#..", "..#.....#..",
               "..#.....#..", "..#.....#..", "..#.....#..", "..#.....#..", "...#####..."),
    "android": ("..#######..", "..#.....#..", "..#..#..#..", "..#.....#..", "..#.....#..", "..#.....#..",
                "..#.....#..", "..#.....#..", "..#.###.#..", "..#.....#..", "..#######.."),
    "camera": ("...#####...", "..#.....#..", ".#..###..#.", ".#.#...#.#.", ".#.#...#.#.", ".#..###..#.",
               "..#.....#..", "...#####...", ".....#.....", "...#####...", "..........."),
    "microphone": ("....###....", "...#####...", "...#####...", "...#####...", ".#.#####.#.", ".#..###..#.",
                   ".#.......#.", "..#.....#..", "...#####...", ".....#.....", "...#####..."),
    "headset": ("...#####...", "..#.....#..", ".#.......#.", ".#.......#.", "###.....###", "###.....###",
                "###.....###", "###.....#.#", "........#..", ".....###...", "..........."),
    "speaker": ("...........", "......#....", ".....##..#.", "....###...#", ".######.#.#", ".######.#.#",
                ".######.#.#", "....###...#", ".....##..#.", "......#....", "..........."),
    "audio": ("...........", "....######.", "....######.", "....#....#.", "....#....#.", "....#....#.",
              ".####.####.", ".####.####.", "..##...##..", "...........", "..........."),
    "network": ("...........", "....###....", "....#.#....", "....###....", ".....#.....", ".#########.",
                ".#.......#.", "###.....###", "#.#.....#.#", "###.....###", "..........."),
    "storage": ("...#####...", "...#.#.#...", "...#####...", "..#######..", "..#.....#..", "..#.....#..",
                "..#.....#..", "..#.....#..", "..#.....#..", "..#.....#..", "..#######.."),
    "keyboard": ("...........", "...........", "###########", "#.........#", "#.#.#.#.#.#", "#.........#",
                 "#.#.###.#.#", "#.........#", "###########", "...........", "..........."),
    "mouse": ("...#####...", "..#..#..#..", "..#..#..#..", "..#..#..#..", "..#######..", "..#.....#..",
              "..#.....#..", "..#.....#..", "..#.....#..", "...#...#...", "....###...."),
    "gamepad": ("...........", "...........", ".#########.", "#.........#", "#..#....#.#", "#.###..#..#",
                "#..#......#", "#.........#", "#..#####..#", ".##.....##.", "..........."),
    "input": (".#.........", ".##........", ".###.......", ".####......", ".#####.....", ".######....",
              ".#######...", ".####......", ".#..##.....", ".....##....", "......#...."),
    "serial": ("...........", "...........", "###########", "#.........#", "#.#.#.#.#.#", ".#.......#.",
               ".#..#.#..#.", "..#.....#..", "..#######..", "...........", "..........."),
    "hub": (".....#.....", ".....#.....", ".....#.....", ".#########.", ".#...#...#.", ".#...#...#.",
            ".#...#...#.", "###.###.###", "###.###.###", "###.###.###", "..........."),
    "unknown": ("...#####...", "..##...##..", "..##...##..", ".......##..", "......##...", ".....##....",
                ".....##....", "...........", ".....##....", ".....##....", "..........."),
}


def label(kind, sentence=False):
    """The kind in words, or an empty string for no device. `sentence` gives the mid-sentence form."""
    words = LABELS.get(kind, "")
    if sentence and words and kind not in _PROPER:
        words = words[0].lower() + words[1:]
    return words


def _field(path):
    try:
        with path.open("rb") as handle:
            return handle.read(16).decode("ascii", "ignore").strip().lower()
    except OSError:
        return ""


def _code(path):
    """One short lower-case hex field, or an empty string when it cannot be read."""
    text = _field(path)
    return text if _HEX.fullmatch(text) else ""


def _names(path):
    try:
        return [item.name for item in path.iterdir()]
    except OSError:
        return []


def _has(path, pattern):
    return any(re.fullmatch(pattern, name) for name in _names(path))


def _streams(interface):
    """Which ALSA directions the kernel made for an audio interface: a subset of "cp"."""
    found = set()
    for card in _names(interface / "sound"):
        if re.fullmatch(r"card[0-9]+", card):
            for pcm in _names(interface / "sound" / card):
                if re.fullmatch(r"pcmC[0-9]+D[0-9]+[cp]", pcm):
                    found.add(pcm[-1])
    return found


def _joystick(interface):
    """A joystick node under the interface, directly or one HID device down."""
    folders = [interface] + [interface / name for name in _names(interface) if re.fullmatch(_HID_NODE, name)]
    for folder in folders:
        for name in _names(folder / "input"):
            if re.fullmatch(r"input[0-9]+", name) and _has(folder / "input" / name, r"js[0-9]+"):
                return True
    return False


def classify_device(device):
    """The kind of the USB device whose sysfs directory is `device`, or None for no socket device."""
    device = Path(device)
    route = device.name
    if not _ROUTE.fullmatch(route) or not device.is_dir():
        return None
    if _field(device / "removable") == "fixed":
        return None
    vendor, product = _code(device / "idVendor"), _code(device / "idProduct")
    if (vendor, product) == FLIPPER:
        return "flipper"
    interfaces = []
    for name in sorted(_names(device)):
        if re.fullmatch(re.escape(route) + r":[0-9]+\.[0-9]+", name):
            path = device / name
            interfaces.append((path, tuple(_code(path / field) for field in
                                           ("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol"))))
    triples = {triple for _, triple in interfaces}
    classes = {triple[0] for triple in triples}
    pairs = {triple[:2] for triple in triples}
    if vendor == APPLE and triples & APPLE_PHONE:
        return "iphone"
    if ADB in triples or (vendor in PHONE_VENDORS and ("06" in classes or RNDIS in triples or NCM in pairs)):
        return "android"
    if "0e" in classes:
        return "camera"
    if "01" in classes:
        streams = set()
        for path, triple in interfaces:
            if triple[0] == "01":
                streams |= _streams(path)
        return {"c": "microphone", "p": "speaker", "cp": "headset"}.get("".join(sorted(streams)), "audio")
    if (RNDIS in triples or ("ef", "04", "01") in triples or pairs & _NETWORK
            or any(_has(path, "net") for path, _ in interfaces)):
        return "network"
    if "08" in classes:
        return "storage"
    for protocol, kind in (("01", "keyboard"), ("02", "mouse")):
        if ("03", "01", protocol) in triples:
            return kind
    if any(_joystick(path) for path, triple in interfaces if triple[0] == "03" or triple == ("ff", "5d", "01")):
        return "gamepad"
    if "03" in classes:
        return "input"
    if ("02", "02") in pairs or any(_has(path, r"tty[A-Za-z]*[0-9]*") for path, _ in interfaces):
        return "serial"
    if "09" in classes or _code(device / "bDeviceClass") == "09":
        return "hub"
    return "unknown"


def classify(route, root=Path("/sys")):
    """The kind of device on a bus route such as "1-1.2", or None when nothing removable is there."""
    if not isinstance(route, str) or not _ROUTE.fullmatch(route):
        return None
    return classify_device(Path(root) / "bus/usb/devices" / route)
