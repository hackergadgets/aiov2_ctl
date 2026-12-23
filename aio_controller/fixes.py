from typing import Any, Callable, Collection, Iterable, Mapping, TypedDict
from pathlib import Path
import stat
from .config import firmware_gpio_text, firmware_gpio_pins, sync_firmware_gpio_config
from .status import _boot_path_exists, boot_file
from .install import _atomic_write
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from .common import install_call
from .config import RAILS_BOOT_SERVICE, RAILS_BOOT_SERVICE_PATH
from .install import (
    RPI_EEPROM_UNAVAILABLE, apt_install_argv, apt_quiet_env, charger_on_battery, hardware_facts,
    parse_sim_upgrade, read_sysfs, rpi_eeprom_available
)
from .status import DOCTOR_CONFIG_PATH, KERNEL_PACKAGES, _config_lines, _doctor_cmd, remembered_apt_answer


# ================================================================================================================
# Common fixes: aiov2_ctl --fixes [--json] (read only) and sudo aiov2_ctl --fixes apply [--only NAME...] [--yes]
#
# Everything here is one self-contained block so it merges cleanly with other controller branches. Each fix is a
# pure checker returning a Fix, so it tests with fixtures (config text, model string, apt simulation, package set,
# file contents). The apply path is the only part that writes, every writer and runner is a parameter, and it
# touches only SAFE idempotent fixes (or a consent fix named explicitly). It backs up any file it edits to
# *.pre-fix and refuses apt steps on battery unless overridden.
# ----------------------------------------------------------------------------------------------------------------

FIXES_BLOCK_BEGIN = "# BEGIN aiov2_ctl fixes (managed)"
FIXES_BLOCK_END = "# END aiov2_ctl fixes (managed)"
WIFI_POWERSAVE_CONF_PATH = "/etc/NetworkManager/conf.d/wifi-powersave.conf"
WIFI_POWERSAVE_CONF = "# Installed by aiov2_ctl --fixes. Remove this file to restore the default.\n[connection]\nwifi.powersave=2\n"
FIXES_STATES = ("applied", "needed", "n/a", "info")
FIXES_CLASSES = ("safe", "consent", "document")
# The safe fixes the apply path may install without being named, and the consent fixes it will install only when
# named. Everything else is report or document only and is never written.
FIXES_SAFE_APPLIABLE = ("config-txt", "wifi-powersave", "cm5-backlight", "qt6-wayland")
FIXES_CONSENT_APPLIABLE = ("eeprom-poweroff", "ant2")
FIXES_APT = ("cm5-backlight", "qt6-wayland")   # steps that call apt, so they are refused on battery


class Fix:
    """One common fix as plain data. `state` is applied/needed/n-a/info, `cls` is safe/consent/document, `command`
    is the exact command or config line that would fix it (shown, never run by the checker), `appliable` says
    whether the apply path can carry it out."""
    __slots__ = ("name", "title", "cls", "state", "risk", "command", "detail", "appliable")

    def __init__(self, name: str, title: str, cls: str, state: str, risk: str, command: str = "",
                 detail: str = "", appliable: bool = False) -> None:
        self.name, self.title, self.cls, self.state = name, title, cls, state
        self.risk, self.command, self.detail, self.appliable = risk, command, detail, appliable

    def as_dict(self) -> dict[str, str | bool]:
        return {"name": self.name, "title": self.title, "class": self.cls, "state": self.state,
                "risk": self.risk, "command": self.command, "detail": self.detail, "appliable": self.appliable}


def pi_model(cpuinfo_text: str | None = None, dt_model_text: str | None = None) -> str | None:
    """'CM5', 'CM4' or None. Reads /proc/device-tree/model and /proc/cpuinfo. The Compute Module name decides it
    when named; otherwise the SoC does, told from the model string ('Raspberry Pi 5'/'4'), the SoC name
    (bcm2712 is the Pi 5 / CM5 family, bcm2711 the Pi 4 / CM4) or the revision code's processor nibble (4 is
    BCM2712, 3 is BCM2711). The two families share overlays, so a Pi 5 board reads as CM5 here."""
    low = ((dt_model_text or "") + " " + (cpuinfo_text or "")).lower()
    if "compute module 5" in low or "cm5" in low:
        return "CM5"
    if "compute module 4" in low or "cm4" in low:
        return "CM4"
    if "bcm2712" in low or re.search(r"raspberry pi 5\b", low):
        return "CM5"
    if "bcm2711" in low or re.search(r"raspberry pi 4\b", low):
        return "CM4"
    m = re.search(r"^\s*revision\s*:\s*([0-9a-fA-F]+)", cpuinfo_text or "", re.M | re.I)
    if m and len(m.group(1)) >= 6:
        processor = (int(m.group(1), 16) >> 12) & 0xF    # new-style revision code: processor field
        if processor == 4:
            return "CM5"
        if processor == 3:
            return "CM4"
    return None


def desired_config_lines(model: str | None, rtc_probed: bool) -> list[str]:
    """The AIO lines the managed block should hold for this module. The block opens with [all] so the lines are
    unconditional, and it is always kept at the end of the file (apply moves it there), so that [all] never
    changes the section of anything below it."""
    lines = ["[all]", "dtoverlay=spi1-1cs"]
    if rtc_probed:
        lines.append("dtoverlay=i2c-rtc,pcf85063a,i2c_csi_dsi0" if model == "CM5"
                     else "dtoverlay=i2c-rtc,pcf85063a")
    if model == "CM5":
        lines.append("dtparam=uart0=on")
    elif model == "CM4":
        lines.append("enable_uart=1")
    return lines


def render_managed_block(lines: Iterable[str]) -> str:
    return "\n".join([FIXES_BLOCK_BEGIN, *lines, FIXES_BLOCK_END])


def strip_managed_block(text: str, begin: str = FIXES_BLOCK_BEGIN, end: str = FIXES_BLOCK_END) -> str:
    """`text` with any existing managed block (BEGIN..END inclusive) removed."""
    out, skipping = [], False
    for line in (text or "").splitlines():
        if line.strip() == begin:
            if skipping:
                raise ValueError("nested managed config.txt block")
            skipping = True
            continue
        if line.strip() == end:
            if not skipping:
                raise ValueError("unmatched managed config.txt end marker")
            skipping = False
            continue
        if not skipping:
            out.append(line)
    if skipping:
        raise ValueError("unterminated managed config.txt block")
    return "\n".join(out)


def firmware_gpio_command(args: list[str], path: str | Path | None = None,
                          say: Callable[[str], object] = print) -> int:
    """Preview, explicitly install, or remove early firmware rail settings."""
    if len(args) > 1 or (args and args[0] not in ("show", "apply", "remove")):
        say("Usage: aiov2_ctl --firmware-gpio [show|apply|remove]")
        return 2
    action = args[0] if args else "show"
    if action != "show" and os.geteuid() != 0:
        say("Changing firmware GPIO settings needs root.")
        return 1
    if action != "show":
        return 0 if sync_firmware_gpio_config(remove=action == "remove", path=path) else 1
    path = path or boot_file("config.txt")
    try:
        with Path(path).open(encoding="latin-1", newline="") as f:
            say(firmware_gpio_text(f.read(), firmware_gpio_pins()))
        return 0
    except (OSError, ValueError, KeyError, RecursionError) as exc:
        say(f"Could not preview firmware GPIO settings ({path}): {exc}")
        return 1


def extract_managed_block(text: str | None) -> list[str] | None:
    """The lines inside the managed block, or None when there is no block."""
    inside, body = False, []
    for line in (text or "").splitlines():
        if line.strip() == FIXES_BLOCK_BEGIN:
            inside, body = True, []
            continue
        if inside:
            if line.strip() == FIXES_BLOCK_END:
                return body
            body.append(line)
    return None


def apply_managed_block(text: str, lines: Iterable[str]) -> str:
    """`text` with the managed block set to `lines` and kept at the end. Idempotent: applying the result again
    returns it unchanged."""
    block = render_managed_block(lines)
    base = strip_managed_block(text).rstrip("\n")
    return (base + "\n\n" + block + "\n") if base else (block + "\n")


def _config_line_list(config_text: str) -> list[str]:
    return _config_lines(config_text)   # strips comments and blanks, already defined for the doctor


def fix_kernel_guard(installed: Collection[str], sim_full_text: str | None) -> Fix:
    removing = ([n for n in parse_sim_upgrade(sim_full_text)["remove"]
                 if re.search(r"kernel|linux-image|clockworkpi|firmware", n)]
                if sim_full_text is not None else [])
    if removing:
        return Fix("kernel-guard", "Kernel package guard", "safe", "needed",
                   "high: a full-upgrade that removes the uConsole kernel or firmware can leave the unit unable to boot",
                   command="sudo apt-mark hold " + " ".join(sorted(set(removing))),
                   detail="A pending apt full-upgrade would REMOVE: " + ", ".join(removing) +
                          ". Reported only and never changed automatically. Hold these, or resolve the conflict, "
                          "before you upgrade.")
    if not any(p in installed for p in KERNEL_PACKAGES):
        return Fix("kernel-guard", "Kernel package guard", "safe", "needed",
                   "medium: a stock kernel may not drive the uConsole display or radios",
                   command="sudo apt install clockworkpi-cm-firmware akrex-kernel",
                   detail="Neither clockworkpi-kernel nor akrex-kernel is installed. Reported only.")
    return Fix("kernel-guard", "Kernel package guard", "safe", "applied", "none",
               detail="The uConsole kernel package is installed and a full-upgrade would not remove it.")


def fix_config_txt(config_text: str, model: str | None, rtc_probed: bool) -> Fix:
    if model is None:
        return Fix("config-txt", "Managed config.txt block", "safe", "n/a",
                   "none", detail="The Pi model could not be read, so the right overlays are not known.")
    lines = desired_config_lines(model, rtc_probed)
    if config_text is None:
        return Fix("config-txt", "Managed config.txt block", "safe", "n/a",
                   "none", detail="config.txt could not be read.")
    try:
        new_text = apply_managed_block(config_text, lines)
    except ValueError as exc:
        return Fix("config-txt", "Managed config.txt block", "safe", "n/a",
                   "none", detail=str(exc))
    block = render_managed_block(lines)
    if new_text == (config_text or ""):
        return Fix("config-txt", "Managed config.txt block", "safe", "applied", "none",
                   command=block, detail="The managed AIO block is present and up to date in "
                                         f"{DOCTOR_CONFIG_PATH}.", appliable=True)
    return Fix("config-txt", "Managed config.txt block", "safe", "needed",
               "low: adds AIO overlay lines between markers; reversible by deleting the block; backed up first",
               command=block,
               detail=f"Write these lines to {DOCTOR_CONFIG_PATH} between the markers so they survive upgrades "
                      f"and can be removed cleanly (module {model}" +
                      (", RTC chip present" if rtc_probed else "") + ").", appliable=True)


def fix_cm5_backlight(model: str | None, config_lines: Collection[str], backlight_installed: bool) -> Fix:
    if model != "CM5":
        return Fix("cm5-backlight", "CM5 SPI backlight fix", "safe", "n/a", "none",
                   detail="Only the CM5 blacks the screen when plain SPI is enabled.")
    spi_plain = "dtparam=spi=on" in config_lines
    extra = (" The config has dtparam=spi=on, which blacks the CM5 screen; the managed config.txt block replaces "
             "it with dtoverlay=spi1-1cs." if spi_plain else "")
    if backlight_installed:
        return Fix("cm5-backlight", "CM5 SPI backlight fix", "safe", "applied", "none",
                   detail="clockworkpi-backlight is installed." + extra, appliable=True)
    return Fix("cm5-backlight", "CM5 SPI backlight fix", "safe", "needed",
               "low: installs clockworkpi-backlight (apt) so enabling SPI does not black the screen",
               command="sudo apt install clockworkpi-backlight",
               detail="clockworkpi-backlight is not installed." + extra, appliable=True)


def fix_wifi_powersave(conf_text: str | None) -> Fix:
    if conf_text is not None and "wifi.powersave=2" in conf_text.replace(" ", ""):
        return Fix("wifi-powersave", "Wi-Fi power-save off", "safe", "applied", "none",
                   command=WIFI_POWERSAVE_CONF_PATH,
                   detail="Wi-Fi power-save is turned off via " + WIFI_POWERSAVE_CONF_PATH + ".", appliable=True)
    return Fix("wifi-powersave", "Wi-Fi power-save off", "safe", "needed",
               "low: writes a NetworkManager drop-in; reversible by deleting the file",
               command="write " + WIFI_POWERSAVE_CONF_PATH + " with [connection] wifi.powersave=2",
               detail="Wi-Fi power-save left on causes lag and drops on the uConsole radio.", appliable=True)


def fix_qt6_wayland(wayland_installed: bool, desktop: bool) -> Fix:
    if not desktop:
        return Fix("qt6-wayland", "qt6-wayland present", "safe", "n/a", "none",
                   detail="No desktop session, so the Qt GUI is not used here.")
    if wayland_installed:
        return Fix("qt6-wayland", "qt6-wayland present", "safe", "applied", "none",
                   detail="qt6-wayland is installed, so the GUI loads on Wayland.", appliable=True)
    return Fix("qt6-wayland", "qt6-wayland present", "safe", "needed",
               "low: installs qt6-wayland (apt) so the Qt GUI loads on a Wayland session",
               command="sudo apt install qt6-wayland",
               detail="Without qt6-wayland the GUI fails to start on a Wayland session.", appliable=True)


def fix_mesh_restart(mesh_known: bool) -> Fix:
    if not mesh_known:
        return Fix("meshtastic-restart", "meshtasticd restart on LoRa power-on", "safe", "n/a", "none",
                   detail="meshtasticd is not installed.")
    return Fix("meshtastic-restart", "meshtasticd restart on LoRa power-on", "safe", "info",
               "none",
               command="sudo systemctl restart meshtasticd",
               detail="The SX126x only initialises once it has power, so after the LORA rail is switched on "
                      "meshtasticd should be restarted. Wiring this into the rail-on path belongs in the "
                      "controller or app; reported here with the command so it is not missed.")


def fix_rail_defaults(rails_unit_present: bool) -> Fix:
    if rails_unit_present:
        return Fix("rail-defaults", "Rail defaults at boot", "safe", "applied", "none",
                   detail="The rails are set to their saved defaults at boot by " + RAILS_BOOT_SERVICE + ".")
    return Fix("rail-defaults", "Rail defaults at boot", "safe", "needed",
               "low: installs the boot service that restores saved rail states",
               command="sudo aiov2_ctl --install --only core",
               detail="The rails-at-boot service is not installed, so saved rail states are not restored at boot.")


def fix_eeprom_poweroff(eeprom_config_text: str | None, available: bool | None = None) -> Fix:
    on = bool(eeprom_config_text) and "POWER_OFF_ON_HALT=1" in eeprom_config_text.replace(" ", "")
    if on:
        return Fix("eeprom-poweroff", "EEPROM POWER_OFF_ON_HALT", "consent", "applied", "none",
                   detail="POWER_OFF_ON_HALT is already set in the bootloader EEPROM.", appliable=True)
    # A config text means rpi-eeprom-config ran, so the tool is there.
    if available is None:
        available = bool(eeprom_config_text) or rpi_eeprom_available()
    if not available:
        return Fix("eeprom-poweroff", "EEPROM POWER_OFF_ON_HALT", "consent", "n-a", "none",
                   detail=RPI_EEPROM_UNAVAILABLE)
    return Fix("eeprom-poweroff", "EEPROM POWER_OFF_ON_HALT", "consent", "needed",
               "medium: rewrites the bootloader EEPROM; backed up first, applied only when named with --only",
               command="sudo rpi-eeprom-config --apply (with POWER_OFF_ON_HALT=1)",
               detail="Setting POWER_OFF_ON_HALT=1 lets the PMIC cut power on halt so the unit does not keep "
                      "draining. Never applied automatically: run with --only eeprom-poweroff --yes.", appliable=True)


def fix_battery_capacity(config_lines: Collection[str]) -> Fix:
    present = any(l.startswith("dtparam=battery") or "max17040" in l or "battery_capacity" in l
                  or l.startswith("dtoverlay=clockworkpi-custom-battery") for l in config_lines)
    state = "applied" if present else "needed"
    return Fix("battery-capacity", "Battery-capacity overlay", "consent", state,
               "needs your cell's mAh, so it cannot be applied automatically",
               command="aiov2_ctl --battery-size 3500 x2 (with your own cells' mAh and how many)",
               detail="The fuel gauge needs the design capacity of your actual cell. Reported only: supply the "
                      "mAh yourself, and see the exact line before anything is written.")


def fix_fuel_gauge() -> Fix:
    return Fix("fuel-gauge", "Fuel-gauge calibration guide", "consent", "info",
               "hands-on calibration, not a one-shot command",
               command="aiov2_ctl --battery-calibrate",
               detail="Calibrating the fuel gauge means a full charge then a discharge under load. It is a guide, "
                      "not something applied for you.")


def fix_ant2(config_lines: Collection[str]) -> Fix:
    if "dtparam=ant2" in config_lines:
        return Fix("ant2", "dtparam=ant2 (second antenna)", "consent", "applied", "none",
                   command="dtparam=ant2", detail="dtparam=ant2 is set in config.txt.", appliable=True)
    return Fix("ant2", "dtparam=ant2 (second antenna)", "consent", "needed",
               "depends on how your antenna is wired; wrong here loses reception",
               command="dtparam=ant2",
               detail="Selects the second antenna port. Only correct for specific antenna wiring, so it is never "
                      "applied automatically: run with --only ant2 --yes. Backed up first.", appliable=True)


def _fix_document(name: str, title: str, detail: str, command: str) -> Fix:
    return Fix(name, title, "document", "info", "documented only, never applied", command=command, detail=detail)


def evaluate_fixes(env: Mapping[str, Any]) -> list[Fix]:
    """The full ordered list of Fix objects from already-gathered, read-only `env`. Pure: no I/O here."""
    model = env.get("model")
    config_text = env.get("config_text") or ""
    config_lines = _config_line_list(config_text)
    return [
        fix_kernel_guard(env.get("installed", set()), env.get("sim_full")),
        fix_config_txt(config_text, model, env.get("rtc_probed", False)),
        fix_cm5_backlight(model, config_lines, env.get("backlight_installed", False)),
        fix_wifi_powersave(env.get("wifi_powersave_conf")),
        fix_mesh_restart(env.get("mesh_known", False)),
        fix_qt6_wayland(env.get("qt6_wayland_installed", False), env.get("desktop", False)),
        fix_rail_defaults(env.get("rails_unit_present", False)),
        fix_eeprom_poweroff(env.get("eeprom_config_text")),
        fix_battery_capacity(config_lines),
        fix_fuel_gauge(),
        fix_ant2(config_lines),
        _fix_document("charge-current", "Charge-current udev rule",
                      "A udev rule can raise the USB charge current on some chargers. Hardware dependent, so it is "
                      "documented, not applied. See the Common Fixes wiki page.",
                      "see the Common Fixes wiki page"),
        _fix_document("keyboard-firmware", "Keyboard firmware flashing",
                      "Flashing the keyboard firmware fixes some key and backlight issues. Risky and model "
                      "specific, so it is documented only. See the Common Fixes wiki page.",
                      "see the Common Fixes wiki page"),
        _fix_document("console-rotation", "Console rotation",
                      "Rotating the text console (not the desktop) is a personal preference set in cmdline.txt. "
                      "Documented, not applied. See the Common Fixes wiki page.",
                      "see the Common Fixes wiki page"),
    ]


def fixes_needed_count(report: Iterable[Fix], cls: str = 'safe') -> int:
    """How many fixes of a class are in the 'needed' state: what the install/update offer counts."""
    return sum(1 for f in report if f.state == "needed" and f.cls == cls)


def _full_upgrade_answer(doctor_cmd: Callable[..., str | None]) -> str | None:
    def ask() -> str | None:
        return doctor_cmd(["apt-get", "-s", "full-upgrade"], timeout=120)
    return remembered_apt_answer("full-upgrade", ask) if doctor_cmd is _doctor_cmd else ask()


def gather_fixes_env(doctor_cmd: Callable[..., str | None] = _doctor_cmd,
                     read_file: Callable[[str], str | None] | None = None,
                     facts_fn: Callable[[], Mapping[str, Any]] = hardware_facts,
                     battery: Callable[[], bool | None] = charger_on_battery,
                     exists: Callable[[str], bool] = _boot_path_exists) -> dict[str, Any]:
    """Read every input the fixes need, changing nothing. Reads config.txt, the Pi model, the RTC probe, the
    relevant package states, the apt full-upgrade simulation, the Wi-Fi drop-in, the EEPROM config and the
    desktop/board facts."""
    read_file = _fixes_read_file if read_file is None else read_file
    rtc_probed = False
    try:
        for d in Path("/sys/class/rtc").iterdir():
            if "pcf85063" in (read_sysfs(str(d / "name")) or ""):
                rtc_probed = True
    except OSError:
        pass
    want = ("clockworkpi-backlight", "qt6-wayland", *KERNEL_PACKAGES)
    pkgs = set((doctor_cmd(["dpkg-query", "-W", "-f=${Package}\\n", *want]) or "").split())
    facts = facts_fn()
    return {
        "model": pi_model(read_file("/proc/cpuinfo"), read_file("/proc/device-tree/model")),
        "config_text": read_file(DOCTOR_CONFIG_PATH),
        "rtc_probed": rtc_probed,
        "installed": pkgs,
        "backlight_installed": "clockworkpi-backlight" in pkgs,
        "qt6_wayland_installed": "qt6-wayland" in pkgs,
        "sim_full": _full_upgrade_answer(doctor_cmd),
        "wifi_powersave_conf": read_file(WIFI_POWERSAVE_CONF_PATH),
        "eeprom_config_text": doctor_cmd(["rpi-eeprom-config"]),
        "desktop": facts.get("desktop", False),
        "aio_board": facts.get("aio_board", False),
        "mesh_known": "meshtasticd.service" in (doctor_cmd(["systemctl", "list-unit-files",
                                                            "meshtasticd.service"]) or ""),
        "rails_unit_present": exists(RAILS_BOOT_SERVICE_PATH),
        "on_battery": battery(),
    }


def _fixes_read_file(path: str | Path) -> str | None:
    try:
        return Path(path).read_text()
    except OSError:
        return None


def format_fixes(report: Collection[Fix]) -> str:
    tag = {"applied": "OK  ", "needed": "FIX ", "n/a": "n/a ", "info": "INFO"}
    cls_word = {"safe": "safe", "consent": "consent only", "document": "documented only"}
    lines = ["aiov2_ctl common fixes (read only)", "----------------------------------"]
    for f in report:
        lines.append(f"{tag[f.state]} [{cls_word[f.cls]}] {f.title}")
        if f.state in ("needed", "info") and f.detail:
            lines.append(f"       {f.detail}")
        if f.state == "needed" and f.risk and f.risk != "none":
            lines.append(f"       risk: {f.risk}")
        if f.state == "needed" and f.command:
            lines.append(f"       fix:  {f.command}")
    safe = fixes_needed_count(report, "safe")
    consent = fixes_needed_count(report, "consent")
    lines.append("----------------------------------")
    if safe:
        lines.append(f"{safe} safe fix(es) can be applied: sudo aiov2_ctl --fixes apply")
    else:
        lines.append("No safe fixes needed.")
    if consent:
        lines.append(f"{consent} consent-only fix(es) need you to decide: apply with --only NAME --yes.")
    lines.append("Nothing is applied without asking. Documented fixes are never applied.")
    return "\n".join(lines)


# ---- the apply path: the only part that writes, every writer and runner a parameter -----------------------------

def _fixes_read_root(path: str | Path) -> str | None:
    try:
        return Path(path).read_text()
    except OSError:
        return None


def _fixes_backup(path: str | Path) -> str | None:
    """Copy `path` to `path`.pre-fix once, before it is first edited. Returns the backup path or None."""
    raw = os.fspath(path)
    if raw.rsplit(os.sep, 1)[-1] in ("", ".", ".."):
        return None
    source = Path(raw)
    backup = Path(raw + ".pre-fix")
    if backup.exists():
        return str(backup)
    if not source.exists():
        return None
    original = source.read_bytes()
    _atomic_write(str(backup), original, mode=stat.S_IMODE(source.stat().st_mode), binary=True, strict_sync=True)
    return str(backup)


def _fixes_write_root(path: str | Path, text: str) -> None:
    """Write `text` to a root-owned system file atomically (temp in the same folder, then replace)."""
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        mode = 0o644
    _atomic_write(path, text, mode=mode, strict_sync=True)


def _fixes_apt_run(argv: list[str]) -> int:
    return install_call(apt_install_argv(argv), env=apt_quiet_env(), stdin=subprocess.DEVNULL)


class FixesIO(TypedDict):
    read: Callable[[str], str | None]
    write: Callable[[str, str], None]
    backup: Callable[[str], str | None]
    apt: Callable[[list[str]], int]


def default_fixes_io() -> FixesIO:
    return {"read": _fixes_read_root, "write": _fixes_write_root, "backup": _fixes_backup, "apt": _fixes_apt_run}


def _apply_config_txt(env: Mapping[str, Any], io: FixesIO) -> tuple[str, str]:
    model, path = env.get("model"), DOCTOR_CONFIG_PATH
    if model is None:
        return ("skipped", "the Pi model could not be read, so the overlays are not known")
    current = io["read"](path)
    if current is None:
        return ("failed", f"could not read {path}")
    new_text = apply_managed_block(current, desired_config_lines(model, env.get("rtc_probed", False)))
    if new_text == current:
        return ("already", "the managed config.txt block is already up to date")
    io["backup"](path)
    io["write"](path, new_text)
    return ("done", f"wrote the managed AIO block to {path} (backup at {path}.pre-fix)")


def _apply_wifi_powersave(env: Mapping[str, Any], io: FixesIO) -> tuple[str, str]:
    path = WIFI_POWERSAVE_CONF_PATH
    current = io["read"](path)
    if current is not None and "wifi.powersave=2" in current.replace(" ", ""):
        return ("already", f"{path} already turns Wi-Fi power-save off")
    io["backup"](path)
    io["write"](path, WIFI_POWERSAVE_CONF)
    return ("done", f"wrote {path}; delete it to restore the default")


def _apply_cm5_backlight(env: Mapping[str, Any], io: FixesIO) -> tuple[str, str]:
    if env.get("backlight_installed"):
        return ("already", "clockworkpi-backlight is already installed")
    code = io["apt"](["clockworkpi-backlight"])
    return ("done", "installed clockworkpi-backlight") if code == 0 else ("failed", f"apt exit {code}")


def _apply_qt6_wayland(env: Mapping[str, Any], io: FixesIO) -> tuple[str, str]:
    if env.get("qt6_wayland_installed"):
        return ("already", "qt6-wayland is already installed")
    code = io["apt"](["qt6-wayland"])
    return ("done", "installed qt6-wayland") if code == 0 else ("failed", f"apt exit {code}")


def _apply_eeprom_poweroff(env: Mapping[str, Any], io: FixesIO) -> tuple[str, str]:
    text = env.get("eeprom_config_text")
    if text and "POWER_OFF_ON_HALT=1" in text.replace(" ", ""):
        return ("already", "POWER_OFF_ON_HALT is already set")
    # Consent-only and system specific: this does not rewrite the EEPROM itself (that stays a deliberate, named
    # hands-on step); it reports the exact command so the user runs it knowingly.
    if not text and not rpi_eeprom_available():
        return ("manual", RPI_EEPROM_UNAVAILABLE)
    return ("manual", "run: sudo rpi-eeprom-config --edit and add POWER_OFF_ON_HALT=1, then reboot "
                      "(back up first with: sudo rpi-eeprom-config > eeprom.pre-fix.conf)")


def _apply_ant2(env: Mapping[str, Any], io: FixesIO) -> tuple[str, str]:
    path = DOCTOR_CONFIG_PATH
    current = io["read"](path)
    if current is None:
        return ("failed", f"could not read {path}")
    if "dtparam=ant2" in _config_line_list(current):
        return ("already", "dtparam=ant2 is already set")
    io["backup"](path)
    io["write"](path, current.rstrip("\n") + "\n\n[all]\ndtparam=ant2\n")
    return ("done", f"added dtparam=ant2 to {path} (backup at {path}.pre-fix)")


_FIXES_APPLY = {
    "config-txt": _apply_config_txt,
    "wifi-powersave": _apply_wifi_powersave,
    "cm5-backlight": _apply_cm5_backlight,
    "qt6-wayland": _apply_qt6_wayland,
    "eeprom-poweroff": _apply_eeprom_poweroff,
    "ant2": _apply_ant2,
}


def choose_fixes_to_apply(report: Collection[Fix], only: Collection[str] | None) -> tuple[list[str], list[str]]:
    """The names the apply path will act on. With no --only: every SAFE appliable fix that is needed. With
    --only: exactly those named, so a consent fix is applied only when named. Returns (names, errors)."""
    by_name = {f.name: f for f in report}
    errors = []
    if only:
        names = []
        for n in only:
            f = by_name.get(n)
            if f is None:
                errors.append(f"unknown fix '{n}'")
            elif n not in FIXES_SAFE_APPLIABLE and n not in FIXES_CONSENT_APPLIABLE:
                errors.append(f"'{n}' is {f.cls} and report only, so it cannot be applied")
            else:
                names.append(n)
        return names, errors
    return [f.name for f in report if f.state == "needed" and f.name in FIXES_SAFE_APPLIABLE], errors


def fixes_apply_command(args: Iterable[str], env: Mapping[str, Any] | None = None,
                        io: FixesIO | None = None, euid: int | None = None,
                        ask: Callable[[str], str] = input, isatty: bool | None = None,
                        say: Callable[[str], None] = print) -> int:
    """sudo aiov2_ctl --fixes apply [--only NAME...] [--yes] [--on-battery]."""
    only, yes, on_battery_ok = [], False, False
    i = 0
    args = list(args)
    while i < len(args):
        a = args[i]
        if a == "--only":
            if i + 1 >= len(args):
                say("--only needs a fix name.")
                return 2
            only += [n for n in re.split(r"[,\s]+", args[i + 1]) if n]
            i += 1
        elif a in ("--yes", "-y"):
            yes = True
        elif a == "--on-battery":
            on_battery_ok = True
        else:
            say(f"Unknown option for --fixes apply: {a}")
            return 2
        i += 1
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        say("Applying fixes needs root. Run: sudo aiov2_ctl --fixes apply " + " ".join(args))
        return 1
    env = gather_fixes_env() if env is None else env
    io = default_fixes_io() if io is None else io
    report = evaluate_fixes(env)
    names, errors = choose_fixes_to_apply(report, only)
    for e in errors:
        say("Refused: " + e)
    if errors:
        return 2
    if not names:
        say("No fixes to apply." + ("" if only else " Run 'aiov2_ctl --fixes' to see what is available."))
        return 0
    by_name = {f.name: f for f in report}
    on_battery = env.get("on_battery")
    say("Plan:")
    for n in names:
        f = by_name[n]
        apt = " (apt" + (", refused on battery" if on_battery and not on_battery_ok else "") + ")" if n in FIXES_APT else ""
        say(f"  {n}: {f.title}{apt}")
    interactive = sys.stdin.isatty() if isatty is None else isatty
    if not yes:
        if not interactive:
            say("Not a terminal, so there is nobody to ask. Run it again with --yes.")
            return 1
        try:
            answer = ask("\nApply these fixes? [y/N]: ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            say("Nothing was changed.")
            return 0
    say("")
    failed = False
    for n in names:
        if n in FIXES_APT and on_battery and not on_battery_ok:
            say(f"  {n}: refused, this uConsole is on battery and the step uses apt. Plug in, or add --on-battery.")
            continue
        try:
            status, words = _FIXES_APPLY[n](env, io)
        except Exception as exc:
            status, words = "failed", f"{type(exc).__name__}: {exc}"
        say(f"  {n}: {status}: {words}")
        if status == "failed":
            failed = True
    say("")
    say("Done." if not failed else "Finished, but something failed (see above).")
    return 1 if failed else 0


def fixes_command(args: Iterable[str], env: Mapping[str, Any] | None = None,
                  say: Callable[[str], None] = print) -> int:
    """aiov2_ctl --fixes [--json] | --count | apply ... . Read only unless 'apply' is given."""
    args = list(args)
    if args and args[0] == "apply":
        return fixes_apply_command(args[1:], env=env, say=say)
    if args == ["--count"]:
        report = evaluate_fixes(gather_fixes_env() if env is None else env)
        n = fixes_needed_count(report, "safe")
        if n:
            say(f"{n} fix(es) available: run aiov2_ctl --fixes")
        return 0
    if args not in ([], ["--json"]):
        say("Usage: aiov2_ctl --fixes [--json]\n       sudo aiov2_ctl --fixes apply [--only NAME...] [--yes] [--on-battery]")
        return 2
    report = evaluate_fixes(gather_fixes_env() if env is None else env)
    if args == ["--json"]:
        say(json.dumps({"version": 1, "fixes": [f.as_dict() for f in report],
                        "safe_needed": fixes_needed_count(report, "safe"),
                        "consent_needed": fixes_needed_count(report, "consent")}, indent=1))
    else:
        say(format_fixes(report))
    return 0
