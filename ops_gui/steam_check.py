"""Read-only Steam readiness check. Run python3 -B -m ops_gui.steam_check as the desktop user."""
import json
import os
from pathlib import Path
import shutil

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
        "Wi-Fi hint: " + flag(steamlink_hint.enabled(prefs)) +
        " | Pop-ups allowed: " + flag(notify.offer_allowed(notify.config(prefs), "steamlink")) +
        " | Card remembered: " + flag(prefs.get("steamlink_card_seen") is True),
        "Streaming signal: " + ("detected" if steamlink.streaming_active(names, ports) else "not observed"),
        "Check in the desktop session. This does not verify client input, streaming quality or rail state.",
    ]


def main():
    env = os.environ
    dirs = apps.data_dirs(env, os.path.expanduser("~"))
    entries = apps.find_apps(dirs, os.listdir, _read, shutil.which, apps.desktops(env))
    lines = report(saved_settings(data.settings_path()), entries, pad.pad_guid(), env,
                   steamlink.read_process_names(), steamlink.read_udp_ports(), shutil.which)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
