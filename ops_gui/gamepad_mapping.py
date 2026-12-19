"""An opt-in SDL mapping for games started by Apps. Leave the desktop and other pads alone."""
import os
import struct
from pathlib import Path

from . import controls

SETTING = "steamlink_gamepad"
SDL_CONFIG = "SDL_GAMECONTROLLERCONFIG"
ACE_STEAM = ("/usr/bin/python3", "/opt/ace-os/ace-gaming.py", "steam")


def pad_guid(inputs="/sys/class/input"):
    """SDL's Linux USB GUID, with the name CRC left zero to match across firmware names."""
    for device in sorted(Path(inputs).glob("js*/device")):
        try:
            name = (device / "name").read_text().casefold()
            if "clockworkpi" not in name and "uconsole" not in name:
                continue
            bus, vendor, product, version = (
                int((device / "id" / field).read_text(), 16)
                for field in ("bustype", "vendor", "product", "version"))
            if bus == 3 and vendor and product:
                return struct.pack("<HxxHxxHxxHxx", bus, vendor, product, version).hex()
        except (OSError, ValueError, struct.error):
            continue
    return None


def mapping(guid):
    buttons = [f"{name}:b{number}" for number, name in controls.DEFAULT_BUTTONS.items()]
    directions = [f"dp{direction}:{sign}a{axis}" for axis, pair in controls.AXES.items()
                  for sign, direction in zip("-+", pair)]
    return ",".join([guid, "uConsole", *buttons, *directions, "platform:Linux", ""])


def _flatpak_client(argv):
    """Recognise direct Valve desktop exports. Never inspect arguments after the application ID."""
    if len(argv) < 3 or argv[1] != "run":
        return None
    clients = {"com.valvesoftware.Steam": "steam", "com.valvesoftware.SteamLink": "steamlink"}
    command = None
    for arg in argv[2:]:
        if arg in ("--file-forwarding", "--user", "--system"):
            continue
        option, equals, value = arg.partition("=")
        if equals and value and option in ("--branch", "--arch", "--installation"):
            continue
        if equals and value and option == "--command" and command is None:
            command = value
            continue
        # Unknown options (including explicit environment changes) and unrelated IDs fail closed.
        client = clients.get(arg)
        return client if client and command in (None, client, "/app/bin/" + client) else None
    return None


def client_name(argv):
    """A fixed identifier for launchers eligible for Apps' mapping, never their arguments."""
    if not argv:
        return None
    program = os.path.basename(argv[0])
    if program == "flatpak":
        return _flatpak_client(argv)
    if tuple(argv) == ACE_STEAM:
        return "steam"
    if program in ("steam", "steamlink", "steam-link", "proton", "umu-run"):
        return program
    return None


def has_mapping(guid, existing):
    # SDL may include a firmware name CRC in bytes 2 and 3 of the same USB GUID.
    ids = (line.partition(",")[0].strip().lower() for line in existing.splitlines())
    return any(device[:4] == guid[:4] and device[8:] == guid[8:] for device in ids)


def launch(argv, settings, environ, inputs="/sys/class/input"):
    """Pass mappings in the child environment only. Flatpak exports inherit this unless overridden."""
    if settings.get(SETTING) is not True or not client_name(argv):
        return argv, None
    program = os.path.basename(argv[0])
    guid = pad_guid(inputs)
    if not guid:
        return argv, None
    # Follow Ace OS desktop/launcher.py for plain Steam starts. Keep game URIs and flags intact.
    if (program == "steam" and len(argv) == 1 and Path("/etc/ace-os/steam-proton-setup").is_file()
            and Path(ACE_STEAM[1]).is_file()):
        argv = list(ACE_STEAM)
    existing = environ.get(SDL_CONFIG, "")
    if has_mapping(guid, existing):
        return argv, None
    config = existing.rstrip("\n") + "\n" if existing else ""
    return argv, {**environ, SDL_CONFIG: config + mapping(guid)}
