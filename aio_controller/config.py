from collections.abc import Callable
from pathlib import Path
from typing import Any
from dataclasses import dataclass
from enum import StrEnum
import math
import fcntl
import time
import stat
import subprocess
import re
__version__ = "0.1.0.dev0"
import json
import os
import sys
import tempfile


INSTALL_META_PATH = "/usr/local/share/aiov2_ctl/install.json"
# The last privileged install/update writes its outcome here, as a small versioned record, so the app can
# report what happened from fact rather than from matching the words the installer printed (see #266).
INSTALL_RESULT_PATH = "/usr/local/share/aiov2_ctl/install-result.json"
INSTALL_RESULT_VERSION = 1
# One previous validated copy is kept beside the controller (and the system config) before it is replaced, so
# there is something to fall back on by hand. Restoring it is always an explicit action, never automatic (#260).
BACKUP_SUFFIX = ".prev"
CONFIG_PATH = "/usr/local/share/aiov2_ctl/config.json"
try:
    USER_CONFIG_PATH = str(Path.home() / ".config" / "aiov2_ctl" / "config.json")
except RuntimeError:
    # Keep imports usable under service accounts without a resolvable home.
    USER_CONFIG_PATH = "~/.config/aiov2_ctl/config.json"
RAILS_BOOT_SERVICE = "aiov2-rails-boot.service"
RAILS_BOOT_SERVICE_PATH = f"/etc/systemd/system/{RAILS_BOOT_SERVICE}"

INSTALLED_PATH = "/usr/local/bin/aiov2_ctl"


def load_install_meta() -> Any:
    try:
        with Path(INSTALL_META_PATH).open() as f:
            return json.load(f)
    except Exception:
        return None


def _config_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate configuration key")
    return values


def _config_number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite configuration number")
    return value


def _decode_config(raw: bytes | str) -> dict[str, object]:
    config = json.loads(raw, object_pairs_hook=_config_pairs, parse_float=_config_number,
                        parse_constant=_config_number)
    if not isinstance(config, dict):
        raise ValueError("system config must be a JSON object")
    return config


def read_config_object(path: str | Path) -> dict[str, object]:
    """Preserve unknown keys and reject ambiguous JSON before changing hardware."""
    return _decode_config(Path(path).read_bytes())


def _read_config(path: str | Path) -> dict[str, object] | None:
    try:
        return read_config_object(path)
    except (OSError, ValueError, RecursionError):
        return None


def _config_or_warn(path: str | Path) -> dict[str, object]:
    from .install import _backup_path
    values = _read_config(path)
    if values is None:
        backup = _backup_path(path)
        has_backup = _read_config(backup) is not None
        try:
            exists = Path(path).exists()
        except OSError:
            exists = False
        if exists or has_backup:
            print(f"Warning: could not read configuration at {path}.", file=sys.stderr)
        if has_backup:
            print(f"A previous configuration is available at {backup}.", file=sys.stderr)
    return values if values is not None else {}

def load_config() -> dict[str, object]:
    config = _config_or_warn(CONFIG_PATH)
    config.update(_config_or_warn(USER_CONFIG_PATH))
    return config


def load_system_config() -> dict[str, object]:
    return _config_or_warn(CONFIG_PATH)

def _atomic_write_json(path: str | Path, config: dict[str, object]) -> None:
    """Publish a complete configuration, with strict file and directory sync."""
    from .install import _atomic_write
    # The tray reads the system file as the person using it, so a new one is made for everyone to read.
    mode = 0o644 if os.fspath(path) == CONFIG_PATH else 0o600
    try:
        mode = stat.S_IMODE(Path(path).stat().st_mode)
    except FileNotFoundError:
        pass
    _atomic_write(path, json.dumps(config, indent=2), mode=mode, strict_sync=True)


def _save_config_with_backup(path: str | Path, config: dict[str, object]) -> None:
    """Keep the previous valid config and preserve damaged bytes before replacing them."""
    from .install import _backup_path, _atomic_write
    # Validate the encoded form before rotating .prev, including keys that
    # would collide after JSON converts numeric keys to strings.
    _decode_config(json.dumps(config, allow_nan=False))
    try:
        previous = Path(path).read_bytes()
    except FileNotFoundError:
        previous = None
    if previous is not None:
        try:
            _decode_config(previous)
            valid = True
        except (ValueError, RecursionError):
            valid = False
        backup = _backup_path(path) if valid else os.fspath(path) + ".corrupt"
        _atomic_write(backup, previous, mode=0o600, binary=True, strict_sync=True)
    _atomic_write_json(path, config)
    if _read_config(_backup_path(path)) is None:
        try:
            _atomic_write_json(_backup_path(path), config)
        except OSError:
            print(f"Warning: could not write recovery copy for {path}.", file=sys.stderr)


def save_config(config: dict[str, object], allow_user_fallback: bool = True) -> bool:
    if not isinstance(config, dict):
        return False
    try:
        _save_config_with_backup(CONFIG_PATH, config)
        return True
    except PermissionError:
        if not allow_user_fallback:
            return False
    except (OSError, TypeError, ValueError, RecursionError):
        return False

    try:
        _save_config_with_backup(USER_CONFIG_PATH, config)
    except (OSError, TypeError, ValueError, RecursionError):
        return False
    print(
        f"Warning: could not write {CONFIG_PATH} (permission denied).\n"
        f"Saved to {USER_CONFIG_PATH} instead. The boot service only reads the "
        "system config, so boot settings saved this way will NOT apply at boot. "
        "Re-run with sudo to fix.",
        file=sys.stderr,
    )
    return True


def read_boot_flag(settings: dict[str, object], key: str) -> bool | None:
    """Read a preference without changing the JSON. Invalid differs from absent (off).

    Legacy displays and mesh preferences accept explicit switch words and 0/1.
    Hardware writes still require JSON booleans in _read_system_boot_config.
    """
    value = settings.get(key, False)
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return value == 1
    if isinstance(value, str):
        match value.strip().casefold():
            case "true" | "yes" | "on" | "1":
                return True
            case "false" | "no" | "off" | "0":
                return False
    return None


def _rails_on_boot_from_config(config: dict[str, object]) -> dict[str, bool]:
    rails = {feature: False for feature in GPIO_MAP}
    raw = config.get("rails_on_boot")
    if isinstance(raw, dict):
        for feature in rails:
            if feature in raw:
                rails[feature] = read_boot_flag(raw, feature) is True
    return rails


def get_rails_on_boot_config(system_only: bool = False) -> dict[str, bool]:
    if system_only:
        return _rails_on_boot_from_config(load_system_config())
    return _rails_on_boot_from_config(load_config())


def set_feature_on_boot(feature: str, enabled: bool) -> bool:
    feature = feature.upper()
    if feature not in GPIO_MAP:
        return False

    try:
        config = _read_system_boot_config()
        check_active_board(config)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Could not save boot rails to {CONFIG_PATH}: {exc}", file=sys.stderr)
        return False
    rails = _rails_on_boot_from_config(config)
    rails[feature] = bool(enabled)
    config["rails_on_boot"] = rails
    if not save_config(config, allow_user_fallback=False):
        return False
    try:
        saved = _read_system_boot_config()
        check_active_board(saved)
        # An absent file defaults to all off, but cannot confirm a successful save.
        if saved.get("rails_on_boot") != rails:
            raise ValueError("boot rail settings changed or disappeared")
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Cannot verify saved boot rails in {CONFIG_PATH}: {exc}", file=sys.stderr)
        return False
    return True


def print_rails_on_boot_status(feature: str | None = None) -> bool:
    try:
        rails = read_boot_rail_config()
    except (ValueError, OSError, RecursionError) as exc:
        print(f"Cannot verify boot rails in {CONFIG_PATH}: {exc}", file=sys.stderr)
        return False
    if feature is not None:
        print(f"{feature} boot state: {'ON' if rails[feature] else 'OFF'}")
        return True
    print("GPIO rails on boot:")
    for name in GPIO_MAP:
        state = "ON" if rails[name] else "OFF"
        print(f"  {name:<5}: {state}")
    return True


def _read_board_config() -> dict[str, object]:
    try:
        config = read_config_object(CONFIG_PATH)
    except FileNotFoundError:
        config = {}
    if not isinstance(config, dict):
        raise ValueError("system config must be a JSON object")
    return config


def _read_system_boot_config() -> dict[str, object]:
    config = _read_board_config()
    _validated_boot_rails(config, GPIO_MAP)
    return config


def _validated_boot_rails(config: dict[str, object], mapping: dict[str, int]) -> dict[str, bool]:
    """Validate against the same profile that will supply the pin numbers."""
    rails = config.get("rails_on_boot", {})
    if not isinstance(rails, dict):
        raise ValueError("rails_on_boot must be a JSON object")
    if set(rails) - mapping.keys():
        raise ValueError("rails_on_boot contains an unknown rail")
    if any(type(state) is not bool for state in rails.values()):
        raise ValueError("rail states must be JSON booleans")
    return rails


def read_boot_rail_config() -> dict[str, bool]:
    config = _read_system_boot_config()
    check_active_board(config)
    return _rails_on_boot_from_config(config)


FIRMWARE_GPIO_BEGIN = "# BEGIN aiov2_ctl GPIO"


FIRMWARE_GPIO_END = "# END aiov2_ctl GPIO"


def firmware_gpio_text(text: str, pins: dict[int, bool] | None = None) -> str:
    """Replace just our marked block. None removes it, leaving other settings alone."""
    # The file is read as Latin-1 to preserve arbitrary comment bytes. In
    # particular, byte 0x85 must not create a new line halfway through a comment.
    lines = re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+\Z", text)
    starts = [i for i, line in enumerate(lines) if line.strip() == FIRMWARE_GPIO_BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == FIRMWARE_GPIO_END]
    if starts or ends:
        if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
            raise ValueError("incomplete or duplicate AIO GPIO markers")
        # Removing the section reset would change the scope of later settings.
        # Retain it when someone has added settings below the managed block.
        after = next((line.strip() for line in lines[ends[0] + 1:]
                      if line.strip() and not line.lstrip().startswith("#")), "")
        # Raspberry Pi filters of different kinds combine. A display filter
        # does not clear a model filter, for example. Only [all] resets both.
        replacement = [lines[starts[0] + 1]] if after and after != "[all]" else []
        managed = lines[starts[0] + 1:ends[0]]
        if not managed or managed[0].strip() != "[all]" or any(
                not re.fullmatch(r"gpio=\d+=op,d[hl]", line.strip()) for line in managed[1:]):
            raise ValueError("unexpected settings inside AIO GPIO markers")
        lines[starts[0]:ends[0] + 1] = replacement
    if pins is None:
        return "".join(lines)

    # Firmware accepts comma-separated pins and inclusive ranges, e.g. gpio=5,7-9=op,dh.
    # A hand-written setting in any conditional section may apply on this device.
    for line in lines:
        match = re.match(r"^\s*gpio\s*=\s*([^=]+)=", line)
        if not match:
            continue
        for selector in match[1].split(","):
            bounds = re.fullmatch(r"\s*(\d+)(?:\s*-\s*(\d+))?\s*", selector)
            if not bounds:
                raise ValueError(f"cannot check GPIO selector: {line.strip()}")
            low = int(bounds[1])
            high = int(bounds[2]) if bounds[2] else low
            if any(low <= pin <= high for pin in pins):
                raise ValueError(f"conflicting existing GPIO setting: {line.strip()}")

    newline = "\r\n" if "\r\n" in text else "\n"
    base = "".join(lines)
    if base and not base.endswith(("\n", "\r")):
        base += newline
    block = [FIRMWARE_GPIO_BEGIN, "[all]"]
    block.extend(f"gpio={pin}=op,{'dh' if state else 'dl'}" for pin, state in pins.items())
    block.append(FIRMWARE_GPIO_END)
    return base + newline.join(block) + newline


def firmware_gpio_pins() -> dict[int, bool]:
    """Use the selected system board profile and validated system boot rail settings."""
    config = _read_board_config()
    profile = config.get("board_profile", "v2")
    if not isinstance(profile, str) or profile not in BOARD_GPIO_PROFILES:
        raise ValueError(f"unknown board profile: {profile!r}")
    mapping = BOARD_GPIO_PROFILES[profile]
    rails = _validated_boot_rails(config, mapping)
    return {pin: rails.get(feature, False) for feature, pin in mapping.items()}


def sync_firmware_gpio_config(remove: bool = False, path: str | Path | None = None) -> bool:
    """Write firmware rail defaults explicitly, keeping the first original as a backup."""
    return _rewrite_firmware_config(
        lambda text: firmware_gpio_text(text, None if remove else firmware_gpio_pins()), "gpio", "GPIO", remove, path)


FAN_BEGIN = "# BEGIN aiov2_ctl fan"
FAN_END = "# END aiov2_ctl fan"
# (C, C of hysteresis, speed out of 255) for the firmware's four steps. "cool" is what bored99 runs on this board:
# https://forum.clockworkpi.com/t/fan-control-speed-control-on-hackergadget-board-cm5/21356
# "normal" is no settings of ours at all, which leaves Raspberry Pi's own defaults below in charge.
FAN_DEFAULTS = ((50, 5, 75), (60, 5, 125), (67.5, 5, 175), (75, 5, 250))
FAN_CURVES = {"normal": None, "cool": ((45, 1.5, 75), (53, 2.5, 127), (58, 3.5, 191), (63, 4.5, 255))}


def fan_lines(name: str) -> list[str]:
    """The config.txt lines for a curve, without the markers. Empty for normal."""
    lines = []
    for n, (temp, hyst, speed) in enumerate(FAN_CURVES[name] or ()):
        lines += [f"dtparam=fan_temp{n}={round(temp * 1000)}", f"dtparam=fan_temp{n}_hyst={round(hyst * 1000)}",
                  f"dtparam=fan_temp{n}_speed={speed}"]
    # an empty dtoverlay ends the one above it, so these reach the board and not that overlay
    return ["[all]", "dtoverlay=", *lines] if lines else []


def _without_block(text: str, begin: str, end: str, what: str, ours: str) -> list[str]:
    """The lines of config.txt without our marked block, which opens with [all] and an empty dtoverlay and otherwise
    holds only lines matching `ours`."""
    lines = re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+\Z", text)       # bytes kept as they are, as for the GPIO block
    starts = [i for i, line in enumerate(lines) if line.strip() == begin]
    ends = [i for i, line in enumerate(lines) if line.strip() == end]
    if starts or ends:
        if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
            raise ValueError(f"incomplete or duplicate AIO {what} markers")
        inside = [line.strip() for line in lines[starts[0] + 1:ends[0]]]
        if inside[:2] != ["[all]", "dtoverlay="] or any(not re.fullmatch(ours, line) for line in inside[2:]):
            raise ValueError(f"unexpected settings inside AIO {what} markers")
        # settings added below our block rely on its two resets, so those stay
        below = any(line.strip() and not line.lstrip().startswith("#") for line in lines[ends[0] + 1:])
        lines[starts[0]:ends[0] + 1] = lines[starts[0] + 1:starts[0] + 3] if below else []
    return lines


def _with_block(lines: list[str], text: str, block: list[str]) -> str:
    """Those lines with our block at the end, in the file's own line endings."""
    newline = "\r\n" if "\r\n" in text else "\n"
    base = "".join(lines)
    if base and not base.endswith(("\n", "\r")):
        base += newline
    return base + newline.join(block) + newline


def fan_config_text(text: str, name: str) -> str:
    """Replace just our fan block, or remove it for normal. Refuses when someone has set the fan by hand."""
    lines = _without_block(text, FAN_BEGIN, FAN_END, "fan", r"dtparam=fan_temp[0-3](_hyst|_speed)?=\d+")
    if not fan_lines(name):
        return "".join(lines)
    for line in lines:
        if re.match(r"\s*dtparam\s*=.*fan_temp\d", line):
            raise ValueError(f"the fan is already set by hand: {line.strip()}")
    return _with_block(lines, text, [FAN_BEGIN, *fan_lines(name), FAN_END])


def fan_curve_name(text: str) -> str:
    """'normal', 'cool', or 'custom' when the fan is set some other way."""
    lines = [line.strip() for line in re.split(r"\r\n?|\n", text)]
    ours: list[str] = []
    if FAN_BEGIN in lines and FAN_END in lines[lines.index(FAN_BEGIN):]:
        start = lines.index(FAN_BEGIN)
        end = lines.index(FAN_END, start)
        ours, lines = lines[start + 1:end], lines[:start] + lines[end + 1:]
    if any(re.match(r"dtparam\s*=.*fan_temp\d", line) for line in lines):
        return "custom"
    return next((name for name in FAN_CURVES if fan_lines(name) == ours), "custom")


def fan_found(root: str | Path = "/") -> bool | None:
    """Whether the firmware found a fan on the CM5's fan control. None when this board describes no such thing."""
    try:
        status = (Path(root) / "proc/device-tree/cooling_fan/status").read_bytes()
    except OSError:
        return None
    return status.replace(b"\0", b"").strip() in (b"okay", b"ok")


def set_fan_curve(name: str, path: str | Path | None = None) -> bool:
    return _rewrite_firmware_config(lambda text: fan_config_text(text, name), "fan", "fan", name == "normal", path)


def fan_command(args: list[str], root: str | Path = "/", path: str | Path | None = None) -> int:
    """--fan [status | normal | cool] [--yes]: the CM5's own fan control. Shows the change, and makes it with --yes."""
    from .status import boot_file
    rest = [a for a in args if a != "--yes"]
    if len(rest) > 1 or (rest and rest[0] not in ("status", *FAN_CURVES)):
        print("Usage: aiov2_ctl --fan [status | normal | cool] [--yes]", file=sys.stderr)
        return 2
    want = rest[0] if rest else "status"
    found = fan_found(root)
    if found is None and want != "normal":
        print("This board has no fan control of its own. It needs a CM5; a CM4 has none, so there is nothing to choose.")
        return 0 if want == "status" else 1
    where = Path(path or boot_file("config.txt"))
    try:
        now = fan_curve_name(where.read_bytes().decode("latin-1"))
    except OSError as exc:
        print(f"Could not read {where}: {exc}", file=sys.stderr)
        return 1
    if found is not None:
        print("Fan:     " + ("found" if found else "none found by the firmware, so a curve does nothing until one is "
                             "connected to the CM5's fan control and it has restarted"))
    print(f"Curve:   {now}" + (" (set by hand in config.txt, left alone)" if now == "custom" else ""))
    if want == "status":
        return 0
    if now == want:
        print("Nothing to change.")
        return 0
    if now == "custom":
        print(f"The fan is already set by hand in {where}. Remove those lines first.", file=sys.stderr)
        return 1
    print(f"\n{want}:")
    for n, (temp, hyst, speed) in enumerate(FAN_CURVES[want] or FAN_DEFAULTS):
        print(f"  step {n + 1}: on at {temp:g} C, off {hyst:g} C below that, {round(speed / 2.55)}% speed")
    if fan_lines(want):
        print(f"\nThis adds to {where}:")
        print("\n".join("  " + line for line in fan_lines(want)))
    else:
        print(f"\nThis removes the fan lines aiov2_ctl added to {where}.")
    if "--yes" not in args:
        print(f"\nNothing has been changed. To do it: sudo aiov2_ctl --fan {want} --yes")
        return 0
    if os.geteuid() != 0:
        print(f"\nRun with sudo: sudo aiov2_ctl --fan {want} --yes", file=sys.stderr)
        return 1
    if not set_fan_curve(want, path):
        return 1
    print("Restart the uConsole for it to take effect.")
    return 0


ETHERNET_BEGIN = "# BEGIN aiov2_ctl ethernet"
ETHERNET_END = "# END aiov2_ctl ethernet"
ETHERNET_OVERLAY = "aiov2-ethernet"
# The uConsole's CM5 overlay in some images switches the port off. This is the overlay LOCOSP worked out to switch it
# back on, and it has to be loaded after that one: https://forum.clockworkpi.com/t/20800/72
ETHERNET_DTS = """/dts-v1/;
/plugin/;
/ {
    compatible = "brcm,bcm2712";
    fragment@0 {
        target-path = "ethernet0";
        __overlay__ {
            status = "okay";
        };
    };
};
"""
ETHERNET_LINES = ("[all]", "dtoverlay=", "[pi5]", f"dtoverlay={ETHERNET_OVERLAY}", "dtoverlay=", "[all]")


def ethernet_config_text(text: str, on: bool) -> str:
    """Put our Ethernet block at the end of config.txt, or take it out."""
    lines = _without_block(text, ETHERNET_BEGIN, ETHERNET_END, "ethernet",
                           "|".join(re.escape(line) for line in ETHERNET_LINES))
    if not on:
        return "".join(lines)
    for line in lines:
        if re.match(r"\s*(os_prefix|overlay_prefix)\s*=", line):
            raise ValueError(f"the overlays are kept somewhere else: {line.strip()}")
        if re.match(r"\s*dtoverlay\s*=.*ethernet", line, re.I):
            raise ValueError(f"an Ethernet overlay is already set by hand: {line.strip()}")
    if not any(re.match(r"\s*dtoverlay\s*=\s*clockworkpi-uconsole-cm5\b", line) for line in lines):
        raise ValueError("the uConsole's CM5 overlay is not loaded here, so this is not the fault this puts right")
    return _with_block(lines, text, [ETHERNET_BEGIN, *ETHERNET_LINES, ETHERNET_END])


def compile_ethernet_overlay() -> bytes:
    """The overlay as the firmware reads it, made by the device tree compiler. Raises ValueError with the reason."""
    try:
        made = subprocess.run(["dtc", "-q", "-I", "dts", "-O", "dtb", "-o", "-", "-"], input=ETHERNET_DTS.encode(),
                              capture_output=True, check=False, timeout=20)
    except FileNotFoundError:
        raise ValueError("the device tree compiler is not installed. "
                         "Add it with: sudo apt install device-tree-compiler") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"the overlay could not be made: {exc}") from None
    if made.returncode != 0 or not made.stdout.startswith(b"\xd0\x0d\xfe\xed"):
        raise ValueError("the overlay could not be made by the device tree compiler")
    return made.stdout


def set_ethernet_overlay(on: bool, path: str | Path | None = None) -> bool:
    """Write the overlay and load it from config.txt, or undo both. The overlay is always there before it is named,
    and is only deleted once it is not."""
    from .install import _atomic_write
    from .status import boot_file
    where = Path(path or boot_file("config.txt")).resolve()
    overlay = where.parent / "overlays" / f"{ETHERNET_OVERLAY}.dtbo"
    had = overlay.exists()
    if on:
        try:
            ethernet_config_text(where.read_bytes().decode("latin-1"), True)          # refuse before writing anything
            _atomic_write(overlay, compile_ethernet_overlay(), mode=stat.S_IMODE(where.stat().st_mode), binary=True,
                          strict_sync=True)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"Nothing was changed: {exc}", file=sys.stderr)
            return False
    done = _rewrite_firmware_config(lambda text: ethernet_config_text(text, on), "ethernet", "Ethernet", not on, path)
    if done != on and not (on and had):
        try:
            overlay.unlink(missing_ok=True)
        except OSError as exc:
            print(f"Could not remove {overlay}: {exc}", file=sys.stderr)
            return False
    return done


def ethernet_port_command(args: list[str], root: str | Path = "/", path: str | Path | None = None) -> int:
    """--ethernet-port [status | on | off] [--yes]: switch the CM5's own Ethernet back on where an image has switched it
    off (#542). Shows the change, and makes it with --yes."""
    from .status import boot_file, check_ethernet, ethernet_facts
    rest = [a for a in args if a != "--yes"]
    if len(rest) > 1 or (rest and rest[0] not in ("status", "on", "off")):
        print("Usage: aiov2_ctl --ethernet-port [status | on | off] [--yes]", file=sys.stderr)
        return 2
    want = rest[0] if rest else "status"
    model, status, wired = ethernet_facts(str(root))
    where = Path(path or boot_file("config.txt"))
    try:
        text = where.read_bytes().decode("latin-1")
        ours = ETHERNET_BEGIN in [line.strip() for line in re.split(r"\r\n?|\n", text)]
        now = ethernet_config_text(text, want == "on") if want != "status" else text
    except OSError as exc:
        print(f"Could not read {where}: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        now = exc
    found = check_ethernet(model, status, wired)
    for _, words in found:
        print(words)
    if not found:
        print("This is not a CM5, so there is no switched off Ethernet port to look for.")
    print("Our overlay: " + ("in config.txt" if ours else "not used"))
    if want == "status":
        return 0
    if want == "on":
        if not found or wired:
            print("There is nothing to switch on, so nothing was changed.", file=sys.stderr)
            return 1
        if status is None or status in ("okay", "ok"):
            print("The port is not switched off, so this would not help. Nothing was changed.", file=sys.stderr)
            return 1
    if isinstance(now, ValueError):
        print(f"Nothing was changed: {now}", file=sys.stderr)
        return 1
    if now == text:
        print("Already in config.txt. Restart the uConsole if you have not since." if want == "on" else
              "Nothing to undo.")
        return 0
    overlay = where.parent / "overlays" / f"{ETHERNET_OVERLAY}.dtbo"
    if want == "on":
        print("\nTry the kernel package first, as newer ones have this put right. If the port is still missing after a "
              "restart, this switches it back on. Only do it with a board that has an Ethernet socket.")
        print(f"\nThis writes {overlay}, made from:")
        print("\n".join("  " + line for line in ETHERNET_DTS.splitlines()))
        print(f"\nand adds to {where}:")
        print("\n".join("  " + line for line in ETHERNET_LINES))
    else:
        print(f"\nThis removes the lines aiov2_ctl added to {where}, and {overlay}.")
    if "--yes" not in args:
        print(f"\nNothing has been changed. To do it: sudo aiov2_ctl --ethernet-port {want} --yes")
        return 0
    if os.geteuid() != 0:
        print(f"\nRun with sudo: sudo aiov2_ctl --ethernet-port {want} --yes", file=sys.stderr)
        return 1
    if not set_ethernet_overlay(want == "on", path):
        return 1
    print("Restart the uConsole for it to take effect." + (
        " To undo it: sudo aiov2_ctl --ethernet-port off --yes" if want == "on" else ""))
    return 0


def _rewrite_firmware_config(rewrite: Callable[[str], str], tag: str, what: str, remove: bool,
                             path: str | Path | None) -> bool:
    """Put config.txt through `rewrite`, keeping the first original for this `tag` as a backup."""
    from .status import boot_file
    from .install import _atomic_write
    try:
        path = Path(path or boot_file("config.txt")).resolve()
        folder = path.parent
        prefix = path.name + f".aio-{tag}-backup-"
        # Serialise cooperating sync and remove commands, including the first backup.
        try:
            fd = os.open(folder, os.O_RDONLY)
        except FileNotFoundError:
            if remove:
                return True
            raise
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                with path.open("rb") as f:
                    original = f.read()
                    mode = stat.S_IMODE(os.fstat(f.fileno()).st_mode)
            except FileNotFoundError:
                if remove:
                    return True
                raise
            updated = rewrite(original.decode("latin-1")).encode("latin-1")
            backups = sorted(item for item in folder.iterdir()
                             if re.fullmatch(re.escape(prefix) + r"\d{8}T\d{6}Z", item.name))
            def backup_identity(candidate: Path) -> tuple[int, ...] | None:
                try:
                    info = candidate.lstat()
                except FileNotFoundError:
                    return None
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f"invalid firmware {what} backup: {candidate}")
                return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns

            def check_backup() -> None:
                if backup_identity(backup) != expected_backup:
                    raise ValueError(f"firmware {what} backup changed during update: {backup}")

            if backups:
                # A failed directory sync leaves the rename visible. Confirm it before
                # relying on an earlier backup or reporting a retried change complete.
                os.fsync(fd)
                backup = backups[0]
                expected_backup = backup_identity(backup)
                if expected_backup is None:
                    raise ValueError(f"invalid firmware {what} backup: {backup}")
            if updated == original:
                print(f"Firmware {what} config already up to date: {path}")
                return True

            if backups:
                print(f"Keeping original firmware {what} backup: {backup}")
            else:
                backup = folder / (prefix + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
                expected_backup = None
                _atomic_write(backup, original, mode=mode, binary=True, strict_sync=True,
                              before_replace=check_backup)
                expected_backup = backup_identity(backup)
                if expected_backup is None or backup.read_bytes() != original:
                    raise ValueError(f"could not verify firmware {what} backup: {backup}")
                print(f"Saved original firmware {what} config: {backup}")
            _atomic_write(path, updated, mode=mode, binary=True, strict_sync=True, expected_original=original,
                          before_replace=check_backup)
            print(f"Firmware {what} settings {'removed from' if remove else 'written to'} {path}.")
            return True
        finally:
            os.close(fd)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"Firmware {what} config failed ({path}): {exc}", file=sys.stderr)
        return False


def sync_firmware_gpio_command(args: list[str]) -> int:
    if args not in ([], ["--remove"]):
        print("Usage: sudo aiov2_ctl --sync-firmware-gpio [--remove]", file=sys.stderr)
        return 1
    if os.geteuid() != 0:
        print("Run with sudo: aiov2_ctl --sync-firmware-gpio", file=sys.stderr)
        return 1
    return 0 if sync_firmware_gpio_config(remove=bool(args)) else 1


# ==============================
# Configuration
# ==============================
# GPIO mappings must come from a verified board profile. Never infer a board
# revision from its battery driver: the same supply may appear on both boards.
class RailFeature(StrEnum):
    GPS = "GPS"
    LORA = "LORA"
    SDR = "SDR"
    USB = "USB"


@dataclass(frozen=True)
class RailDefinition:
    feature: RailFeature
    pin: int
    kind: str
    undriven_default: bool = False
    device: str | None = None


# Keep the established GPIO order and the per-pin fallback for an undriven
# level ("--"). An undriven fallback is independent of the saved boot state.
RAIL_DEFINITIONS = (
    RailDefinition(RailFeature.GPS, 27, "serial", device="/dev/ttyAMA0"),
    RailDefinition(RailFeature.LORA, 16, "spi"),
    RailDefinition(RailFeature.SDR, 7, "usb", undriven_default=True),
    RailDefinition(RailFeature.USB, 23, "usb"),
)


@dataclass(frozen=True)
class BoardDefinition:
    name: str
    rails: tuple[RailDefinition, ...]

    def mappings(self) -> dict[str, dict]:
        return {
            "gpio_map": {rail.feature.value: rail.pin for rail in self.rails},
            "boot_defaults": {rail.pin: rail.undriven_default for rail in self.rails},
            "feature_meta": {
                rail.feature.value: {"type": rail.kind, **({"device": rail.device} if rail.device else {})}
                for rail in self.rails
            },
        }


BOARDS = (BoardDefinition("v2", RAIL_DEFINITIONS),)
BOARD_PROFILES = {board.name: board.mappings() for board in BOARDS}
BOARD_GPIO_PROFILES = {name: profile["gpio_map"] for name, profile in BOARD_PROFILES.items()}


def check_active_board(config: dict[str, object]) -> None:
    name, _ = select_board_profile(config)
    if name != BOARD_PROFILE:
        raise ValueError("Board profile changed. Restart the controller before changing rails.")


def select_board_profile(config: object) -> tuple[str, dict[str, dict]]:
    name = config.get("board_profile", "v2") if isinstance(config, dict) else "v2"
    if not isinstance(name, str) or name not in BOARD_PROFILES:
        raise ValueError(f"Unsupported AIO board profile: {name!r}. Check {CONFIG_PATH}.")
    return name, BOARD_PROFILES[name]


# Use the system config for hardware mapping so the GUI, sudo commands and
# boot service agree, regardless of the invoking user's preferences.
try:
    try:
        board_config = {} if sys.argv[1:] == ["--version"] else _read_board_config()
    except PermissionError:
        # A root-only settings file must not prevent an ordinary user reading
        # the one supported pinout. Every write still requires a strict read.
        if set(BOARD_PROFILES) != {"v2"}:
            raise
        board_config = {}
    BOARD_PROFILE, _BOARD = select_board_profile(board_config)
    del board_config
except (ValueError, OSError, RecursionError) as exc:
    # Leave help and firmware removal available, without selecting guessed pins.
    print(exc, file=sys.stderr)
    BOARD_PROFILE = None
    _BOARD = {"gpio_map": {}, "boot_defaults": {}, "feature_meta": {}}
GPIO_MAP = _BOARD["gpio_map"]

# If pinctrl reports level "--" (not driven), fall back to a boot default.
# Keep this per-pin; do NOT infer state using "no pu" globally.
BOOT_DEFAULTS = _BOARD["boot_defaults"]

FEATURE_META = _BOARD["feature_meta"]

BATTERY_SUPPLY = "axp20x-battery"
AC_SUPPLY = "axp22x-ac"
