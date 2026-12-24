from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, TypeAlias
from .config import INSTALLED_PATH
from .devices import _macmakers, MAKERS_PATH
from .config import BOARD_PROFILE
from .power import print_firmware_power, firmware_power_flags, read_throttled
import json
import os
import re
import subprocess
import sys
import threading
import time
from . import CONTROLLER_PATH
from .adsb_feed import check_adsb_feed
from .common import rerun_with_sudo
from .config import (
    CONFIG_PATH, GPIO_MAP, RAILS_BOOT_SERVICE, USER_CONFIG_PATH, _atomic_write_json,
    _rails_on_boot_from_config, load_system_config
)
from .desktop import mark_rails_changed
from .devices import (
    SYS_NET, _tool, companions_summary_line, detect_companions, detect_wifi_radios, freq_to_channel
)
from .gpio import GpioController, _usb_guard_module
from .rootcode import ROOT_CODE_ADVICE, code_bases
from .telemetry import (
    Telemetry, battery_guard_report, blackbox_unclean, brownout_doctor, brownout_report,
    brownout_sources, capacity_text, gauge_disagrees, gauge_warning_text, read_load_shed,
    read_safe_shutdown, read_undervoltage, uptime_seconds
)


def _reported_power_source(summary: Mapping[str, Any]) -> str:
    """Older controller snapshots have no independent charger reading."""
    if "charger_online" in summary and summary["charger_online"] is None:
        return "unknown"
    return summary.get("source") or "unknown"


def status_data() -> dict[str, Any]:
    """Everything --status shows, as plain data, for the GUI and other tools."""
    rails = {name: GpioController.rail_state(pin) for name, pin in GPIO_MAP.items()}
    summary = Telemetry.power_summary()
    ignored, taken = Telemetry.last_discarded
    firmware = read_throttled()
    return {
        "board_profile": BOARD_PROFILE,
        "kit_mode_silence_lock": True,
        "firmware_power": firmware_power_flags(firmware),
        "rails": rails,
        "power": dict(summary, source=_reported_power_source(summary)) if summary else summary,
        "gauge_ignored": {"ignored": ignored, "taken": taken},
        "gauge_warning": bool(summary and gauge_disagrees(summary)),
        "battery_guard": battery_guard_report(summary, read_safe_shutdown(), uptime_seconds(),
                                              bool(firmware_power_flags(firmware)["undervoltage_now"]),
                                              read_load_shed(), blackbox_unclean()),
        "companions": detect_companions(),
    }


def show_status() -> None:
    print(f"AIO {BOARD_PROFILE} Status")
    print("====================")

    debug = os.environ.get("AIOV2_CTL_DEBUG") == "1"

    for f, p in GPIO_MAP.items():
        state_bool, source = GpioController.get_pin_state(p)
        state = "UNKNOWN" if source == "unknown" else ("ON" if state_bool else "OFF")
        if debug:
            print(f"{f:<5} GPIO{p}: {state} ({source})")
        else:
            print(f"{f:<5} GPIO{p}: {state}")

    print("--------------------")
    print(companions_summary_line(detect_companions()))
    print("--------------------")

    throttled = read_throttled()
    print_firmware_power(throttled)
    if throttled is not None and throttled & 1:
        print("Warning: the Pi reports under-voltage now.")
    summary = Telemetry.power_summary()
    ignored, taken = Telemetry.last_discarded
    if not summary:
        if taken:
            print("Power: n/a (battery gauge readings were not believable. Check the battery contacts.)")
        else:
            print("Power: n/a")
        return

    print(f"Source    : {_reported_power_source(summary)}")
    print(f"Status    : {summary['status']}")
    print(f"Capacity  : {capacity_text(summary)}")
    print(f"Direction : {summary['direction']}")
    print(f"Mode      : {summary['mode']}")
    print(f"Voltage   : {summary['voltage']} V")
    print(f"Current   : {summary['current']} A")
    print(f"Power     : {summary['power']} W")
    warning = gauge_warning_text(summary)
    if warning:
        print(f"Warning   : {warning}")
    if ignored:
        print(f"Gauge     : {ignored} of {taken} readings ignored as implausible. "
              "If this keeps happening, check the battery contacts.")

# ==============================
# Sampling / Measurement
# ==============================
# ==============================
# Doctor: read only health checks for the uConsole
# ==============================
# Everything here only reads. Each check takes plain text in and returns a list
# of (level, message), where level is "ok", "info" or "warn", so it can be
# tested without a uConsole. Sources are in the README.
DoctorFinding: TypeAlias = tuple[Literal["ok", "info", "warn"], str]


def _boot_path_exists(path: str) -> bool:
    """Follow links and treat inaccessible boot files as absent on older Python too."""
    try:
        return bool(path) and Path(path).exists()
    except (OSError, ValueError):
        return False


def boot_file(name: str, exists: Callable[[str], bool] = _boot_path_exists) -> str:
    """Where the Pi firmware's config.txt or cmdline.txt lives: /boot/firmware on Pi OS bookworm and later,
    /boot on older images and Kali's Pi images. /boot/firmware when neither is there."""
    for base in ("/boot/firmware", "/boot"):
        path = f"{base}/{name}"
        if exists(path):
            return path
    return f"/boot/firmware/{name}"


DOCTOR_CONFIG_PATH = boot_file("config.txt")
KERNEL_PACKAGES = ("clockworkpi-kernel", "akrex-kernel")
EEPROM_MIN_DATE = "2025-01-06"   # Rex's Trixie post: CM5 Lite needs newer than this


def _doctor_cmd(args: Sequence[str], timeout: float = 10) -> str | None:
    try:
        return subprocess.run(args, capture_output=True, text=True, check=False, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return None


APT_ANSWER_PLACES = ("/var/lib/dpkg/status", "/var/lib/apt/extended_states", "/var/lib/apt/lists", "/etc/apt",
                     "/etc/apt/sources.list.d", "/etc/apt/preferences.d", "/etc/apt/apt.conf.d")
APT_ANSWER_HOURS = 12


def _apt_answer_stamp(places: Sequence[str] = APT_ANSWER_PLACES) -> list[list[Any]] | None:
    """What apt's answer depends on: the lists, the installed packages and its settings. None if unreadable."""
    seen: list[list[Any]] = []
    try:
        for place in places:
            paths = [place]
            if os.path.isdir(place):
                paths += [os.path.join(place, name) for name in sorted(os.listdir(place)) if name not in ("lock", "partial")]
            for path in paths:
                try:
                    st = os.stat(path)
                except FileNotFoundError:
                    seen.append([path, None])
                    continue
                seen.append([path, st.st_mtime_ns, st.st_size])
    except OSError:
        return None
    return seen


def remembered_apt_answer(kind: str, ask: Callable[[], str | None]) -> str | None:
    """A read-only apt simulation takes half a minute with hundreds of updates waiting, so keep its answer until
    something it depends on changes. Root never uses this: a file a user can write must not guide a change."""
    if os.geteuid() == 0:
        return ask()
    path = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "aiov2_ctl", f"apt-{kind}.json")
    before = _apt_answer_stamp()
    try:
        with open(path, encoding="utf-8") as f:
            kept = json.load(f)
        if (before is not None and kept["stamp"] == before and isinstance(kept["text"], str)
                and 0 <= time.time() - kept["t"] < APT_ANSWER_HOURS * 3600):
            return kept["text"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    text = ask()
    if text and before is not None and before == _apt_answer_stamp():
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            part = f"{path}.{os.getpid()}.{threading.get_ident()}"
            with open(part, "w", encoding="utf-8") as f:
                json.dump({"t": time.time(), "stamp": before, "text": text}, f)
            os.replace(part, path)
        except OSError:
            pass
    return text


def _config_lines(text: str | None) -> list[str]:
    return [l.strip() for l in (text or "").splitlines()
            if l.strip() and not l.strip().startswith("#")]


def check_rtc(config_text: str | None, rtc_names: Iterable[str], dmesg_text: str | None) -> list[DoctorFinding]:
    lines = _config_lines(config_text)
    rtc_off = "dtparam=rtc=off" in lines
    overlay = any(l.startswith("dtoverlay=i2c-rtc") and "pcf85063" in l for l in lines)
    out: list[DoctorFinding] = []
    if rtc_off and not overlay:
        out.append(("warn", "RTC: dtparam=rtc=off is set but there is no i2c-rtc,pcf85063a overlay, so there is no clock at all. "
                            "Add: dtoverlay=i2c-rtc,pcf85063a,i2c_csi_dsi0 under [pi5]."))
    elif overlay:
        out.append(("ok", "RTC: AIO clock overlay is in config.txt."))
    if overlay and not any("pcf85063" in n for n in rtc_names):
        out.append(("warn", "RTC: the overlay is set but no pcf85063 clock registered. Check the board is seated."))
    if dmesg_text and "POR issue detected" in dmesg_text:
        out.append(("info", "RTC: the clock reported a power on reset at boot. If the time is wrong after power off, "
                            "check the CR1220 battery is fitted, tight and not flat, then set it once with: "
                            "sudo hwclock --systohc"))
    if dmesg_text and "hctosys: unable to read" in dmesg_text:
        out.append(("info", "RTC: the system could not read the clock at boot. It is harmless once the clock is set."))
    return out


def check_kernel(installed: Collection[str], sim_upgrade_text: str | None) -> list[DoctorFinding]:
    from .install import parse_sim_upgrade
    out: list[DoctorFinding] = []
    if any(p in installed for p in KERNEL_PACKAGES):
        out.append(("ok", "Kernel: uConsole kernel package is installed (" +
                    ", ".join(p for p in KERNEL_PACKAGES if p in installed) + ")."))
    else:
        out.append(("warn", "Kernel: no clockworkpi-kernel or akrex-kernel package found. If you upgraded recently, "
                            "try: sudo apt install clockworkpi-cm-firmware akrex-kernel"))
    removing = [name for name in parse_sim_upgrade(sim_upgrade_text)["remove"]
                if re.search(r"kernel|linux-image|clockworkpi|firmware", name)]
    if removing:
        out.append(("warn", "Upgrade: a full-upgrade would REMOVE " + ", ".join(removing) +
                            ". Do not upgrade until you know why."))
    elif sim_upgrade_text is not None:
        out.append(("ok", "Upgrade: a full-upgrade would not remove any kernel or firmware package."))
    return out


def check_eeprom(version_text: str | None) -> list[DoctorFinding]:
    from .install import rpi_eeprom_hint
    m = re.search(r"(\d{4})/(\d{2})/(\d{2})|(\d{4}-\d{2}-\d{2})", version_text or "")
    if not m:
        return [("info", "EEPROM: could not read the bootloader version.")]
    date = m.group(4) or f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    if date <= EEPROM_MIN_DATE:
        return [("warn", f"EEPROM: bootloader is dated {date}. A CM5 Lite should be newer than {EEPROM_MIN_DATE}. "
                         + rpi_eeprom_hint("Check with: sudo rpi-eeprom-update"))]
    return [("ok", f"EEPROM: bootloader is dated {date}.")]


def check_config(config_text: str | None) -> list[DoctorFinding]:
    lines = _config_lines(config_text)
    out: list[DoctorFinding] = []
    if "dtparam=spi=on" in lines:
        out.append(("warn", "config.txt: dtparam=spi=on disables the backlight on the CM5. Use dtoverlay=spi1-1cs instead."))
    if any(l.startswith("disable_audio_dither") for l in lines):
        out.append(("info", "config.txt: disable_audio_dither is not recommended on the uConsole."))
    if any(l.startswith("gpio=11=op") for l in lines):
        out.append(("info", "config.txt: gpio=11=op,dh is for the CM3 only."))
    if not out:
        out.append(("ok", "config.txt: no known problem settings."))
    return out


def check_alsa(version: str | None) -> list[DoctorFinding]:
    if version and version.startswith("1.2.14-1") and not version.startswith("1.2.14-2"):
        return [("info", f"Audio: alsa-utils {version} has a known udev rule typo (Debian bug 1093057). "
                         "It only prints a warning at boot.")]
    return []


def check_battery(summary: Mapping[str, object] | None, throttled: int | None) -> list[DoctorFinding]:
    out: list[DoctorFinding] = []
    if summary:
        if summary.get("capacity_source") == "voltage":
            out.append(("warn", f"Battery: the gauge says {summary.get('capacity_gauge')}% but the cell voltage "
                                f"({summary['voltage']} V at {summary.get('current')} A) rules that out, so the gauge "
                                f"is being overridden: the level shown everywhere is the voltage estimate, "
                                f"~{summary['capacity']}%. Plug in if that is low."))
        elif gauge_disagrees(summary):
            out.append(("warn", f"Battery: gauge says {summary['capacity']}% but the cell is at {summary['voltage']} V. "
                                "One cell may be flat or not making contact."))
        else:
            out.append(("ok", f"Battery: {summary['capacity']}% at {summary['voltage']} V."))
    else:
        out.append(("warn", "Battery: the gauge gave no believable reading. Check the battery contacts."))
    if throttled is not None and throttled != 0:
        out.append(("warn", f"Power: the Pi reports under voltage or throttling (0x{throttled:x}). "
                            "Check the charger, cable and battery."))
    elif throttled == 0:
        out.append(("ok", "Power: no undervoltage or throttling since boot."))
    return out


def check_boot_rails(system_cfg: object, user_cfg: object) -> list[DoctorFinding]:
    """
    The boot service only reads the system config. A rails_on_boot entry in the
    user config (left by a --boot-rail run without sudo) is ignored at boot, so
    say when the two disagree. Reports only, never edits either file.
    """
    if not isinstance(user_cfg, dict) or "rails_on_boot" not in user_cfg:
        return [("ok", "Boot rails: no stray boot settings in your user config.")]
    system = _rails_on_boot_from_config(system_cfg if isinstance(system_cfg, dict) else {})
    user = _rails_on_boot_from_config(user_cfg)
    differ = [f for f in GPIO_MAP if system.get(f) != user.get(f)]
    if not differ:
        return [("ok", "Boot rails: user and system boot settings agree.")]
    wants = ", ".join(f"{f} {'on' if user[f] else 'off'}" for f in differ)
    has = ", ".join(f"{f} {'on' if system[f] else 'off'}" for f in differ)
    return [("info", f"Boot rails: your user config ({USER_CONFIG_PATH}) says {wants}, but the system config "
                     f"({CONFIG_PATH}) says {has}. The boot service only reads the system config, so the user "
                     "entry is ignored. Boot states are set with: sudo aiov2_ctl --boot-rail <RAIL> on|off")]


def check_usb_radio_errors(dmesg_text: str | None) -> list[DoctorFinding]:
    """Surface the revised board's reported probe/reset errors without touching either radio."""
    if not (dmesg_text or "").strip():
        return [("info", "USB radios: kernel log unavailable; probe and reset errors could not be checked.")]
    results: list[DoctorFinding] = []
    for pattern, description in (
        (r"^(?=.*\bmt7921u\b).*\bprobe\b.*\bfailed\b", "MediaTek Wi-Fi probe failure"),
        (r"\bBluetooth:\s+hci\d+:\s+Opcode\s+0x0c03\s+failed:", "Bluetooth controller reset failure"),
    ):
        matcher = re.compile(pattern, re.I)
        matches = [line.strip() for line in dmesg_text.splitlines() if matcher.search(line)]
        if matches:
            results.append(("warn", f"USB radios: {description} ({len(matches)} log entries). "
                            f"Latest: {matches[-1]}. Check the current adapter state and boot rail journal; "
                            "a logged failure alone does not establish whether the adapter recovered."))
    return results


def check_storage(root_options: str | None, dmesg_text: str | None) -> list[DoctorFinding]:
    out: list[DoctorFinding] = []
    if root_options and "ro" in root_options.split(","):
        out.append(("warn", "Storage: the root filesystem is read only. The system may have found errors."))
    errors = [l for l in (dmesg_text or "").splitlines()
              if re.search(r"EXT4-fs.*(error|warning)|mmc\d.*(error|timeout)|I/O error", l, re.I)]
    if errors:
        out.append(("warn", f"Storage: {len(errors)} filesystem or card error line(s) in this boot's kernel log. "
                            "Back up, then run fsck from another machine. Latest: " + errors[-1].strip()))
    if not out:
        out.append(("ok", "Storage: root is read write with no filesystem errors this boot."))
    return out


def check_mesh(known: bool | None, active: bool | None, rail: Literal["on", "off"] | None,
               spi_node: bool, owner: str = "meshtastic") -> list[DoctorFinding]:
    """
    The LoRa radio needs two things: the LORA rail on and meshtasticd running.
    known: meshtasticd has a unit file (None or False means it is not set up,
    so say nothing). active: the service is running. rail: 'on', 'off' or None.
    """
    if not known or rail is None:
        return []
    if owner != "meshtastic":
        # The radio belongs to another mesh program; lora_owner_findings says whether meshtasticd is in its way.
        return []
    if rail == "on" and active:
        if not spi_node:
            return [("warn", "Mesh: LORA rail is on and meshtasticd is running, but /dev/spidev1.0 "
                             f"is missing. Check 'dtoverlay=spi1-1cs' in {DOCTOR_CONFIG_PATH}.")]
        return [("ok", "Mesh: LORA rail on and meshtasticd running.")]
    if rail == "on":
        return [("warn", "Mesh: LORA rail is on but meshtasticd is not running. "
                         "Start it with: sudo systemctl start meshtasticd")]
    if active:
        return [("warn", "Mesh: meshtasticd is running but the LORA rail is off, so the radio has no power. "
                         "Turn it on with: aiov2_ctl LORA on")]
    return [("info", "Mesh: idle (LORA rail off, meshtasticd stopped). Turn the rail on, then "
                     "start meshtasticd, to use it.")]


def parse_iw_modes(text: str | None) -> list[str] | None:
    """The interface modes listed under 'Supported interface modes:' in 'iw phy' output, as a list of lower case
    names (for example ['managed', 'monitor']), or None when the output has no such list."""
    modes, inside = None, False
    for line in (text or "").splitlines():
        if re.match(r"^\s*Supported interface modes:", line):
            modes, inside = [], True
            continue
        if inside:
            m = re.match(r"^\s*\*\s*(.+?)\s*$", line)
            if not m:
                inside = False
                continue
            modes.append(m.group(1).lower())
    return modes


def parse_iw_link_freq(text: str | None) -> int | None:
    """The frequency in MHz from 'iw dev <iface> link' when connected, or None when not connected."""
    if not text or "Connected to" not in text:
        return None
    m = re.search(r"^\s*freq:\s*(\d+)", text, re.M)
    return int(float(m.group(1))) if m else 0


def check_wifi_monitor(iface: str | None, driver: str | None, kernel: str | None, iw_found: bool,
                       phy_text: str | None, link_text: str | None) -> list[DoctorFinding]:
    """
    What can be told about listening (monitor mode) on the internal card without changing anything.
    iface: its interface name, or None when the card is not present (it is on a switchable power rail and is
    often off). phy_text: 'iw phy <phy> info' output, link_text: 'iw dev <iface> link' output. Advertising
    monitor mode does not prove it works on this kernel; only a real listen shows that.
    """
    if not iface:
        return [("info", "Wi-Fi listening: the internal card (USB 0e8d:7961) is not present, so there is nothing "
                         "to check. It is on a switchable power rail and is often off.")]
    about = f"{iface}, driver {driver or 'unknown'}, kernel {kernel or 'unknown'}"
    if not iw_found:
        return [("info", f"Wi-Fi listening: {about}. 'iw' is not installed, so monitor mode support cannot be read. "
                         "Install it with: sudo apt install iw")]
    modes = parse_iw_modes(phy_text)
    out = []
    if modes is None:
        out.append(("info", f"Wi-Fi listening: {about}. Could not read the card's supported modes from 'iw phy'."))
    elif "monitor" in modes:
        out.append(("ok", f"Wi-Fi listening: {about}. The card advertises monitor mode. That it works on this "
                          "kernel is only shown by a real listen (Survey or Sense)."))
    else:
        out.append(("warn", f"Wi-Fi listening: {about}. The card does not advertise monitor mode, so Survey and "
                            "Sense cannot listen with it."))
    freq = parse_iw_link_freq(link_text)
    if freq is not None:
        where = f" on channel {freq_to_channel(freq)} ({freq} MHz)" if freq and freq_to_channel(freq) else ""
        out.append(("info", f"Wi-Fi listening: {iface} is connected to a network{where}. While it is connected the "
                            "card stays on that network's channel, so listening follows that channel; Survey and "
                            "Sense ask for it to be disconnected first."))
    return out


def _doctor_wifi_monitor() -> list[DoctorFinding]:
    """Gather check_wifi_monitor's inputs. Reads only: sysfs, 'iw dev', 'iw phy ... info' and 'iw dev ... link'."""
    from .install import read_sysfs
    iface, driver = None, ""
    for radio in detect_wifi_radios():
        if radio["kind"] == "internal-usb":
            iface, driver = radio["name"], radio["driver"]
            break
    if not iface:
        return check_wifi_monitor(None, "", "", False, None, None)
    iw = _tool("iw")
    phy_text = link_text = None
    if iw:
        phy = (read_sysfs(os.path.join(SYS_NET, iface, "phy80211", "name")) or "").strip()
        if re.match(r"^[A-Za-z0-9_.-]{1,32}$", phy):
            phy_text = _doctor_cmd([iw, "phy", phy, "info"])
        link_text = _doctor_cmd([iw, "dev", iface, "link"])
    return check_wifi_monitor(iface, driver, os.uname().release, bool(iw), phy_text, link_text)


def boot_rail_journal_check() -> DoctorFinding:
    """Report the current boot's latest rail application from the service journal."""
    entries = _doctor_cmd([
        "journalctl", "--boot", "--unit", RAILS_BOOT_SERVICE, "--no-pager",
        "--output=cat", "--grep=^AIO boot rails: ", "--lines=1",
    ])
    latest = (entries or "").strip()
    if latest.startswith("AIO boot rails: succeeded: "):
        return ("ok", latest)
    if latest.startswith("AIO boot rails: failed: "):
        return ("warn", latest)
    if latest == "AIO boot rails: started":
        return ("warn", "Boot rails: application started but no result was recorded.")
    return ("info", "Boot rails: no result visible in the service journal for this boot.")


# Radio silence (#470): one switch that stops everything that can transmit, and puts it back afterwards.
RADIO_SILENCE_PATH = "/usr/local/share/aiov2_ctl/radio-silence.json"
RADIO_SILENCE_RFKILL = {"wifi": "wlan", "bluetooth": "bluetooth"}


def parse_rfkill_soft(text: str | None) -> dict[str, bool]:
    """Map 'rfkill -n -o TYPE,SOFT' output to {"wifi": on, "bluetooth": on}. A radio counts as on if any
    device of that type is soft unblocked; a type with no devices is left out."""
    seen = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        for name, kind in RADIO_SILENCE_RFKILL.items():
            if parts[0] == kind:
                seen[name] = seen.get(name, False) or parts[1] == "unblocked"
    return seen


def _silence_probe(cmd: Sequence[str], codes: Collection[int] = (0,)) -> str | None:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=5,
                                env=dict(os.environ, LC_ALL="C"))
        if result.returncode in codes:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _silence_lora() -> bool | None:
    try:
        state, source = GpioController.get_pin_state(GPIO_MAP["LORA"])
        if source in ("pinctrl", "gpiod"):
            return state
    except Exception:
        pass
    return None


def radio_silence_snapshot() -> dict[str, Any]:
    """Unknown readings must never be recorded as a powered-down radio."""
    raw = _silence_probe(["rfkill", "-n", "-r", "-o", "ID,TYPE,SOFT,DEVICE"])
    service = _silence_probe(["systemctl", "is-active", "meshtasticd"], (0, 3, 4))
    snap = {"lora": _silence_lora(), "mesh": {"active": True, "inactive": False,
            "failed": False, "unknown": False}.get(service), "devices": {}}
    if raw is None:
        snap["rfkill"] = None
    for row in (raw or "").splitlines():
        fields = row.split(None, 3)
        if len(fields) != 4 or not fields[0].isdecimal() or fields[2] not in ("blocked", "unblocked"):
            snap["rfkill"] = None
            break
        ident, kind, soft, device = fields
        for name, target in RADIO_SILENCE_RFKILL.items():
            if kind == target:
                enabled = soft == "unblocked"
                snap["devices"][ident] = [name, device, enabled]
                snap[name] = snap.get(name, False) or enabled
    return snap


def load_radio_silence() -> dict[str, Any] | None:
    """Only a missing file means off. Preserve unreadable or damaged restore data."""
    import stat
    limit = 1024 * 1024
    try:
        fd = os.open(RADIO_SILENCE_PATH, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular radio silence file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
    finally:
        os.close(fd)
    if len(data) > limit:
        raise ValueError("Radio silence state exceeds 1 MiB")
    try:
        saved = json.loads(data.decode("utf-8"))
    except RecursionError as exc:
        raise ValueError("Radio silence state is too deeply nested") from exc
    before = saved.get("before") if isinstance(saved, dict) else None
    if (not isinstance(before, dict) or not {"mesh", "lora"} <= before.keys()
            or any(type(value) is not bool for key, value in before.items() if key != "devices")
            or not isinstance(before.get("devices", {}), dict)):
        raise ValueError("Damaged radio silence state")
    for ident, item in before.get("devices", {}).items():
        if (not ident.isdecimal() or not isinstance(item, list) or len(item) != 3
                or item[0] not in ("wifi", "bluetooth") or not isinstance(item[1], str)
                or type(item[2]) is not bool):
            raise ValueError("Damaged radio device state")
    if "devices" in before:
        for name in RADIO_SILENCE_RFKILL:
            if bool(before.get(name)) != any(item[0] == name and item[2] for item in before["devices"].values()):
                raise ValueError("Incomplete radio device state")
    return saved


def _radio_silence_run(cmd: Sequence[str]) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _silence_set_rail(on: bool) -> bool:
    try:
        if GpioController.set_gpio(GPIO_MAP["LORA"], on) != 0:
            return False
        if on:
            time.sleep(0.5)
        return _silence_lora() is on
    except Exception:
        return False


def radio_silence_apply(snap: Mapping[str, Any]) -> list[str]:
    failed = set()
    for ident, (name, device, enabled) in snap["devices"].items():
        if enabled and not _radio_silence_run(["rfkill", "block", ident]):
            failed.add(name)
    if snap["mesh"] and not _radio_silence_run(["systemctl", "stop", "meshtasticd"]):
        failed.add("mesh")
    if snap["lora"] and not _silence_set_rail(False):
        failed.add("lora")
    live = radio_silence_snapshot()
    failed.update(k for k, v in live.items() if k != "devices" and v is not False)
    return sorted(failed)


def radio_silence_restore(before: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    """Only unblock an adapter that was enabled and still has the saved identity."""
    failed = set()
    devices = before.get("devices")
    if devices is None:
        # Older saves only knew the type. Do not guess between multiple adapters.
        devices = {}
        for name in RADIO_SILENCE_RFKILL:
            if before.get(name):
                matches = [(i, d) for i, (n, d, _) in live["devices"].items() if n == name]
                if len(matches) != 1:
                    failed.add(name)
                else:
                    ident, device = matches[0]
                    devices[ident] = [name, device, True]
    for ident, (name, device, enabled) in devices.items():
        current = live["devices"].get(ident)
        if not enabled:
            continue
        if not current or current[:2] != [name, device]:
            failed.add(name)
        elif not current[2] and not _radio_silence_run(["rfkill", "unblock", ident]):
            failed.add(name)
    if before["lora"] and not live["lora"] and not _silence_set_rail(True):
        failed.add("lora")
    if before["mesh"] and not live["mesh"]:
        if "lora" in failed or not _radio_silence_run(["systemctl", "start", "meshtasticd"]):
            failed.add("mesh")
    check = radio_silence_snapshot()
    for ident, item in devices.items():
        if item[2] and check["devices"].get(ident) != item:
            failed.add(item[0])
    for name in ("mesh", "lora"):
        if before[name] and not check[name]:
            failed.add(name)
    return sorted(failed)


def radio_silence_status() -> dict[str, Any]:
    engaged = True
    damaged = False
    try:
        saved = load_radio_silence()
        engaged = saved is not None
    except PermissionError:
        saved = None  # A desktop reader can see the marker but not root's private restore data.
    except (OSError, ValueError):
        saved, damaged = None, True
    live = radio_silence_snapshot()
    transmitting = sorted(k for k, v in live.items() if v is True)
    unknown = sorted(k for k, v in live.items() if v is None)
    if damaged:
        unknown.append("restore data")
    return {"silent": engaged and not transmitting and not unknown, "engaged": engaged,
            "saved": saved["before"] if saved else None, "since": saved.get("since") if saved else None,
            "transmitting": transmitting, "live": live, "unknown": unknown}


def tray_radio_silence(on: bool) -> tuple[bool, str]:
    """Use the same restricted controller command as the Power switch."""
    cmd = ["sudo", "-n", INSTALLED_PATH, "--radio-silence", "on" if on else "off", "--json"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
        data = json.loads(result.stdout)
        if isinstance(data, dict):
            if result.returncode == 0 and data.get("ok") is True:
                return True, "Wi-Fi, Bluetooth and LoRa off." if on else "Previous radio settings restored."
            if data.get("error"):
                return False, str(data["error"])
            if data.get("failed"):
                return False, "Incomplete. Check: " + ", ".join(data["failed"])
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        pass
    return False, "Could not confirm the switch. Check radio silence status and the sudoers setup."


def radio_silence_command(args: Sequence[str]) -> int:
    """--radio-silence on|off|status [--json]. The saved state is written before anything is switched off,
    and only removed once everything that was on is back, so an interrupted run can always be undone."""
    from .install import AlreadyRunning, _take_flock
    state = (args[0].lower() if args else "status")
    as_json = "--json" in args
    if state not in ("on", "off", "status"):
        print("Usage: aiov2_ctl --radio-silence on|off|status [--json]")
        return 1

    def report(result: Mapping[str, object], lines: Iterable[str]) -> None:
        print(json.dumps(result, indent=2) if as_json else "\n".join(lines))

    if state == "status":
        st = radio_silence_status()
        if st["unknown"]:
            lines = ["Radio silence unverified. Cannot read: " + ", ".join(st["unknown"])]
        elif st["silent"]:
            lines = ["Radio silence: ON. Wi-Fi, Bluetooth and LoRa checked."]
        elif st["engaged"]:
            lines = ["Radio silence: ON, but these are live again: " + ", ".join(st["transmitting"]),
                     "Run: sudo aiov2_ctl --radio-silence on"]
        else:
            lines = ["Radio silence: OFF. Live: " + (", ".join(st["transmitting"]) or "nothing")]
        report(st, lines)
        return 0

    if os.geteuid() != 0:
        rerun_with_sudo(["--radio-silence", *args])

    def error(message: str) -> int:
        report({"ok": False, "error": message}, ["Radio silence: " + message])
        return 1

    try:
        fd = _take_flock(RADIO_SILENCE_PATH + ".lock", 0, "Another radio switch is in progress")
    except (OSError, AlreadyRunning) as exc:
        return error(str(exc))
    directory = None
    try:
        # A desktop kit mode cannot create root's marker lock on first use.
        # Serialise both operations on the existing directory as well.
        import fcntl
        directory = os.open(Path(RADIO_SILENCE_PATH).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return error("Kit setup in progress. Check radio silence and retry.")
        saved = load_radio_silence()
        if state == "off" and saved is None:
            report({"ok": True, "restored": [], "failed": []}, ["Radio silence is not on. Nothing to put back."])
            return 0
        live = radio_silence_snapshot()
        unknown = sorted(k for k, v in live.items() if v is None)
        if unknown:
            return error("Cannot read " + ", ".join(unknown) + ". Nothing changed.")
        if state == "on":
            if saved is None:
                saved = {"before": live, "since": int(time.time())}
                _atomic_write_json(RADIO_SILENCE_PATH, saved)
            elif "devices" in saved["before"]:
                before = saved["before"]
                added = False
                for ident, item in live["devices"].items():
                    previous = before["devices"].get(ident)
                    if previous and previous[:2] != item[:2]:
                        return error("Radio identity changed. Restore the original adapter first.")
                    if previous is None:
                        before["devices"][ident] = item
                        before[item[0]] = before.get(item[0], False) or item[2]
                        added = True
                if added:
                    _atomic_write_json(RADIO_SILENCE_PATH, saved)
            failed = radio_silence_apply(live)
            mark_rails_changed()
            report({"ok": not failed, "failed": failed, "saved": saved["before"]},
                   ["Radio silence: ON." if not failed else
                    "Radio silence incomplete. Check: " + ", ".join(failed)])
        else:
            before = saved["before"]
            failed = radio_silence_restore(before, live)
            restored = sorted(k for k, v in before.items() if v is True and k not in failed)
            mark_rails_changed()
            if not failed:
                os.remove(RADIO_SILENCE_PATH)
            report({"ok": not failed, "restored": restored, "failed": failed},
                   ["Radio silence: OFF. Put back: " + (", ".join(restored) or "nothing was on before")]
                   if not failed else ["Could not put back: " + ", ".join(failed) + ". Saved state kept."])
        return int(bool(failed))
    except (OSError, ValueError) as exc:
        return error(str(exc))
    finally:
        if directory is not None:
            os.close(directory)
        os.close(fd)


# Group membership in doctor (#486): the radios need these groups to work without sudo.
# Linking each group to the hardware that needs it is an idea from Spectral by Stephen Paul.
RADIO_GROUPS = ("plugdev", "dialout", "gpio", "netdev")
GROUP_REASONS = {
    "plugdev": "RTL-SDR and HackRF over USB",
    "dialout": "GPS and serial radios",
    "gpio": "the board power switches",
    "netdev": "Wi-Fi control",
}


def _group_list(groups: Iterable[str]) -> str:
    return ", ".join(f"{g} ({GROUP_REASONS[g]})" if g in GROUP_REASONS else g for g in groups)


def check_groups(user: str | None, member_of: Collection[str], existing: Collection[str],
                 session: Collection[str] | None = None) -> list[DoctorFinding]:
    """Warn for each radio group that exists on this system and user is not in, with the exact usermod fix.

    session, when given, is the set of groups the running process actually has. A group the user is in
    per the group database but missing from session was added since login, so the fix is to log out and
    back in, not to run usermod again."""
    if not user or user == "root":
        return [("info", "Groups: running as root, so group membership was not checked.")]
    missing = [g for g in RADIO_GROUPS if g in existing and g not in member_of]
    stale = [] if session is None else [g for g in RADIO_GROUPS
                                        if g in existing and g in member_of and g not in session]
    results: list[DoctorFinding] = []
    if missing:
        results.append(("warn", f"Groups: {user} is not in {_group_list(missing)}, so those need sudo. "
                                f"Fix: sudo usermod -aG {','.join(missing)} {user} (then log out and back in)."))
    if stale:
        results.append(("warn", f"Groups: {user} was added to {_group_list(stale)} since logging in, so this "
                                f"session does not have them yet. Fix: log out and back in (or reboot)."))
    if not results:
        present = [g for g in RADIO_GROUPS if g in existing]
        results.append(("ok", f"Groups: {user} is in " + (", ".join(present) or "no radio groups (none exist here)") + "."))
    return results


def _doctor_groups() -> list[DoctorFinding]:
    from .install import target_user
    import grp
    import pwd
    try:
        user = target_user() or pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, OSError):
        return [("warn", f"Groups: cannot identify the account for UID {os.getuid()}. Group checks skipped.")]
    existing = {g.gr_name for g in grp.getgrall()}
    try:
        entry = pwd.getpwnam(user)
        primary = grp.getgrgid(entry.pw_gid).gr_name
    except (KeyError, TypeError):
        entry, primary = None, None
    member_of = {g.gr_name for g in grp.getgrall() if user in g.gr_mem}
    if primary:
        member_of.add(primary)
    session = None
    # Only compare live groups when this process is that user; under sudo they are root's.
    if entry is not None and os.getuid() == entry.pw_uid:
        session = set()
        for gid in os.getgroups() + [os.getgid()]:
            try:
                session.add(grp.getgrgid(gid).gr_name)
            except KeyError:
                pass
    return check_groups(user, member_of, existing, session)


def _doctor_keyboard() -> list[DoctorFinding]:
    """Which firmware the built-in keyboard has, or how to recover one stuck in update mode (#550)."""
    mod = _ops_gui_module("keyboard_fw")
    return mod.doctor(mod.detect_settled()) if mod else []


def check_makers(mk: ModuleType | None, path: str | Path | None = None) -> list[DoctorFinding]:
    """Doctor line for the network-card maker list: its date and block counts, or that it is missing."""
    if mk is None:
        return [("info", "IEEE maker list: ops_agent not found, using the system 24-bit list")]
    try:
        return [("info", mk.summary(path or MAKERS_PATH or mk.MAKERS))]
    except Exception as e:
        return [("info", f"IEEE maker list could not be read ({e})")]


# ==============================
# Hardware clock (RTC) and GPS time
# ==============================
RTC_SYSFS = "/sys/class/rtc"
# A clock holding a time before this has lost power and started again from its reset date (the PCF85063 comes
# back at the year 2000). It is also the earliest GPS time believed, which keeps out a receiver that has not
# worked out the date yet.
RTC_RESET_BEFORE = 1704067200           # 2024-01-01 00:00:00 UTC
RTC_AGREES_S = 2
RTC_NEAR_S = 60


def read_rtcs(base: str = RTC_SYSFS) -> list[dict[str, Any]]:
    """[{'dev', 'name', 'epoch'}] for each hardware clock, from sysfs. Read only; needs no root."""
    def read(path: str) -> str | None:
        try:
            with open(path) as f:
                return f.read().strip()
        except OSError:
            return None
    try:
        devs = sorted(d for d in os.listdir(base) if re.fullmatch(r"rtc\d+", d))
    except OSError:
        return []
    out = []
    for dev in devs:
        raw = read(f"{base}/{dev}/since_epoch")
        out.append({"dev": dev, "name": read(f"{base}/{dev}/name") or "",
                    "epoch": int(raw) if raw and raw.isdigit() else None})
    return out


def span_text(seconds: float) -> str:
    """A length of time in the largest sensible unit: '3 s', '4 min', '2 h', '5 days'."""
    s = abs(seconds)
    if s < 120:
        return f"{round(s)} s"
    if s < 2 * 3600:
        return f"{round(s / 60)} min"
    if s < 2 * 86400:
        return f"{round(s / 3600)} h"
    return f"{round(s / 86400)} days"


def utc_text(epoch: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(epoch))


def rtc_findings(rtcs: Sequence[Mapping[str, Any]], now: float, synced: bool | None) -> list[DoctorFinding]:
    """What the hardware clock holds against system time, in words. Pure."""
    if not rtcs:
        return [("warn", "RTC: no hardware clock was found. See the RTC lines in: aiov2_ctl --doctor")]
    out: list[DoctorFinding] = []
    for rtc in rtcs:
        label = f"RTC {rtc['dev']}" + (f" ({rtc['name']})" if rtc.get("name") else "")
        epoch = rtc.get("epoch")
        if epoch is None:
            out.append(("info", f"{label}: found, but its time could not be read."))
            continue
        if epoch < RTC_RESET_BEFORE:
            out.append(("warn", f"{label}: holds {utc_text(epoch)}, so it lost power and started again. Check "
                                "the CR1220 backup battery is fitted, the right way up and not flat, then set the "
                                "clock once: sudo aiov2_ctl --sync-rtc (or --rtc-from-gps with a GPS fix)."))
            continue
        drift = epoch - now
        if abs(drift) <= RTC_AGREES_S:
            out.append(("ok", f"{label}: holds {utc_text(epoch)} and agrees with system time."))
            continue
        words = f"{label}: holds {utc_text(epoch)}, {span_text(drift)} {'ahead of' if drift > 0 else 'behind'} system time."
        if abs(drift) <= RTC_NEAR_S:
            out.append(("info", words))
        elif synced:
            out.append(("warn", words + " System time is synchronised, so it is the clock that is wrong. Set it: "
                                        "sudo aiov2_ctl --sync-rtc"))
        else:
            out.append(("warn", words + " System time is not synchronised either, so it is not known which is "
                                        "right. With a GPS fix, set the clock from GPS: sudo aiov2_ctl --rtc-from-gps"))
    return out


def system_time_synced() -> bool | None:
    out = _doctor_cmd(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    return None if out is None else out.strip() == "yes"


def parse_gpsd_time(line: str) -> float | None:
    """UTC seconds from one gpsd report, only when it is a position report with a real fix (2D or 3D) and a date
    the receiver has worked out. None for anything else."""
    import calendar
    try:
        report = json.loads(line)
    except ValueError:
        return None
    if not isinstance(report, dict) or report.get("class") != "TPV":
        return None
    mode = report.get("mode")
    if isinstance(mode, bool) or not isinstance(mode, int) or mode < 2:
        return None
    m = re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)(\.\d+)?Z", str(report.get("time") or ""))
    if not m:
        return None
    try:
        epoch = calendar.timegm(tuple(int(m.group(i)) for i in range(1, 7)) + (0, 0, 0)) + float(m.group(7) or 0)
    except (ValueError, OverflowError):
        return None
    return epoch if RTC_RESET_BEFORE <= epoch < 4102444800 else None        # 2100-01-01


def gps_fix_time(seconds: float = 6.0, host: str = "127.0.0.1", port: int = 2947) -> tuple[float | None, str]:
    """(UTC seconds, '') from gpsd once it reports a fix, else (None, why). Read only."""
    import socket
    try:
        conn = socket.create_connection((host, port), timeout=2)
    except OSError:
        return None, "gpsd is not answering. Switch the GPS rail on and check gpsd is running."
    try:
        with conn:
            conn.settimeout(0.5)
            conn.sendall(b'?WATCH={"enable":true,"json":true};\n')
            deadline, pending = time.monotonic() + seconds, b""
            while time.monotonic() < deadline:
                try:
                    chunk = conn.recv(4096)
                except TimeoutError:
                    continue
                if not chunk:
                    break
                pending += chunk
                *lines, pending = pending.split(b"\n")
                for raw in lines:
                    epoch = parse_gpsd_time(raw.decode("utf-8", "replace"))
                    if epoch is not None:
                        return epoch, ""
    except OSError:
        return None, "gpsd stopped answering."
    return None, "The GPS has no fix yet. It needs a view of the sky; try again once it has a position."


def rtc_status_command() -> int:
    """--rtc: what the hardware clock holds against system time. Read only; 1 when something is wrong."""
    now = time.time()
    synced = system_time_synced()
    print("aiov2_ctl hardware clock (read only)")
    print("------------------------------------")
    print(f"System time: {utc_text(now)} "
          f"({'synchronised' if synced else 'not synchronised' if synced is False else 'sync state unknown'})")
    results = rtc_findings(read_rtcs(), now, synced)
    tags = {"ok": "OK  ", "info": "INFO", "warn": "WARN"}
    for level, msg in results:
        print(f"{tags[level]}  {msg}")
    print("------------------------------------")
    print("Set it from system time: sudo aiov2_ctl --sync-rtc    From GPS: sudo aiov2_ctl --rtc-from-gps")
    return 1 if any(level == "warn" for level, _ in results) else 0


def rtc_from_gps_command(yes: bool = False, ask: Callable[[str], str] = input) -> int:
    """--rtc-from-gps: write GPS time to the hardware clock, once, after asking. Only with a real GPS fix.
    The system clock is not touched."""
    import shutil
    if os.geteuid() != 0:
        print("Setting the hardware clock needs sudo.")
        print("Run: sudo aiov2_ctl --rtc-from-gps")
        return 1
    if not shutil.which("hwclock"):
        print("hwclock was not found, so the hardware clock cannot be set. Nothing was changed.")
        return 1
    rtcs = read_rtcs()
    if not rtcs:
        print("No hardware clock was found. Nothing was changed. See: aiov2_ctl --doctor")
        return 1
    gps, why = gps_fix_time()
    if gps is None:
        print(f"{why} Nothing was changed.")
        return 1
    now = time.time()
    print(f"GPS time:    {utc_text(gps)}")
    print(f"System time: {utc_text(now)} ({span_text(now - gps)} {'ahead of' if now > gps else 'behind'} GPS)")
    for rtc in rtcs:
        held = "could not be read" if rtc["epoch"] is None else utc_text(rtc["epoch"])
        print(f"RTC {rtc['dev']}:    {held}")
    print("GPS time read this way is good to about a second, which is all a hardware clock keeps.")
    if not yes:
        if not sys.stdin.isatty():
            print("Not asked, so nothing was changed. Run it in a terminal, or add --yes.")
            return 1
        if ask("Write GPS time to the hardware clock? The system clock is left alone. [y/N] ").strip().lower() \
                not in ("y", "yes"):
            print("Nothing was changed.")
            return 1
        gps, why = gps_fix_time()                # the question took time: read the time again, not add it up
        if gps is None:
            print(f"{why} Nothing was changed.")
            return 1
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(round(gps)))
    try:
        # TZ=UTC so the plain date is read as UTC whatever the system's zone is.
        rc = subprocess.run(["hwclock", "--set", "--utc", "--date", stamp], env=dict(os.environ, TZ="UTC"),
                            check=False, timeout=20).returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"hwclock could not be run ({exc}). The hardware clock was not set.")
        return 1
    if rc != 0:
        print(f"hwclock failed (exit code {rc}). The hardware clock was not set.")
        return 1
    after = read_rtcs()
    held = next((r["epoch"] for r in after if r["epoch"] is not None), None)
    if held is None or abs(held - gps) > 5:
        print("hwclock reported success, but the clock does not read back as GPS time. Check it: aiov2_ctl --rtc")
        return 1
    print(f"The hardware clock now holds {utc_text(held)}. The system clock was not changed.")
    return 0


INTERNAL_CARD_USB_ID = ("0e8d", "7961")


def gps_data_seen(device: str, seconds: float = 3.0, host: str = "127.0.0.1", port: int = 2947) -> bool | None:
    """True when the GPS is sending, False when it stays silent, None when that could not be told. Read only.

    gpsd is asked first when it is listening, so no bytes are taken from under it. Without gpsd the serial port
    is opened read only, with its settings left alone, and any byte at all counts as the receiver talking."""
    import select
    import socket
    try:
        conn = socket.create_connection((host, port), timeout=1)
    except OSError:
        conn = None
    if conn is not None:
        try:
            with conn:
                conn.settimeout(0.5)
                conn.sendall(b'?WATCH={"enable":true,"json":true};\n')
                deadline, seen = time.monotonic() + seconds, b""
                while time.monotonic() < deadline:
                    try:
                        chunk = conn.recv(4096)
                    except TimeoutError:
                        continue
                    if not chunk:
                        break
                    seen += chunk
                    if b'"class":"TPV"' in seen or b'"class":"SKY"' in seen:
                        return True
                return False
        except OSError:
            return None
    try:
        fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY)
    except OSError:
        return None
    try:
        ready, _, _ = select.select([fd], [], [], seconds)
        return bool(ready and os.read(fd, 64))
    except OSError:
        return None
    finally:
        os.close(fd)


def check_rail_devices(rails: Mapping[str, str | None], usb_ids: Collection[tuple[str, str]], spi_node: bool,
                       mesh_active: bool | None, gps_alive: bool | None,
                       gps_device: str = "/dev/ttyAMA0") -> list[DoctorFinding]:
    """Whether the thing behind each rail that is on has actually turned up. Pure: takes what was read.

    A rail's pin reading 'on' only says the pin is driven. A faulty or badly seated board can show the pin on
    while the device it feeds never appears, so each rail that is on is checked by the device, not the pin."""
    from .install import RTLSDR_USB_IDS
    ids = {(v.lower(), p.lower()) for v, p in usb_ids}
    out: list[DoctorFinding] = []
    if rails.get("SDR") == "on":
        if any(i in ids for i in RTLSDR_USB_IDS):
            out.append(("ok", "SDR: rail on and the receiver is on USB."))
        else:
            out.append(("warn", "SDR: the rail is on but no RTL-SDR has appeared on USB. The pin being on does "
                                "not prove the receiver has power. Check the board is seated on its header, then "
                                "try: aiov2_ctl --fix-sdr. If it never appears the board may be faulty."))
    if rails.get("USB") == "on":
        if INTERNAL_CARD_USB_ID in ids:
            out.append(("ok", "USB: rail on and the internal Wi-Fi and Bluetooth card is on USB."))
        else:
            out.append(("info", "USB: the rail is on but the internal Wi-Fi and Bluetooth card (USB 0e8d:7961) "
                                "is not on USB. That is expected with nothing fitted to the internal port. With "
                                "the card fitted, check its seating and see: aiov2_ctl --usb-rail-check"))
    if rails.get("LORA") == "on":
        if not spi_node:
            out.append(("warn", "LORA: the rail is on but /dev/spidev1.0 is missing, so nothing can reach the "
                                f"radio. Check 'dtoverlay=spi1-1cs' in {DOCTOR_CONFIG_PATH}."))
        elif mesh_active:
            out.append(("ok", "LORA: rail on, the SPI port is there and meshtasticd is running. Its own log says "
                              "whether it found the radio: journalctl -u meshtasticd -n 30"))
        else:
            out.append(("info", "LORA: rail on and the SPI port is there. The radio itself is only confirmed "
                                "when a mesh program starts on it; this check never talks to the radio."))
    if rails.get("GPS") == "on":
        if gps_alive:
            out.append(("ok", "GPS: rail on and the receiver is sending."))
        elif gps_alive is None:
            out.append(("info", f"GPS: rail on, but {gps_device} could not be read to see whether the receiver "
                                "is sending."))
        else:
            out.append(("warn", f"GPS: the rail is on but nothing is arriving from the receiver on {gps_device}. "
                                "It sends straight away, fix or no fix, though gpsd can need ten seconds to tune "
                                "in. The Steady GPS choice in the installer stops that. If aiov2_ctl --rail-check, "
                                "which listens longer, says the same, check the board is "
                                "seated and that the serial port is enabled. If it stays silent the board may be "
                                "faulty."))
    return out


def gather_rail_devices(rails: Mapping[str, str | None], only: str | None = None,
                        gps_seconds: float = 3.0) -> list[DoctorFinding]:
    """Read what check_rail_devices needs for the rails that are on, and nothing else. Changes nothing."""
    from .config import FEATURE_META
    from .install import usb_ids_present
    rails = {k: v for k, v in rails.items() if only is None or k == only}
    gps_device = FEATURE_META.get("GPS", {}).get("device") or "/dev/ttyAMA0"
    gps_alive = gps_data_seen(gps_device, gps_seconds) if rails.get("GPS") == "on" else None
    mesh_active = None
    if rails.get("LORA") == "on":
        mesh_active = (_doctor_cmd(["systemctl", "is-active", "meshtasticd"]) or "").strip() == "active"
    return check_rail_devices(rails, usb_ids_present(), os.path.exists("/dev/spidev1.0"), mesh_active,
                              gps_alive, gps_device)


# While the GPS rail is off gpsd tries other speeds on the silent port. Coming back to the right one was measured at
# ten seconds, and hanging up and asking again starts it over, so this is one long listen. It ends as soon as it hears.
GPS_LISTEN_S = 25.0


def rail_check_command() -> int:
    """--rail-check: for each rail that is on, whether its device has turned up. Read only; 1 if one has not."""
    from .power import read_rails
    rails = read_rails()
    print("aiov2_ctl rail check (read only)")
    print("--------------------------------")
    if rails is None:
        print("FAIL  The rails could not be read.")
        return 1
    results = gather_rail_devices(rails, gps_seconds=GPS_LISTEN_S)
    tags = {"ok": "PASS", "info": "INFO", "warn": "FAIL"}
    for level, msg in results:
        print(f"{tags[level]}  {msg}")
    for name in GPIO_MAP:
        if rails.get(name) != "on":
            print(f"SKIP  {name}: rail {rails.get(name) or 'unknown'}, so there is nothing to look for.")
    for level, msg in check_adsb_feed():
        if level == "warn":
            print(f"WARN  {msg}")
    print("--------------------------------")
    failed = sum(1 for level, _ in results if level == "warn")
    if not results:
        print("No rail is on, so there was nothing to check.")
        return 0
    print("Every rail that is on has its device." if not failed else
          f"{failed} rail(s) on without a device behind them. Nothing was switched or restarted.")
    return 1 if failed else 0


USB_CARD_WAIT_S = 4.0


def rail_on_followup(feature: str, wait: float = 6.0, sleep: Callable[[float], None] = time.sleep) -> bool:
    """After a rail is switched on, give its device a few seconds to appear and say plainly if it has not.
    Read only. True unless the device is known to be missing. The warning goes to standard output with a
    'WARNING: ' prefix, so the Ops app, which reads one stream, sees it."""
    if rail_reads_off(feature):
        return True                 # something (the USB guard, say) switched it back off: nothing to look for
    # The internal card takes over a second to appear. Its socket may be empty, so that wait is shorter.
    waiting = ("warn", "info") if feature == "USB" else ("warn",)
    deadline = time.monotonic() + (min(wait, USB_CARD_WAIT_S) if feature == "USB" else wait)
    while True:
        left = max(0.5, deadline - time.monotonic())
        results = gather_rail_devices({feature: "on"}, gps_seconds=left)
        if not any(level in waiting for level, _ in results) or time.monotonic() >= deadline:
            break
        sleep(0.5)
    for level, msg in results:
        print(f"WARNING: {msg}" if level == "warn" else msg)
    return not any(level == "warn" for level, _ in results)


def rail_reads_off(feature: str) -> bool:
    """True only when the rail can be read and reads off."""
    pin = GPIO_MAP.get(feature)
    try:
        return pin is not None and GpioController.rail_state(pin) == "off"
    except Exception:
        return False


def rail_missing_note(feature: str, gps_seconds: float = 1.5) -> str | None:
    """Words for a rail that is on with no device behind it, or None. One look, read only, for the tray."""
    if rail_reads_off(feature):
        return None
    for level, msg in gather_rail_devices({feature: "on"}, gps_seconds=gps_seconds):
        if level == "warn":
            return msg
    return None


# ---- the board's sockets and antenna leads (#542, #543, #544). All read only.

ANTENNA_OK_DB = 6                   # the thresholds uconsole-cloud (MIT, Michael Vitelli) settled on
ANTENNA_BAD_DB = 12


def check_ethernet(model: str | None, status: str | None, wired: Collection[str]) -> list[DoctorFinding]:
    """The CM5's own Ethernet. `status` is the device tree's word for the port (None: no such port described),
    `wired` the names of the interfaces that port's driver has made."""
    if "Compute Module 5" not in (model or ""):
        return []
    if wired:
        return [("ok", f"Ethernet: the CM5's own port is there ({', '.join(sorted(wired))}).")]
    if status is None:
        return [("info", "Ethernet: the device tree does not describe the CM5's port, so it could not be checked.")]
    if status in ("okay", "ok"):
        return [("warn", "Ethernet: the CM5's port is switched on but no interface has appeared. "
                         "Look for macb in: sudo dmesg")]
    return [("warn", "Ethernet: this image switches the CM5's Ethernet port off, so a socket on the AIO board cannot "
                     "work. People have fixed it by reinstalling the clockworkpi-kernel package and restarting: "
                     "sudo apt install --reinstall clockworkpi-kernel. If it is still missing after that, see: "
                     "aiov2_ctl --ethernet-port on, which shows a small fix and changes nothing until you say yes. "
                     "Nothing was changed.")]


# From vileer of HackerGadgets, who make the board: https://forum.clockworkpi.com/t/22829/10
USB3_SOCKETS = ("on the HackerGadgets RJ45 and USB 3.0 board only the side USB-A and USB-C sockets are USB 3, not the "
                "internal USB-C.")


def usb3_capable(bos: bytes) -> bool:
    """Whether a USB BOS descriptor lists the SuperSpeed capability: what the device could do, whatever it got."""
    at = bos[0] if len(bos) >= 5 and bos[1] == 0x0F else len(bos)
    while at + 2 < len(bos) and bos[at] >= 3:
        if bos[at + 1] == 0x10 and bos[at + 2] == 0x03:
            return True
        at += bos[at]
    return False


def check_usb_speeds(devices: Iterable[tuple[str, float, bool]]) -> list[DoctorFinding]:
    """[(name, speed in Mbit/s, USB 3 capable)] for what is plugged in, without the hubs."""
    out: list[DoctorFinding] = []
    for name, speed, capable in devices:
        if capable and speed < 5000:
            out.append(("warn", f"USB: {name} can run at USB 3 speed but is running at {speed:g} Mbit/s. Check it is in "
                                f"a USB 3 socket: {USB3_SOCKETS} Then check the cable or adapter and the board's "
                                "ribbon cable. Switch off and unplug the charger before touching the ribbon."))
        elif capable:
            out.append(("ok", f"USB: {name} is running at USB 3 speed ({speed:g} Mbit/s)."))
    return out


def antenna_chains(station_dump: str | None) -> list[int]:
    """The per-antenna signal in dBm from `iw dev X station dump`, [] when the driver gives only one figure."""
    m = re.search(r"^\s*signal:\s*-?\d+\s*\[([-\d,\s]+)\]", station_dump or "", re.M)
    return [int(n) for n in re.findall(r"-?\d+", m.group(1))] if m else []


def check_antennas(iface: str, station_dump: str | None) -> list[DoctorFinding]:
    if not re.search(r"^Station ", station_dump or "", re.M):
        return [("info", f"Wi-Fi antennas: {iface} is not connected, so its antennas could not be compared.")]
    chains = antenna_chains(station_dump)
    if len(chains) < 2:
        return [("info", f"Wi-Fi antennas: {iface} reports one signal for the whole card, so its antennas could not be "
                         "compared.")]
    gap = max(chains) - min(chains)
    levels = ", ".join(f"{n + 1}: {dbm} dBm" for n, dbm in enumerate(chains))
    if gap <= ANTENNA_OK_DB:
        return [("ok", f"Wi-Fi antennas: {iface} is balanced ({levels}).")]
    if gap <= ANTENNA_BAD_DB:
        return [("info", f"Wi-Fi antennas: {iface} differs by {gap} dB ({levels}). That can be normal. Move the uConsole "
                         "and look again.")]
    weak = chains.index(min(chains)) + 1
    return [("warn", f"Wi-Fi antennas: antenna {weak} on {iface} is {gap} dB weaker ({levels}). If it stays like that when "
                     "you move, check that antenna's connector is pushed home.")]


def _tree_text(path: str | Path) -> str | None:
    try:
        return Path(path).read_bytes().replace(b"\0", b"").decode("utf-8", "replace").strip()
    except OSError:
        return None


def ethernet_facts(root: str = "/") -> tuple[str | None, str | None, list[str]]:
    """(model, the device tree's word for the CM5's Ethernet port or None, the interfaces its driver has made)."""
    base = Path(root) / "proc/device-tree"
    alias = _tree_text(base / "aliases/ethernet0")
    node = base / alias.lstrip("/") if alias else None
    # a node with no status at all is on: that is the device tree's own rule
    status = None if not node or not os.path.isdir(node) else (_tree_text(node / "status") or "okay")
    net = Path(root) / "sys/class/net"
    try:
        names = os.listdir(net)
    except OSError:
        names = []
    wired = [n for n in names if os.path.basename(os.path.realpath(net / n / "device/driver")) == "macb"]
    return _tree_text(base / "model"), status, wired


def _doctor_ethernet(root: str = "/") -> list[DoctorFinding]:
    return check_ethernet(*ethernet_facts(root))


def _doctor_usb_speeds(root: str = "/sys/bus/usb/devices") -> list[DoctorFinding]:
    found = []
    try:
        ports = sorted(os.listdir(root))
    except OSError:
        return []
    for port in ports:
        folder = Path(root) / port
        try:
            bos = (folder / "bos_descriptors").read_bytes()
            speed = float(_tree_text(folder / "speed") or 0)
        except (OSError, ValueError):
            continue                    # interfaces, older kernels, and devices with nothing to declare
        if tuple(_tree_text(folder / name) for name in ("idVendor", "idProduct")) == ("0e8d", "7961"):
            continue                    # the AIO's own Wi-Fi and Bluetooth card: its internal rail is USB 2 only
        # the USB 2 half of a USB 3 hub is meant to be slow, so hubs say nothing useful here
        if speed and _tree_text(folder / "bDeviceClass") != "09":
            found.append((_tree_text(folder / "product") or f"the device on {port}", speed,
                          usb3_capable(bos)))
    return check_usb_speeds(found)


def _doctor_antennas(root: str = "/sys/class/net") -> list[DoctorFinding]:
    out: list[DoctorFinding] = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    for name in names:
        if os.path.isdir(os.path.join(root, name, "wireless")):
            dump = _doctor_cmd(["iw", "dev", name, "station", "dump"])
            if dump is None:
                dump = _doctor_cmd(["/usr/sbin/iw", "dev", name, "station", "dump"])
            if dump is not None:
                out += check_antennas(name, dump)
    return out


def doctor_command() -> int:
    from .install import autostart_path, check_tray_autostart, meshtastic_repo_notice, read_sysfs
    config = None
    try:
        with Path(DOCTOR_CONFIG_PATH).open() as f:
            config = f.read()
    except OSError:
        pass
    dmesg = _doctor_cmd(["dmesg"])
    rtc_names = []
    try:
        for d in sorted(os.listdir("/sys/class/rtc")):
            rtc_names.append(read_sysfs(f"/sys/class/rtc/{d}/name") or "")
    except OSError:
        pass
    pkgs = _doctor_cmd(["dpkg-query", "-W", "-f=${Package}\\n", *KERNEL_PACKAGES]) or ""
    sim = remembered_apt_answer("full-upgrade", lambda: _doctor_cmd(["apt-get", "-s", "full-upgrade"], timeout=120))
    alsa = (_doctor_cmd(["dpkg-query", "-W", "-f=${Version}", "alsa-utils"]) or "").strip()
    throttled = None
    m = re.search(r"0x([0-9a-fA-F]+)", _doctor_cmd(["vcgencmd", "get_throttled"]) or "")
    if m:
        throttled = int(m.group(1), 16)
    root_opts = (_doctor_cmd(["findmnt", "-no", "OPTIONS", "/"]) or "").strip()

    results = []
    results += check_rtc(config, rtc_names, dmesg)
    rtcs = read_rtcs()
    if rtcs:                            # with no clock at all, check_rtc above has already said why
        results += rtc_findings(rtcs, time.time(), system_time_synced())
    results += check_kernel(set(pkgs.split()), sim)
    results += check_eeprom(_doctor_cmd(["vcgencmd", "bootloader_version"]))
    results += check_config(config)
    results += check_alsa(alsa)
    results += check_battery(Telemetry.power_summary(), throttled)
    results += brownout_doctor(brownout_report(brownout_sources(), read_safe_shutdown()))
    try:
        with open(USER_CONFIG_PATH) as f:
            user_cfg = json.load(f)
    except (OSError, ValueError):
        user_cfg = None
    results += check_boot_rails(load_system_config(), user_cfg)
    results.append(boot_rail_journal_check())
    results += check_usb_radio_errors(dmesg)
    results += check_storage(root_opts, dmesg)
    units = _doctor_cmd(["systemctl", "list-unit-files", "meshtasticd.service"]) or ""
    state = (_doctor_cmd(["systemctl", "is-active", "meshtasticd"]) or "").strip()
    lora_pin = GPIO_MAP.get("LORA")
    try:
        lora_level = GpioController.get_gpio(lora_pin) if lora_pin is not None else None
    except Exception:
        lora_level = None
    lora_rail = None if lora_level is None else ("on" if lora_level else "off")
    try:
        with open(autostart_path()) as f:
            autostart_text = f.read()
    except OSError:
        autostart_text = None
    tray_up = bool((_doctor_cmd(["pgrep", "-f", "aiov2_ctl --gui"]) or "").strip())
    results += check_tray_autostart(autostart_text, tray_up)
    from .service import lora_owner, lora_owner_findings, lora_stacks
    owner = lora_owner()
    results += check_mesh("meshtasticd.service" in units, state == "active", lora_rail,
                          os.path.exists("/dev/spidev1.0"), owner)
    stacks = lora_stacks()
    if owner != "meshtastic" or any(s["running"] for name, s in stacks.items() if name != "meshtastic"):
        results += lora_owner_findings(owner, stacks)
    if notice := meshtastic_repo_notice():
        results.append(("warn", notice))
    from .power import read_rails
    rails = read_rails() or {}
    results += gather_rail_devices({k: v for k, v in rails.items() if k != "LORA"})
    results += check_adsb_feed()
    results += _doctor_ethernet()
    results += _doctor_usb_speeds()
    results += _doctor_antennas()
    results += _doctor_wifi_monitor()
    results += _doctor_groups()
    results += _doctor_keyboard()
    results += check_makers(_macmakers())

    guard = _usb_guard_module()
    if guard and guard.is_affected():
        results.append(("warn", "USB rail: this unit is marked affected by the brown-out issue; the internal "
                                "USB rail is kept off. See: aiov2_ctl --usb-rail-check. Wiki: " + guard.WIKI_URL))

    print("aiov2_ctl doctor (read only)")
    print("----------------------------")
    tags = {"ok": "OK  ", "info": "INFO", "warn": "WARN"}
    for level, msg in results:
        print(f"{tags[level]}  {msg}")
    warns = sum(1 for l, _ in results if l == "warn")
    print("----------------------------")
    print("Nothing to worry about." if not warns else f"{warns} thing(s) worth a look.")
    return 0


# ==============================
# Live modes
# ==============================
def show_power_live() -> None:
    try:
        while True:
            summary = Telemetry.power_summary()
            print("\033[2J\033[H", end="", flush=True)
            print("Power Monitor (Ctrl+C)")
            print("----------------------")

            if not summary:
                print("Telemetry unavailable")
            else:
                print(f"Source: {_reported_power_source(summary)} | {summary['status']}")
                print(
                    f"Battery: {summary['capacity']}% | "
                    f"{summary['current']} A ({summary['direction']})"
                )
                print(
                    f"Battery rail: {summary['voltage']} V | "
                    f"{summary['power']} W"
                )
                print(f"Mode: {summary['mode']}")

            time.sleep(1)
    except KeyboardInterrupt:
        pass

def show_watch() -> None:
    try:
        while True:
            states = [
                f"{f}:{GpioController.rail_state(p).upper()}"
                for f, p in GPIO_MAP.items()
            ]

            summary = Telemetry.power_summary()
            if summary:
                print(
                    "  ".join(states)
                    + f"  Src:{_reported_power_source(summary)}"
                    + f"  Batt:{summary['status']}"
                    + f"  {summary['capacity']}%"
                    + f"  {summary['power']:.2f}W",
                    end="\r",
                    flush=True,
                )
            else:
                print("  ".join(states) + "  Power:n/a", end="\r", flush=True)

            time.sleep(1)
    except KeyboardInterrupt:
        pass


# ==============================
# Headless debug CLI: read only app state over SSH when the screen is dead
# ==============================
# A dead screen after a brown out still leaves the controller reachable over SSH.
# These commands print the app's state the way the Home screen shows it, reusing
# the GUI's own gather and format code. Everything is read only except --app
# restart and --crash clear --yes, which both need the action spelled out. The
# decisions and formatting live in ops_gui/reports.py as pure, unit tested
# functions; these wrappers only gather the live data, redact it and print.

def _ops_package_present(base: Path, package: str) -> bool:
    """An inaccessible checkout should not prevent trying the next one."""
    try:
        return (base / package).is_dir()
    except (OSError, ValueError):
        return False


def _ops_bases() -> list[Path]:
    """Where the app can be: beside the controller, then the recorded checkout for a lone-file install. Root gets
    only places that root alone can change (see rootcode.py)."""
    from .install import app_source, source_repo
    bases = [Path(CONTROLLER_PATH).parent]
    try:
        source = app_source(source_repo())
        if source:
            bases.append(Path(source))
    except Exception:
        pass
    return code_bases(bases)


def _ops_missing(text: str) -> str:
    """What to say when a module is not there. Root is told why, as the person's own checkout may well hold it."""
    return ROOT_CODE_ADVICE if os.geteuid() == 0 else text


def _ops_module(package: str, name: str) -> ModuleType | None:
    """Prefer the adjacent package, then try the recorded checkout for a lone-file install."""
    import importlib
    for base in _ops_bases():
        if _ops_package_present(base, package):
            # Python's import machinery expects strings in sys.path.
            if str(base) not in sys.path:
                sys.path.insert(0, str(base))
            try:
                return importlib.import_module(f"{package}.{name}")
            except Exception:
                continue
    return None


def _ops_gui_module(name: str) -> ModuleType | None:
    return _ops_module("ops_gui", name)


def _ops_agent_module(name: str) -> ModuleType | None:
    return _ops_module("ops_agent", name)


def _ops_agent_cli(name: str, argv: list[str]) -> int | None:
    """Delegate to an ops_agent CLI handler module's main(argv); a plain message and non-zero exit when the
    full checkout is not beside the lone-file install."""
    mod = _ops_agent_module(name)
    if mod is None:
        print(_ops_missing("This feature needs the full ops_agent checkout beside the controller; "
                           "it is not available on this install."))
        sys.exit(1)
    return mod.main(argv)


def _reports_module() -> ModuleType:
    m = _ops_gui_module("reports")
    if m is None:
        print(_ops_missing("The debug reports module (ops_gui.reports) could not be found beside the controller here."))
        sys.exit(1)
    return m


def crash_command(args: Sequence[str]) -> int:
    """--crash [list | show N | latest | clear --yes] [--json]: the saved crash reports, redacted."""
    reports = _reports_module()
    sub, selector, as_json, yes = reports.parse_crash_args(args)
    names = reports.pending_crashes()
    if sub == "list":
        if as_json:
            print(json.dumps({"crashes": names, "dir": reports.redact(reports.crash_dir())}, indent=2))
        else:
            print(reports.crash_list_text(names))
        return 0
    if sub == "clear":
        if not yes:
            print("This deletes every saved crash report, the local log and the saved sessions. "
                  "Re-run to confirm:\n  aiov2_ctl --crash clear --yes")
            return 1
        print(f"Cleared {reports.clear_all()} file(s).")
        return 0
    if sub in ("show", "latest"):
        name = reports.resolve_crash(names, selector)
        if not name:
            print("No crash reports saved." if not names else "No such crash report.")
            return 1
        try:
            text = (Path(reports.crash_dir()) / name).read_text()
        except OSError:
            print("Could not read that crash report.")
            return 1
        if as_json:
            sig = reports.crash_signature(text)
            print(json.dumps({"name": name, "title": reports.crash_title(text),
                              "fingerprint": sig[0] if sig else None,
                              "traceback": reports.redact(text)}, indent=2))
        else:
            print(reports.redact(reports.crash_show_text(name, text)))
        return 0
    print("Usage: aiov2_ctl --crash [list | show N | latest | clear --yes] [--json]")
    return 2


def report_command(args: Sequence[str]) -> int:
    """--report [--save FILE] [--issue-url]: the same redacted report the GUI's Debug page prepares."""
    reports = _reports_module()
    save, issue, err = reports.parse_report_args(args)
    if err:
        print(err)
        print("Usage: aiov2_ctl --report [--save FILE] [--issue-url]")
        return 2
    text = reports.build_report()
    print(text)
    if save:
        try:
            Path(save).write_text(text + "\n")
            print(f"\nSaved to {save}")
        except OSError as e:
            print(f"\nCould not save to {save}: {e}")
            return 1
    if issue:
        print("\nOpen a pre-filled issue:\n" + reports.issue_url())
    return 0


def dictate_command(args: Sequence[str]) -> int:
    """--dictate [setup]: listen until it is run again, then type the words where the cursor is."""
    module = _ops_module("ops_agent", "dictate")
    if module is None:
        print("Dictation needs the Ops app, which is not installed here.")
        return 2
    return int(module.command(list(args)))


def kit_test_command(args: Sequence[str]) -> int:
    """--kit-test [quick|gps|sdr|lora|usb|together|all] [--yes] [--speak|--quiet]: run the Debug page's kit test in the open Ops app."""
    module = _ops_gui_module("kit_test")
    if module is None:
        print("The kit test needs the Ops app, which is not installed here.")
        return 2
    return int(module.command(list(args)))


def what_works_command(args: Sequence[str]) -> int:
    """--what-works: which features are ready on this kit, as the Ops app's page says it. Switches nothing."""
    module = _ops_gui_module("kit_works")
    if module is None:
        print("This list needs the Ops app, which is not installed here.")
        return 2
    return int(module.command(list(args)))


def gather_wifi() -> dict[str, bool | str | int | None]:
    """Connected SSID and signal from nmcli, or {'connected': False}. Best effort; never raises."""
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"],
                             capture_output=True, text=True, check=False, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {"connected": False}
    for line in out.splitlines():
        parts = line.split(":")
        if parts and parts[0] == "yes":
            try:
                sig = int(parts[2]) if len(parts) > 2 and parts[2] else None
            except ValueError:
                sig = None
            return {"connected": True, "ssid": parts[1] if len(parts) > 1 else "", "signal": sig}
    return {"connected": False}


def gather_home_facts() -> dict[str, Any]:
    """The Home tiles as plain data, reusing the GUI's gather functions."""
    snap = status_data()
    rt = _ops_gui_module("runtime")
    appdata = _ops_gui_module("data")
    hp = _ops_gui_module("home_panel")
    statusbar = _ops_gui_module("statusbar")
    pixel = _ops_gui_module("pixel")
    rails = snap.get("rails") or {}
    wh = rt.load_capacity()[0] if rt else None
    draws = rt.rail_draws(snap, appdata.load_rail_power()) if rt and appdata else {}
    stats = statusbar.read_stats() if statusbar else {}
    gps = {"on": rails.get("GPS") == "on", "present": False, "mode": None, "sats": None}
    if gps["on"] and hp and pixel:
        lines = hp.query_gpsd()
        gps["present"] = bool(lines)
        if lines:
            gps["mode"], gps["sats"] = pixel.parse_gpsd(lines)
    sdr_mhz, mesh = hp.scan_processes() if hp else (None, False)
    return {
        "rails": rails, "power": snap.get("power"), "wh_per_pct": wh, "draws": draws,
        "cpu": stats.get("cpu"), "temp": stats.get("temp"), "load": stats.get("load"),
        "uptime": stats.get("uptime"), "wifi": gather_wifi(), "gps": gps,
        "services": {"sdr_mhz": sdr_mhz, "mesh": mesh, "running": []},
    }


def home_command(args: Sequence[str]) -> int:
    """--home [--json]: a text version of the Home tiles. The key report for a dead screen."""
    reports = _reports_module()
    facts = gather_home_facts()
    if "--json" in args:
        print(json.dumps(reports.home_dict(facts), indent=2))
    else:
        print(reports.redact("\n".join(reports.home_lines(facts))))
    return 0


def battery_cli_command(args: Sequence[str]) -> int:
    """--battery [--json]: percent, volts, amps, watts, direction, time left and per-rail draw."""
    reports = _reports_module()
    snap = status_data()
    rt = _ops_gui_module("runtime")
    appdata = _ops_gui_module("data")
    wh = rt.load_capacity()[0] if rt else None
    draws = rt.rail_draws(snap, appdata.load_rail_power()) if rt and appdata else {}
    power = snap.get("power")
    if "--json" in args:
        print(json.dumps(reports.battery_dict(power, wh, draws), indent=2))
    else:
        print(reports.redact("\n".join(reports.battery_lines(power, wh, draws))))
    return 0


def _process_environment(pid: int) -> dict[str, str]:
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            return dict(p.split("=", 1) for p in f.read().decode("utf-8", "replace").split("\x00") if "=" in p)
    except OSError:
        return {}


def _process_display(pid: int) -> str | None:
    env = _process_environment(pid)
    return env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")


def ops_gui_processes() -> list[dict[str, str | int | None]]:
    """[{'pid', 'kind', 'display'}] for the running ops app and tray, from /proc. 'kind' is 'app' or 'tray'."""
    from .install import is_tray_process, process_table
    found = []
    for pid, uid, parent, argv, cwd in process_table():
        if is_tray_process(argv, cwd):
            kind = "tray"
        elif any(a == "-m" and b == "ops_gui" for a, b in zip(argv, argv[1:])):
            kind = "app"
        else:
            continue
        found.append({"pid": pid, "kind": kind, "display": _process_display(pid)})
    return found


SESSION_KEYS = ("WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP",
                "DBUS_SESSION_BUS_ADDRESS")


def app_restart() -> int:
    """Close the running app with SIGTERM (never SIGKILL) and start it again the same way the app's own
    Restart button does, reusing ops_gui.features.restart_argv and the controller's close_processes."""
    from .install import close_processes
    base = next((b for b in _ops_bases() if _ops_package_present(b, "ops_gui")), None)
    features = _ops_gui_module("features")
    if features is None or base is None:
        print("Cannot restart: the Ops app was not found here.")
        return 1
    running = ops_gui_processes()
    pids = [p["pid"] for p in running if p["kind"] == "app"]
    # Over SSH this shell has no screen, so take the desktop session from the app, or from the tray.
    env = dict(os.environ)
    for pid in pids + [p["pid"] for p in running if p["kind"] != "app"]:
        theirs = _process_environment(pid)
        if theirs.get("WAYLAND_DISPLAY") or theirs.get("DISPLAY"):
            env.update({key: theirs[key] for key in SESSION_KEYS if key in theirs})
            break
    if not (env.get("WAYLAND_DISPLAY") or env.get("DISPLAY")):
        print("Cannot restart: no desktop was found to show the app on. Nothing was closed.")
        return 1
    if pids:
        print(f"Asked {close_processes(pids)} app process(es) to close.")
    else:
        print("The app was not running; starting it.")
    system_python = Path("/usr/bin/python3")
    try:
        python = str(system_python) if system_python.exists() else sys.executable
    except OSError:
        python = sys.executable
    subprocess.Popen(features.restart_argv(python), cwd=str(base), env=env, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("Started the app again.")
    return 0


def app_command(args: Sequence[str]) -> int:
    """--app [status | restart | log [-n 200]]: is the GUI running and where, restart it, or tail its log."""
    reports = _reports_module()
    sub, count, err = reports.parse_app_args(args)
    if err:
        print(err)
        return 2
    if sub == "status":
        print(reports.redact("\n".join(reports.app_status_lines(ops_gui_processes()))))
        return 0
    if sub == "log":
        print(reports.redact(reports.tail_log(count)) or "(logging is off or empty)")
        return 0
    if sub == "restart":
        return app_restart()
    return 2
