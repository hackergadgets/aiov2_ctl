"""An opt-in SDL mapping for games started by Apps. Leave the desktop and other pads alone."""
import os
import struct
import shutil
from pathlib import Path

from . import controls

SETTING = "steamlink_gamepad"
PREFER_LINK = "steamlink_prefer_uconsole"
SDL_CONFIG = "SDL_GAMECONTROLLERCONFIG"
ACE_STEAM = ("/usr/bin/python3", "/opt/ace-os/ace-gaming.py", "steam")


def pad_identity(inputs):
    """SDL's Linux USB GUID, with the name CRC left zero to match across firmware names."""
    for device in sorted(Path(inputs).glob("js*/device")):
        try:
            raw = (device / "name").read_bytes().rstrip(b"\n")
            name = raw.decode().casefold()
            if "clockworkpi" not in name and "uconsole" not in name:
                continue
            bus, vendor, product, version = (
                int((device / "id" / field).read_text(), 16)
                for field in ("bustype", "vendor", "product", "version"))
            if bus == 3 and vendor and product:
                return struct.pack("<HxxHxxHxxHxx", bus, vendor, product, version).hex(), raw
        except (OSError, ValueError, struct.error):
            continue
    return None, None


def pad_guid(inputs="/sys/class/input"):
    return pad_identity(inputs)[0]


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


def _name_crc(name):
    """SDL's USB joystick name tag, as used in Steam Link's saved mappings."""
    crc = 0
    for byte in name:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0xa001 if crc & 1 else 0)
    return f"{crc:04x}"


def _saved_layout(guid, name, saved):
    """Only match a unique Linux mapping for this exact USB revision and SDL name tag."""
    if not guid or not name:
        return None
    tag = _name_crc(name)
    matches = []
    for line in saved.splitlines():
        parts = line.split(",")
        if parts[0].lower() != guid or len(parts) < 4:
            continue
        fields = [field.partition(":") for field in parts[2:] if field]
        values = {key: value for key, _, value in fields}
        if values.get("platform") != "Linux" or values.get("crc", "").lower() != tag:
            continue
        if len(fields) != len(values) or any(not sep or not value for _, sep, value in fields):
            return None
        matches.append(values)
    if len(matches) != 1:
        return None
    return matches[0]


def missing_directions(guid, name, saved):
    layout = _saved_layout(guid, name, saved)
    if layout is None:
        return ()
    return tuple(direction for pair in controls.AXES.values() for direction in pair
                 if "dp" + direction not in layout)


def reversed_directions(guid, name, saved):
    """Report only an explicit swap of both halves of a known axis or SDL hat."""
    layout = _saved_layout(guid, name, saved)
    if layout is None:
        return ()
    hats = {"left": "h0.8", "right": "h0.2", "up": "h0.1", "down": "h0.4"}
    swapped = []
    for axis, (negative, positive) in controls.AXES.items():
        pair = layout.get("dp" + negative), layout.get("dp" + positive)
        if pair in ((f"+a{axis}", f"-a{axis}"), (hats[positive], hats[negative])):
            swapped.extend((negative, positive))
    return tuple(swapped)


def missing_buttons(guid, name, saved):
    layout = _saved_layout(guid, name, saved)
    if layout is None:
        return ()
    return tuple(key.upper() for key in controls.DEFAULT_BUTTONS.values() if key not in layout)


def conflicting_buttons(guid, name, saved):
    saved_buttons = _saved_layout(guid, name, saved)
    if saved_buttons is None:
        return ()
    return tuple(key.upper() for number, key in controls.DEFAULT_BUTTONS.items()
                 if key in saved_buttons and saved_buttons[key] != f"b{number}")


def shared_inputs(guid, name, saved):
    """Only compare known controls in one exact layout. Never display raw file values."""
    layout = _saved_layout(guid, name, saved)
    if not layout:
        return ()
    groups = {}
    names = {key: key.upper() for key in controls.DEFAULT_BUTTONS.values()}
    names.update(("dp" + d, d) for pair in controls.AXES.values() for d in pair)
    for key, label in names.items():
        if key in layout:
            groups.setdefault(layout[key], []).append(label)
    return tuple(" + ".join(labels) for labels in groups.values() if len(labels) > 1)


def read_saved_mapping(path):
    """Both the launcher and review must see the complete file or neither can trust it."""
    if not path.is_absolute():
        raise ValueError("relative mapping path")
    if not path.is_file():
        return ""
    with path.open(encoding="utf-8") as stream:
        saved = stream.read(1024 * 1024 + 1)
    if len(saved) > 1024 * 1024:
        raise ValueError("oversized mapping")
    return saved


def _preference_tag(guid, inputs, environ):
    current, name = pad_identity(inputs)
    if current != guid or not name:
        return None
    home = environ.get("XDG_DATA_HOME") or os.path.join(environ.get("HOME", ""), ".local/share")
    path = Path(home) / "Valve Corporation/SteamLink/controller_map.txt"
    try:
        saved = read_saved_mapping(path)
    except (OSError, ValueError):
        return None
    if conflicting_buttons(guid, name, saved):
        return _name_crc(name)
    return None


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
    layout = mapping(guid)
    if settings.get(PREFER_LINK) is True and program == "steamlink":
        executable = argv[0]
        if executable == "steamlink":
            executable = shutil.which(executable, path=environ.get("PATH", ""))
        if executable == "/usr/bin/steamlink" and SDL_CONFIG + "_FILE" not in environ:
            # Match the saved entry's specificity for this child process only.
            tag = _preference_tag(guid, inputs, environ)
            if tag:
                layout += f"crc:{tag},"
    return argv, {**environ, SDL_CONFIG: config + layout}
