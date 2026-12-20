"""Read-only Steam readiness check. Run python3 -B -m ops_gui.steam_check as the desktop user."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import stat

from ops_agent import steamlink
from . import apps, data, gamepad_mapping as pad, notify, steamlink_hint


def _read(path):
    try:
        if Path(path).is_file():
            with open(path, encoding="utf-8", errors="replace") as stream:
                return stream.read(1024 * 1024)
    except OSError:
        pass
    return None


def saved_settings(path):
    # The normal GUI loader can write recovery copies. Never do that during a check.
    try:
        raw = json.loads(_read(path) or "")
        return data.coerce_settings(raw) if isinstance(raw, dict) else None
    except (ValueError, RecursionError, OverflowError):
        return None


def launchers(entries):
    """Summarise only known IDs or recognised commands. Never print user-defined names or arguments."""
    known = {"steam", "steamlink", "steam-link", "com.valvesoftware.steam", "com.valvesoftware.steamlink"}
    found = set()
    recognised = False
    for entry in entries:
        argv = entry["argv"]
        client = pad.client_name(argv)
        if not client and entry["id"].lower() not in known:
            continue
        if not client or entry["terminal"]:
            found.add("unmapped Steam entry (wrapper or terminal)")
            continue
        recognised = True
        kind = "Flatpak" if os.path.basename(argv[0]) == "flatpak" else "direct"
        found.add(f"{client} ({kind})")
    return sorted(found), recognised


def native_link_status(launcher, data_home, guid, name=None):
    """Recognise the Pi bootstrap by its script, without executing it or reading logs."""
    if not launcher:
        return []
    script = _read(launcher) or ""
    if "STEAMLINK_DATA_HOME=" not in script or "STEAMLINK=steamlink.sh" not in script:
        return []
    root = Path(data_home) / "SteamLink"
    start = root / "steamlink.sh"
    if not all(f.is_file() and os.access(f, os.X_OK) for f in (start, root / "bin/shell")):
        return ["Steam Link bootstrap found. Local client missing or not executable, setup may require a download."]
    lines = ["Steam Link bootstrap and local client executables found."]
    if not guid or "SDL_GAMECONTROLLERCONFIG_FILE=" not in (_read(start) or ""):
        return lines
    try:
        saved = pad.read_saved_mapping(Path(data_home) / "Valve Corporation/SteamLink/controller_map.txt")
    except (OSError, ValueError):
        return lines + ["Saved layout could not be checked in full. Check the controls inside Steam Link."]
    if not saved:
        return lines
    expected = {name: f"b{number}" for number, name in pad.controls.DEFAULT_BUTTONS.items()}
    tag = pad._name_crc(name) if name else None
    differs = matched = False
    for line in saved.splitlines():
        if pad.has_mapping(guid, line):
            fields = line.split(",")[2:]
            if any(field.startswith("platform:") and field != "platform:Linux" for field in fields):
                continue
            if tag and any(field.startswith("crc:") and field[4:].lower() != tag for field in fields):
                continue
            matched = True
            for field in fields:
                key, _, value = field.partition(":")
                if key in expected and value and value != expected[key]:
                    differs = True
    if matched:
        note = " At least one face button differs from Apps." if differs else ""
        buttons = pad.conflicting_buttons(guid, name, saved)
        if buttons:
            note = " Different face buttons: " + ", ".join(sorted(buttons)) + "."
        absent = pad.missing_buttons(guid, name, saved)
        if absent:
            note += " Missing face buttons: " + ", ".join(sorted(absent)) + "."
        missing = pad.missing_directions(guid, name, saved)
        if missing:
            note += " Missing D-pad directions: " + ", ".join(missing) + "."
        swapped = pad.reversed_directions(guid, name, saved)
        if swapped:
            note += " Reversed D-pad directions: " + ", ".join(swapped) + "."
        shared = pad.shared_inputs(guid, name, saved)
        if shared:
            note += " Shared inputs: " + ", ".join(shared) + "."
        if buttons and missing:
            note += " For the Apps layout, check both gamepad options in Settings > Platform."
        lines.append("Steam Link has a saved mapping for this pad." + note +
                     " Check the active layout inside the client before playing.")
    return lines


def report(settings, entries, guid, env, names, ports, which):
    def flag(value):
        return "unknown" if settings is None else "on" if value else "off"

    prefs = settings or {}
    enabled = prefs.get(pad.SETTING) is True
    menu, recognised = launchers(entries)
    if not guid:
        mode = "no matching USB joystick detected, check gamepad mode"
    elif pad.has_mapping(guid, env.get(pad.SDL_CONFIG, "")):
        mode = "existing SDL mapping takes priority"
    elif settings is None:
        mode = "saved settings missing or unreadable"
    elif not recognised:
        mode = "no recognised Apps launcher detected"
    elif not apps.wanted(prefs):
        mode = "Apps tab disabled"
    elif not enabled:
        mode = "off, see Settings > Platform > uConsole gamepad for Steam"
    else:
        mode = "Apps can supply the mapping to recognised launchers"
    direct = [name for name in ("steamlink", "steam-link", "steam", "proton", "umu-run") if which(name)]
    return [
        "uConsole joystick GUID (USB model and firmware): " + (guid or "not detected"),
        "Executables on PATH: " + (", ".join(direct) or "none detected"),
        "Apps menu launchers: " + (", ".join(menu) or "none detected"),
        "Apps tab: " + flag(apps.wanted(prefs)) + " | Steam gamepad: " + flag(enabled),
        "Mapping: " + mode,
        "Prefer uConsole buttons in Steam Link: " + flag(prefs.get(pad.PREFER_LINK) is True),
        "Wi-Fi hint: " + flag(steamlink_hint.enabled(prefs)) +
        " | Pop-ups allowed: " + flag(notify.offer_allowed(notify.config(prefs), "steamlink")) +
        " | Card remembered: " + flag(prefs.get("steamlink_card_seen") is True),
        "Streaming signal: " + ("detected" if steamlink.streaming_active(names, ports) else "not observed"),
        "Check in the desktop session. This does not verify client input, streaming quality or rail state.",
    ]


def decoder_summary(text):
    """Only fixed messages leave this parser. A decoder choice does not prove playback."""
    result = "No decoder selection identified."
    failure = None
    fallback = False
    for index, row in enumerate(text.casefold().splitlines()):
        if re.search(r"\b(?:starting (?:the )?stream|connecting to|streaming started|stream_start\b)", row):
            result, failure, fallback = "No decoder selection identified.", None, False
        # A healthy counter and a disabled option are not decoder selections.
        status = row.replace("_", " ")
        status = re.sub(r"\b(?:no|0) (?:errors?|failures?)\b|"
                        r"\b(?:errors?|failures?)\s*[:=]\s*0\b", "", status)
        failed = any(word in status for word in ("fail", "error", "can't", "unable", "unsupported"))
        unavailable = re.search(r"\b(?:disabled|unavailable|not (?:available|supported|found|enabled)|"
                                r"no (?:software|hardware) decod\w*)\b|"
                                r"\bdecod\w*\s*[:=]\s*(?:off|false|0)\b", status)
        if "v4l2" in row and failed:
            failure, fallback = index, False
            result = "V4L2 failed. No fallback identified."
        elif "decod" in row and not failed and not unavailable:
            if "software" in row:
                if failure is not None and index - failure <= 12:
                    fallback = True
                    result = ("V4L2 failed, followed by software decoding. "
                              "Try 720p at 30 fps and check decoding time and frame loss.")
                elif not fallback:
                    result = "Software decoding mentioned."
                failure = None
            elif "hardware" in row:
                result, failure, fallback = "Hardware decoding mentioned.", None, False
        # Keep the historical result, but never join decoder choices across attempts.
        if re.search(r"\b(?:disconnected|stream_end|(?:stream(?:ing)?|connection) "
                     r"(?:stopped|ended|closed|failed|cancelled|canceled)|"
                     r"(?:steam ?link|client) (?:exited|exiting)|exiting steam ?link)\b", row):
            failure, fallback = None, False
    return result


def decoder_log_status(data_home):
    """Inspect just the tail of the newest regular native log, never copying paths or log lines."""
    folder = Path(data_home) / "Valve Corporation/SteamLink"
    missing = "Steam Link log: no readable native log."
    try:
        files = []
        for path in folder.glob("*.log"):
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                files.append((info.st_mtime_ns, path))
        if not files:
            return missing
        fd = os.open(max(files)[1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return missing
            limit = 256 * 1024
            offset = max(0, info.st_size - limit)
            stream.seek(offset)
            data = stream.read(limit)
            if offset:
                data = data.partition(b"\n")[2]
    except OSError:
        return missing
    return "Steam Link log (historical): " + decoder_summary(data.decode("utf-8", "replace"))


def main(argv=()):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decoder-log", action="store_true",
                        help="Summarise decoder fallback from the latest local Steam Link log.")
    options = parser.parse_args(argv)
    env = os.environ
    dirs = apps.data_dirs(env, os.path.expanduser("~"))
    entries = apps.find_apps(dirs, os.listdir, _read, shutil.which, apps.desktops(env))
    guid, name = pad.pad_identity("/sys/class/input")
    lines = report(saved_settings(data.settings_path()), entries, guid, env,
                   steamlink.read_process_names(), steamlink.read_udp_ports(), shutil.which)
    native = next((entry["argv"][0] for entry in entries
                   if os.path.basename(entry["argv"][0]) == "steamlink" and not entry["terminal"]), "steamlink")
    home = env.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    lines[3:3] = native_link_status(shutil.which(native), home, guid, name)
    if options.decoder_log:
        lines.append(decoder_log_status(home))
    print("\n".join(lines))


if __name__ == "__main__":
    import sys
    main(sys.argv[1:])
