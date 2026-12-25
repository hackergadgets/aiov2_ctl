from collections.abc import Callable, Sequence
from types import ModuleType
from typing import Literal
from .config import check_active_board, _read_board_config
import json
import os
import re
import shutil
import subprocess
import sys
import time
from .common import call_command
from .config import BOOT_DEFAULTS, GPIO_MAP, read_boot_rail_config
from .desktop import mark_rails_changed
from .service import LORA_OWNER_TITLES, disable_mesh_autostart_if_default, lora_owner


def apply_rails_on_boot(announce: bool = False) -> int:
    print("AIO boot rails: started", flush=True)
    try:
        rails = read_boot_rail_config()
    except json.JSONDecodeError as exc:
        print(f"AIO boot rails: failed: invalid JSON at line {exc.lineno}, column {exc.colno}", flush=True)
        return 1
    except (OSError, ValueError) as exc:
        print(f"AIO boot rails: failed: {exc}", flush=True)
        return 1

    failures = []
    if announce:
        print("Applying GPIO rail boot states...")
    for feature, pin in GPIO_MAP.items():
        desired = rails[feature]
        try:
            status = GpioController.set_gpio(pin, desired)
            write = f"exit {status}"
        except (OSError, subprocess.SubprocessError) as exc:
            status = None
            write = type(exc).__name__
        observed, source = GpioController.get_pin_state(pin)
        measured = source in ("pinctrl", "gpiod")
        readback = ("on" if observed else "off") if measured else "unknown"
        print(f"AIO boot rail {feature} (GPIO {pin}): requested {'on' if desired else 'off'}, "
              f"write {write}, readback {readback}", flush=True)
        if status != 0 or not measured or observed != desired:
            failures.append(feature)

    if failures:
        print(f"AIO boot rails: failed: {', '.join(failures)}; see the rail entries in the journal", flush=True)
        return 1
    print(f"AIO boot rails: succeeded: {len(GPIO_MAP)} rails confirmed", flush=True)
    return 0


def parse_pinctrl_level(out: str | None) -> Literal["hi", "lo", "--"] | None:
    """
    Extract pin level from `pinctrl get <pin>` output.
    Returns: "hi", "lo", "--", or None.
    """
    if not out:
        return None

    if re.search(r"\bhi\b", out):
        return "hi"
    if re.search(r"\blo\b", out):
        return "lo"
    if re.search(r"(?<!\S)--(?!\S)", out):
        return "--"

    return None


# ==============================
# GPIO Helpers
# ==============================
GPIOD_CHIP = "gpiochip0"
# The chip that has the header's lines, by the name its driver gives it: CM5 and Pi 5, then CM4 and Pi 4, then CM3.
# On the first of those the number has differed between kernels, so the name decides and the number is the fallback.
GPIOD_LABELS = ("pinctrl-rp1", "pinctrl-bcm2711", "pinctrl-bcm2835")
_found_chip: list[str] = []
GPIO_TOOL_HINT = ("Neither pinctrl nor gpioset was found, so the power rails cannot be switched. "
                  "Install raspi-utils (Raspberry Pi OS) or gpiod (Debian, Kali).")


class GpioController:
    @staticmethod
    def run(cmd: Sequence[str]) -> str | None:
        try:
            return subprocess.run(cmd, text=True, stdout=subprocess.PIPE, check=True, timeout=5).stdout.strip()
        except Exception:
            return None

    @staticmethod
    def _service_active(name: str) -> bool | None:
        # Any user may ask systemd whether a unit is active, and "no" is
        # an ordinary answer, not a failure. This used to ask again under
        # sudo whenever the answer was no, which gave the same answer and
        # wrote a sudo line to the journal each time.
        cmd = ["systemctl", "is-active", name]
        try:
            return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  check=False, timeout=5).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return None

    @staticmethod
    def _service_enabled(name: str) -> bool | None:
        # Any user may ask this, so it is asked once and plainly. It used to be asked again under sudo when the
        # answer was no, which only repeated the answer and wrote a line in the journal each time.
        cmd = ["systemctl", "is-enabled", name]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode == 0:
            return True
        # Missing units and bus errors can also exit non-zero.
        if (result.stdout or "").strip() in ("disabled", "masked", "masked-runtime"):
            return False
        return None

    @staticmethod
    def _service_installed(name: str) -> bool | None:
        cmd = ["systemctl", "show", "-p", "LoadState", name]
        try:
            output = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    check=True, timeout=5).stdout.strip()
            return output != "LoadState=not-found"
        except (OSError, subprocess.SubprocessError):
            return None

    @staticmethod
    def _run_service(action: str | list[str] | tuple[str, ...], service_name: str = "meshtasticd") -> int:
        lead = [] if os.geteuid() == 0 else ["sudo", "-n"]
        actions = action if isinstance(action, (list, tuple)) else [action]
        try:
            if action == "start":
                subprocess.run([*lead, "systemctl", "reset-failed", service_name],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=5)
            return subprocess.run([*lead, "systemctl", *actions, service_name],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  check=False, timeout=30).returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"Could not control {service_name}: {exc}", file=sys.stderr)
            return 1

    @staticmethod
    def gpio_backend(which: Callable[[str], str | None] | None = None) -> Literal["pinctrl", "gpiod"] | None:
        """'pinctrl' (Pi OS raspi-utils), 'gpiod' (libgpiod gpioset/gpioget, e.g. on Kali) or None."""
        which = which or shutil.which
        if which("pinctrl"):
            return "pinctrl"
        if which("gpioset"):
            return "gpiod"
        return None

    @staticmethod
    def gpiod_major(run: Callable[[list[str]], str | None] | None = None) -> int:
        """libgpiod's CLI major version: 2 changed the syntax (-c chip, --as-is), 1 otherwise."""
        out = (run or GpioController.run)(["gpioset", "--version"]) or ""
        m = re.search(r"v?(\d+)\.\d+", out)
        return int(m.group(1)) if m else 1

    @staticmethod
    def gpiod_chip(run: Callable[[list[str]], str | None] | None = None) -> str:
        """The gpiochip the rails are on. Looked up once, and again next time if nothing was recognised."""
        if not _found_chip:
            out = (run or GpioController.run)(["gpiodetect"]) or ""
            chips = {label: name for name, label in re.findall(r"^(gpiochip\d+) \[([^\]]+)\]", out, re.M)}
            _found_chip.extend([chips[label] for label in GPIOD_LABELS if label in chips][:1])
        return _found_chip[0] if _found_chip else GPIOD_CHIP

    @staticmethod
    def gpioset_argv(pin: int, state: bool, major: int, chip: str = GPIOD_CHIP) -> list[str]:
        value = "1" if state else "0"
        if major >= 2:
            # -t0: set the line and exit, leaving it driven, instead of holding it until killed.
            return ["gpioset", "-t0", "-c", chip, f"{pin}={value}"]
        return ["gpioset", chip, f"{pin}={value}"]

    @staticmethod
    def set_gpio(pin: int, state: bool) -> int:
        try:
            check_active_board(_read_board_config())
        except (ValueError, OSError, RecursionError) as exc:
            print(f"Cannot verify board profile: {exc}", file=sys.stderr)
            return 1
        backend = GpioController.gpio_backend()
        if backend == "gpiod":
            argv = GpioController.gpioset_argv(pin, state, GpioController.gpiod_major(),
                                               GpioController.gpiod_chip())
        elif backend is None:
            print(GPIO_TOOL_HINT, file=sys.stderr)
            return 1
        else:
            argv = ["pinctrl", "set", str(pin), "op", "dh" if state else "dl"]
        status = call_command(argv, timeout=5)
        mark_rails_changed()                     # the tray and the ops app show the change at once
        return status

    @staticmethod
    def set_feature(feature: str, state: bool) -> int:
        pin = GPIO_MAP.get(feature)
        if pin is None:
            return 1
        status = GpioController.set_gpio(pin, state)
        if status == 0 and feature == "LORA":
            GpioController.sync_lora_service(state)
        return status

    @staticmethod
    def sync_lora_service(state: bool) -> None:
        if state:
            owner = lora_owner()
            if owner != "meshtastic":
                # The radio belongs to another mesh program: starting meshtasticd would fight it for the radio.
                print(f"meshtasticd left stopped: the LoRa radio is set to belong to {LORA_OWNER_TITLES[owner]} "
                      "(aiov2_ctl --lora-owner).")
                return
            # Allow device enumeration after power-on
            time.sleep(0.5)
            GpioController._run_service("start", "meshtasticd.service")
        else:
            GpioController._run_service("stop", "meshtasticd.service")
            disable_mesh_autostart_if_default(announce=False)

    @staticmethod
    def get_gpio(pin: int) -> bool | None:
        state, source = GpioController.get_pin_state(pin)
        return None if source == "unknown" else state

    @staticmethod
    def rail_state(pin: int) -> Literal["unknown", "on", "off"]:
        level = GpioController.get_gpio(pin)
        return "unknown" if level is None else ("on" if level else "off")

    @staticmethod
    def get_pin_state(pin: int) -> tuple[bool, Literal["pinctrl", "gpiod", "boot_default", "unknown"]]:
        if GpioController.gpio_backend() == "gpiod":
            # Only libgpiod 2 can read a line without reconfiguring it (--as-is); v1's gpioget would turn
            # a driven rail into an input, so its state is left unknown.
            if GpioController.gpiod_major() < 2:
                return False, "unknown"
            out = GpioController.run(["gpioget", "--as-is", "-c", GpioController.gpiod_chip(), str(pin)]) or ""
            # A partial response or another line's level cannot confirm this rail.
            value = out.strip()
            for prefix in (f'"{pin}"=', f'{pin}='):
                if value.startswith(prefix):
                    value = value[len(prefix):]
                    break
            if value in ("active", "1"):
                return True, "gpiod"
            if value in ("inactive", "0"):
                return False, "gpiod"
            return False, "unknown"
        out = GpioController.run(["pinctrl", "get", str(pin)])
        level = parse_pinctrl_level(out)

        # Truth-first
        if level == "hi":
            return True, "pinctrl"
        if level == "lo":
            return False, "pinctrl"

        # Only not-driven pins use explicit per-pin boot defaults
        if level == "--":
            return bool(BOOT_DEFAULTS.get(pin, False)), "boot_default"

        # Unparseable / command-failure path
        return False, "unknown"


# ---- USB-rail brown-out guard (issue #175) ------------------------------------------------------------------
# The internal MT7921 Wi-Fi+BT card (0e8d:7961) sits on the current-limited internal USB rail on the earlier
# AIO hardware. When it browns out we mark the unit, warn, and keep the rail off. The pure decision logic and
# the persisted marker live in ops_gui/usb_guard.py, loaded beside the controller like the other shared modules.

USB_GUARD_SETTLE_ENUM_S = 1.5        # let the card enumerate after the rail comes up
USB_GUARD_WATCH_S = 4.0              # the Bluetooth-init window where the brown-out bites


def _usb_guard_module() -> ModuleType | None:
    from .status import _ops_gui_module
    return _ops_gui_module("usb_guard")


def _cell_volts_now() -> float | None:
    """The rested cell voltage (OCV) right now, or None when it cannot be read."""
    from .telemetry import Telemetry
    try:
        summary = Telemetry.power_summary()
    except Exception:
        return None
    return summary.get("ocv") if summary else None


def usb_rail_on_guarded(say: Callable[[str], object] = print) -> int:
    """Turn the USB rail on, watching for the brown-out symptom on a not-yet-seen unit.
    A marked unit is enabled as asked (the app pre-warns and the user chose to override); an unmarked unit is
    sampled once and, if it browns out, marked affected and switched straight back off. Fails when the rail could
    not be switched back off. `say` is given anything the person has to know."""
    from .devices import MT7921_USB_ID
    from .install import usb_ids_present
    guard = _usb_guard_module()
    if guard is None:
        return GpioController.set_feature("USB", True)
    if guard.is_affected():
        status = GpioController.set_feature("USB", True)
        if status:
            return status
        say("Note: this unit is marked affected by the USB-rail brown-out issue "
            "(internal Wi-Fi/BT card). Wiki: " + guard.WIKI_URL)
        return 0
    if guard.is_checked():
        # already watched once on this unit with no symptom: enable straight away, no delay
        return GpioController.set_feature("USB", True)

    status = GpioController.set_feature("USB", True)
    if status:
        return status
    time.sleep(USB_GUARD_SETTLE_ENUM_S)
    card_mid = MT7921_USB_ID in usb_ids_present()
    time.sleep(USB_GUARD_WATCH_S)
    card_after = MT7921_USB_ID in usb_ids_present()

    # Only the unambiguous card-drop symptom is used at enable time: the cell voltage naturally
    # droops when the rail's ~1 A load comes on, so a pre-vs-post "sag" would false-positive on
    # fixed hardware. (symptom_seen keeps its voltage path for a future under-load monitor.)
    before = {"card": card_mid, "volts": None, "resets": None}
    after = {"card": card_after, "volts": None, "resets": None}
    off = 0

    def turn_off() -> int:
        nonlocal off
        off = GpioController.set_feature("USB", False)
        return off
    note = guard.guard_usb_on(lambda: (before, after), turn_off)
    if note:
        say(note)
    else:
        guard.mark_checked()        # clean watch: remember it so later enables are instant
    return 1 if off else 0


def usb_rail_check_command(args: Sequence[str]) -> int:
    """--usb-rail-check [--json]: say whether this unit is marked affected. Read only."""
    guard = _usb_guard_module()
    affected = bool(guard and guard.is_affected())
    if "--json" in args:
        print(json.dumps({"affected": affected,
                          "marker": (guard.marker_path() if guard else None),
                          "wiki": (guard.WIKI_URL if guard else None)}, indent=2))
        return 0
    if affected:
        print("USB rail brown-out guard: this unit is MARKED AFFECTED.")
        print("The internal USB rail is kept off to protect it; the app warns before any enable.")
        print("Swapped to a fixed board? Clear with: aiov2_ctl --usb-rail-clear")
        print("Wiki: " + guard.WIKI_URL)
    else:
        print("USB rail brown-out guard: no brown-out seen on this unit.")
    return 0


def _usb_marker_as_root(flag: str) -> int:
    try:
        return call_command(["sudo", "aiov2_ctl", flag])
    except OSError as exc:
        print(f"Cannot start sudo: {exc}", file=sys.stderr)
        return 1


def usb_rail_clear_command() -> int:
    """--usb-rail-clear: forget the affected marker (e.g. after swapping to fixed hardware)."""
    if os.geteuid() != 0:
        return _usb_marker_as_root("--usb-rail-clear")
    guard = _usb_guard_module()
    if guard is None:
        print("The USB-rail guard module (ops_gui.usb_guard) could not be found beside the controller.")
        return 1
    ok = guard.clear_affected()
    try:
        guard.clear_checked()
    except Exception:
        pass
    print("USB-rail brown-out marker cleared; the next enable will be re-checked."
          if ok else "Could not clear the USB-rail marker.")
    return 0 if ok else 1


def usb_rail_mark_command() -> int:
    """--usb-rail-mark: mark this unit as affected, for an owner who already knows their earlier
    hardware browns out. The app then warns before every USB-rail enable and keeps it off."""
    if os.geteuid() != 0:                 # the marker lives in the root-owned system dir
        return _usb_marker_as_root("--usb-rail-mark")
    guard = _usb_guard_module()
    if guard is None:
        print("The USB-rail guard module (ops_gui.usb_guard) could not be found beside the controller.")
        return 1
    ok = guard.mark_affected(note="marked by the owner")
    print("This unit is now marked affected by the USB-rail brown-out issue. "
          "Clear with: aiov2_ctl --usb-rail-clear" if ok else "Could not write the USB-rail marker.")
    return 0 if ok else 1
