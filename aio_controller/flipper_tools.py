"""Flipper and Marauder commands built on the serial clients in devices.py.

What the Flipper has saved, its Marauder logs, its charging, apps checked against its firmware, starting the
USB-UART Bridge, and Marauder results as JSON. Nothing here transmits, emulates or writes to a card."""
import argparse
import hashlib
import json
import os
import re
import struct
import tempfile
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from .devices import (
    CAPTURES_DIR, FLIPPER_APP_CATEGORIES, FLIPPER_MAX_APP_BYTES, MARAUDER_LISTS, MARAUDER_SCAN_MODES,
    FlipperCli, FlipperError, FlipperRpc, FlipperRpcError, MarauderError, MarauderLog,
    MarauderSerial, _flipper_port, _marauder_port, flipper_check_app, flipper_command, flipper_install,
    flipper_safe_arg, marauder_command, marauder_scan, parse_flipper_kv, parse_flipper_storage_list,
    parse_marauder_aps, probe_wifi_board
)
from .telemetry import Telemetry


# ---- What the Flipper has saved: how many, and the names only when one kind is asked for ----
# Folders and endings are the firmware's own (nfc_app_i.h, lfrfid_i.h, infrared_app_i.h, subghz). Files are
# never opened, so no key, card or code is read. "assets" holds the firmware's own dictionaries and remotes.
FLIPPER_SAVED = {
    "nfc": ("NFC cards", "/ext/nfc", ".nfc"),
    "rfid": ("125 kHz RFID tags", "/ext/lfrfid", ".rfid"),
    "infrared": ("Infrared remotes", "/ext/infrared", ".ir"),
    "subghz": ("Sub-GHz files", "/ext/subghz", ".sub"),
}
FLIPPER_SAVED_FOLDERS = 40


def flipper_folder(cli: FlipperCli, path: str) -> list[tuple[str, str, str]]:
    """A folder's entries. A folder that is not there is an empty one."""
    try:
        return parse_flipper_storage_list(cli.run(f"storage list {flipper_safe_arg(path)}"))
    except FlipperError as exc:
        if "not exist" in str(exc).lower():
            return []
        raise


def flipper_saved(cli: FlipperCli, kind: str) -> dict[str, Any]:
    label, root, ending = FLIPPER_SAVED[kind]
    names, complete, waiting, looked = [], True, [root], 0
    while waiting:
        if looked >= FLIPPER_SAVED_FOLDERS:
            complete = False
            break
        folder = waiting.pop(0)
        looked += 1
        for what, name, _size in flipper_folder(cli, folder):
            path = f"{folder}/{name}"
            if what == "file" and name.lower().endswith(ending):
                names.append(path[len(root) + 1:])
            elif what == "dir" and path != f"{root}/assets":
                try:
                    waiting.append(flipper_safe_arg(path))
                except FlipperError:
                    complete = False
    return {"label": label, "count": len(names), "complete": complete, "names": sorted(names, key=str.lower)}


def flipper_saved_command(cli: FlipperCli, kind: str | None, as_json: bool) -> None:
    found = {key: flipper_saved(cli, key) for key in ([kind] if kind else FLIPPER_SAVED)}
    if not kind:
        for row in found.values():
            del row["names"]
    if as_json:
        print(json.dumps(found, indent=2))
        return
    for row in found.values():
        print(f"{row['label']}: {row['count']}" + ("" if row["complete"] else " or more (some folders were not read)"))
        for name in row.get("names", ()):
            print(f"  {name}")


# ---- Marauder logs from the Flipper's SD card ----
# The folders are the Marauder app's own (wifi_marauder_app_i.h). Read only on the Flipper.
FLIPPER_MARAUDER_ROOT = "/ext/apps_data/marauder"
FLIPPER_MARAUDER_FOLDERS = ("logs", "pcaps", "dumps")


def flipper_marauder_files(cli: FlipperCli) -> list[tuple[str, str]]:
    return [(folder, name) for folder in FLIPPER_MARAUDER_FOLDERS
            for what, name, _size in flipper_folder(cli, f"{FLIPPER_MARAUDER_ROOT}/{folder}") if what == "file"]


def _file_md5(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "md5").hexdigest()


def _free_or_same(path: str, digest: str) -> tuple[str, bool]:
    """(where to save, already held). The Marauder app reuses names, so a different file gets a number."""
    stem, ending = os.path.splitext(path)
    number = 1
    while os.path.lexists(path):
        if os.path.isfile(path) and _file_md5(path) == digest:
            return path, True
        number += 1
        path = f"{stem}-{number}{ending}"
    return path, False


def flipper_logs_pull(cli: FlipperCli, files: Iterable[tuple[str, str]]) -> dict[str, Any]:
    root = os.path.join(CAPTURES_DIR, "flipper", "marauder")
    for folder in (CAPTURES_DIR, os.path.dirname(root), root):
        os.makedirs(folder, mode=0o700, exist_ok=True)
    done: dict[str, Any] = {"copied": 0, "already_here": 0, "failed": 0, "folder": root}
    cli.timeout = 60.0                  # the Flipper takes its time over the checksum of a long capture
    with FlipperRpc(cli) as rpc:
        for folder, name in files:
            try:
                remote = flipper_safe_arg(f"{FLIPPER_MARAUDER_ROOT}/{folder}/{name}")
                digest = rpc.md5(remote)
                where = os.path.join(root, folder)
                os.makedirs(where, mode=0o700, exist_ok=True)
                local, held = _free_or_same(os.path.join(where, os.path.basename(name)), digest)
                if held:
                    done["already_here"] += 1
                    continue
                data = rpc.read(remote)
            except FlipperRpcError:
                done["failed"] += 1
                continue
            except FlipperError as exc:
                if "unusual argument" not in str(exc):
                    raise
                done["failed"] += 1
                continue
            if hashlib.md5(data).hexdigest() != digest:
                done["failed"] += 1
                continue
            fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            done["copied"] += 1
    return done


def flipper_logs_command(cli: FlipperCli, pull: bool, as_json: bool) -> int:
    files = flipper_marauder_files(cli)
    if not pull:
        counts = {folder: sum(where == folder for where, _ in files) for folder in FLIPPER_MARAUDER_FOLDERS}
        if as_json:
            print(json.dumps(counts, indent=2))
        else:
            print("Marauder files on the Flipper: " + ", ".join(f"{n} in {folder}" for folder, n in counts.items()))
            if files:
                print("Copy them here with: aiov2_ctl --flipper logs pull")
        return 0
    done = flipper_logs_pull(cli, files) if files else {"copied": 0, "already_here": 0, "failed": 0, "folder": ""}
    if as_json:
        print(json.dumps(done, indent=2))
    elif not files:
        print("No Marauder logs are on the Flipper.")
    else:
        print(f"Copied {done['copied']}, already here {done['already_here']}, failed {done['failed']}. "
              f"They are in {done['folder']} (private).")
    return 1 if done["failed"] else 0


# ---- Charging ----
# `info power` is the only charging information the Flipper's command line gives, and it has no command to
# stop charging (power_cli.c), so this reads and says what can be done instead.

def _number(text: str | None) -> int | None:
    return int(text) if re.fullmatch(r"-?[0-9]{1,6}", text or "") else None


def flipper_power(cli: FlipperCli) -> dict[str, Any]:
    power = parse_flipper_kv(cli.run("info power"))
    state = power.get("charge.state", "")
    if state not in ("charging", "charged", "discharging"):
        raise FlipperError("The Flipper did not say whether it is charging.")
    return {"state": state, "level": _number(power.get("charge.level")),
            "battery_ma": _number(power.get("battery.current")), "uconsole_on_charger": Telemetry.ac_online()}


def flipper_power_text(power: Mapping[str, Any]) -> str:
    level = "" if power["level"] is None else f" at {power['level']}%"
    current = power["battery_ma"]
    flow = "" if not current else f", {abs(current)} mA {'into' if power['state'] == 'charging' else 'at'} its battery"
    source = {True: "The uConsole is on its charger.", False: "The uConsole is on its own battery."}.get(
        power["uconsole_on_charger"], "The uConsole's own power source is not known.")
    text = f"The Flipper is {power['state']}{level}{flow}. {source}"
    if power["state"] == "charging" and power["uconsole_on_charger"] is False:
        text += (" It is draining the uConsole. The Flipper has no command to stop charging, so unplug it, or "
                 "switch the USB rail off if nothing else needs it.")
    return text


# ---- Apps: checksum and firmware API ----
# A .fap states what it was built for in its .fapmeta section (application_manifest.h: magic, manifest
# version, API minor, API major, hardware target). The Flipper's loader compares the API major and the target.
FAP_MAGIC = 0x52474448
CATALOGUE_URL = "https://catalog.flipperzero.one/api/v0/0"      # documented at catalog.flipperzero.one/docs
FLIPPER_CATALOGUE = {
    "esp32_wifi_marauder": ("GPIO", "Marauder companion. Its own menu on the Flipper can also send attacks."),
    "gps_nmea": ("GPIO", "Shows a GPS module on the header."),
    "uart_terminal": ("GPIO", "A terminal for a serial device on the header."),
    "air_mouse": ("GPIO", "A motion mouse. Needs a BMI160 module on the header."),
}


def flipper_fap_built_for(data: bytes) -> tuple[int, int, int]:
    """(API major, API minor, hardware target) from an app, or FlipperError."""
    try:
        if data[:6] != b"\x7fELF\x01\x01":
            raise ValueError
        table, = struct.unpack_from("<I", data, 32)
        size, count, names = struct.unpack_from("<HHH", data, 46)
        sections = [struct.unpack_from("<10I", data, table + i * size) for i in range(count)]
        for section in sections:
            start = sections[names][4] + section[0]
            if data[start:start + 9] == b".fapmeta\0":
                magic, version, minor, major, target = struct.unpack_from("<IIHHH", data, section[4])
                if magic == FAP_MAGIC and version == 1:
                    return major, minor, target
    except (struct.error, IndexError, ValueError):
        pass
    raise FlipperError("That file does not say which Flipper firmware it was built for, so it is not installed.")


def flipper_firmware_api(device: Mapping[str, str]) -> tuple[int, int, int]:
    """(API major, API minor, hardware target) the Flipper reports."""
    found = [_number(device.get(key)) for key in ("firmware_api_major", "firmware_api_minor", "firmware_target")]
    if None in found:
        raise FlipperError("The Flipper did not report its firmware API, so an app cannot be matched to it.")
    return found[0], found[1], found[2]


def flipper_check_api(app: tuple[int, int, int], flipper: tuple[int, int, int]) -> str:
    """'' or a note when the app fits this firmware. FlipperError when it does not."""
    if app[2] != flipper[2]:
        raise FlipperError(f"That app is for hardware target f{app[2]}, and this Flipper is f{flipper[2]}.")
    if app[0] != flipper[0]:
        raise FlipperError(f"That app was built for firmware API {app[0]}.{app[1]}, and this Flipper has "
                           f"{flipper[0]}.{flipper[1]}. Get the build that matches.")
    if app[1] > flipper[1]:
        return (f"Built for API {app[0]}.{app[1]}, a little newer than this Flipper's {flipper[0]}.{flipper[1]}. "
                "The Flipper may refuse to open it.")
    return ""


def flipper_install_checked(port: str | None, local: str, category: str, pin: str | None, force: bool) -> None:
    checked = flipper_check_app(local, category)
    data = checked[1]
    digest = hashlib.sha256(data).hexdigest()
    if pin and pin.lower() != digest:
        raise FlipperError(f"The checksum does not match, so nothing was installed. This file is {digest}.")
    built = flipper_fap_built_for(data)
    with FlipperCli(_flipper_port(port)) as cli:
        note = flipper_check_api(built, flipper_firmware_api(parse_flipper_kv(cli.run("device_info"))))
        print(f"SHA-256  : {digest}" + (" (matches)" if pin else ""))
        print(f"Built for: firmware API {built[0]}.{built[1]}, target f{built[2]}")
        if note:
            print(note)
        flipper_install(cli, local, category, force, checked)


def flipper_catalogue_get(path: str, limit: int) -> bytes:
    import urllib.request
    request = urllib.request.Request(CATALOGUE_URL + path, headers={"User-Agent": "catalogue-client"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            if not reply.url.startswith(CATALOGUE_URL + "/"):
                raise FlipperError("The app catalogue sent us somewhere else, so nothing was fetched.")
            data = reply.read(limit + 1)
    except OSError as exc:
        raise FlipperError(f"The Flipper app catalogue did not answer: {exc}")
    if len(data) > limit:
        raise FlipperError("The app catalogue's answer is too big.")
    return data


def _catalogue_query(api: tuple[int, int, int]) -> str:
    return urllib.parse.urlencode({"target": f"f{api[2]}", "api": f"{api[0]}.{api[1]}"})


def flipper_catalogue_entry(alias: str, api: tuple[int, int, int]) -> dict[str, Any]:
    """What the catalogue holds for this app on this firmware."""
    raw = flipper_catalogue_get(f"/application/{alias}?{_catalogue_query(api)}", 1024 * 1024)
    try:
        version = json.loads(raw)["current_version"]
        build = version["current_build"]
        entry = {"app": alias, "name": str(version["name"])[:60], "version": str(version["version"])[:20],
                 "category": FLIPPER_CATALOGUE[alias][0], "about": FLIPPER_CATALOGUE[alias][1],
                 "api": build["sdk"]["api"], "sha256": build["fap_hash"], "id": version["_id"],
                 "source": "catalog.flipperzero.one"}
        fits = (version["status"] == "READY" and re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
                and re.fullmatch(r"[0-9a-f]{24}", entry["id"]) and re.fullmatch(r"[0-9]+\.[0-9]+", entry["api"])
                and build["sdk"]["target"] == f"f{api[2]}")
    except (ValueError, KeyError, TypeError):
        fits = None
    if not fits:
        raise FlipperError("The catalogue has no ready build of that app for this Flipper's firmware.")
    major, minor = map(int, entry["api"].split("."))
    flipper_check_api((major, minor, api[2]), api)
    return entry


def flipper_catalogue_command(port: str | None, alias: str | None, pin: str | None, force: bool, as_json: bool) -> None:
    if alias is None:
        if as_json:
            print(json.dumps([{"app": key, "category": c, "about": about}
                              for key, (c, about) in FLIPPER_CATALOGUE.items()], indent=2))
        else:
            for key, (_category, about) in FLIPPER_CATALOGUE.items():
                print(f"  {key:<20} {about}")
        return
    if alias not in FLIPPER_CATALOGUE:
        raise FlipperError(f"Choose one of: {', '.join(FLIPPER_CATALOGUE)}.")
    with FlipperCli(_flipper_port(port)) as cli:
        api = flipper_firmware_api(parse_flipper_kv(cli.run("device_info")))
    entry = flipper_catalogue_entry(alias, api)
    if not pin:
        if as_json:
            print(json.dumps(entry, indent=2))
            return
        print(f"{entry['name']} {entry['version']}, from {entry['source']}\n{entry['about']}")
        print(f"Built for: firmware API {entry['api']} (this Flipper has {api[0]}.{api[1]})\nSHA-256  : {entry['sha256']}")
        print(f"Install exactly this build with: aiov2_ctl --flipper catalogue {alias} --sha256 {entry['sha256']}")
        return
    if pin.lower() != entry["sha256"]:
        raise FlipperError("The catalogue now holds a different build from the one you chose. Look it up again.")
    data = flipper_catalogue_get(f"/application/version/{entry['id']}/build/compatible?{_catalogue_query(api)}",
                                 FLIPPER_MAX_APP_BYTES)
    with tempfile.TemporaryDirectory(prefix="aiov2-fap-") as folder:
        local = os.path.join(folder, f"{alias}.fap")
        with open(local, "wb") as handle:
            handle.write(data)
        flipper_install_checked(port, local, entry["category"], pin, force)


# ---- Starting the USB-UART Bridge ----
# The bridge is an entry in the GPIO app, which takes no argument (gpio_app.c). It is the entry already chosen
# when that app opens (gpio_scene_start.c, the same in official 0.82.3 to 1.4.3 and Unleashed unlshd-070 to
# unlshd-095), so one OK press starts it. `loader open` and `input send` are the firmware's own commands. On
# any other firmware the app is opened and the press is left to the person. No other entry acts on OK alone.
FLIPPER_BRIDGE_ORIGINS = ("Official", "Unleashed")
FLIPPER_BRIDGE_PRESS = b"input send ok press\rinput send ok short\rinput send ok release\r"
FLIPPER_BRIDGE_WAIT = 10.0


def _bridge_open(cli: FlipperCli) -> None:
    device = parse_flipper_kv(cli.run("device_info"))
    if "No application is running" not in cli.run("loader info"):
        raise FlipperError("Close the app on the Flipper (go to its home screen) before starting the bridge.")
    said = cli.run("loader open GPIO").strip()
    time.sleep(1.0)                         # its menu has to be on screen before the press
    if 'Application "GPIO" is running' not in cli.run("loader info"):
        raise FlipperError("The Flipper did not open its GPIO app." + (f" It said: {said[:120]}" if said else ""))
    if device.get("firmware_origin_fork") not in FLIPPER_BRIDGE_ORIGINS:
        raise FlipperError("I opened the GPIO app, but I do not know this firmware's menu. Choose USB-UART Bridge "
                           "on the Flipper yourself.")
    # Sent together: the command line goes away as soon as the bridge has the port.
    os.write(cli.fd, FLIPPER_BRIDGE_PRESS)
    time.sleep(0.5)


def _bridge_has_port(port: str | None) -> str:
    """The port, once the Flipper has come back on it without a command line."""
    deadline = time.monotonic() + FLIPPER_BRIDGE_WAIT
    while True:
        time.sleep(1.0)
        try:
            path = _flipper_port(port)
            with FlipperCli(path):
                pass
        except FlipperError as exc:
            if "No CLI prompt" in str(exc):
                return path
            if time.monotonic() >= deadline:
                raise
        else:
            raise FlipperError("The bridge did not start. The GPIO app is open on the Flipper: choose USB-UART "
                               "Bridge there.")


def flipper_bridge(port: str | None) -> None:
    pressed = False
    try:
        with FlipperCli(_flipper_port(port)) as cli:
            _bridge_open(cli)
            pressed = True
    except FlipperError as exc:
        if "No CLI prompt" not in str(exc):
            raise
    except OSError:
        if not pressed:                     # the port going away afterwards is the bridge starting
            raise
    path = _bridge_has_port(port) if pressed else _flipper_port(port)
    board = probe_wifi_board(path) == "present"
    if not pressed and not board:
        raise FlipperError("The Flipper's command line does not answer and neither does a Wi-Fi board. The bridge may "
                           "already be running with no board, or something else is using the Flipper.")
    print("The USB-UART Bridge is running." if pressed else "The USB-UART Bridge was already running.")
    print("The Wi-Fi board answered." if board else "No Wi-Fi board answered through it.")
    print("Press Back on the Flipper to end it.")


FLIPPER_TOOLS_USAGE = (
    "More:\n"
    "  saved [nfc|rfid|infrared|subghz] [--json]   how many of each are saved; name one to list its files\n"
    "  logs [pull] [--json]  count the Marauder app's logs, or copy new ones to ~/aiov2-captures/flipper/marauder/\n"
    "  power [--json]        whether the Flipper is charging, and from what\n"
    "  bridge --yes          open GPIO on the Flipper and press OK once, to start its USB-UART Bridge\n"
    "  catalogue [APP] [--json]      look up an app in Flipper's own catalogue for this firmware\n"
    "  catalogue APP --sha256 HASH [--force]   install exactly that build\n"
    "  install also takes --sha256 HASH, and always checks the firmware API"
)


def _tool_parser(sub: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=f"aiov2_ctl --flipper {sub}", add_help=False, allow_abbrev=False)
    parser.add_argument("--port")
    if sub not in ("bridge", "install"):
        parser.add_argument("--json", action="store_true")
    if sub == "saved":
        parser.add_argument("kind", nargs="?", choices=FLIPPER_SAVED)
    elif sub == "logs":
        parser.add_argument("pull", nargs="?", choices=("pull",))
    elif sub == "bridge":
        parser.add_argument("--yes", action="store_true")
    elif sub in ("install", "catalogue"):
        parser.add_argument("app", nargs=None if sub == "install" else "?")
        parser.add_argument("--sha256")
        parser.add_argument("--force", action="store_true")
        if sub == "install":
            parser.add_argument("--category", default="Tools", choices=FLIPPER_APP_CATEGORIES)
    return parser


FLIPPER_TOOLS = ("saved", "logs", "power", "bridge", "catalogue", "install")


def _subcommand(args: Sequence[str]) -> str:
    """The command word, wherever --port stands."""
    skip = args.index("--port") if "--port" in args else -9
    return next((a for i, a in enumerate(args) if i not in (skip, skip + 1)), "")


def flipper_tools_command(args: Iterable[str]) -> int:
    args = list(args)
    sub = _subcommand(args)
    if sub not in FLIPPER_TOOLS:
        code = flipper_command(args)
        if not sub:
            print(FLIPPER_TOOLS_USAGE)
        return code
    args.remove(sub)
    try:
        given = _tool_parser(sub).parse_args(args)
    except SystemExit:
        return 1
    try:
        if sub == "install":
            flipper_install_checked(given.port, given.app, given.category, given.sha256, given.force)
        elif sub == "catalogue":
            flipper_catalogue_command(given.port, given.app, given.sha256, given.force, given.json)
        elif sub == "bridge":
            if not given.yes:
                raise FlipperError("This opens GPIO on the Flipper and presses OK once. Add --yes to do it.")
            flipper_bridge(given.port)
        else:
            with FlipperCli(_flipper_port(given.port)) as cli:
                if sub == "saved":
                    flipper_saved_command(cli, given.kind, given.json)
                elif sub == "logs":
                    return flipper_logs_command(cli, bool(given.pull), given.json)
                else:
                    power = flipper_power(cli)
                    print(json.dumps(power, indent=2) if given.json else flipper_power_text(power))
    except (FlipperError, OSError) as exc:
        print(f"Error: {exc}")
        return 1
    return 0


# ---- Marauder: results as JSON, and recon ----
# `recon wifi` is Marauder's longer listen (ReconMission.cpp: it runs the same access point and station scan as
# scanall and keeps its own log on a board with a card). `recon ble` is left out: I have not confirmed that its
# Bluetooth scan only listens. stopscan ends recon as well.
_STATION_RE = re.compile(r"^\[\d+\]\s*((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})\b")


def marauder_recon(ser: MarauderSerial, seconds: float, log: MarauderLog, say: Callable[[str], object]) -> None:
    answer = [line.split()[-1].lower() for line in ser.collect("recon status", idle=1.0, limit=4.0)]
    if not {"active", "stopped"} & set(answer):
        raise MarauderError("This board's firmware has no recon. Use scan instead.")
    log.write(f"# recon wifi for {seconds:g}s")
    end = time.monotonic() + seconds
    try:
        ser.send("recon wifi")
        while (left := end - time.monotonic()) > 0:
            for line in ser.read_lines(min(0.5, left)):
                say(line)
                log.write(line)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            ser.send("stopscan")
        except (OSError, MarauderError):
            pass
        time.sleep(0.3)


def marauder_results(lists: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """The board's `list` answers as rows. Names and addresses here are other people's, so treat it as private."""
    plain = {key: [line.removesuffix(" (selected)") for line in lines] for key, lines in lists.items()}
    networks = [{key: row[key] for key in ("ssid", "channel", "freq_mhz")} | {"signal_dbm": row["signal_dbm"] or None}
                for row in parse_marauder_aps(plain["aps"])]
    return {"networks": networks,
            "stations": sorted({m[1].lower() for line in plain["stations"] if (m := _STATION_RE.match(line))}),
            "ssids": [m[1] for line in plain["ssids"] if (m := re.match(r"^\[\d+\]\s+(.+)$", line))]}


def marauder_listen(port: str | None, mode: str, seconds: float, as_json: bool) -> int:
    heard: list[str] = []
    say = heard.append if as_json else print
    try:
        path, note = _marauder_port(port)
        if note and not as_json:
            print(note)
        with MarauderSerial(path) as ser:
            log = MarauderLog()
            try:
                if mode == "recon":
                    marauder_recon(ser, seconds, log, say)
                else:
                    marauder_scan(ser, mode, seconds, log, say=say)
                lists = {}
                for name, command in MARAUDER_LISTS.items():
                    log.write(f"# {command}")
                    lists[name] = ser.collect(command)
                    for line in lists[name]:
                        log.write(line)
                        if not as_json:
                            print(line)
            finally:
                log.close()
    except (MarauderError, OSError) as exc:
        print(json.dumps({"error": str(exc)}) if as_json else f"Error: {exc}")
        return 1
    if as_json:
        print(json.dumps({"mode": mode, "seconds": seconds, "saved": log.path, "lines": heard,
                          **marauder_results(lists)}, indent=2))
    else:
        print(f"\nSaved to {log.path} (private, mode 600).")
    return 0


def marauder_tools_command(args: Iterable[str]) -> int:
    args = list(args)
    sub = _subcommand(args)
    recon = sub == "recon"
    if recon or (sub == "scan" and "--json" in args):
        parser = argparse.ArgumentParser(prog=f"aiov2_ctl --marauder {sub}", add_help=False, allow_abbrev=False)
        parser.add_argument("--port")
        parser.add_argument("--seconds", type=float, default=60.0 if recon else 30.0)
        parser.add_argument("--json", action="store_true")
        if not recon:
            parser.add_argument("mode", nargs="?", default="all")
        args.remove(sub)
        try:
            given = parser.parse_args(args)
        except SystemExit:
            return 1
        mode = "recon" if recon else given.mode
        if not recon and mode not in MARAUDER_SCAN_MODES:
            return marauder_command(["scan", mode])         # it says why, and opens nothing
        if not 1 <= given.seconds <= 3600:
            print("--seconds needs a number between 1 and 3600.")
            return 1
        return marauder_listen(given.port, mode, given.seconds, given.json)
    code = marauder_command(args)
    if not sub:
        print("  recon [--seconds N] [--json]   a longer listen, on firmware that has it (default 60 seconds)\n"
              "  scan also takes --json")
    return code
