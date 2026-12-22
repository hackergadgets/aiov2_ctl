from collections.abc import Mapping
from collections.abc import Callable, Sequence
from typing import Any, NotRequired, Protocol
from pathlib import Path
from typing import Literal, TypedDict
from .config import BATTERY_SUPPLY, AC_SUPPLY, load_system_config
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from .config import GPIO_MAP, INSTALLED_PATH, USER_CONFIG_PATH
from .gpio import GpioController


# ==============================
# Entrypoint
# ==============================
# ---- power tools: --power-report, --power-profile and --benchmark
#
# Every reader takes the file system root and the command runner as parameters, so the tests run them against a
# temporary folder and a fake runner. Nothing here contacts the network, switches a rail or changes anything at
# boot. A reading that cannot be taken is None and is shown as "not available on this unit".

PT_NA = "not available on this unit"
PT_CPUFREQ = "/sys/devices/system/cpu/cpufreq"
PT_THERMAL = "/sys/class/thermal/thermal_zone0/temp"
PT_BACKLIGHT = "/sys/class/backlight"
PT_SUPPLIES = "/sys/class/power_supply"
PT_NET = "/sys/class/net"
PT_BLUETOOTH = "/sys/class/bluetooth"
PT_MEMINFO = "/proc/meminfo"
PT_SWAPPINESS = "/proc/sys/vm/swappiness"
PT_AUTOSUSPEND = "/sys/module/usbcore/parameters/autosuspend"
PT_IW_PLACES = ("/usr/sbin/iw", "/sbin/iw", "/usr/bin/iw")
POWER_PROFILES = ("performance", "balanced", "battery")
PROFILE_NOT_KEPT = "This lasts until the next reboot: nothing is written to the boot configuration."

# Services that are optional on a handheld: (name shown, units to check, what it is for, stop and disable command).
OPTIONAL_SERVICES = (
    ("docker", ("docker.service",), "Runs Docker containers. Nothing in AIO v2 needs it.",
     "sudo systemctl disable --now docker.service docker.socket"),
    ("containerd", ("containerd.service",), "The container runtime under Docker. Only needed with Docker.",
     "sudo systemctl disable --now containerd.service"),
    ("cups", ("cups.service",), "The printing system. Only needed if you print from the uConsole.",
     "sudo systemctl disable --now cups.service cups.socket cups.path"),
    ("cups-browsed", ("cups-browsed.service",), "Looks for network printers. Only needed if you print.",
     "sudo systemctl disable --now cups-browsed.service"),
    ("snapd", ("snapd.service",), "The Snap package service. Only needed if you install Snap packages.",
     "sudo systemctl disable --now snapd.service snapd.socket"),
    ("lighttpd", ("lighttpd.service",), "A web server, here usually for the tar1090 aircraft map.",
     "sudo systemctl disable --now lighttpd.service"),
    ("tar1090", ("tar1090.service",), "The aircraft map web page for readsb. Only needed while you track aircraft.",
     "sudo systemctl disable --now tar1090.service"),
    ("ModemManager", ("ModemManager.service",), "Drives mobile data modems. Only needed with a 4G modem fitted.",
     "sudo systemctl disable --now ModemManager.service"),
    ("rpcbind", ("rpcbind.service",), "Needed for NFS network file shares. Not needed otherwise.",
     "sudo systemctl disable --now rpcbind.service rpcbind.socket"),
    ("nfs-blkmap", ("nfs-blkmap.service",), "Part of NFS (pNFS block layout). Not needed without NFS.",
     "sudo systemctl disable --now nfs-blkmap.service"),
    ("avahi-daemon", ("avahi-daemon.service",), "Announces this machine on the local network (name.local).",
     "sudo systemctl disable --now avahi-daemon.service avahi-daemon.socket"),
)

THROTTLE_BITS = (
    (0, "under-voltage now", "Under-voltage right now"),
    (1, "frequency capped now", "CPU frequency capped right now"),
    (2, "throttled now", "Throttled right now"),
    (3, "soft temperature limit now", "Soft temperature limit active right now"),
    (16, "under-voltage has happened", "Under-voltage has happened since boot"),
    (17, "frequency capped has happened", "CPU frequency has been capped since boot"),
    (18, "throttled has happened", "Throttled since boot"),
    (19, "soft temperature limit has happened", "Soft temperature limit has been reached since boot"),
)


def _pt_path(root: str | Path, path: str | Path) -> Path:
    """Use an optional sysfs fixture root without resolving kernel symlinks."""
    return Path(root) / os.fspath(path).lstrip("/") if root else Path(path)


def _pt_text(root: str | Path, path: str | Path) -> str | None:
    try:
        return _pt_path(root, path).read_text().strip()
    except (OSError, UnicodeDecodeError):
        return None


def _pt_int(root: str | Path, path: str | Path) -> int | None:
    text = _pt_text(root, path)
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None


def _pt_listdir(root: str | Path, path: str | Path) -> list[str]:
    try:
        return sorted(entry.name for entry in _pt_path(root, path).iterdir())
    except OSError:
        return []


PowerRunner = Callable[[list[str]], tuple[int | None, str]]


class CpuReading(TypedDict):
    policies: list[str]
    governor: str | None
    governors: list[str]
    min_khz: int | None
    max_khz: int | None
    cur_khz: int | None
    hw_min_khz: int | None
    hw_max_khz: int | None
    cores: int | None


class ThrottleFlag(TypedDict):
    bit: int
    key: str
    text: str
    set: bool


class FirmwarePowerFlags(TypedDict):
    undervoltage_now: bool | None
    undervoltage_since_boot: bool | None


def pt_run(cmd: Sequence[str], timeout: float = 10) -> tuple[int | None, str]:
    """(returncode, stdout) of a command, or (None, '') when it is not there or fails to start."""
    try:
        r = subprocess.run(cmd, text=True, capture_output=True, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return r.returncode, r.stdout or ""


def read_cpu(root: str | Path = "") -> CpuReading:
    """The CPU frequency policy: governor, the range it may use, where it is now. None for what is missing."""
    policies = [p for p in _pt_listdir(root, PT_CPUFREQ) if p.startswith("policy")]
    base = f"{PT_CPUFREQ}/{policies[0]}" if policies else f"{PT_CPUFREQ}/policy0"
    govs = _pt_text(root, f"{base}/scaling_available_governors")
    return {
        "policies": policies,
        "governor": _pt_text(root, f"{base}/scaling_governor"),
        "governors": govs.split() if govs else [],
        "min_khz": _pt_int(root, f"{base}/scaling_min_freq"),
        "max_khz": _pt_int(root, f"{base}/scaling_max_freq"),
        "cur_khz": _pt_int(root, f"{base}/scaling_cur_freq"),
        "hw_min_khz": _pt_int(root, f"{base}/cpuinfo_min_freq"),
        "hw_max_khz": _pt_int(root, f"{base}/cpuinfo_max_freq"),
        "cores": os.cpu_count(),
    }


def read_temperature(root: str | Path = "", runner: PowerRunner = pt_run) -> float | None:
    """The SoC temperature in degrees C, from the thermal zone or vcgencmd, or None."""
    milli = _pt_int(root, PT_THERMAL)
    if milli is not None:
        return round(milli / 1000.0, 1)
    rc, out = runner(["vcgencmd", "measure_temp"])
    m = re.search(r"temp=([0-9.]+)", out or "") if rc == 0 else None
    return float(m.group(1)) if m else None


def read_rp1_temperature(root: str | Path = "") -> float | None:
    """The CM5's RP1 chip in degrees C, or None (a CM4 has no RP1). It handles USB, Ethernet and GPIO, and it can run
    a good deal hotter than the processor."""
    base = "/sys/class/hwmon"
    for name in _pt_listdir(root, base):
        if _pt_text(root, f"{base}/{name}/name") == "rp1_adc":
            milli = _pt_int(root, f"{base}/{name}/temp1_input")
            return None if milli is None else round(milli / 1000.0, 1)
    return None


def read_throttled(runner: PowerRunner = pt_run) -> int | None:
    """The firmware's throttle flags as an int, or None when vcgencmd is not there."""
    rc, out = runner(["vcgencmd", "get_throttled"])
    m = re.search(r"throttled=(0x[0-9a-fA-F]+)", out or "") if rc == 0 else None
    return int(m.group(1), 16) if m else None


def firmware_power_flags(value: int | None) -> FirmwarePowerFlags:
    return {
        "undervoltage_now": None if value is None else bool(value & 1),
        "undervoltage_since_boot": None if value is None else bool(value & (1 << 16)),
    }


def print_firmware_power(value: int | None) -> None:
    flags = firmware_power_flags(value)
    if value is None:
        print("Pi under-voltage: unavailable")
    else:
        print("Pi under-voltage: " + ("YES" if flags["undervoltage_now"] else "no")
              + " (since boot: " + ("YES" if flags["undervoltage_since_boot"] else "no") + ")")


def decode_throttled(value: int | None) -> list[ThrottleFlag]:
    """[{bit, key, text, set}] for every flag the firmware reports, set or not. [] when there is no value."""
    if value is None:
        return []
    return [{"bit": bit, "key": key, "text": text, "set": bool(value & (1 << bit))} for bit, key, text in THROTTLE_BITS]


def _system_supply(root: str | Path, name: str) -> bool:
    """Ignore peripheral supplies. Older board drivers do not always expose scope."""
    return (_pt_text(root, Path(PT_SUPPLIES) / name / "scope") or "").casefold() != "device"


def configured_supply(key: str, config: object) -> str | None:
    """Overrides are sysfs entry names, never arbitrary filesystem paths."""
    value = config.get(key) if isinstance(config, dict) else None
    if value is None and isinstance(config, dict):
        supplies = config.get("power_supplies")
        if isinstance(supplies, dict):
            value = supplies.get(key.removesuffix("_supply"))
    if isinstance(value, str) and value not in ("", ".", "..") and "/" not in value and "\x00" not in value:
        return value
    return None


def battery_supply(root: str | Path = "", config: dict[str, object] | None = None) -> str | None:
    config = load_system_config() if config is None else config
    override = configured_supply("battery_supply", config)
    names = _pt_listdir(root, PT_SUPPLIES)
    legacy = None
    for name in ([override] if override else sorted(names, key=lambda n: n != BATTERY_SUPPLY)):
        if name not in names or not _system_supply(root, name):
            continue
        path = Path(PT_SUPPLIES) / name
        if _pt_int(root, path / "present") == 0:
            continue
        kind = _pt_text(root, path / "type")
        if kind == "Battery":
            return name
        if kind is None and (override or name == BATTERY_SUPPLY):
            legacy = name
    return legacy


def battery_path() -> str | None:
    name = battery_supply()
    return str(Path(PT_SUPPLIES) / name) if name else None


def charger_state(root: str | Path = "", config: dict[str, object] | None = None) -> tuple[bool | None, list[str], list[str]]:
    config = load_system_config() if config is None else config
    override = configured_supply("ac_supply", config)
    names = []
    for name in ([override] if override else _pt_listdir(root, PT_SUPPLIES)):
        if not _system_supply(root, name):
            continue
        kind = _pt_text(root, Path(PT_SUPPLIES) / name / "type")
        if (kind or "").startswith(("USB", "Mains")) or (override and kind != "Battery"):
            names.append(name)
        elif kind is None and name == AC_SUPPLY:
            # A separate USB input can report offline while the untyped
            # board mains input is powering the kit.
            names.append(name)
    readings = {name: _pt_int(root, Path(PT_SUPPLIES) / name / "online") for name in names}
    online = [name for name, value in readings.items() if value == 1]
    state = True if online else False if readings and all(value == 0 for value in readings.values()) else None
    return state, online, names


def wear_percent(full: float | None, design: float | None) -> int | None:
    """How much of its design capacity the battery has lost, as a whole percent, or None."""
    if not full or not design or design <= 0:
        return None
    return max(0, round(100 - 100.0 * full / design))


def current_direction(status: str | None, amps: float | None) -> Literal["in", "out"] | None:
    """'out' (the battery is being drained), 'in' (being charged) or None, from the status or else the sign."""
    status = (status or "").lower()
    if status == "discharging":
        return "out"
    if status == "charging":
        return "in"
    if amps:
        return "out" if amps < 0 else "in"
    return None


class BatteryMetrics(TypedDict, total=False):
    """Gauge fields are omitted when the battery is absent."""

    percent: int | None
    volts: float | None
    amps: float | None
    watts: float | None
    status: str | None
    health: str | None
    charge_limit_a: float | None
    charge_limit_max_a: float | None
    full_wh: float | None
    design_wh: float | None
    direction: Literal["in", "out"] | None
    wear_percent: int | None


class BatteryReading(BatteryMetrics):
    present: bool
    name: str | None
    charger_online: bool | None
    chargers: list[str]
    input_limit_a: float | None
    input_limits_a: NotRequired[dict[str, float]]
    charging: bool | None
    on_battery: bool | None


def amps_text(bat: BatteryMetrics) -> str:
    amps = bat.get("amps")
    if amps is None:
        return PT_NA
    return f"{amps:.2f} A" + (f" {bat['direction']}" if bat.get("direction") else "")


def input_limit_text(bat: BatteryReading) -> str:
    if bat.get("charger_online") is False:
        return "not available while no charger is connected"
    if limits := bat.get("input_limits_a"):
        return ", ".join(f"{name} {amps:.2f} A" for name, amps in limits.items())
    limit = bat.get("input_limit_a")
    return _na(None if limit is None else abs(limit), "{:.2f} A")


def read_battery(root: str | Path = "") -> BatteryReading:
    """Battery and charger readings in plain units (V, A, W, Wh). None for any that cannot be read."""
    name = battery_supply(root)
    present = bool(name and name in _pt_listdir(root, PT_SUPPLIES))
    out: BatteryMetrics = {}
    if present and name:
        b = Path(PT_SUPPLIES) / name

        def scale(key: str) -> float | None:
            value = _pt_int(root, b / key)
            return None if value is None else round(value / 1e6, 3)

        out = {
            "percent": _pt_int(root, b / "capacity"),
            "volts": scale("voltage_now"),
            "amps": scale("current_now"),
            "watts": scale("power_now"),
            "status": _pt_text(root, b / "status"),
            "health": _pt_text(root, b / "health"),
            "charge_limit_a": scale("constant_charge_current"),
            "charge_limit_max_a": scale("constant_charge_current_max"),
            "full_wh": scale("energy_full"),
            "design_wh": scale("energy_full_design"),
        }
        # Some gauges (the AXP228 among them) leave power_now at 0: work it out from volts and amps instead.
        if not out["watts"] and out["volts"] is not None and out["amps"] is not None:
            out["watts"] = round(abs(out["volts"] * out["amps"]), 3)
        elif out["watts"] is not None:
            out["watts"] = abs(out["watts"])
        out["direction"] = current_direction(out["status"], out["amps"])
        if out["amps"] is not None:
            out["amps"] = abs(out["amps"])
        out["wear_percent"] = wear_percent(out["full_wh"], out["design_wh"])
    state, online, _ = charger_state(root)
    limits = {}
    for sup in online:
        limit = _pt_int(root, Path(PT_SUPPLIES) / sup / "input_current_limit")
        if limit is not None and limit >= 0:
            limits[sup] = round(limit / 1e6, 3)
    # Multiple online inputs may have distinct limits. Do not infer which
    # one powers the kit from the alphabetical order of sysfs names.
    different = len(set(limits.values())) > 1
    input_limit = None if different else next(iter(limits.values()), None)
    status = (out.get("status") or "").lower()
    return {
        "present": present, "name": name, **out,
        "charger_online": state, "chargers": online, "input_limit_a": input_limit,
        **({"input_limits_a": limits} if different else {}),
        "charging": status == "charging" if status else None,
        "on_battery": status == "discharging" if status in ("charging", "discharging")
        else (None if state is None else not state),
    }


class BacklightReading(TypedDict):
    name: str
    level: int
    max: int | None


class BluetoothReading(TypedDict):
    adapter: bool
    service: bool | None


class MemoryReading(TypedDict):
    total_mb: int | None
    available_mb: int | None
    swap_total_mb: int | None
    swap_free_mb: int | None
    swappiness: int | None
    usb_autosuspend_s: int | None


class WifiPowerReading(TypedDict):
    iface: str | None
    power_save: bool | None


class ProfileReadings(TypedDict):
    cpu: CpuReading
    wifi: WifiPowerReading


class ProfileMatch(TypedDict):
    name: str | None
    differs: list[str]
    closest: NotRequired[str]


RailStates = dict[str, Literal["on", "off", "unknown"]]


class PowerReport(ProfileReadings):
    temperature_c: float | None
    rp1_temperature_c: float | None
    throttled: str | None
    throttle_flags: list[ThrottleFlag]
    battery: BatteryReading
    backlight: BacklightReading | None
    bluetooth: BluetoothReading
    rails: RailStates | None
    memory: MemoryReading | None
    services: list[dict[str, str]] | None
    # Derived from the collected readings once the initial report has been built.
    profile: NotRequired[ProfileMatch]
    findings: NotRequired[list[str]]


def read_backlight(root: str | Path = "") -> BacklightReading | None:
    for name in _pt_listdir(root, PT_BACKLIGHT):
        level = _pt_int(root, f"{PT_BACKLIGHT}/{name}/brightness")
        top = _pt_int(root, f"{PT_BACKLIGHT}/{name}/max_brightness")
        if level is not None:
            return {"name": name, "level": level, "max": top}
    return None


def wifi_iface(root: str | Path = "") -> str | None:
    """The first wireless interface (wlan0 on the uConsole), or None."""
    for name in _pt_listdir(root, PT_NET):
        try:
            if _pt_path(root, Path(PT_NET) / name / "wireless").is_dir():
                return name
        except (OSError, ValueError):
            continue
    return None


def _pt_exists(path: str) -> bool:
    try:
        return bool(path) and Path(path).exists()
    except (OSError, ValueError):
        return False


def iw_path(exists: Callable[[str], bool] = _pt_exists) -> str | None:
    found = shutil.which("iw")
    if found:
        return found
    for place in PT_IW_PLACES:
        if exists(place):
            return place
    return None


def read_wifi_powersave(iface: str | None, runner: PowerRunner = pt_run, iw: str | None = None) -> bool | None:
    """True, False, or None when there is no Wi-Fi or no iw."""
    iw = iw or iw_path()
    if not iface or not iw:
        return None
    rc, out = runner([iw, "dev", iface, "get", "power_save"])
    m = re.search(r"Power save:\s*(on|off)", out or "", re.I) if rc == 0 else None
    return None if not m else m.group(1).lower() == "on"


def services_active(units: Sequence[str], runner: PowerRunner = pt_run) -> dict[str, bool] | None:
    """{unit: True/False} from one `systemctl is-active`, or None when systemctl is not there."""
    if not units:
        return {}
    rc, out = runner(["systemctl", "is-active", *units])
    lines = (out or "").split()
    if rc is None or len(lines) != len(units):
        return None
    return {u: s == "active" for u, s in zip(units, lines)}


def read_bluetooth(root: str | Path = "", runner: PowerRunner = pt_run, active: bool | None = None) -> BluetoothReading:
    """{'adapter': bool, 'service': True/False/None}."""
    adapter = any(n.startswith("hci") for n in _pt_listdir(root, PT_BLUETOOTH))
    if active is None:
        got = services_active(["bluetooth.service"], runner)
        active = None if got is None else got["bluetooth.service"]
    return {"adapter": adapter, "service": active}


def read_memory(root: str | Path = "") -> MemoryReading | None:
    text = _pt_text(root, PT_MEMINFO)
    if not text:
        return None
    vals = {}
    for line in text.splitlines():
        m = re.match(r"(\w+):\s+(\d+)", line)
        if m:
            vals[m.group(1)] = int(m.group(2))
    mb = lambda k: None if k not in vals else round(vals[k] / 1024)
    return {"total_mb": mb("MemTotal"), "available_mb": mb("MemAvailable"), "swap_total_mb": mb("SwapTotal"),
            "swap_free_mb": mb("SwapFree"), "swappiness": _pt_int(root, PT_SWAPPINESS),
            "usb_autosuspend_s": _pt_int(root, PT_AUTOSUSPEND)}


def read_rails() -> RailStates | None:
    """The four AIO rails, read the same way --status reads them, or None if they cannot be read."""
    try:
        return {name: GpioController.rail_state(pin) for name, pin in GPIO_MAP.items()}
    except Exception:
        return None


def power_report(root: str | Path = "", runner: PowerRunner = pt_run,
                 rails_reader: Callable[[], RailStates | None] | None = read_rails, iw: str | None = None) -> PowerReport:
    """Everything --power-report shows, as plain data. Read only."""
    cpu = read_cpu(root)
    throttled = read_throttled(runner)
    iface = wifi_iface(root)
    units = [u for _, us, _, _ in OPTIONAL_SERVICES for u in us]
    states = services_active(units + ["bluetooth.service"], runner)
    running = None
    if states is not None:
        running = [{"name": n, "what": what, "command": cmd} for n, us, what, cmd in OPTIONAL_SERVICES
                   if any(states.get(u) for u in us)]
    report: PowerReport = {
        "cpu": cpu,
        "temperature_c": read_temperature(root, runner),
        "rp1_temperature_c": read_rp1_temperature(root),
        "throttled": None if throttled is None else hex(throttled),
        "throttle_flags": decode_throttled(throttled),
        "battery": read_battery(root),
        "backlight": read_backlight(root),
        "wifi": {"iface": iface, "power_save": read_wifi_powersave(iface, runner, iw)},
        "bluetooth": read_bluetooth(root, runner, None if states is None else states.get("bluetooth.service")),
        "rails": rails_reader() if rails_reader else None,
        "memory": read_memory(root),
        "services": running,
    }
    report["profile"] = match_profile(report)
    report["findings"] = power_findings(report)
    return report


def _mhz(khz: int | None) -> str:
    return PT_NA if khz is None else f"{khz // 1000} MHz"


def _na(value: object, fmt: str = "{}") -> str:
    return PT_NA if value is None else fmt.format(value)


def power_findings(report: PowerReport) -> list[str]:
    """Plain suggestions about what is costing battery or performance right now. Never an action."""
    out = []
    cpu = report.get("cpu") or {}
    bat = report.get("battery") or {}
    on_battery = bat.get("on_battery") is True
    flags = {f["key"]: f["set"] for f in report.get("throttle_flags") or []}
    if flags.get("under-voltage now"):
        out.append("The supply is too weak right now (under-voltage). Use a stronger charger or a shorter cable, "
                   "or check the battery contacts.")
    elif flags.get("under-voltage has happened"):
        out.append("Under-voltage has happened since boot. If it keeps happening, try a stronger charger or check "
                   "the battery contacts.")
    if flags.get("throttled now") or flags.get("frequency capped now"):
        out.append("The firmware is holding the CPU back right now. Check the temperature and the supply.")
    elif flags.get("throttled has happened") or flags.get("frequency capped has happened"):
        out.append("The CPU has been throttled or capped since boot, so benchmarks may read low. A cooler case or "
                   "the battery profile reduces it.")
    temp = report.get("temperature_c")
    if temp is not None and temp >= 80:
        out.append(f"The CPU is hot ({temp:.0f} C). It will slow itself down; the battery or balanced profile "
                   "runs cooler.")
    if on_battery and cpu.get("governor") == "performance":
        out.append("The CPU governor is 'performance' on battery: it holds the top frequency and costs battery. "
                   "'aiov2_ctl --power-profile balanced' saves power.")
    if cpu.get("max_khz") and cpu.get("hw_max_khz") and cpu["max_khz"] < cpu["hw_max_khz"]:
        out.append(f"The CPU is limited to {_mhz(cpu['max_khz'])} of {_mhz(cpu['hw_max_khz'])}. That saves "
                   "power but costs speed; a profile puts the full range back.")
    wifi = report.get("wifi") or {}
    if on_battery and wifi.get("power_save") is False:
        out.append(f"Wi-Fi power save is off on {wifi.get('iface')}. On battery the battery profile turns it on.")
    light = report.get("backlight") or {}
    if on_battery and light.get("max") and light.get("level") == light["max"]:
        out.append("The screen is at full brightness on battery. A step or two down saves noticeable power.")
    bt = report.get("bluetooth") or {}
    if on_battery and bt.get("service"):
        out.append("Bluetooth is on. If you are not using it, 'sudo systemctl stop bluetooth' saves a little.")
    rails = report.get("rails") or {}
    on_rails = [r for r, s in rails.items() if s == "on"]
    if on_battery and on_rails:
        out.append(f"These AIO rails are on and draw power: {', '.join(on_rails)}. Turn them off when you are "
                   "not using them.")
    services = report.get("services") or []
    if len(services) == 1:
        out.append(f"{services[0]['name']} is running and nothing in AIO v2 needs it. It costs memory and some "
                   "power. The list above has the command to stop it.")
    elif services:
        out.append(f"{len(services)} optional services are running: {', '.join(s['name'] for s in services)}. "
                   "They cost memory and some power. The list above has the command to stop each.")
    if bat.get("wear_percent") is not None and bat["wear_percent"] >= 20:
        out.append(f"The battery holds {100 - bat['wear_percent']}% of its design capacity. Run times will be "
                   "shorter than when it was new.")
    mem = report.get("memory") or {}
    if mem.get("total_mb") and mem.get("available_mb") is not None and mem["available_mb"] < mem["total_mb"] * 0.1:
        out.append("Less than a tenth of the memory is free, so the system may be swapping and feel slow.")
    if not out:
        out.append("Nothing obvious is costing battery or performance right now.")
    return out


class ProfilePlan(TypedDict):
    governor: str
    min_khz: int
    max_khz: int
    wifi_power_save: bool | None


ProfileResult = tuple[int, list[str], list[str]]  # exit code, changes, problems
PowerSource = Literal["charging", "battery"]


def profile_plan(name: str, cpu: CpuReading, wifi_present: bool = False) -> tuple[ProfilePlan, None] | tuple[None, str]:
    """(settings, error). settings: governor, min_khz, max_khz and wifi_power_save (on for battery, off for the
    others, None on a unit where it cannot be read or set, which is then left alone)."""
    if name not in POWER_PROFILES:
        return None, f"Unknown profile '{name}'. Use one of: {', '.join(POWER_PROFILES)}."
    govs = (cpu or {}).get("governors") or []
    if not govs or not (cpu or {}).get("policies"):
        return None, f"CPU frequency control is {PT_NA}."
    if name == "performance":
        gov = "performance"
    elif name == "battery":
        gov = "powersave"
    else:
        gov = "ondemand" if "ondemand" in govs else "schedutil" if "schedutil" in govs else None
    if gov not in govs:
        return None, (f"This unit has no '{gov or 'ondemand or schedutil'}' CPU governor (it has: "
                      f"{', '.join(govs)}). Nothing was changed.")
    if cpu.get("hw_min_khz") is None or cpu.get("hw_max_khz") is None:
        return None, f"The CPU frequency range is {PT_NA}. Nothing was changed."
    return {"governor": gov, "min_khz": cpu["hw_min_khz"], "max_khz": cpu["hw_max_khz"],
            "wifi_power_save": (name == "battery") if wifi_present else None}, None


def profile_differences(name: str, report: ProfileReadings) -> list[str]:
    """What in the current state differs from a profile, as plain lines ([] means it matches)."""
    cpu = report.get("cpu") or {}
    wifi = report.get("wifi") or {}
    # Wi-Fi power save only counts where it can be read; otherwise the profile is judged on the CPU alone.
    plan, err = profile_plan(name, cpu, wifi.get("power_save") is not None)
    if err:
        return [err]
    diffs = []
    if cpu.get("governor") != plan["governor"]:
        diffs.append(f"governor is {cpu.get('governor') or PT_NA}, {name} uses {plan['governor']}")
    if cpu.get("min_khz") != plan["min_khz"]:
        diffs.append(f"lowest frequency is {_mhz(cpu.get('min_khz'))}, {name} uses {_mhz(plan['min_khz'])}")
    if cpu.get("max_khz") != plan["max_khz"]:
        diffs.append(f"highest frequency is {_mhz(cpu.get('max_khz'))}, {name} uses {_mhz(plan['max_khz'])}")
    want = plan["wifi_power_save"]
    if want is not None and wifi.get("power_save") is not want:
        diffs.append(f"Wi-Fi power save is {_pt_on_off(wifi.get('power_save'))}, {name} turns it "
                     f"{'on' if want else 'off'}")
    return diffs


def match_profile(report: ProfileReadings) -> ProfileMatch:
    """{'name': profile or 'custom' or None, 'differs': [...]} for the current state."""
    cpu = report.get("cpu") or {}
    if not cpu.get("governors") or not cpu.get("policies"):
        return {"name": None, "differs": [f"CPU frequency control is {PT_NA}"]}
    for name in POWER_PROFILES:
        if not profile_differences(name, report):
            return {"name": name, "differs": []}
    closest = {"performance": "performance", "powersave": "battery"}.get(cpu.get("governor"), "balanced")
    return {"name": "custom", "closest": closest, "differs": profile_differences(closest, report)}


def _pt_write(path: str | Path, text: str) -> None:
    Path(path).write_text(text)


def apply_profile(name: str, root: str | Path = "", runner: PowerRunner = pt_run,
                  writer: Callable[[str, str], None] = _pt_write, iw: str | None = None) -> ProfileResult:
    """Apply a profile now. (code, changed lines, problems). Only the CPU policy and Wi-Fi power save are touched."""
    cpu = read_cpu(root)
    iface = wifi_iface(root)
    iw = iw or iw_path()
    wifi_now = read_wifi_powersave(iface, runner, iw)
    plan, err = profile_plan(name, cpu, wifi_now is not None)
    if err:
        return 1, [], [err]
    changed, problems = [], []
    for policy in cpu["policies"]:
        base = f"{PT_CPUFREQ}/{policy}"
        # Widen first (max up, then min down), so no write is refused for crossing the other limit.
        for key, value in (("scaling_governor", plan["governor"]), ("scaling_max_freq", str(plan["max_khz"])),
                           ("scaling_min_freq", str(plan["min_khz"]))):
            path = _pt_path(root, f"{base}/{key}")
            before = _pt_text(root, f"{base}/{key}")
            if before == value:
                continue
            try:
                writer(str(path), value)
                changed.append(f"{policy} {key}: {before} -> {value}")
            except OSError as e:
                problems.append(f"Could not set {policy} {key} to {value}: {e.strerror or e}")
    want = plan["wifi_power_save"]
    if want is None:
        changed.append("Left alone: Wi-Fi power save (" + ("no Wi-Fi" if not iface else "iw cannot read it" if iw
                                                            else "iw is not installed") + " on this unit).")
    elif wifi_now is not want:
        word = "on" if want else "off"
        rc, _ = runner([iw, "dev", iface, "set", "power_save", word])
        if rc == 0:
            changed.append(f"Wi-Fi power save on {iface}: {_pt_on_off(wifi_now)} -> {word}")
        else:
            problems.append(f"Could not turn Wi-Fi power save {word} for {iface}.")
    return (1 if problems else 0), changed, problems


def _pt_on_off(value: bool | None) -> str:
    return PT_NA if value is None else ("on" if value else "off")


def power_report_text(report: PowerReport) -> list[str]:
    """The report as plain text lines, for the terminal and the app's Copy report."""
    cpu, bat = report.get("cpu") or {}, report.get("battery") or {}
    L = ["AIO v2 power report", "==================="]
    L.append("CPU")
    L.append(f"  Governor:            {_na(cpu.get('governor'))}")
    L.append(f"  Available governors: {' '.join(cpu.get('governors') or []) or PT_NA}")
    L.append(f"  Frequency now:       {_mhz(cpu.get('cur_khz'))}")
    L.append(f"  Allowed range:       {_mhz(cpu.get('min_khz'))} to {_mhz(cpu.get('max_khz'))}")
    L.append(f"  Hardware range:      {_mhz(cpu.get('hw_min_khz'))} to {_mhz(cpu.get('hw_max_khz'))}")
    L.append(f"  Cores:               {_na(cpu.get('cores'))}")
    prof = report.get("profile") or {}
    L.append(f"  Profile:             {prof.get('name') or PT_NA}"
             + (f" ({'; '.join(prof['differs'])})" if prof.get("name") == "custom" and prof.get("differs") else ""))
    L.append(f"Temperature:           {_na(report.get('temperature_c'), '{:.1f} C')}")
    if report.get("rp1_temperature_c") is not None:
        L.append(f"RP1 chip temperature:  {report['rp1_temperature_c']:.1f} C")
    L.append(f"Firmware throttle:     {_na(report.get('throttled'))}")
    for f in report.get("throttle_flags") or []:
        L.append(f"  {'YES' if f['set'] else 'no ':<4}{f['text']}")
    L.append("Battery and charger")
    if not bat.get("present"):
        L.append(f"  Battery:             {PT_NA}")
    else:
        L.append(f"  Charge:              {_na(bat.get('percent'), '{}%')}")
        L.append(f"  Status:              {_na(bat.get('status'))}")
        L.append(f"  Voltage:             {_na(bat.get('volts'), '{:.2f} V')}")
        L.append(f"  Current:             {amps_text(bat)}")
        L.append(f"  Power:               {_na(bat.get('watts'), '{:.2f} W')}")
        L.append(f"  Health:              {_na(bat.get('health'))}")
        L.append(f"  Charge current limit:{_na(bat.get('charge_limit_a'), ' {:.2f} A')}"
                 + (f" (most {bat['charge_limit_max_a']:.2f} A)" if bat.get("charge_limit_max_a") else ""))
        cap = (f"{bat['full_wh']:.1f} Wh of {bat['design_wh']:.1f} Wh design, {bat['wear_percent']}% worn"
               if bat.get("wear_percent") is not None else PT_NA)
        L.append(f"  Capacity:            {cap}")
    charger = bat.get("charger_online")
    L.append(f"  Charger connected:   {PT_NA if charger is None else ('yes' if charger else 'no')}")
    L.append(f"  Input current limit: {input_limit_text(bat)}")
    light = report.get("backlight")
    L.append(f"Display brightness:    {PT_NA if not light else str(light['level']) + ' of ' + _na(light.get('max'))}")
    wifi = report.get("wifi") or {}
    L.append(f"Wi-Fi power save:      {_pt_on_off(wifi.get('power_save'))}"
             + (f" ({wifi['iface']})" if wifi.get("iface") else ""))
    bt = report.get("bluetooth") or {}
    L.append(f"Bluetooth:             {_pt_on_off(bt.get('service'))}"
             + ("" if bt.get("adapter") else " (no adapter found)"))
    rails = report.get("rails")
    L.append(f"AIO rails:             {PT_NA if not rails else '  '.join(f'{k} {v}' for k, v in rails.items())}")
    mem = report.get("memory") or {}
    if mem.get("total_mb") is None:
        L.append(f"Memory:                {PT_NA}")
    else:
        L.append(f"Memory:                {_na(mem.get('available_mb'))} MB free of {mem['total_mb']} MB")
        swap = (f"{mem['swap_total_mb'] - mem['swap_free_mb']} MB used of {mem['swap_total_mb']} MB"
                if mem.get("swap_total_mb") is not None and mem.get("swap_free_mb") is not None else PT_NA)
        L.append(f"Swap:                  {swap}, swappiness {_na(mem.get('swappiness'))}")
        L.append(f"USB autosuspend:       {_na(mem.get('usb_autosuspend_s'), '{} s')}")
    L.append("Optional services running")
    services = report.get("services")
    if services is None:
        L.append(f"  {PT_NA} (no systemctl)")
    elif not services:
        L.append("  none of the usual optional ones")
    for s in services or []:
        L.append(f"  {s['name']}: {s['what']}")
        L.append(f"    to stop and disable: {s['command']}")
    L.append("Findings (suggestions only, nothing has been changed)")
    for line in report.get("findings") or []:
        L.append(f"  - {line}")
    return L


def power_report_command(args: Sequence[str], report_fn: Callable[[], PowerReport] = power_report) -> int:
    report = report_fn()
    if "--json" in args:
        print(json.dumps(report, indent=2))
    else:
        print("\n".join(power_report_text(report)))
    return 0


def power_profile_command(args: Sequence[str], euid: int | None = None,
                          report_fn: Callable[[], ProfileReadings] | None = None,
                          apply_fn: Callable[[str], ProfileResult] = apply_profile,
                          rule_path: str | Path | None = None, last_path: str | Path | None = None,
                          source_fn: Callable[[], PowerSource | None] | None = None) -> int:
    args = list(args)
    by = "hand"
    if "--by" in args:
        at = args.index("--by")
        by = args[at + 1] if at + 1 < len(args) else ""
        del args[at:at + 2]
    what = (args[0].lower() if args else "status")
    if what not in ("status",) + POWER_PROFILES or by not in ("hand", "rule") or len(args) > 1:
        print("Usage: aiov2_ctl --power-profile [status|performance|balanced|battery]")
        return 1
    if what == "status":
        prof = match_profile((report_fn or power_report_light)())
        if prof["name"] is None:
            print("Profile: " + "; ".join(prof["differs"]))
        elif prof["name"] == "custom":
            print(f"Profile: custom (closest is {prof['closest']}: " + "; ".join(prof["differs"]) + ")")
        else:
            print(f"Profile: {prof['name']}")
        rule = read_power_auto(rule_path)
        print(f"Automatic rule: {'on' if rule['enabled'] else 'off'} (on battery {rule['battery']}, "
              f"on charge {rule['charging']}; see aiov2_ctl --power-auto status)")
        return 0
    euid = os.geteuid() if euid is None else euid
    if euid != 0:
        print("This command requires sudo.")
        print(f"Run: sudo aiov2_ctl --power-profile {what}")
        return 1
    code, changed, problems = apply_fn(what)
    recorded = code != 0 or write_power_last(what, by, (source_fn or read_power_source)(),
                                            last_path or POWER_LAST_PATH)
    for line in changed:
        print(line if line.startswith("Left alone:") else "Changed: " + line)
    if not [c for c in changed if not c.startswith("Left alone:")] and not problems:
        print(f"Already on the {what} profile; nothing changed.")
    for line in problems:
        print("Problem: " + line)
    print(("Applied the " + what + " profile. " if code == 0 else "The profile was not fully applied. ")
          + PROFILE_NOT_KEPT)
    if not recorded:
        print(POWER_RECORD_FAILURE, file=sys.stderr)
        return 1
    return code


# ---- benchmark

BENCH_WORK = 45_000_000          # loop steps per core: about five seconds on a Pi 5 at 2.4 GHz
BENCH_MEM_MB = 64
BENCH_MEM_ROUNDS = 64
BENCH_DISK_MB = 128
BENCH_DISK_MIN_FREE = 1 << 30
BENCH_HISTORY_KEEP = 50
BENCH_TESTS = ("cpu", "memory", "disk")


class BenchmarkContext(TypedDict):
    temperature_c: float | None
    cur_khz: int | None
    governor: str | None
    throttled: str | None
    battery_watts: float | None


class BenchmarkResult(TypedDict, total=False):
    """Each test adds its own readings, or a reason for skipping or failing."""
    before: BenchmarkContext
    after: BenchmarkContext
    error: str
    skipped: str
    work: int
    cores: int
    single_seconds: float
    multi_seconds: float
    single_score: float | None
    multi_score: float | None
    openssl_sha256_mb_s: float | None
    mb: int
    rounds: int
    seconds: float
    copy_gb_s: float | None
    folder: str
    write_seconds: float
    read_seconds: float
    write_mb_s: float | None
    read_mb_s: float | None
    cache_dropped: bool
    read_note: str


class BenchmarkEntry(TypedDict):
    time: int
    profile: str | None
    tests: dict[str, BenchmarkResult]


class BenchmarkRunner(Protocol):
    def __call__(self, which: str, *, folder: str | None, progress: Callable[[str], None]) -> BenchmarkEntry: ...


def bench_work(n: int) -> int:
    """The fixed CPU workload: integer sums and remainders, the same on every unit."""
    s = 0
    for i in range(n):
        s = (s + i * i) % 1000003
    return s


def bench_state_dir(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    base = env.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return str(Path(base) / "aiov2_ctl")


def bench_cache_dir(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")


def bench_context(root: str | Path = "", runner: PowerRunner = pt_run) -> BenchmarkContext:
    """What the device was doing at one moment: for the before and after of each test."""
    cpu = read_cpu(root)
    bat = read_battery(root)
    flags = read_throttled(runner)
    return {"temperature_c": read_temperature(root, runner), "cur_khz": cpu.get("cur_khz"),
            "governor": cpu.get("governor"), "throttled": None if flags is None else hex(flags),
            "battery_watts": bat.get("watts") if bat.get("on_battery") else None}


def parse_openssl_speed(text: str | None) -> float | None:
    """sha256 throughput in MB/s at the largest block size from `openssl speed`, or None."""
    for line in (text or "").splitlines():
        if line.startswith("sha256"):
            vals = re.findall(r"([0-9.]+)k", line)
            if vals:
                return round(float(vals[-1]) / 1000.0, 1)
    return None


def bench_cpu(work: int = BENCH_WORK, cores: int | None = None, clock: Callable[[], float] = time.monotonic,
              runner: Callable[[list[str], int], tuple[int | None, str]] = pt_run,
              which: Callable[[str], str | None] = shutil.which) -> BenchmarkResult:
    import multiprocessing
    cores = cores or os.cpu_count() or 1
    t = clock()
    bench_work(work)
    single = clock() - t
    t = clock()
    with multiprocessing.Pool(cores) as pool:
        pool.map(bench_work, [work] * cores)
    multi = clock() - t
    out: BenchmarkResult = {
        "work": work, "cores": cores,
        "single_seconds": round(single, 2), "single_score": round(work / single / 1e6, 2) if single > 0 else None,
        "multi_seconds": round(multi, 2),
        "multi_score": round(work * cores / multi / 1e6, 2) if multi > 0 else None,
        "openssl_sha256_mb_s": None,
    }
    if which("openssl"):
        rc, text = runner(["openssl", "speed", "-seconds", "3", "sha256"], 60)
        out["openssl_sha256_mb_s"] = parse_openssl_speed(text) if rc == 0 else None
    return out


def bench_memory(mb: int = BENCH_MEM_MB, rounds: int = BENCH_MEM_ROUNDS,
                 clock: Callable[[], float] = time.monotonic) -> BenchmarkResult:
    src = bytearray(mb << 20)
    dst = bytearray(mb << 20)
    t = clock()
    for _ in range(rounds):
        dst[:] = src
    took = clock() - t
    return {"mb": mb, "rounds": rounds, "seconds": round(took, 3),
            "copy_gb_s": round(mb * rounds / 1024.0 / took, 2) if took > 0 else None}


MEMORY_FILESYSTEMS = ("tmpfs", "ramfs")


def folder_fs_type(folder: str | Path, mounts_path: str | Path = "/proc/mounts") -> str | None:
    """The file system type of the mount `folder` is on (the longest mount point that contains it), or None."""
    try:
        # Filenames need not be UTF-8. Only LF separates entries, even if a
        # filename contains other whitespace such as a non-breaking space.
        lines = Path(mounts_path).read_bytes().split(b"\n")
    except OSError:
        return None
    try:
        path = str(Path(folder).resolve(strict=False))
    except (OSError, RuntimeError):
        # Older pathlib raises on link loops even in non-strict mode.
        path = os.path.realpath(folder)
    best, kind = "", None
    for line in lines:
        parts = re.split(rb"[ \t]+", line.strip(b" \t"), maxsplit=3)
        if len(parts) < 3:
            continue
        # Decode kernel mount escapes exactly once. A quoted backslash
        # followed by the digits 040 is a literal filename, not a space.
        point = os.fsdecode(re.sub(rb"\\([0-3][0-7]{2})", lambda m: bytes([int(m[1], 8)]), parts[1]))
        inside = path == point or path.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best):
            best, kind = point, os.fsdecode(parts[2])
    return kind


def bench_disk(folder: str, mb: int = BENCH_DISK_MB, clock: Callable[[], float] = time.monotonic,
               free: int | None = None, mounts_path: str | Path = "/proc/mounts",
               memory_backed: bool | None = None) -> BenchmarkResult:
    """Sequential write (fsync included in the time) then read of a temp file in `folder`, always deleted.
    `memory_backed` overrides the tmpfs/ramfs detection: None (the default) detects it from /proc/mounts,
    a bool forces it. The tests force it so they do not depend on where the temp dir happens to live."""
    try:
        if not folder:
            raise FileNotFoundError(2, os.strerror(2), folder)
        Path(folder).mkdir(parents=True, exist_ok=True)
        space = shutil.disk_usage(folder).free if free is None else free
    except OSError as e:
        return {"skipped": f"Cannot use {folder}: {e.strerror or e}"}
    fs_type = folder_fs_type(folder, mounts_path)
    in_memory = (fs_type in MEMORY_FILESYSTEMS) if memory_backed is None else bool(memory_backed)
    if in_memory:
        where = fs_type if fs_type in MEMORY_FILESYSTEMS else "tmpfs"
        return {"skipped": f"{folder} is in memory ({where}), so this would not be a "
                           "disk speed. Pick a folder on the card or drive with --dir."}
    if space < BENCH_DISK_MIN_FREE:
        return {"skipped": f"Less than 1 GB free in {folder}, so the disk test was skipped."}
    fd, path = tempfile.mkstemp(prefix="aiov2-bench-", dir=folder)
    chunk = os.urandom(1 << 20)
    try:
        t = clock()
        for _ in range(mb):
            os.write(fd, chunk)
        os.fsync(fd)
        write_s = clock() - t
        dropped = False
        if hasattr(os, "posix_fadvise"):          # ask the kernel to forget the file, so the read hits the disk
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                dropped = True
            except OSError:
                pass
        os.close(fd)
        fd = None
        t = clock()
        with Path(path).open("rb", buffering=0) as f:
            while f.read(1 << 20):
                pass
        read_s = clock() - t
    finally:
        if fd is not None:
            os.close(fd)
        try:
            Path(path).unlink()
        except OSError:
            pass
    return {"folder": folder, "mb": mb, "write_seconds": round(write_s, 2), "read_seconds": round(read_s, 2),
            "write_mb_s": round(mb / write_s, 1) if write_s > 0 else None,
            "read_mb_s": round(mb / read_s, 1) if read_s > 0 else None,
            "cache_dropped": dropped,
            "read_note": ("The file was dropped from the page cache before reading, so the read should be the "
                          "disk's, though the kernel may still keep some of it." if dropped else
                          "The read may come partly from memory (the page cache), so it can read high.")}


def run_benchmark(which: str = "all", folder: str | None = None, root: str | Path = "", runner: PowerRunner = pt_run,
                  progress: Callable[[str], None] | None = None,
                  tests: Mapping[str, Callable[[], BenchmarkResult]] | None = None,
                  now: Callable[[], float] = time.time) -> BenchmarkEntry:
    """Run the chosen tests, each wrapped in a before/after reading. Returns one history entry."""
    tests = tests or {"cpu": bench_cpu, "memory": bench_memory,
                      "disk": lambda: bench_disk(folder or bench_cache_dir())}
    names = BENCH_TESTS if which == "all" else (which,)
    entry: BenchmarkEntry = {
        "time": round(now()),
        "profile": match_profile(power_report_light(root, runner)).get("name"),
        "tests": {},
    }
    for name in names:
        if progress:
            progress(f"Running {name}...")
        before = bench_context(root, runner)
        try:
            result = tests[name]()
        except Exception as e:
            result = {"error": str(e)}
        result["before"] = before
        result["after"] = bench_context(root, runner)
        entry["tests"][name] = result
    return entry


def power_report_light(root: str | Path = "", runner: PowerRunner = pt_run) -> ProfileReadings:
    """Just what the profile match needs: no services, no rails."""
    iface = wifi_iface(root)
    return {"cpu": read_cpu(root), "wifi": {"iface": iface, "power_save": read_wifi_powersave(iface, runner)}}


def bench_history_path(environ: Mapping[str, str] | None = None) -> str:
    return str(Path(bench_state_dir(environ)) / "benchmark.jsonl")


def _bench_rows(raw: bytes) -> tuple[list[dict[str, Any]], int]:
    rows = []
    skipped = 0
    for line in raw.splitlines():
        try:
            row = json.loads(line)
            if (not isinstance(row, dict) or type(row.get("time")) not in (int, float)
                    or not isinstance(row.get("tests", {}), dict)
                    or not all(isinstance(result, dict) for result in row.get("tests", {}).values())):
                raise ValueError("invalid benchmark entry")
            json.dumps(row, allow_nan=False)
            # Validate fields used in the text report before exposing a partial record.
            bench_entry_text(row)
        except (ValueError, TypeError, AttributeError, OverflowError, OSError, RecursionError, KeyError):
            skipped += 1
        else:
            rows.append(row)
    if skipped:
        print(f"Skipped {skipped} damaged benchmark record(s).", file=sys.stderr)
    return rows, skipped


def _history_bytes(path: str | Path) -> bytes:
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return b""


def load_bench_history(path: str | Path) -> list[dict[str, Any]]:
    return _bench_rows(_history_bytes(path))[0]


def save_bench_entry(path: str | Path, entry: Mapping[str, object],
                     keep: int = BENCH_HISTORY_KEEP) -> list[Mapping[str, object]]:
    from .install import _atomic_write
    raw = _history_bytes(path)
    valid, skipped = _bench_rows(raw)
    rows: list[Mapping[str, object]] = (valid + [entry])[-keep:]
    text = "".join(json.dumps(row, allow_nan=False) + "\n" for row in rows)
    if skipped:
        _atomic_write(str(path) + ".corrupt", raw, mode=0o600, binary=True, strict_sync=True)
    _atomic_write(path, text, mode=0o600, strict_sync=True)
    return rows


def _ctx_text(c: BenchmarkContext) -> str:
    return (f"{_na(c.get('temperature_c'), '{:.1f} C')}, {_mhz(c.get('cur_khz'))}, {_na(c.get('governor'))}, "
            f"throttle {_na(c.get('throttled'))}"
            + (f", {c['battery_watts']:.2f} W from battery" if c.get("battery_watts") is not None else ""))


def bench_entry_text(entry: Mapping[str, Any]) -> list[str]:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.get("time") or 0))
    L = [f"Benchmark {when}, profile {entry.get('profile') or PT_NA}"]
    for name, r in (entry.get("tests") or {}).items():
        if r.get("error"):
            L.append(f"  {name}: failed: {r['error']}")
        elif r.get("skipped"):
            L.append(f"  {name}: {r['skipped']}")
        elif name == "cpu":
            L.append(f"  cpu: single core {_na(r.get('single_score'))} (in {r.get('single_seconds')} s), "
                     f"{r.get('cores')} cores {_na(r.get('multi_score'))} (in {r.get('multi_seconds')} s), "
                     "in million loop steps a second, higher is faster")
            L.append(f"       openssl sha256: {_na(r.get('openssl_sha256_mb_s'), '{} MB/s')}")
        elif name == "memory":
            L.append(f"  memory: copy {_na(r.get('copy_gb_s'), '{} GB/s')} (in {r.get('seconds')} s)")
        elif name == "disk":
            L.append(f"  disk: write {_na(r.get('write_mb_s'), '{} MB/s')}, read {_na(r.get('read_mb_s'), '{} MB/s')}"
                     f" ({r.get('mb')} MB in {r.get('folder')})")
            L.append(f"        {r.get('read_note', '')}")
        if r.get("before") and r.get("after"):
            L.append(f"    before: {_ctx_text(r['before'])}")
            L.append(f"    after:  {_ctx_text(r['after'])}")
            if (r["after"].get("throttled") or "0x0") not in ("0x0",) and \
                    int(r["after"]["throttled"], 16) & 0xF:
                L.append("    The device was throttled at the end of this test, so the result is lower than it could be.")
    return L


BENCH_USAGE = "Usage: aiov2_ctl --benchmark [cpu|memory|disk|all|history] [--json] [--dir FOLDER]"


def benchmark_command(args: Sequence[str], history_path: str | Path | None = None,
                      run: BenchmarkRunner = run_benchmark) -> int:
    json_out = "--json" in args
    rest = [x for x in args if x != "--json"]
    folder = None
    if "--dir" in rest:
        at = rest.index("--dir")
        if at + 1 >= len(rest):
            print(BENCH_USAGE)
            return 1
        folder = rest[at + 1]
        del rest[at:at + 2]
    which = (rest[0].lower() if rest else "all")
    if len(rest) > 1 or which not in BENCH_TESTS + ("all", "history"):
        print(BENCH_USAGE)
        return 1
    path = history_path or bench_history_path()
    if which == "history":
        try:
            rows = load_bench_history(path)
        except OSError:
            print("Could not read benchmark history.", file=sys.stderr)
            return 1
        if json_out:
            print(json.dumps(rows, indent=2))
        elif not rows:
            print("No benchmark has been run yet. Run: aiov2_ctl --benchmark")
        else:
            for row in rows:
                print("\n".join(bench_entry_text(row)))
        return 0
    say = lambda text: print(text, file=sys.stderr, flush=True)
    say("The CPU tests take about five seconds each; nothing else should be busy while they run.")
    entry = run(which, folder=folder, progress=say)
    saved = True
    try:
        save_bench_entry(path, entry)
    except (OSError, ValueError, TypeError, RecursionError):
        saved = False
        say(f"Could not confirm saving this run in {path}.")
    if json_out:
        print(json.dumps(dict(entry, history_saved=saved), indent=2))
    else:
        print("\n".join(bench_entry_text(entry)))
    return 1 if not saved or any(r.get("error") for r in entry["tests"].values()) else 0



# ---- automatic profile by power source: --power-auto
#
# The rule lives in the user's config (~/.config/aiov2_ctl/config.json, key "power_auto"). It is applied by the
# tray and the ops app while they run, never by a system service: nothing new starts at boot. Who last set the
# profile is kept in /run (cleared by a reboot, like the profile itself).

class PowerRule(TypedDict):
    enabled: bool
    battery: str
    charging: str


PowerDecision = tuple[Literal["apply"], str, str] | tuple[Literal["none"], str | None, str]


POWER_AUTO_DEFAULT: PowerRule = {"enabled": False, "battery": "battery", "charging": "balanced"}
POWER_LAST_PATH = "/run/aiov2_ctl/power_profile.json"
POWER_AUTO_STEADY = 5.0           # seconds the power source must hold before the rule acts
POWER_AUTO_WHO = ("the tray (aiov2_ctl --gui) or the ops app is running; it is not a system service, "
                  "so nothing applies it at boot or when neither is open.")


def read_power_auto(path: str | Path | None = None) -> PowerRule:
    """The rule, with the defaults filled in for anything missing or wrong."""
    from .config import read_config_object
    rule: PowerRule = POWER_AUTO_DEFAULT.copy()
    try:
        got = read_config_object(path or USER_CONFIG_PATH).get("power_auto")
    except (OSError, ValueError, RecursionError):
        return rule
    if isinstance(got, dict):
        rule["enabled"] = got.get("enabled") is True
        for key in ("battery", "charging"):
            if got.get(key) in POWER_PROFILES:
                rule[key] = got[key]
            elif key in got:
                # Never apply a different profile when an explicit choice is damaged.
                rule["enabled"] = False
    return rule


def write_power_auto(rule: PowerRule, path: str | Path | None = None) -> None:
    """Preserve other preferences. A missing file may be created, an unreadable one needs repair."""
    from .config import read_config_object, _save_config_with_backup
    target = Path(path or USER_CONFIG_PATH)
    try:
        config = read_config_object(target)
    except FileNotFoundError:
        config = {}
    existing = config.get("power_auto", {})
    saved = dict(existing) if isinstance(existing, dict) else {}
    saved.update({k: rule[k] for k in ("enabled", "battery", "charging")})
    config["power_auto"] = saved
    _save_config_with_backup(target, config)


def _save_power_rule(rule: PowerRule, path: str | Path | None) -> bool:
    try:
        write_power_auto(rule, path)
    except (OSError, ValueError, TypeError, RecursionError):
        print("Could not confirm saving the power rule. Check the user configuration and storage.", file=sys.stderr)
        return False
    return True


def read_power_source(root: str | Path = "") -> Literal["charging", "battery"] | None:
    """'charging' when a charger is online, 'battery' when none is, None when this unit cannot tell."""
    online, _, chargers = charger_state(root)
    if online is not None:
        return "charging" if online else "battery"
    # A known input with missing telemetry can be mid-disconnect. Wait for
    # a fresh reading. Only battery-only drivers need the status fallback.
    if chargers:
        return None
    bat = battery_supply(root)
    status = (_pt_text(root, Path(PT_SUPPLIES) / bat / "status") or "").lower() if bat else ""
    if status == "discharging":
        return "battery"
    if status == "charging":
        return "charging"
    return None


def source_text(source: object) -> str:
    return {"charging": "on charge", "battery": "on battery"}.get(source, PT_NA)


POWER_RECORD_FAILURE = "Profile applied, but saving the override state failed. Check automatic switching."


def read_power_last(path: str | Path = POWER_LAST_PATH) -> dict[str, object] | None:
    from .config import _read_config
    return _read_config(path)


def write_power_last(profile: str, by: str, source: PowerSource | None, path: str | Path = POWER_LAST_PATH,
                     now: Callable[[], float] = time.time) -> bool:
    from .install import _atomic_write
    try:
        data = {"profile": profile, "by": by, "source": source, "time": round(now())}
        _atomic_write(path, json.dumps(data), mode=0o644, strict_sync=True)
    except OSError:
        return False
    return True


def power_auto_decision(rule: PowerRule | None, source: str | None, current: str | None,
                        last: Mapping[str, object] | None = None) -> PowerDecision:
    """(action, profile, reason). action is 'apply' or 'none'. Pure: the rule, the power source now, the profile
    now (a name, 'custom' or None) and who last set it ({'by', 'source'} or None)."""
    if not (rule or {}).get("enabled"):
        return "none", None, "The automatic rule is off."
    if source not in ("battery", "charging"):
        return "none", None, "The power source is not known on this unit, so nothing was changed."
    want = rule.get(source)
    if want not in POWER_PROFILES:
        return "none", None, f"No valid profile is set for {source_text(source)}."
    if last and last.get("by") == "hand" and last.get("source") == source:
        return "none", None, (f"{str(last.get('profile') or current).capitalize()} was chosen by hand. The rule takes "
                              "over again when you plug in or unplug.")
    if current == want:
        return "none", want, f"Already on {want}, the profile for {source_text(source)}."
    return "apply", want, f"{source_text(source).capitalize()}: switching to {want}."


class SourceWatch:
    """Debounce for the power source: says a source once it has held for `steady` seconds and differs from the
    last one acted on. The first steady reading counts as a change, so the rule is applied once on start."""

    def __init__(self, steady: float = POWER_AUTO_STEADY) -> None:
        self.steady = steady
        self.seen: PowerSource | None = None
        self.since: float | None = None
        self.acted = object()

    def feed(self, source: PowerSource | None, now: float) -> PowerSource | None:
        if source != self.seen:
            self.seen, self.since = source, now
            return None
        if source is None or now - self.since < self.steady or source == self.acted:
            return None
        self.acted = source
        return source


def power_auto_status(rule: PowerRule, source: PowerSource | None, profile: ProfileMatch | None,
                      last: Mapping[str, object] | None) -> list[str]:
    """The lines of --power-auto status (and the app's Automatically block), all plain words."""
    L = [f"Automatic rule:   {'on' if rule['enabled'] else 'off'}",
         f"  On battery:     {rule['battery']}",
         f"  On charge:      {rule['charging']}",
         f"Power source now: {source_text(source)}",
         f"Profile now:      {(profile or {}).get('name') or PT_NA}"]
    if last:
        L.append(f"Last set by:      {'the automatic rule' if last.get('by') == 'rule' else 'hand'}"
                 f" ({last.get('profile')}, {source_text(last.get('source'))})")
    else:
        L.append("Last set by:      not known since boot")
    action, _, reason = power_auto_decision(rule, source, (profile or {}).get("name"), last)
    L.append(f"Rule says:        {reason}")
    L.append("The rule is applied while " + POWER_AUTO_WHO)
    return L


def run_privileged_ctl(args: Sequence[str], timeout: float = 60) -> tuple[int, str]:
    """aiov2_ctl through sudo -n (the installed copy, as the password-free rules allow). (code, output)."""
    try:
        r = subprocess.run(["sudo", "-n", INSTALLED_PATH, *args], text=True, capture_output=True, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def power_auto_apply(root: str | Path = "", rule_path: str | Path | None = None,
                     last_path: str | Path = POWER_LAST_PATH, euid: int | None = None,
                     runner: PowerRunner = pt_run, privileged: Callable[[list[str]], tuple[int, str]] = run_privileged_ctl,
                     apply_fn: Callable[[str], ProfileResult] | None = None,
                     source: PowerSource | None = None) -> tuple[int, str]:
    """Apply the rule once. (code, message). Root applies directly; anyone else goes through sudo -n."""
    rule = read_power_auto(rule_path)
    source = read_power_source(root) if source is None else source
    current = match_profile(power_report_light(root, runner)).get("name")
    action, want, reason = power_auto_decision(rule, source, current, read_power_last(last_path))
    if action != "apply":
        return 0, reason
    euid = os.geteuid() if euid is None else euid
    if euid == 0:
        code, changed, problems = (apply_fn or apply_profile)(want)
        if code == 0 and not write_power_last(want, "rule", source, last_path):
            return 1, "\n".join([reason] + changed + problems + [POWER_RECORD_FAILURE])
        return code, "\n".join([reason] + changed + problems)
    code, out = privileged(["--power-profile", want, "--by", "rule"])
    return code, reason + ("" if code == 0 else f" It could not be applied: {out or 'no answer from sudo'}")


POWER_AUTO_USAGE = ("Usage: aiov2_ctl --power-auto status|on|off|apply\n"
                    "       aiov2_ctl --power-auto set battery=<profile> charging=<profile>   (either or both)")


def power_auto_command(args: Sequence[str], rule_path: str | Path | None = None, root: str | Path = "",
                       last_path: str | Path = POWER_LAST_PATH, runner: PowerRunner = pt_run,
                       apply: Callable[[], tuple[int, str]] | None = None) -> int:
    what = args[0].lower() if args else "status"
    rule = read_power_auto(rule_path)
    if what == "status":
        report = power_report_light(root, runner)
        if "--json" in args:
            src = read_power_source(root)
            last = read_power_last(last_path)
            prof = match_profile(report)
            print(json.dumps({"rule": rule, "source": src, "profile": prof, "last": last,
                              "decision": power_auto_decision(rule, src, prof.get("name"), last)}, indent=2))
        else:
            print("\n".join(power_auto_status(rule, read_power_source(root), match_profile(report),
                                              read_power_last(last_path))))
        return 0
    if what in ("on", "off"):
        rule["enabled"] = what == "on"
        if not _save_power_rule(rule, rule_path):
            return 1
        print(f"Automatic rule turned {what}. It is applied while " + POWER_AUTO_WHO)
        return 0
    if what == "set":
        pairs = args[1:]
        if not pairs:
            print(POWER_AUTO_USAGE)
            return 1
        for pair in pairs:
            key, _, value = pair.partition("=")
            if key not in ("battery", "charging") or value not in POWER_PROFILES:
                print(f"Not understood: {pair}")
                print(POWER_AUTO_USAGE)
                return 1
            rule[key] = value
        if not _save_power_rule(rule, rule_path):
            return 1
        print(f"On battery: {rule['battery']}. On charge: {rule['charging']}. "
              f"The rule is {'on' if rule['enabled'] else 'off'}.")
        return 0
    if what == "apply":
        code, message = (apply or power_auto_apply)()
        print(message)
        return code
    print(POWER_AUTO_USAGE)
    return 1
