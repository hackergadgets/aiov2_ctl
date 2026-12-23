"""
Pure helpers for the Flipper tab's session view: what the plugged-in Flipper says it is, which of the tab's
read-only features can work on it, its clock, and short previews of capture files copied off it.

Nothing here talks to the Flipper or to Qt. The tab feeds in text it already has (the `device_info` answer that
`aiov2_ctl --flipper status` collects, the `date` answer, a capture file copied to the uConsole) and shows what
comes back, so all of it can be tested without a Flipper.
"""
import html as _html
import re

_KEY_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _clean(value, limit=120):
    """A value safe to show: control characters dropped, length capped."""
    return _CONTROL_RE.sub("", str(value)).strip()[:limit]


def _norm_key(key):
    # Older firmware prints `firmware_origin_fork`, newer `info device` prints `firmware.origin.fork`.
    return key.strip().lower().replace(".", "_").replace(" ", "_")


# ---- 1. What the Flipper says it is ------------------------------------------------------------------------

def parse_device_info(source):
    """A small record from the Flipper's own device information.

    `source` is either the text of `device_info` / `info device` ('key : value' lines) or the dict that
    `aiov2_ctl --flipper status --json` already holds under "device". Only what the device reports is used:
    the origin (stock or a fork) is the device's own `firmware_origin_fork`, never guessed from a version
    string. Returns {} for empty or unrecognisable input."""
    if isinstance(source, dict):
        pairs = list(source.items())
    elif isinstance(source, str):
        pairs = [line.partition(":")[::2] for line in source.splitlines() if ":" in line]
    else:
        return {}
    kv = {}
    for key, value in pairs:
        if not isinstance(key, str) or value is None:
            continue
        key, value = _norm_key(key), _clean(value)
        if _KEY_RE.match(key) and value:
            kv[key] = value
    if not any(k.startswith(("hardware_", "firmware_", "radio_")) for k in kv):
        return {}

    def pair(major, minor):
        if kv.get(major) is None:
            return ""
        return kv[major] + (f".{kv[minor]}" if kv.get(minor) is not None else "")

    radio = pair("radio_stack_major", "radio_stack_minor")
    if radio and kv.get("radio_stack_type"):
        radio += f" (type {kv['radio_stack_type']})"      # a number on the device; not decoded here
    modules = []
    for key, name, yes, no in (("radio_alive", "Bluetooth radio core", "running", "not running"),
                               ("enclave_valid", "secure enclave", "valid", "not valid")):
        if key in kv:
            state = kv[key].lower()
            modules.append((name, yes if state in ("true", "1", "yes") else no if state in ("false", "0", "no")
                            else kv[key]))
    return {
        "model": kv.get("hardware_model", ""),
        "name": kv.get("hardware_name", ""),
        "hardware_version": kv.get("hardware_ver", ""),
        "region": kv.get("hardware_region", ""),
        "firmware_version": kv.get("firmware_version", ""),
        "branch": kv.get("firmware_branch", ""),
        "origin": kv.get("firmware_origin_fork", ""),
        "origin_git": kv.get("firmware_origin_git", ""),
        "commit": kv.get("firmware_commit", ""),
        "build_date": kv.get("firmware_build_date", ""),
        "radio_stack": radio,
        "rpc_version": pair("protobuf_version_major", "protobuf_version_minor"),
        "modules": modules,
    }


def about_rows(record):
    """[(label, value)] for the tab's compact 'About this Flipper' block."""
    if not record:
        return [("Details", "The Flipper has not described itself yet.")]
    hw = " ".join(x for x in (record.get("model") or "Flipper",
                              f"“{record['name']}”" if record.get("name") else "",
                              f"hardware {record['hardware_version']}" if record.get("hardware_version") else "")
                  if x)
    fw = record.get("firmware_version") or "not reported"
    if record.get("build_date"):
        fw += f", built {record['build_date']}"
    origin = record.get("origin") or "not reported"
    if record.get("origin_git"):
        origin += f" ({record['origin_git']})"
    rows = [("Hardware", hw), ("Firmware", fw), ("Branch", record.get("branch") or "not reported"),
            ("Origin", origin), ("Radio stack", record.get("radio_stack") or "not reported")]
    if record.get("modules"):
        rows.append(("Reports", ", ".join(f"{n} {s}" for n, s in record["modules"])))
    return rows



# ---- 2. Which of the tab's features can work on this Flipper ---------------------------------------------

FEATURES = {
    "live_screen": "Live display",
    "files": "File browser",
    "copy": "Copy to uConsole",
    "send": "Send a file / new folder / install",
    "apps": "App list",
    "pins": "Reading the header pins",
    "clock": "Clock check",
    "listen": "Sub-GHz listen (receive only)",
}
_NEEDS_RPC = ("live_screen", "copy", "send")       # these go over the protobuf RPC session
_NEEDS_SD = ("files", "copy", "send")


def capabilities(record, status=None):
    """{feature: (available, reason)} for the tab's existing features.

    A feature is only switched off on real evidence that it cannot work: the Flipper is in USB-UART Bridge
    mode, it reports no SD card, or it described itself without an RPC (protobuf) version, which the screen
    and file transfers need. When the Flipper has not described itself at all nothing is switched off, so an
    unexpected device_info layout never takes away something that works today."""
    status = status or {}
    out = {}
    for key in FEATURES:
        ok, why = True, ""
        if status.get("mode") == "bridge":
            ok, why = False, "The Flipper is in USB-UART Bridge mode. Press Back on it for the CLI."
        elif key in _NEEDS_SD and status.get("sd_card") == "missing":
            ok, why = False, "The Flipper reports no SD card."
        elif key in _NEEDS_RPC and record and not record.get("rpc_version"):
            ok, why = False, "This firmware does not report an RPC version, which this needs."
        out[key] = (ok, why)
    return out


def unavailable_rows(caps):
    """[(feature label, reason)] for the features switched off, to show under the About block."""
    return [(FEATURES.get(k, k), why) for k, (ok, why) in (caps or {}).items() if not ok]


def available(caps, feature):
    """True unless `caps` says the feature cannot work (unknown features are left alone)."""
    return bool((caps or {}).get(feature, (True, ""))[0])



# ---- 3. The Flipper's clock ------------------------------------------------------------------------------
# The Flipper's real-time clock keeps local wall-clock time with no time zone. So both sides are compared as
# naive local times: the Flipper's `date` answer as printed, and this computer's local time as printed by
# `aiov2_ctl --flipper clock` straight after it. Setting the clock writes this computer's local time. Nothing
# is ever set automatically: only the tab's button, after the person confirms, runs `clock set --yes`.
import datetime as _dt

_STAMP_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
CLOCK_TOLERANCE_S = 2          # the serial round trip takes about a second


def parse_stamp(text):
    """The first 'YYYY-MM-DD HH:MM:SS' in `text` as a naive datetime, or None."""
    m = _STAMP_RE.search(text or "")
    if not m:
        return None
    try:
        return _dt.datetime(*(int(g) for g in m.groups()))
    except ValueError:
        return None


def clock_reading(text):
    """(flipper time, computer time) from the 'Flipper clock:' and 'This computer:' lines, None where missing."""
    flipper = computer = None
    for line in (text or "").splitlines():
        if line.startswith("Flipper clock:"):
            flipper = parse_stamp(line)
        elif line.startswith("This computer:"):
            computer = parse_stamp(line)
    return flipper, computer


def clock_offset(flipper, computer):
    """Whole seconds the Flipper is ahead (positive) or behind (negative), or None."""
    if not isinstance(flipper, _dt.datetime) or not isinstance(computer, _dt.datetime):
        return None
    return round((flipper - computer).total_seconds())


def duration_text(seconds):
    """'3 min 12 s', '2 h 5 min', '4 days 1 h': at most the two largest units."""
    seconds = abs(int(seconds))
    parts = []
    for size, unit in ((86400, "days"), (3600, "h"), (60, "min"), (1, "s")):
        count, seconds = divmod(seconds, size)
        if count or parts:
            parts.append(f"{count} {'day' if unit == 'days' and count == 1 else unit}")
    parts = parts[:2]
    while len(parts) > 1 and parts[-1].startswith("0 "):
        parts.pop()
    return " ".join(parts) or "0 s"


def clock_text(offset):
    if offset is None:
        return "Could not read the Flipper's clock."
    if abs(offset) <= CLOCK_TOLERANCE_S:
        return f"Flipper clock matches this computer (within {CLOCK_TOLERANCE_S} s)."
    return f"Flipper clock is {duration_text(offset)} {'ahead of' if offset > 0 else 'behind'} this computer."


def clock_args():
    return ["aiov2_ctl", "--flipper", "clock"]


def clock_set_args():
    return ["aiov2_ctl", "--flipper", "clock", "set", "--yes"]


CLOCK_SET_QUESTION = ("Set the Flipper's clock to this computer's local time? The Flipper keeps local time "
                      "with no time zone. The clock is read again afterwards to check.")



# ---- 4. Previews of capture files copied to the uConsole -----------------------------------------------------
# Flipper capture files are 'Key: value' text with a 'Filetype:' first line. The preview only states plain facts
# from the header (frequency, preset, protocol, signal names, the stated card or tag type). Keys, UIDs, codes and
# raw samples are never shown. Nothing here runs, sends or re-sends anything: it reads a local copy.
CAPTURE_EXTENSIONS = (".sub", ".ir", ".nfc", ".rfid")
MAX_PREVIEW_BYTES = 256 * 1024
NOT_SHOWN = "Contains key data, not shown."
_SAVED_RE = re.compile(r"^Saved \d+ bytes to (.+)$")
SUBGHZ_PRESETS = {
    "FuriHalSubGhzPresetOok270Async": "AM270 (OOK)",
    "FuriHalSubGhzPresetOok650Async": "AM650 (OOK)",
    "FuriHalSubGhzPreset2FSKDev238Async": "FM238 (2-FSK)",
    "FuriHalSubGhzPreset2FSKDev476Async": "FM476 (2-FSK)",
    "FuriHalSubGhzPresetMSK99_97KbAsync": "MSK 99.97 kbit/s",
    "FuriHalSubGhzPresetGFSK9_99KbAsync": "GFSK 9.99 kbit/s",
    "FuriHalSubGhzPresetCustom": "custom preset",
}


def is_capture(path):
    return isinstance(path, str) and path.lower().endswith(CAPTURE_EXTENSIONS)


def saved_path(line):
    """The local path from aiov2_ctl's 'Saved N bytes to PATH' line, or ''."""
    m = _SAVED_RE.match((line or "").strip())
    return m.group(1) if m else ""


def _pairs(text):
    """[(key, value)] from the file, or None when the first real line is not 'Filetype:'."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    if not lines or not lines[0].startswith("Filetype:"):
        return None
    out = []
    for line in lines:
        if line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        out.append((key.strip(), _clean(value, 60)))
    return out


def _first(pairs, key):
    return next((v for k, v in pairs if k == key), "")


def _has(pairs, *keys):
    return any(k in keys for k, _ in pairs)


def _mhz(value):
    try:
        hz = int(value)
    except (TypeError, ValueError):
        return ""
    return f"{hz / 1e6:.3f}".rstrip("0").rstrip(".") + " MHz" if 0 < hz < 10**10 else ""


def _sentence(head, facts, tail=""):
    body = head + (": " + ", ".join(f for f in facts if f) if any(facts) else "")
    return body + "." + (" " + tail if tail else "")


def summarise_capture(text):
    """One honest preview line for a Flipper capture file's text."""
    pairs = _pairs(text)
    if pairs is None:
        return "Not a Flipper capture file this can read."
    filetype = _first(pairs, "Filetype")
    low = filetype.lower()
    if "subghz" in low:
        protocol = _first(pairs, "Protocol")
        raw = "raw" in low or protocol.upper() == "RAW" or _has(pairs, "RAW_Data")
        preset = _first(pairs, "Preset")
        bits = _first(pairs, "Bit")
        facts = [_mhz(_first(pairs, "Frequency")), SUBGHZ_PRESETS.get(preset, preset),
                 f"protocol {protocol}" if protocol and protocol.upper() != "RAW" else "",
                 f"{bits} bit" if bits.isdigit() else ""]
        if raw:
            return _sentence("Sub-GHz raw samples", facts, "The samples are not shown.")
        return _sentence("Sub-GHz key file", facts, NOT_SHOWN if _has(pairs, "Key", "Data", "Secplus_packet_1")
                         else "")
    if low.startswith("ir "):
        names = [v for k, v in pairs if k == "name" and v]
        protocols = sorted({v for k, v in pairs if k == "protocol" and v})
        raw = sum(1 for k, v in pairs if k == "type" and v == "raw")
        shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
        facts = [f"{len(names)} signal{'s' if len(names) != 1 else ''}" + (f" ({shown})" if shown else ""),
                 f"protocols {', '.join(protocols)}" if protocols else "", f"{raw} raw" if raw else ""]
        return _sentence("Infrared file", facts, "The codes are not shown." if names else "")
    if "nfc" in low:
        kind = _first(pairs, "Device type")
        return _sentence("NFC file", [f"type {kind}" if kind else "type not stated"],
                         NOT_SHOWN if _has(pairs, "UID", "ATQA", "SAK") or any(
                             k.startswith(("Block ", "Page ", "Sector ")) for k, _ in pairs) else "")
    if "rfid" in low:
        kind = _first(pairs, "Key type")
        return _sentence("125 kHz RFID file", [f"type {kind}" if kind else "type not stated"],
                         NOT_SHOWN if _has(pairs, "Data") else "")
    return f"A Flipper file of type “{filetype or 'unknown'}”, not a capture this can preview."


def preview_file(path):
    """The preview line for a capture copied to this computer, or '' when it cannot be read."""
    if not is_capture(path):
        return ""
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_PREVIEW_BYTES + 1)
    except OSError:
        return ""
    if len(data) > MAX_PREVIEW_BYTES:
        return "Too big to preview."
    return summarise_capture(data.decode("utf-8", errors="replace"))




# ---- 5. The Home screen's Flipper block ------------------------------------------------------------------
# Home does not advertise a Flipper. With none plugged in there is no Flipper row at all; while one is plugged
# in a small block appears in the rack and says what is known about it. Everything shown is something the app
# already holds: the status `aiov2_ctl --flipper status` collected (mode, device information, battery, SD card,
# port), whether this app is mirroring its display, and whether the Flipper tab is running a command. The
# Flipper does not report which of its own apps is open, so that is never shown or guessed.
HOME_ROLES = ("label", "text", "good", "warn")      # the palette colours the block's wording is drawn in


def _battery_level(battery):
    if not isinstance(battery, dict):
        return None
    try:
        level = int(str(battery.get("charge.level")).strip())
    except (TypeError, ValueError):
        return None
    return level if 0 <= level <= 100 else None


def home_status(status, present=True, live=False, busy=False):
    """What the Home screen shows for the Flipper: None when there is none, else a small record.

    `status` is the window's last Flipper status and `present` is whether the app currently counts a Flipper as
    plugged in (its tab is there). `live` is whether the app is mirroring the Flipper's display, `busy` whether
    the Flipper tab is in the middle of a command. Nothing is probed here.

    The record: `name` and `firmware` as the Flipper states them ('' when it has not described itself),
    `state` (CONNECTED, BRIDGE or NO ANSWER) with its `level`, `doing` (what the link is being used for),
    and `battery`, `sd` and `port` where the status has them."""
    if not present or not isinstance(status, dict):
        return None
    mode = status.get("mode")
    if not (status.get("device") or status.get("port") or mode in ("cli", "bridge")):
        return None
    record = parse_device_info(status.get("device"))
    firmware = record.get("firmware_version", "")
    if firmware and record.get("origin"):
        firmware += f" ({record['origin']})"
    answering = mode == "cli" and bool(status.get("device"))
    if mode == "bridge":
        state, level, doing = "BRIDGE", "good", "USB-UART BRIDGE"
    elif not answering:
        state, level, doing = "NO ANSWER", "warn", "WAITING FOR ITS CLI"
    elif live:
        state, level, doing = "CONNECTED", "good", "SHOWING ITS DISPLAY"
    elif busy:
        state, level, doing = "CONNECTED", "good", "RUNNING A COMMAND"
    else:
        state, level, doing = "CONNECTED", "good", "CLI READY"
    level_pct = _battery_level(status.get("battery"))
    port = _clean(status.get("port") or "", 40)
    return {
        "name": record.get("name", ""),
        "firmware": firmware,
        "state": state,
        "level": level,
        "doing": doing,
        "battery": "" if level_pct is None else f"{level_pct}%",
        "sd": {"missing": "NO SD", "present": "SD OK"}.get(status.get("sd_card"), ""),
        "port": port.rsplit("/", 1)[-1],
    }


def home_lines(info, chars=36):
    """(heading, state, detail) for the two lines of Home's Flipper block, or None when there is no Flipper.

    The heading and the state share the first line, so the heading is cut to leave room for the state. The
    detail starts with what the Flipper is doing and then takes as many of the other facts as fit in `chars`
    characters, whole ones only, in order: firmware, battery, SD card, port."""
    if not info:
        return None
    chars = max(12, int(chars))
    state = info.get("state", "")
    head = "FLIPPER" + (f" {info['name'].upper()}" if info.get("name") else "")
    room = max(7, chars - len(state) - 2)
    if len(head) > room:
        head = head[:room - 1] + "~" if room >= 10 else "FLIPPER"     # never a cut-off "FLIPPE~"
    parts = [info.get("doing", "")]
    for extra in (f"FW {info['firmware'].upper()}" if info.get("firmware") else "",
                  f"BAT {info['battery']}" if info.get("battery") else "",
                  info.get("sd", ""), info.get("port", "").upper()):
        if extra and len("  ".join(parts + [extra])) <= chars:
            parts.append(extra)
    detail = "  ".join(p for p in parts if p)
    if len(detail) > chars:
        detail = detail[:chars - 1] + "~"
    return head, state, detail



# ---- 6. The tools row: device report, Wi-Fi board check, listening, and the live display stream ----------
# Still nothing here talks to the Flipper. These build the `aiov2_ctl --flipper` commands the tab runs and
# turn their answers into the short text the tools row shows.
import json as _json

LISTEN_SECONDS = 10
# Common licence-free frequencies, offered as places to listen. Listening is receive only on every one.
LISTEN_FREQUENCIES = (("433.92 MHz", 433_920_000), ("868.35 MHz", 868_350_000),
                      ("315 MHz", 315_000_000), ("915 MHz", 915_000_000))
_PACKETS_RE = re.compile(r"Packets received\s*:?\s*(\d+)", re.IGNORECASE)
_PROTOCOL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 _+/\-]{0,30}?) (\d{1,3}) ?bit$")
_LISTENED_RE = re.compile(r"^Listened on (\d+) Hz for ([0-9.]+) s")
WIFI_HOW = ("A Flipper Zero has no Wi-Fi of its own, and it cannot say what is plugged into its header. To check "
            "for a Wi-Fi dev board: press Start the bridge, or on the Flipper open GPIO > USB-UART Bridge, then press "
            "Wi-Fi board check again.")


def status_args():
    return ["aiov2_ctl", "--flipper", "status", "--json"]


def parse_status(text):
    """The status dictionary from `aiov2_ctl --flipper status --json` output, or {}."""
    text = text or ""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        status = _json.loads(text[start:end + 1])
    except ValueError:
        return {}
    return status if isinstance(status, dict) else {}


def wifi_board_text(status):
    """What is known about a Wi-Fi dev board, and the step that finds out when it is not known yet."""
    state = (status or {}).get("wifi_board")
    if state == "present":
        return "Wi-Fi dev board: answering (Marauder) through the USB-UART Bridge. The Marauder tab uses it."
    if state == "not-detected":
        return ("Wi-Fi dev board: no answer through the USB-UART Bridge. Check the board is seated on the header "
                "and has Marauder on it, then press Wi-Fi board check again.")
    return WIFI_HOW


def info_rows(record, status):
    """[(label, value)] for the Device report tool: what this Flipper says about itself and its radios.

    Only what was reported is stated. The Bluetooth row comes from the device's own radio stack fields; the
    Wi-Fi row is the dev board check, because a Flipper has no Wi-Fi of its own."""
    status = status or {}
    rows = [(label, value) for label, value in about_rows(record) if label in ("Hardware", "Firmware", "Origin")]
    level = _battery_level(status.get("battery"))
    if level is not None:
        rows.append(("Battery", f"{level}%"))
    if charging_text(status.get("battery")):
        rows.append(("Charging", charging_text(status["battery"])))
    sd = {"present": "present", "missing": "none found"}.get(status.get("sd_card"))
    if sd:
        rows.append(("SD card", sd))
    ble = (record or {}).get("radio_stack") or "not reported"
    core = dict((record or {}).get("modules") or []).get("Bluetooth radio core")
    rows.append(("Bluetooth LE", ble + (f", core {core}" if core else "")))
    board = {"present": "dev board answering", "not-detected": "no dev board answering"}.get(
        status.get("wifi_board"), "none built in; dev board not checked")
    rows.append(("Wi-Fi", board))
    return rows


def listen_args(hz, seconds=LISTEN_SECONDS):
    return ["aiov2_ctl", "--flipper", "listen", "subghz", str(int(hz)), "--seconds", str(int(seconds))]


def listen_summary(text):
    """One line for what a listen heard: the Flipper's own packet count and the protocol names it printed.
    Keys, serials and button codes in the Flipper's output are never shown."""
    count = where = None
    protocols = []
    for line in (text or "").splitlines():
        line = _clean(line)
        m = _PACKETS_RE.search(line)
        if m:
            count = int(m.group(1))
        m = _LISTENED_RE.match(line)
        if m:
            where = f"on {_mhz(m.group(1))} in {m.group(2)} s"
        m = _PROTOCOL_RE.match(line)
        if m and f"{m.group(1)} {m.group(2)} bit" not in protocols:
            protocols.append(f"{m.group(1)} {m.group(2)} bit")
    if where is None:
        return "The Flipper did not report a finished listen."
    seen = f" ({', '.join(protocols[:4])}{' and more' if len(protocols) > 4 else ''})" if protocols else ""
    if count is None:
        heard = "Decoded signals" if protocols else "Nothing decoded"
    else:
        heard = "Nothing decoded" if count == 0 else f"{count} packet{'s' if count != 1 else ''} decoded"
    tail = " Key data is not shown." if protocols or count else ""
    return f"{heard} {where}{seen}. Receive only: nothing was sent.{tail}"


# The live display. `aiov2_ctl --flipper screen --stream` keeps one stream open and writes a record per changed
# frame: STREAM_MAGIC then STREAM_FRAME_BYTES bytes, 128 x 64, one bit a pixel, row by row, 16 bytes a row,
# leftmost pixel in the top bit, a set bit meaning the pixel is on.
STREAM_MAGIC = b"FZS1"
STREAM_W, STREAM_H = 128, 64
STREAM_FRAME_BYTES = STREAM_W * STREAM_H // 8
STREAM_SECONDS = 6       # one run; shorter than the 15 s other commands wait for the port, so they get a turn


def stream_args(seconds=STREAM_SECONDS):
    return ["aiov2_ctl", "--flipper", "screen", "--stream", "--seconds", str(int(seconds))]


def next_stream_frame(read):
    """(frame, stray) from a stream: the next frame's bytes, or None with whatever arrived in its place.

    `read(n)` must return exactly n bytes unless the stream has ended. None means stop reading: the stream
    ended, or what came was not a frame (an error line, or the usage text of an aiov2_ctl too old to stream)."""
    head = read(len(STREAM_MAGIC)) or b""
    if head != STREAM_MAGIC:
        return None, head
    body = read(STREAM_FRAME_BYTES) or b""
    return (body, b"") if len(body) == STREAM_FRAME_BYTES else (None, b"")


def stream_unsupported(stray):
    """True when what came back in place of a frame is aiov2_ctl's usage text: it does not know --stream."""
    return bytes(stray or b"").startswith(b"Usag")


# ---- 7. What it has saved, its Marauder logs, and apps from Flipper's own catalogue ----------------------

def saved_args(kind=""):
    return ["aiov2_ctl", "--flipper", "saved", *([kind] if kind else []), "--json"]


def logs_args():
    return ["aiov2_ctl", "--flipper", "logs", "pull", "--json"]


def catalogue_args(app, pin=""):
    return ["aiov2_ctl", "--flipper", "catalogue", app, *(["--sha256", pin] if pin else ["--json"])]


def saved_html(found):
    """How many of each kind are saved, each with a link that lists its names. Names only show once opened."""
    lines = []
    for kind, row in (found or {}).items():
        if not isinstance(row, dict) or not _KEY_RE.match(kind):
            continue
        count = f"{row.get('count', 0)}{'' if row.get('complete', True) else ' or more'}"
        lines.append(f"{_html.escape(str(row.get('label', kind)))}: {count}"
                     + (f' <a href="{kind}">Show names</a>' if row.get("count") and "names" not in row else ""))
        lines += ["&nbsp;&nbsp;" + _html.escape(_clean(name)) for name in row.get("names", ())]
    return "<br>".join(lines + ["Nothing was opened: no key, card or code is read."]) if lines else ""


def logs_text(done):
    if not done or "copied" not in done:
        return "No answer from the Flipper."
    if not any(done.get(key) for key in ("copied", "already_here", "failed")):
        return "No Marauder logs are on the Flipper."
    text = f"Marauder logs: {done['copied']} copied, {done.get('already_here', 0)} already here."
    if done.get("failed"):
        text += f" {done['failed']} could not be copied."
    return text + f" They are private, in {done.get('folder', '')}. Nothing was changed on the Flipper."


def catalogue_question(entry):
    return (f"Install {entry['name']} {entry['version']} on the Flipper? {entry['about']}\n\n"
            f"From {entry['source']}, built for firmware API {entry['api']}.\nSHA-256 {entry['sha256']}\n\n"
            "Only this exact build is installed. An app that is already there is not replaced.")


# ---- 8. Charging, and starting the USB-UART Bridge from here ---------------------------------------------

BRIDGE_QUESTION = ("Start the USB-UART Bridge on the Flipper? I open its GPIO app and press OK once, so it must be on its "
                   "home screen. While the bridge runs the Flipper's screen, files and apps are not available here. Press "
                   "Back on the Flipper to end it.")


def bridge_args():
    return ["aiov2_ctl", "--flipper", "bridge", "--yes"]


def charging_text(battery):
    """'charging, 870 mA into its battery' from the status, or '' when the Flipper did not say."""
    battery = battery if isinstance(battery, dict) else {}
    state = battery.get("charge.state")
    if state not in ("charging", "charged", "discharging"):
        return ""
    current = re.fullmatch(r"-?([0-9]{1,6})", str(battery.get("battery.current", "")))
    if state != "charging" or not current or not int(current[1]):
        return state
    return f"charging, {int(current[1])} mA into its battery"
