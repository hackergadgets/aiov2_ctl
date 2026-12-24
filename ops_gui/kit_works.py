"""What works on my kit: each feature, whether its part and its programs are here, and what to do when they are not.

gather() only looks: the installer's own list, program names, what is on USB and which settings are on. It switches no rail,
opens no radio and uses no network. judge() turns what was found into rows and is plain data in, plain data out."""
import json
import os
import shutil
import subprocess
from collections import namedtuple
from pathlib import Path

from ops_agent import proven

TITLE = "What works on my kit"
READY, BENCH, SETUP, PART, UNKNOWN = "ready", "bench", "setup", "part", "unknown"
WORDS = {READY: "Ready", BENCH: "Bench tested", SETUP: "Set up", PART: "Needs a part", UNKNOWN: "Not known"}
MEANS = {
    READY: "ready, and seen working on a real signal or device",
    BENCH: "ready, but not tested on a real signal or device yet",
    SETUP: "to set up",
    PART: "need a part you do not have",
    UNKNOWN: "could not be checked",
}
ABOUT = ("Ready: everything it needs is here, and it has been seen working on a uConsole. Bench tested: everything it needs is "
         "here, but it has only been tested with recordings or pretend devices, not on a real signal yet.")
POWER = ("Nothing is switched on to look. A part whose power is off can look as if it is missing: switch its rail on in Home, "
         "then press Check again.")

# What a feature needs, in words that follow "Needs".
PARTS = {
    "board": "the AIO v2 board",
    "sdr": "the AIO v2 board, or an RTL-SDR dongle on USB",
    "card": "the AIO v2 board's internal Wi-Fi and Bluetooth card",
    "wifi": "a Wi-Fi adapter",
    "bluetooth": "a Bluetooth adapter",
    "flipper": "a Flipper Zero on USB",
    "marauder": "an ESP32 board with Marauder on USB",
    "iphone": "an iPhone on USB",
    "modem": "a 4G modem",
    "microphone": "a microphone",
    "speaker": "a speaker or headphones",
}

# key: its entry in ops_agent.proven. part: a key of PARTS. feature: the installer feature it needs. flag: the setting that has
# to be on. programs: any one of these. rail: the rail that powers it. note: said when everything it needs is here.
Item = namedtuple("Item", "key area part feature flag programs rail note title", defaults=("", "", "", (), "", "", ""))

BOARD, AIR, PLACE, MESH, RADIO, DECODERS, SOUND, PLUG = (
    "Board and power", "Wi-Fi, Bluetooth and network", "GPS", "Mesh and LoRa", "Software radio", "Decoders",
    "Media, Together and Squelch", "Phones and things you plug in")
AREAS = (BOARD, AIR, PLACE, MESH, RADIO, DECODERS, SOUND, PLUG)

ITEMS = (
    Item("rails", BOARD, "board", "core"),
    Item("fan", BOARD, note="The app cannot tell whether a fan is fitted."),
    Item("light_sleep", BOARD),
    Item("wifi_scan", AIR, "wifi"),
    Item("bt_scan", AIR, "bluetooth"),
    Item("wifi_listen", AIR, "card", "listening", rail="USB"),
    Item("drones", AIR, "card", "listening", rail="USB"),
    Item("trackers", AIR, "bluetooth", "listening"),
    Item("tracker_ring", AIR, "bluetooth", "listening"),
    Item("flock", AIR, "bluetooth", "listening"),
    Item("auracast", AIR, "bluetooth", "listening"),
    Item("room_check", AIR),
    Item("netscan", AIR, feature="nettools"),
    Item("kismet", AIR, programs=("kismet",)),
    Item("gps", PLACE, "board", "gps", rail="GPS", note="It needs a view of the sky."),
    Item("compass", PLACE, "board", "gps", rail="GPS"),
    Item("coverage", PLACE, "board", "gps", rail="GPS"),
    Item("gpstime", PLACE, "board", "gps", "gpstime_apply", rail="GPS"),
    Item("mesh", MESH, "board", "mesh", rail="LORA"),
    Item("mesh_replies", MESH, "board", "mesh", rail="LORA", note="It takes a second node to answer."),
    Item("meshcore", MESH, "board", "mesh", "meshcore_engine", rail="LORA"),
    Item("lorawan", MESH, "board", "mesh", rail="LORA"),
    Item("sdr", RADIO, "sdr", "sdr", rail="SDR"),
    Item("fm", RADIO, "sdr", "sdr", rail="SDR"),
    Item("record", RADIO, "sdr", "sdr", rail="SDR"),
    Item("vor", RADIO, "sdr", "sdr", rail="SDR"),
    Item("fox", RADIO, "sdr", "sdr", rail="SDR"),
    Item("antenna_ab", RADIO, "sdr", "sdr", rail="SDR"),
    Item("occupancy", RADIO, "sdr", "sdr", "occupancy_on", rail="SDR"),
    Item("satellites", RADIO, "sdr", "sdr", "satpass_on", rail="SDR"),
    Item("media", SOUND, feature="media"),
    Item("together", SOUND, feature="together", note="Looking a place up needs the internet."),
    Item("microphone", SOUND, "microphone", note="Settings > Audio has its gain and a test."),
    Item("speaker", SOUND, "speaker", note="Settings > Audio has a test sound."),
    Item("squelch", SOUND),
    Item("local_ai", SOUND, feature="localai"),
    Item("library", SOUND, feature="library", flag="library_on"),
    Item("library", SOUND, programs=("kiwix-desktop", "kiwix-serve"), title="Kiwix reader"),
    Item("flipper", PLUG, "flipper", "flipper"),
    Item("marauder", PLUG, "marauder", "flipper"),
    Item("iphone", PLUG, "iphone"),
    Item("webaccess", PLUG, flag="webaccess_enabled", note="Your phone has to be on the same network."),
    Item("modem", PLUG, "modem"),
)
FLAGS = tuple(dict.fromkeys(item.flag for item in ITEMS if item.flag))
SHORT_WAVE = "Short wave also needs an upconverter or an HF receiver, which cannot be checked here."
DECODER_PARTS = {"epirb": "", "remotes": ""}                # these read recordings or the survey, not the air
DECODER_NOTES = {"navtex": SHORT_WAVE, "hfdl": SHORT_WAVE, "same": "There is nothing to hear outside the United States."}
# Debian 12 has no package of these, so the installer cannot add them there.
NOT_IN_DEBIAN_12 = ("adsb", "wxsat")
# Which rows a failed step of the last kit test belongs to.
TESTED = {"power": ("rails",), "wifi": ("wifi_scan",), "gps": ("gps",), "sdr": ("sdr",), "lora": ("mesh",), "usb": ("wifi_listen",)}

# action: ("feature", key), ("decoder", key), ("extras", ""), ("speech", ""), ("settings", "") or None
Row = namedtuple("Row", "key title area state reason action")
KEYS = {"feature": "Set up", "decoder": "Set up", "speech": "Set up", "extras": "Open extras", "settings": "Settings"}

SPIDEV = "/dev/spidev1.0"
BOARD_PACKAGE = "/usr/share/doc/hackergadgets-uconsole-aio-board"
CARD_ID, DONGLE_IDS = ("0e8d", "7961"), {("0bda", "2832"), ("0bda", "2838")}


# ---- looking

def usb_ids(root="/sys"):
    found = set()
    try:
        for folder in (Path(root) / "bus/usb/devices").iterdir():
            try:
                found.add(tuple((folder / name).read_text().strip().lower() for name in ("idVendor", "idProduct")))
            except (OSError, ValueError):
                pass
    except OSError:
        pass
    return found


def parts_here(settings=None, marauder=None, root="/sys", exists=os.path.exists):
    """{part: True, False or None for not checked}, from files the kernel already keeps."""
    from . import data, device_check
    ids = usb_ids(root)
    nets = Path(root) / "class/net"
    try:
        wifi = any((net / "wireless").is_dir() for net in nets.iterdir())
    except OSError:
        wifi = False
    try:
        bluetooth = any(True for _ in (Path(root) / "class/bluetooth").iterdir())
    except OSError:
        bluetooth = False
    board = CARD_ID in ids or exists(SPIDEV) or exists(BOARD_PACKAGE)
    return {"board": board, "sdr": board or bool(ids & DONGLE_IDS), "card": CARD_ID in ids, "wifi": wifi, "bluetooth": bluetooth,
            "flipper": bool(device_check.routes_of("flipper", root)), "iphone": bool(device_check.routes_of("iphone", root)),
            "marauder": marauder, "modem": data.has_modem()}


def read_report(run=subprocess.run):
    """The installer's own list of features, or None when it cannot be read."""
    from . import features
    try:
        done = run(features.REPORT_ARGS, capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return features.parse_report(done.stdout)


def sound_here(run=None):
    """{"microphone": ..., "speaker": ...} from the sound server's list, None for each when no sound server answers."""
    from ops_agent import sound_devices
    found = sound_devices.look(run or sound_devices.run_command)
    return {"microphone": bool(found.inputs), "speaker": bool(found.outputs)} if found.tool else {"microphone": None, "speaker": None}


def last_test():
    """{check key: what went wrong} from the last kit test."""
    from . import kit_test
    try:
        with open(kit_test.path(), encoding="utf-8") as handle:
            held = json.load(handle)
        return {r["key"]: f"{held['when']}: {r['detail']}" for r in held["results"] if r["state"] == "fail"}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def codename(path="/etc/os-release"):
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return ""
    return next((line.partition("=")[2].strip('"\' ') for line in lines if line.startswith("VERSION_CODENAME=")), "")


def decoders_here():
    """{decoder key: (ready, what is missing in words)} for every card on the Decoders tab."""
    from . import decoders_panel as panel
    found = {}
    for spec in panel.DECODERS + panel.EXTRAS:
        ready, missing = panel.decoder_status(spec)
        found[spec.key] = (ready, "" if ready else panel.status_text(False, missing))
    return found


def speech_here():
    """(it can hear, it can speak)"""
    from ops_agent import narrate, transcribe
    from . import model_check
    return bool(transcribe.find_tool() and model_check.readable(transcribe.find_model())), bool(narrate.tool())


def chat_here():
    """What the file check says about Local AI: '' when its engine and a model are here."""
    from . import local_chat, model_check
    if not any(model_check.readable(path) for path in local_chat.models()):
        return "No model file was found."
    said = model_check.chat_package()
    return "" if said == "found" else "Its engine is missing." if said == "missing" else "Its engine could not be checked."


def gather(rails=None, flags=None, marauder=None, which=shutil.which):
    """Everything judge() needs. Slow: call it away from the window's own thread."""
    return {"report": read_report(), "parts": {**parts_here(marauder=marauder), **sound_here()}, "rails": dict(rails or {}), "flags": dict(flags or {}),
            "programs": {name for item in ITEMS for name in item.programs if which(name)}, "decoders": decoders_here(),
            "speech": speech_here(), "chat": chat_here(), "failed": last_test(), "codename": codename()}


# ---- deciding

def _features(facts):
    report = facts.get("report")
    return None if not isinstance(report, dict) else {row["key"]: row for row in report["features"]}


def _part(item, facts):
    """(state, reason) when the part is not here, else None."""
    here = facts["parts"].get(item.part) if item.part else True
    if here:
        return None
    if here is None and item.part in ("microphone", "speaker"):
        return UNKNOWN, "No sound server is answering, so it was not checked."
    if here is None:
        return UNKNOWN, f"Needs {PARTS[item.part]}, which was not checked."
    if item.part == "card" and facts["parts"].get("board") and facts["rails"].get("USB") != "on":
        return SETUP, "The internal card cannot be seen while the USB rail is off. Switch it on in Home, then check again."
    return PART, f"Needs {PARTS[item.part]}."


def _feature(key, facts):
    """(state, reason, action) when the installer has something left to do, else None."""
    if not key:
        return None
    rows = _features(facts)
    if rows is None:
        return UNKNOWN, "The installer's list could not be read.", None
    if key not in rows:
        return UNKNOWN, "The installer here does not offer it. Update first.", None
    row = rows[key]
    if row.get("installed") and row.get("usable") is not False:
        return None
    if row.get("installed"):
        lacking = [*(row.get("missing") or ()), *(row.get("prerequisites_missing") or ())]
        return SETUP, "Installed, but not finished" + (f". Missing: {', '.join(map(str, lacking))}." if lacking else "."), ("feature", key)
    if key in NOT_IN_DEBIAN_12 and facts.get("codename") == "bookworm":
        return SETUP, f"Debian 12 has no package for {row['title']}. Extras from other people says how to build it.", ("extras", "")
    return SETUP, f"Not installed. Add {row['title']}.", ("feature", key)


def _squelch(facts):
    hears, speaks = facts["speech"]
    if not hears:
        return SETUP, "You can type to him. To talk, set up speech in the Media tab.", ("speech", "")
    if not speaks:
        return SETUP, "He hears you but has no voice. Add Spoken voice.", ("feature", "voice")
    return None


def _done(key, rail, note, facts):
    """The row once everything is here: proven or bench, and what to know before using it."""
    held = proven.entry(key)
    good = held is not None and held.state == proven.PROVEN
    said = [("Seen on a uConsole: " if good else "Not proven yet: ") + held.note[0].lower() + held.note[1:]] if held else []
    said += [note] if note else []
    if rail and facts["parts"].get("board") and facts["rails"].get(rail) == "off":
        said.append(f"Its {'LoRa' if rail == 'LORA' else rail} rail is off now.")
    return (READY if good else BENCH), " ".join(said)


def _judge(item, facts):
    out = _part(item, facts)
    if out:
        return (*out, None)
    out = _feature(item.feature, facts)
    if out:
        return out
    if item.programs and not set(item.programs) & set(facts["programs"]):
        return SETUP, "Not installed. It is in Extras from other people.", ("extras", "")
    if item.key == "squelch" and (out := _squelch(facts)):
        return out
    if item.key == "local_ai" and facts["chat"]:
        return SETUP, facts["chat"], ("feature", "localai")
    if item.flag and not facts["flags"].get(item.flag):
        return SETUP, "Switched off. Turn it on in Settings.", ("settings", "")
    return (*_done(item.key, item.rail, item.note, facts), None)


def _decoder(spec, facts):
    from .decoders_panel import SETUP_FEATURES, SOURCE_SETUPS
    part = DECODER_PARTS.get(spec.key, "sdr")
    if part and not facts["parts"].get(part):
        return PART, f"Needs {PARTS[part]}.", None
    ready, words = facts["decoders"].get(spec.key, (False, "Not installed"))
    if ready:
        return (*_done(spec.key, "SDR" if part else "", DECODER_NOTES.get(spec.key, ""), facts), None)
    if spec.key in SOURCE_SETUPS:
        return SETUP, f"{words}. The Decoders tab can build it here.", ("decoder", spec.key)
    if spec.key in SETUP_FEATURES:
        out = _feature(SETUP_FEATURES[spec.key], facts)
        return out or (SETUP, words + ".", ("feature", SETUP_FEATURES[spec.key]))
    return SETUP, f"{words}. It has to be installed by hand.", None


def judge(facts):
    """Every feature as a Row, area by area."""
    from .decoders_panel import DECODERS as SPECS, EXTRAS
    rows = []
    for area in AREAS:
        for item in ITEMS:
            if item.area == area:
                rows.append(Row(item.key, item.title or proven.TABLE[item.key].title, area, *_judge(item, facts)))
        if area == DECODERS:
            rows += [Row(spec.key, spec.title, area, *_decoder(spec, facts)) for spec in SPECS + EXTRAS]
    failed = {key: words for check, words in facts["failed"].items() for key in TESTED.get(check, ())}
    return [row._replace(state=SETUP, reason=f"It failed in the last kit test, {failed[row.key]}")
            if row.key in failed and row.area != DECODERS and row.state in (READY, BENCH) else row for row in rows]


def summary(rows):
    """How many of each, in one line."""
    counts = [(sum(row.state == state for row in rows), words) for state, words in MEANS.items()]
    return "; ".join(f"{n} {words}" for n, words in counts if n) + "."


def text(rows):
    lines = [TITLE, summary(rows), "", ABOUT, POWER]
    for area in AREAS:
        lines += ["", area]
        lines += [f"  {WORDS[row.state]:<13} {row.title}: {row.reason}" for row in rows if row.area == area]
    return "\n".join(lines)


def command(args, say=print, look=gather):
    """`aiov2_ctl --what-works`: the same lists as the app's page, as text."""
    if args:
        say("Usage: aiov2_ctl --what-works")
        return 2
    from . import data
    saved = data.load_settings()
    say(text(judge(look(flags={flag: bool(saved.get(flag)) for flag in FLAGS}))))
    return 0
