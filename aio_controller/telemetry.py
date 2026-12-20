from collections.abc import Callable, Sequence
from typing import Any, Literal, TypedDict
from pathlib import Path
from .power import print_firmware_power, charger_state, battery_path, read_throttled
import math
import json
import os
import shutil
import subprocess
import sys
import time
from statistics import mean, median
from .config import AC_SUPPLY, BATTERY_SUPPLY, GPIO_MAP, USER_CONFIG_PATH, load_config, save_config
from .gpio import GpioController, _usb_guard_module


# ==============================
# Telemetry
# ==============================
CapacitySource = Literal["voltage", "gauge"]
GuardLevel = Literal["ok", "low", "critical"]


class PowerSummary(TypedDict, total=False):
    """Older snapshots may omit newer fields such as voltage_min and capacity_gauge."""
    source: Literal["AC", "BAT", "unknown"]
    charger_online: bool | None
    status: str
    capacity: int | None
    capacity_source: CapacitySource
    capacity_gauge: int | None
    energy_full_wh: float | None
    direction: Literal["charging", "discharging", "idle"]
    mode: str
    voltage: float
    voltage_min: float
    ocv: float | None
    current: float
    current_peak: float
    power: float


class TrustedBattery(TypedDict):
    percent: int | None
    estimated: bool
    gauge: int | None
    volts: float | None
    volts_min: float | None
    amps: float
    ocv: float | None
    discharging: bool
    charging: bool
    charger: bool


class GuardEvent(TypedDict):
    kind: str
    title: str
    body: str
    level: str
    offer: str | None
    latched: bool


class Telemetry:
    @staticmethod
    def _read_int(path: str | Path) -> int | None:
        try:
            return int(Path(path).read_text().strip())
        except Exception:
            return None

    @staticmethod
    def ac_online() -> bool | None:
        return charger_state()[0]

    @staticmethod
    def battery_status() -> str | None:
        base = battery_path()
        if not base:
            return None
        try:
            return (Path(base) / "status").read_text().strip()
        except Exception:
            return None

    @staticmethod
    def battery_capacity() -> int | None:
        base = battery_path()
        return Telemetry._read_int(f"{base}/capacity") if base else None

    # Single cell voltage range. The AXP223 gauge on the revised board sometimes
    # returns 1.3 to 1.7 V with 0 A for a moment, so a lone reading is not
    # trusted. Take a few and ignore the ones that cannot be a real cell.
    BATTERY_MIN_V = 2.5
    BATTERY_MAX_V = 4.5
    GAUGE_SAMPLES = 8
    GAUGE_DELAY = 0.05
    GAUGE_SPREAD_V = 0.15
    last_discarded = (0, 0)   # (ignored, taken) from the latest battery_v_i_w()

    @staticmethod
    def battery_v_i_w() -> dict[str, float] | None:
        base = battery_path()
        if not base:
            Telemetry.last_discarded = (0, 0)
            return None
        good = []
        taken = 0
        for n in range(Telemetry.GAUGE_SAMPLES):
            if n:
                time.sleep(Telemetry.GAUGE_DELAY)
            microvolts = Telemetry._read_int(f"{base}/voltage_now")
            microamps = Telemetry._read_int(f"{base}/current_now")
            if microvolts is None or microamps is None:
                continue
            taken += 1
            v, i = microvolts / 1e6, microamps / 1e6
            if Telemetry.BATTERY_MIN_V <= v <= Telemetry.BATTERY_MAX_V:
                good.append((v, i))

        # The glitch only ever reads low, and on the board it ramps through
        # everything between about 1.3 V and the real value. So trust the
        # highest plausible reading and keep only those close to it for the
        # headline voltage ...
        plausible = list(good)
        if good:
            top = max(g[0] for g in good)
            good = [g for g in good if top - g[0] <= Telemetry.GAUGE_SPREAD_V]

        Telemetry.last_discarded = (taken - len(good), taken)
        if not good:
            return None

        v = median(g[0] for g in good)
        i = median(g[1] for g in good)
        # ... but report the lowest plausible sample as well: a real sag under load dips well below the top,
        # and keeping only the top hid exactly the collapse the battery guard needs to see. The peak draw is
        # the most negative current seen, for the load-aware cut-out floor.
        v_min = min(g[0] for g in plausible)
        i_peak = min(g[1] for g in plausible)
        return {
            "voltage": round(v, 2),
            "voltage_min": round(v_min, 2),
            "current": round(i, 2),      # signed
            "current_peak": round(i_peak, 2),   # signed, the hardest pull
            "power": round(v * i, 2),    # signed
        }

    @staticmethod
    def power_summary() -> PowerSummary | None:
        viw = Telemetry.battery_v_i_w()
        if not viw:
            return None

        ac = Telemetry.ac_online()
        status = Telemetry.battery_status() or "n/a"
        cap = Telemetry.battery_capacity()

        cur = viw["current"]

        if cur > 0.05:
            direction = "charging"
        elif cur < -0.05:
            direction = "discharging"
        else:
            direction = "idle"

        if ac is None:
            mode = "Power source unknown"
        elif ac and direction == "charging":
            mode = "AC powering system + battery"
        elif ac:
            mode = "AC powering system"
        else:
            mode = "Battery powering system"

        # The AXP gauge on this board has been seen stuck at 100% ("full") for a whole hour of discharging at
        # 8 W, with the cell at 3.65 V. A percentage the voltage says cannot be true is not passed on: an
        # estimate from the voltage is given instead, and marked as one.
        gauge = cap
        cap, source = choose_capacity(gauge, viw["voltage"], cur)
        base = battery_path()
        full_wh = Telemetry._read_int(f"{base}/energy_full_design") if base else None

        return {
            # Preserve the conservative policy used by legacy callers. Reports use the observed state.
            "source": "AC" if ac else "BAT",
            "charger_online": ac,
            "status": status,
            "capacity": cap,
            "capacity_source": source,
            "capacity_gauge": gauge,
            "energy_full_wh": round(full_wh / 1e6, 2) if full_wh and full_wh > 0 else None,
            "direction": direction,
            "mode": mode,
            "voltage": viw["voltage"],
            "voltage_min": viw.get("voltage_min", viw["voltage"]),
            "ocv": load_compensated_volts(viw["voltage"], cur),
            "current": round(abs(cur), 2),
            "current_peak": round(abs(viw.get("current_peak", cur)), 2),
            "power": round(abs(viw["power"]), 2),
        }


# Resting voltage of a lithium-ion cell against how full it is. Rough by nature: good to ten percent or so.
CELL_CURVE: tuple[tuple[float, int], ...] = ((3.00, 0), (3.30, 2), (3.50, 6), (3.60, 12), (3.65, 20), (3.70, 30), (3.75, 40), (3.80, 50),
              (3.87, 60), (3.92, 70), (4.00, 80), (4.10, 90), (4.20, 100))
CELL_RESISTANCE: float = 0.10               # ohms, the two-cell pack and its wiring (0.08 to 0.12 seen): sag per amp drawn
GAUGE_TOLERANCE: int = 30                 # percent the gauge may differ from the voltage's story before it is doubted


def percent_from_voltage(volts: float | None, amps: float | None = 0.0,
                         resistance: float | None = None) -> int | None:
    """About how full the cell is, from its voltage. `amps` is positive while charging and negative while
    discharging; the voltage is corrected for the sag (or lift) that current causes. None with no reading."""
    rest = load_compensated_volts(volts, amps, resistance)
    if rest is None:
        return None
    if rest <= CELL_CURVE[0][0]:
        return 0
    for (v0, p0), (v1, p1) in zip(CELL_CURVE, CELL_CURVE[1:]):
        if rest <= v1:
            return int(round(p0 + (p1 - p0) * (rest - v0) / (v1 - v0)))
    return 100


FULL_GAUGE: int = 99                      # a gauge at or above this is saying "full"
FULL_CHARGE_AMPS: float = 0.3               # a battery that really is full takes less charge than this
STUCK_FULL_MAX: int = 95                  # a "full" gauge is not believed on discharge once the voltage says this or less


def gauge_unbelievable(gauge: int | None, estimate: int | None, tolerance: int = GAUGE_TOLERANCE,
                       amps: float | None = 0.0) -> bool:
    """True when the gauge's percentage cannot be right. Two tests. One: it is further from what the voltage
    says than a rough curve can explain. Two: it says full while the battery is still taking a real charging
    current (`amps`, positive while charging). The second is needed because a charger lifts the cell voltage:
    the stuck gauge on this board read 100% at a real 56%, and once on charge the voltage's story rose to
    within the first test's tolerance and the 100% was believed again."""
    if gauge is None or estimate is None:
        return False
    if abs(gauge - estimate) >= tolerance:
        return True
    return gauge >= FULL_GAUGE and isinstance(amps, (int, float)) and amps >= FULL_CHARGE_AMPS and estimate < gauge


def capacity_text(summary: PowerSummary) -> str:
    """The percentage as --status prints it: '45%', or '~45% (estimated ...)' when it is not the gauge's."""
    cap = summary.get("capacity")
    if summary.get("capacity_source") == "voltage":
        return (f"~{cap}% (estimated from the cell voltage; the gauge says {summary.get('capacity_gauge')}%, "
                "which is overridden)")
    return f"{cap}%"


def gauge_warning_text(summary: PowerSummary) -> str:
    """What to say when the gauge cannot be believed, or '' when it can. Two different cases. When the
    percentage shown is already our estimate, the sentence is about the gauge being stuck. Otherwise it is the
    older case of a high percentage on a very low cell, which points at the battery itself."""
    if summary.get("capacity_source") == "voltage":
        return (f"the battery gauge says {summary.get('capacity_gauge')}%, which the cell voltage "
                f"({summary.get('voltage')} V) rules out. The percentage above is worked out from the voltage "
                "instead and is rough, good to about ten percent. The gauge needs calibrating: one full "
                "charge, a full discharge, and a full charge again.")
    if gauge_disagrees(summary):
        return (f"the gauge says {summary.get('capacity')}% but the battery is at {summary.get('voltage')} V. "
                "A full cell reads about 4.2 V, so one cell may be flat or not making contact. "
                "Check the battery before running on battery power.")
    return ""


def gauge_disagrees(summary: PowerSummary) -> bool:
    """True when the reported charge level cannot match the cell voltage."""
    if summary.get("capacity_source") == "voltage":
        return True
    cap, volts = summary.get("capacity"), summary.get("voltage")
    return cap is not None and volts is not None and cap >= 90 and volts < 3.3


# ==============================
# Battery guard: one trusted level, warnings, and an optional safe shutdown
# ==============================
# The gauge on this board has read 98 to 100% for hours while the cell sat at 3.45 V under a 2.8 A load, and
# the unit then ran flat with no warning. Everything here is pure: readings in, decisions out. The tray
# (aiov2_ctl --gui) applies it while the ops app is closed, and the ops app applies it while it is open. There
# is no system service: with neither running, nothing warns and nothing shuts down.
CELL_SAG_MAX_AMPS: float = 4.0              # the load correction is clamped to this current, not to a flat voltage, so a
                                    # real 0.15 ohm pack at 2.8 A is not clipped, while a mad 40 A glitch is
CONFIDENT_FULL_MIN: int = 80             # a "full" gauge is not believed off charge when the voltage says below this
# All the levels below may need tuning per unit: cells, wiring and age differ. The incident this guards
# against: the console froze at 3.45 V raw under a 2.8 A draw, with the gauge still reading 100%, and had to
# be recovered by pulling a cell. "OCV" volts are the load-compensated resting estimate; "raw" volts are what
# the pin reads under load (the lowest plausible sample, where the sag shows).
GUARD_AVERAGE_S: int = 30                # window for the moving average of OCV and for the recent peak current
TICK_GAP_RESET_S: int = 30              # a gap longer than this (sleep, resume, a clock jump) resets every hold
PEAK_CURRENT_HEADROOM_A: float = 0.5       # the predicted sag allows for a little more draw than the recent peak
# Warning levels, on the worse of the trusted percentage and the averaged OCV. The OCV lines are set to bite
# at about the same fullness as the percentage lines do on CELL_CURVE (40% is about 3.75 V, 15% about 3.62 V),
# so neither path lags far behind the other.
WARN_OCV: float = 3.75
WARN_HOLD_S: int = 30
CRITICAL_OCV: float = 3.62
LEVEL_CLEAR_MARGIN_V: float = 0.10         # a level clears only once the figure is this far back above its threshold
BATTERY_LOW_PCT: int = 40               # low also when the trusted percentage is at or below this ...
BATTERY_CRITICAL_PCT: int = 15          # ... and critical at or below this
PCT_CLEAR_MARGIN: int = 5
# About to cut out, on the RAW voltage, whatever any percentage says. The floor rises with the load, because
# the cell sags further the harder it is pushed and the freeze struck at a raw voltage that looked fine at
# rest. FREEZE_FLOOR_V is the predicted-sag trip: if the cell is predicted to dip below it at the recent peak
# current, the unit is treated as about to cut out even while the voltage still looks acceptable now.
FREEZE_FLOOR_V: float = 3.55
CUTOUT_RAW_LOW_LOAD_V: float = 3.40        # raw floor at or below CUTOUT_LOW_LOAD_A of draw ...
CUTOUT_LOW_LOAD_A: float = 1.0
CUTOUT_RAW_HIGH_LOAD_V: float = 3.55       # ... rising to this at or above CUTOUT_HIGH_LOAD_A of draw
CUTOUT_HIGH_LOAD_A: float = 2.0
CUTOUT_NOW_V: float = 3.30                 # under this, or on the Pi's under-voltage flag, it is immediate
CUTOUT_HOLD_S: int = 10
CUTOUT_CLEAR_V: float = 3.65               # the cut-out state clears only above this raw voltage (or a real charger)
COLLAPSE_DROP_V: float = 0.10             # a fall this big between ticks while the draw rises counts as collapsing
CHARGER_CONFIRM_TICKS: int = 3          # a charger counts as connected only after this many non-discharging reads
SYNC_MIN_INTERVAL_S: int = 30            # the default periodic card sync at critical/cut-out, no faster than this
SAFE_SHUTDOWN_COUNTDOWN_S: int = 25      # short: at this point the cell is nearly gone
SAFE_SHUTDOWN_IMMEDIATE_V: float = 3.30    # under this raw voltage the countdown is skipped
SAFE_SHUTDOWN_SNOOZE_S: int = 600        # an explicit Cancel holds the shutdown off this long
SAFE_SHUTDOWN_BOOT_GRACE_S: int = 180    # never acts this soon after boot
SAFE_SHUTDOWN_KEY = "battery_safe_shutdown"
LOAD_SHED_KEY = "battery_load_shed"  # part of the opt-in shutdown: SDR rail off, screen dim, governor powersave
GUARD_APPLIED_BY = ("the tray (aiov2_ctl --gui) while the ops app is closed, and the ops app while it is open; "
                    "there is no system service, so with neither running nothing is applied")
GUARD_RANK: dict[GuardLevel, int] = {"ok": 0, "low": 1, "critical": 2}


RESISTANCE_KEY = "cell_resistance"   # the measured pack resistance from --battery-guard calibrate, when set
RESISTANCE_MIN: float = 0.02                # a measured R outside this range is not believed
RESISTANCE_MAX: float = 0.50
_active_resistance: list[float] = [CELL_RESISTANCE]   # the R in use: the default until apply_configured_resistance() runs


def active_resistance() -> float:
    return _active_resistance[0]


def load_compensated_volts(volts: float | None, amps: float | None = 0.0,
                           resistance: float | None = None) -> float | None:
    """The cell's estimated resting (open circuit) voltage: the measured volts plus the sag the current causes.
    `amps` is negative while discharging, so a draw raises the figure and a charge lowers it. The current, not
    the voltage, is clamped (to CELL_SAG_MAX_AMPS), so a genuine high-resistance pack is not clipped but a wild
    current reading cannot invent a huge swing. With no `resistance` the active one (configured or default) is
    used. None with no reading."""
    if not isinstance(volts, (int, float)) or isinstance(volts, bool) or volts <= 0:
        return None
    resistance = _active_resistance[0] if resistance is None else resistance
    amps = amps if isinstance(amps, (int, float)) and not isinstance(amps, bool) else 0.0
    amps = max(-CELL_SAG_MAX_AMPS, min(CELL_SAG_MAX_AMPS, amps))
    return round(volts - amps * resistance, 3)


GuardConfigLoader = Callable[[], dict[str, object]]
GuardPath = str | Path
GuardRunner = Callable[..., subprocess.CompletedProcess[str]]
CalibrationResult = tuple[float | None, dict[str, object]]


class BrownoutItem(TypedDict):
    item: str
    state: str
    risk: bool
    fix: str


class BrownoutReport(TypedDict):
    items: list[BrownoutItem]
    risks: int
    summary: str
    applied: bool


def read_resistance(load: GuardConfigLoader | None = None) -> float:
    """The measured pack resistance from the config, or the default when unset or out of range. Reads through
    load_config, so a value stored under sudo (the shared config) is seen by later non-root runs too."""
    try:
        config = (load or load_config)()
        r = config.get(RESISTANCE_KEY) if isinstance(config, dict) else None
    except (OSError, ValueError, AttributeError, RecursionError):
        return CELL_RESISTANCE
    if isinstance(r, bool) or not isinstance(r, (int, float)):
        return CELL_RESISTANCE
    return r if RESISTANCE_MIN <= r <= RESISTANCE_MAX else CELL_RESISTANCE


def apply_configured_resistance(load: GuardConfigLoader | None = None) -> float:
    """Load the measured R (if any) into the value the load compensation uses from here on."""
    _active_resistance[0] = read_resistance(load)
    return _active_resistance[0]


def write_resistance(ohms: float | str, load: GuardConfigLoader | None = None,
                     save: Callable[[dict[str, object]], bool | None] | None = None) -> bool:
    """Store the measured pack resistance through save_config, the mechanism other settings use, so a value
    measured under sudo lands in the shared config and is read back on later runs. Values outside
    RESISTANCE_MIN..RESISTANCE_MAX are refused. True when stored."""
    try:
        ohms = round(float(ohms), 3)
    except (TypeError, ValueError):
        return False
    if not (RESISTANCE_MIN <= ohms <= RESISTANCE_MAX):
        return False
    config = (load or load_config)()
    if not isinstance(config, dict):
        config = {}
    config[RESISTANCE_KEY] = ohms
    return (save or save_config)(config) is not False


def predict_min_volts(ocv: float | None, peak_amps: float | None,
                      resistance: float = CELL_RESISTANCE) -> float | None:
    """The voltage the cell is predicted to sag to at `peak_amps` of draw (a magnitude). None without both."""
    if not isinstance(ocv, (int, float)) or not isinstance(peak_amps, (int, float)):
        return None
    return round(ocv - abs(peak_amps) * resistance, 3)


def cutout_floor_for(peak_draw: float | None) -> float:
    """The raw voltage below which the cell is about to cut out, for a draw of `peak_draw` amps (a magnitude).
    It rises with the load, interpolating between the low-load and high-load floors."""
    draw = abs(peak_draw) if isinstance(peak_draw, (int, float)) else 0.0
    lo_a, lo_v, hi_a, hi_v = CUTOUT_LOW_LOAD_A, CUTOUT_RAW_LOW_LOAD_V, CUTOUT_HIGH_LOAD_A, CUTOUT_RAW_HIGH_LOAD_V
    if draw <= lo_a:
        return lo_v
    if draw >= hi_a:
        return hi_v
    return round(lo_v + (hi_v - lo_v) * (draw - lo_a) / (hi_a - lo_a), 3)


def choose_capacity(gauge: int | None, volts: float | None,
                    amps: float | None = 0.0) -> tuple[int | None, CapacitySource]:
    """(percent, source) the whole app shows: the gauge's figure when the voltage agrees with it, otherwise the
    load-compensated voltage estimate ('voltage'). A confident full gauge is never passed on off charge when
    the voltage rules it out."""
    estimate = percent_from_voltage(volts, amps)
    if gauge is None:
        return (estimate, "voltage") if estimate is not None else (None, "gauge")
    if estimate is None:
        return gauge, "gauge"
    if gauge_unbelievable(gauge, estimate, amps=amps):
        return estimate, "voltage"
    if gauge >= FULL_GAUGE and (amps or 0.0) <= 0.05 and estimate < CONFIDENT_FULL_MIN:
        return estimate, "voltage"
    # A gauge still saying full under a real discharge is stuck. Seen in the field: 100% shown for a quarter of
    # an hour at 12 W, then flipping between 100% and 79% as the estimate crossed the line above.
    if gauge >= FULL_GAUGE and (amps or 0.0) <= -FULL_CHARGE_AMPS and estimate <= STUCK_FULL_MAX:
        return estimate, "voltage"
    return gauge, "gauge"


def signed_amps(power: PowerSummary | None) -> float:
    """The current from a power summary, negative while discharging."""
    cur = (power or {}).get("current")
    if not isinstance(cur, (int, float)):
        return 0.0
    direction = str((power or {}).get("direction", "")).lower()
    return -abs(cur) if direction == "discharging" else abs(cur) if direction == "charging" else 0.0


def trusted_battery(power: PowerSummary | None) -> TrustedBattery | None:
    """The one battery figure, from a power summary written by any version of this program (an older one has no
    capacity_gauge and its capacity is the gauge's, and no voltage_min). None with no summary."""
    if not isinstance(power, dict):
        return None
    volts, amps = power.get("voltage"), signed_amps(power)
    vmin = power.get("voltage_min")
    vmin = vmin if isinstance(vmin, (int, float)) else volts
    gauge = power.get("capacity_gauge") if "capacity_gauge" in power else power.get("capacity")
    pct, source = choose_capacity(gauge, volts, amps)
    direction = str(power.get("direction", "")).lower()
    discharging = direction == "discharging" or (direction not in ("charging", "idle") and amps < -0.05)
    charging = direction == "charging" or amps > 0.05
    return {"percent": pct, "estimated": source == "voltage", "gauge": gauge, "volts": volts,
            "volts_min": vmin, "amps": amps, "ocv": load_compensated_volts(volts, amps),
            "discharging": discharging, "charging": charging,
            "charger": power.get("source") == "AC" or direction == "charging"}


def level_text(pct: int | None, estimated: bool) -> str:
    """'52%', or '~52%' when it is an estimate."""
    return "---" if pct is None else f"{'~' if estimated else ''}{pct}%"


def guard_level(pct: int | None, charger: bool, prev: GuardLevel = "ok", ocv: float | None = None,
                warn_ocv_held: bool | None = None, low_pct: int = BATTERY_LOW_PCT,
                critical_pct: int = BATTERY_CRITICAL_PCT, pct_margin: int = PCT_CLEAR_MARGIN,
                warn_v: float = WARN_OCV, critical_v: float = CRITICAL_OCV,
                margin_v: float = LEVEL_CLEAR_MARGIN_V) -> GuardLevel:
    """'ok', 'low' or 'critical': the worse of what the trusted percentage and the averaged compensated voltage
    (`ocv`) say. A level holds until its figure is back above its threshold by the margin, so it does not flap.
    `warn_ocv_held` is True once the voltage has been under warn_v for the hold time (None: not tracked)."""
    if charger:
        return "ok"
    found: list[GuardLevel] = ["ok"]
    def worse(level: GuardLevel) -> GuardLevel:
        return level if GUARD_RANK[level] > GUARD_RANK[found[0]] else found[0]
    was_crit, was_low = prev == "critical", prev in ("low", "critical")
    if pct is not None:
        if pct <= critical_pct or (was_crit and pct < critical_pct + pct_margin):
            found[0] = worse("critical")
        elif pct <= low_pct or (was_low and pct < low_pct + pct_margin):
            found[0] = worse("low")
    if isinstance(ocv, (int, float)):
        if ocv < critical_v or (was_crit and ocv < critical_v + margin_v):
            found[0] = worse("critical")
        elif (ocv < warn_v and warn_ocv_held is not False) or (was_low and ocv < warn_v + margin_v):
            found[0] = worse("low")
    return found[0]


def cutout_decision(volts_min: float | None, peak_draw: float | None, charging: bool, discharging: bool,
                    ocv_avg: float | None = None, undervoltage: bool = False, dropped: bool = False,
                    resistance: float = CELL_RESISTANCE) -> Literal["now", "under"] | None:
    """'now', 'under' or None, on the RAW voltage and the predicted sag, whatever any percentage says. It is
    suppressed only while the cell is actually taking charge (`charging`, a positive current), never while the
    current is negative, so a weak charger mid-discharge cannot switch it off and an empty cell at idle still
    trips. The Pi's under-voltage flag, which latches a spike a 5 s poll would miss, is an immediate cut-out."""
    if charging:
        return None
    if undervoltage:
        return "now"
    if not isinstance(volts_min, (int, float)) or volts_min <= 0:
        return None
    if volts_min < CUTOUT_NOW_V:
        return "now"
    if volts_min < cutout_floor_for(peak_draw):
        return "under"
    predicted = predict_min_volts(ocv_avg, (abs(peak_draw) if isinstance(peak_draw, (int, float)) else 0.0)
                                  + PEAK_CURRENT_HEADROOM_A, resistance)
    if predicted is not None and predicted <= FREEZE_FLOOR_V:
        return "under"
    if dropped:
        return "under"
    return None


def cutout_text(percent: int | None, estimated: bool, volts_min: float | None, peak_draw: float | None) -> str:
    """Why the unit is about to cut out although charge is left. The percentage is how full the cell is; the
    cut-out is the voltage it can hold at this draw, and a part-full pack still sags under a heavy load. Without
    this the warning reads as a contradiction beside a level of 60%."""
    volts = f"{volts_min} V" if isinstance(volts_min, (int, float)) else "too low a voltage"
    floor = cutout_floor_for(peak_draw)
    left = (f"{level_text(percent, estimated)} is left, but the" if isinstance(percent, int) and percent > BATTERY_CRITICAL_PCT
            else "The")
    return (f"{left} cell sags to {volts} at this draw and the unit cuts out near {floor:.2f} V. Switch off rails "
            "you are not using or plug in the charger now, or save your work and shut down.")


def moving_average(samples: Sequence[tuple[float, float | None]], now: float,
                   window: float = GUARD_AVERAGE_S) -> float | None:
    """Mean of the (time, value) samples within `window` seconds of `now`, or None."""
    vals = [v for t, v in samples if now - t <= window and isinstance(v, (int, float))]
    return round(sum(vals) / len(vals), 3) if vals else None


def recent_peak_draw(samples: Sequence[tuple[float, float | None, float | None, float | None]],
                     now: float, window: float = GUARD_AVERAGE_S) -> float:
    """The highest discharge current (a magnitude) among recent samples [(t, ocv, volts, amps)], or 0."""
    draws = [abs(a) for t, _o, _v, a in samples if now - t <= window and isinstance(a, (int, float)) and a < 0]
    return round(max(draws), 3) if draws else 0.0


def guard_event(kind: str, title: str, body: str, level: str, offer: str | None = None,
                latched: bool = False) -> GuardEvent:
    return {"kind": kind, "title": title, "body": body, "level": level, "offer": offer, "latched": latched}


class BatteryGuard:
    """The warnings, the default protective sync, and the opt-in safe shutdown, stepped once per reading. `now`
    must be a monotonic clock (so a wall-clock jump or a resume cannot satisfy a hold or expire a countdown);
    tests pass their own. step() returns events with kind low, critical, cutout, sync, shed, countdown,
    stopped, cancelled or shutdown. The caller shows them, runs os.sync() for 'sync', sheds load for 'shed',
    and runs the privileged poweroff for 'shutdown'."""

    level: GuardLevel
    samples: list[tuple[float, float, float | None, float]]
    last: TrustedBattery | None
    under_since: float | None
    warn_since: float | None
    prev_volts: float | None
    last_tick: float | None
    last_sync: float | None
    countdown_ends: float | None
    snooze_until: float | None

    def __init__(self) -> None:
        self.level, self.cutout, self.under_since = "ok", False, None
        self.countdown_ends, self.snooze_until, self.offered, self.last = None, None, False, None
        self.samples, self.warn_since, self.prev_volts = [], None, None
        self.charger_streak, self.last_tick, self.last_sync, self.shed = 0, None, None, False
        self.fired = False                                 # a shutdown has been emitted; do not re-emit it

    def active(self) -> Literal["ok", "low", "critical", "cutout"]:
        return "cutout" if self.cutout else self.level

    def _reset_holds(self) -> None:
        self.under_since = self.warn_since = self.countdown_ends = None
        self.samples, self.prev_volts, self.fired = [], None, False

    def step(self, power: PowerSummary | None, now: float, uptime: float | None = None,
             safe_on: bool = False, undervoltage: bool = False, load_shed: bool = False) -> list[GuardEvent]:
        t = self.last = trusted_battery(power)
        events = []
        if t is None:
            return events + self._stop("there is no battery reading")
        if self.last_tick is not None and now - self.last_tick > TICK_GAP_RESET_S:
            self._reset_holds()                            # a long gap invalidates every hold and the average
        self.last_tick = now

        discharging = t["discharging"]
        self.charger_streak = self.charger_streak + 1 if (t["charger"] and not discharging) else 0
        charger = self.charger_streak >= CHARGER_CONFIRM_TICKS
        if charger:
            self.samples, self.warn_since, self.shed, self.fired = [], None, False, False
        elif isinstance(t["ocv"], (int, float)):
            self.samples = [s for s in self.samples if now - s[0] <= GUARD_AVERAGE_S]
            self.samples.append((now, t["ocv"], t["volts_min"], t["amps"]))

        ocv_avg = moving_average([(s[0], s[1]) for s in self.samples], now)
        peak_draw = recent_peak_draw(self.samples, now)
        if isinstance(ocv_avg, (int, float)) and ocv_avg < WARN_OCV:
            self.warn_since = now if self.warn_since is None else self.warn_since
        else:
            self.warn_since = None
        held = self.warn_since is not None and now - self.warn_since >= WARN_HOLD_S

        level = guard_level(t["percent"], charger, self.level, ocv_avg, held)
        if GUARD_RANK[level] > GUARD_RANK[self.level]:
            text = level_text(t["percent"], t["estimated"])
            if level == "low":
                offer = None if (safe_on or self.offered) else "safe_shutdown"
                self.offered = self.offered or offer is not None
                events.append(guard_event("low", f"Battery low: {text}", "Plug in the charger soon.", "warn", offer))
            else:
                events.append(guard_event("critical", f"Battery critical: {text}",
                                          "Plug in the charger now. The unit will cut out soon.", "hot"))
        self.level = level

        dropped = (self.prev_volts is not None and isinstance(t["volts_min"], (int, float))
                   and self.prev_volts - t["volts_min"] >= COLLAPSE_DROP_V and discharging)
        if isinstance(t["volts_min"], (int, float)):
            self.prev_volts = t["volts_min"]
        reading = cutout_decision(t["volts_min"], peak_draw, t["charging"], discharging, ocv_avg, undervoltage, dropped)
        if reading is None:
            self.under_since = None
            if charger or (isinstance(t["volts_min"], (int, float)) and t["volts_min"] >= CUTOUT_CLEAR_V):
                self.cutout, self.fired = False, False
        else:
            self.under_since = now if self.under_since is None else self.under_since
            if not self.cutout and (reading == "now" or now - self.under_since >= CUTOUT_HOLD_S):
                self.cutout = True
                events.append(guard_event("cutout", "Battery about to cut out",
                                          cutout_text(t["percent"], t["estimated"], t["volts_min"], peak_draw),
                                          "hot"))

        # A periodic card sync at critical or cut-out is ON by default: it needs no sudo and cannot hurt, and a
        # brown-out mid-write is what corrupts the card.
        if (self.cutout or level == "critical") and not charger:
            if self.last_sync is None or now - self.last_sync >= SYNC_MIN_INTERVAL_S:
                self.last_sync = now
                events.append(guard_event("sync", "Saving to the card", "", "info"))

        wants = (self.cutout and safe_on and not charger and not self.fired and uptime is not None
                 and uptime >= SAFE_SHUTDOWN_BOOT_GRACE_S
                 and (self.snooze_until is None or now >= self.snooze_until))
        if not wants:
            return events + self._stop("the charger is connected" if charger else "the battery recovered")
        immediate = isinstance(t["volts_min"], (int, float)) and t["volts_min"] < SAFE_SHUTDOWN_IMMEDIATE_V
        if self.countdown_ends is None:
            secs = 0 if immediate else SAFE_SHUTDOWN_COUNTDOWN_S
            self.countdown_ends = now + secs
            if load_shed and not self.shed:
                self.shed = True
                events.append(guard_event("shed", "Freeing power", "Turning the SDR off, dimming the screen and "
                                          "easing the processor, to buy time.", "hot"))
            events.append(guard_event("countdown", f"Shutting down in {secs} s" if secs else "Shutting down now",
                                      "The battery is about to cut out. Plug in the charger, or press Cancel to "
                                      "hold off for 10 minutes.", "hot"))
        elif now >= self.countdown_ends:
            self.countdown_ends, self.fired = None, True   # no snooze here: snoozing belongs to Cancel only
            events.append(guard_event("shutdown", "Shutting down safely", "The battery is about to cut out.",
                                      "hot", latched=True))
        return events

    def _stop(self, why: str) -> list[GuardEvent]:
        if self.countdown_ends is None:
            return []
        self.countdown_ends = None
        return [guard_event("stopped", "Shutdown called off", f"Not shutting down: {why}.", "good")]

    def cancel(self, now: float) -> GuardEvent:
        """Cancel pressed: the one thing that snoozes. No shutdown for SAFE_SHUTDOWN_SNOOZE_S."""
        self.countdown_ends, self.snooze_until = None, now + SAFE_SHUTDOWN_SNOOZE_S
        return guard_event("cancelled", "Shutdown cancelled",
                           "Held off for 10 minutes. Plug in the charger.", "warn")



def tray_guard_action(event: GuardEvent) -> str:
    """What the tray does with a guard event: 'message', 'countdown', 'close' (the countdown ended without a
    shutdown) or 'shutdown'."""
    kind = event.get("kind")
    return {"countdown": "countdown", "stopped": "close", "shutdown": "shutdown",
            "sync": "sync", "shed": "shed"}.get(kind, "message")


def uptime_seconds(path: GuardPath = '/proc/uptime') -> float | None:
    try:
        with open(path) as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def read_safe_shutdown(path: GuardPath | None = None) -> bool:
    """The safe shutdown setting from the user config. Off unless it is turned on."""
    try:
        with open(path or USER_CONFIG_PATH) as f:
            return json.load(f).get(SAFE_SHUTDOWN_KEY) is True
    except (OSError, ValueError, AttributeError, RecursionError):
        return False


def write_safe_shutdown(on: bool, path: GuardPath | None = None) -> bool:
    """Store the setting in the user config, keeping everything else in it. True when written."""
    return _write_setting(SAFE_SHUTDOWN_KEY, on, path)


# ---- Calibration: measure the pack resistance the load compensation uses (user-run, touches the SDR rail)
CALIBRATE_MIN_DELTA_A: float = 0.3          # the two load levels must differ by at least this, or dV/dI is noise


def resistance_from_pair(light: dict[str, float] | None, heavy: dict[str, float] | None) -> float | None:
    """Pack resistance from a lighter-load and a heavier-load (voltage, signed current) reading. V = OCV + I x
    R, so R = (V_light - V_heavy) / (I_light - I_heavy). None when the load barely changed."""
    if not (isinstance(light, dict) and isinstance(heavy, dict)):
        return None
    di = light.get("current", 0) - heavy.get("current", 0)
    if abs(di) < CALIBRATE_MIN_DELTA_A:
        return None
    return round(abs((light.get("voltage", 0) - heavy.get("voltage", 0)) / di), 3)


def calibrate_resistance(sample_fn: Callable[[], dict[str, float] | None],
                         get_sdr: Callable[[], str | None], set_sdr: Callable[[bool], object],
                         sleep_fn: Callable[[float], object], steps: int = 3, settle: float = 1.5) -> CalibrationResult:
    """Measure the pack resistance by toggling the SDR rail between two load levels, R = dV/dI, the median of a
    few steps. The rail is always put back to how it was found. (R or None, detail). Pure but for the injected
    hardware functions, so it tests with fakes."""
    start = get_sdr()
    if start not in ("on", "off"):
        return None, {"error": "the SDR rail state could not be read"}
    readings = []
    try:
        for _ in range(steps):
            set_sdr(False)
            sleep_fn(settle)
            light = sample_fn()
            set_sdr(True)
            sleep_fn(settle)
            heavy = sample_fn()
            r = resistance_from_pair(light, heavy)
            if r is not None:
                readings.append(r)
    finally:
        set_sdr(start == "on")
    if not readings:
        return None, {"error": "the load barely changed, so the resistance could not be measured", "usable": 0}
    r = round(median(readings), 3)
    sane = RESISTANCE_MIN <= r <= RESISTANCE_MAX
    return (r if sane else None), {"r": r, "default": CELL_RESISTANCE, "usable": len(readings),
                                   "sane": sane, "readings": readings}


def sdr_in_use(runner: GuardRunner = subprocess.run) -> bool:
    """True when something is using the SDR, so calibration (which toggles its rail) must refuse."""
    from .install import readsb_service_running
    try:
        if readsb_service_running():
            return True
    except Exception:
        pass
    try:
        r = runner(["pgrep", "-f", "rtl_|sdrpp|SDR\\+\\+|soapy|dump1090"], capture_output=True, text=True, timeout=5)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _calibrate_sdr() -> CalibrationResult:
    pin = GPIO_MAP.get("SDR")
    if pin is None:
        return None, {"error": "this board has no SDR rail"}

    def get_sdr() -> str | None:
        state = GpioController.get_gpio(pin)
        return None if state is None else ("on" if state else "off")

    return calibrate_resistance(Telemetry.battery_v_i_w, get_sdr,
                                lambda on: GpioController.set_gpio(pin, bool(on)), time.sleep)


# ---- Black box: below LOW, record the readings to the card so a freeze can be studied afterwards. A marker is
# set with each record and cleared on a clean shutdown or a recovery; if it survives to the next boot, the unit
# died unexpectedly on a low battery and the last reading is surfaced so the thresholds can be tuned.
BLACKBOX_MAX = 50                    # the file keeps only the last this-many entries


def blackbox_path() -> str:
    return str(Path.home() / ".local/state/aiov2_ctl" / "battery-blackbox.jsonl")


def blackbox_marker_path() -> str:
    return str(Path.home() / ".local/state/aiov2_ctl" / "battery-blackbox.marker")


def blackbox_entry(t: TrustedBattery | None, level: str, undervoltage: bool = False,
                   now: float | None = None) -> dict[str, object]:
    """One record from a trusted_battery reading."""
    return {"t": round(now if now is not None else time.time()), "level": level,
            "volts": (t or {}).get("volts"), "volts_min": (t or {}).get("volts_min"),
            "amps": (t or {}).get("amps"), "ocv": (t or {}).get("ocv"), "undervoltage": bool(undervoltage)}


def _fsync_write(path: GuardPath, text: str) -> None:
    from .install import _atomic_write
    _atomic_write(path, text, mode=0o600, strict_sync=True)


def blackbox_record(entry: dict[str, object], path: GuardPath | None = None,
                    marker: GuardPath | None = None, cap: int = BLACKBOX_MAX) -> bool:
    """Append one entry (keeping only the last `cap`) and set the marker, both fsynced to the card."""
    path, marker = path or blackbox_path(), marker or blackbox_marker_path()
    try:
        lines = []
        if Path(path).exists():
            with open(path) as f:
                lines = [l for l in f.read().splitlines() if l.strip()]
        lines = (lines + [json.dumps(entry)])[-cap:]
        _fsync_write(path, "\n".join(lines) + "\n")
        _fsync_write(marker, json.dumps(entry))
        return True
    except (OSError, TypeError, ValueError):
        return False


def blackbox_unclean(marker: GuardPath | None = None) -> dict[str, object] | None:
    """The marker's entry if it survived (an unclean death after a low-battery record), else None. Reads only."""
    try:
        with open(marker or blackbox_marker_path()) as f:
            e = json.loads(f.read())
        return e if isinstance(e, dict) else None
    except (OSError, ValueError):
        return None


def blackbox_clear(marker: GuardPath | None = None) -> bool:
    """Clear the marker: a clean shutdown, or the battery recovered."""
    try:
        os.remove(marker or blackbox_marker_path())
        return True
    except OSError:
        return False


def blackbox_note(entry: dict[str, object] | None) -> str:
    """A one-line summary of a surviving record, for --brownout-check and --battery-guard status."""
    if not entry:
        return ""
    return (f"the unit last shut down uncleanly on a low battery: {entry.get('volts_min', entry.get('volts'))} V "
            f"at {entry.get('amps')} A ({entry.get('ocv')} V at rest, level {entry.get('level')}"
            + (", under-voltage flagged" if entry.get("undervoltage") else "") + "). Tune the thresholds if this "
            "was earlier than expected. Cleared now.")



def battery_guard_report(power: PowerSummary | None, safe_on: bool = False,
                         uptime: float | None = None, undervoltage: bool = False,
                         load_shed: bool = False, last_unclean: dict[str, object] | None = None) -> dict[str, Any]:
    """What --battery-guard status shows, as plain data (also in --status --json as battery_guard). Stateless:
    one reading, so the peak draw is this reading's own current."""
    t = trusted_battery(power)
    if t is None:
        return {"reading": False, "safe_shutdown": bool(safe_on), "load_shed": bool(load_shed),
                "applied_by": GUARD_APPLIED_BY}
    peak = abs(t["amps"]) if isinstance(t["amps"], (int, float)) else 0.0
    cut = cutout_decision(t["volts_min"], peak, t["charging"], t["discharging"], t["ocv"], undervoltage)
    predicted = predict_min_volts(t["ocv"], peak + PEAK_CURRENT_HEADROOM_A)
    level = "cutout" if cut else guard_level(t["percent"], t["charger"], ocv=t["ocv"])
    return {"reading": True, "level": level_text(t["percent"], t["estimated"]), "percent": t["percent"],
            "estimated": t["estimated"], "gauge_percent": t["gauge"], "gauge_overridden": t["estimated"],
            "volts": t["volts"], "volts_min": t["volts_min"], "amps": t["amps"], "ocv": t["ocv"],
            "predicted_min_volts": predicted, "cutout_floor": cutout_floor_for(peak),
            "charger": t["charger"], "discharging": t["discharging"], "undervoltage": bool(undervoltage),
            "warning": level, "under_floor": cut is not None, "safe_shutdown": bool(safe_on),
            "load_shed": bool(load_shed), "uptime": uptime, "applied_by": GUARD_APPLIED_BY, "note": SHED_NOTE,
            "cell_resistance": active_resistance(), "last_unclean": last_unclean,
            "thresholds": {"low_pct": BATTERY_LOW_PCT, "critical_pct": BATTERY_CRITICAL_PCT,
                           "warn_ocv": WARN_OCV, "warn_hold_s": WARN_HOLD_S, "critical_ocv": CRITICAL_OCV,
                           "clear_margin_v": LEVEL_CLEAR_MARGIN_V, "average_s": GUARD_AVERAGE_S,
                           "freeze_floor_v": FREEZE_FLOOR_V, "cutout_floor_low_v": CUTOUT_RAW_LOW_LOAD_V,
                           "cutout_floor_high_v": CUTOUT_RAW_HIGH_LOAD_V, "cutout_hold_s": CUTOUT_HOLD_S,
                           "cutout_now_v": CUTOUT_NOW_V, "countdown_s": SAFE_SHUTDOWN_COUNTDOWN_S,
                           "snooze_s": SAFE_SHUTDOWN_SNOOZE_S, "boot_grace_s": SAFE_SHUTDOWN_BOOT_GRACE_S,
                           "resistance_ohm": CELL_RESISTANCE}}


def shutdown_allowed(report: dict[str, Any], latched: bool = False) -> tuple[bool, str]:
    """(yes, why) for the final check before poweroff: the setting is on, no charger, the unit is past the boot
    grace, and either this reading is under the cut-out floor or the guard has already latched the cut-out
    (`latched`), so a bounce to just above the floor between the countdown and this check cannot cancel it."""
    if not report.get("reading"):
        return False, "there is no battery reading"
    if not report.get("safe_shutdown"):
        return False, "safe shutdown is off"
    if report.get("charger"):
        return False, "a charger is connected"
    if not (report.get("under_floor") or latched):
        return False, f"the cell is at {report.get('volts_min', report.get('volts'))} V, above the cut-out floor"
    if not isinstance(report.get("uptime"), (int, float)) or report["uptime"] < SAFE_SHUTDOWN_BOOT_GRACE_S:
        return False, "the unit has only just started"
    return True, "the battery is about to cut out"


def safe_poweroff(runner: GuardRunner = subprocess.run, systemctl: str | None = None) -> tuple[bool, str]:
    """A clean poweroff through sudo's exact rule (aiov2_ctl --setup-sudoers). (ok, message)."""
    systemctl = systemctl or shutil.which("systemctl") or "/usr/bin/systemctl"
    try:
        blackbox_clear()                                               # a clean shutdown, not a freeze
        runner(["sync"], capture_output=True, text=True, timeout=60)   # brown-outs corrupt cards: flush first
        r = runner(["sudo", "-n", systemctl, "poweroff"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"could not shut down: {e}"
    if r.returncode != 0:
        return False, "could not shut down without a password. Run once: sudo aiov2_ctl --setup-sudoers"
    return True, "shutting down"


def poweroff_permitted(runner: GuardRunner = subprocess.run, systemctl: str | None = None) -> bool:
    """True when sudo will run systemctl poweroff without a password, checked without running it (sudo -n -l).
    Used so turning the setting on can warn at once if the sudoers rule is missing, rather than failing
    silently at the worst moment."""
    systemctl = systemctl or shutil.which("systemctl") or "/usr/bin/systemctl"
    try:
        r = runner(["sudo", "-n", "-l", systemctl, "poweroff"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def undervoltage_now(throttled: int | str | None) -> bool:
    """Bit 0 of vcgencmd's throttled word: the Pi is browning out right now. Accepts the int or its hex text
    ('throttled=0x50005' or '0x50005'). False when it cannot be read."""
    if isinstance(throttled, bool):
        return False
    if isinstance(throttled, str):
        text = throttled.split("=")[-1].strip()
        try:
            throttled = int(text, 16 if text.lower().startswith("0x") else 10)
        except ValueError:
            return False
    return isinstance(throttled, int) and bool(throttled & 0x1)


def read_undervoltage(runner: GuardRunner = subprocess.run) -> bool:
    """The Pi's live under-voltage flag, or False when vcgencmd is not there."""
    try:
        r = runner(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return undervoltage_now(r.stdout if r.returncode == 0 else "")


def read_load_shed(path: GuardPath | None = None) -> bool:
    """The load-shed setting (part of the opt-in shutdown). Off unless turned on."""
    try:
        with open(path or USER_CONFIG_PATH) as f:
            return json.load(f).get(LOAD_SHED_KEY) is True
    except (OSError, ValueError, AttributeError, RecursionError):
        return False


def _write_setting(key: str, value: bool, path: GuardPath | None = None) -> bool:
    """A single switch must never reset other preferences or overwrite unreadable data."""
    from .config import _save_config_with_backup, read_config_object
    target = Path(path or USER_CONFIG_PATH)
    try:
        if target.is_symlink():
            return False
        try:
            config = read_config_object(target)
        except FileNotFoundError:
            config = {}
        config[key] = bool(value)
        _save_config_with_backup(target, config)
        return read_config_object(target).get(key) is bool(value)
    except (OSError, TypeError, ValueError, RecursionError):
        return False


def write_load_shed(on: bool, path: GuardPath | None = None) -> bool:
    return _write_setting(LOAD_SHED_KEY, on, path)


# The AXP228 on this board: systemctl poweroff halts the CM5 but does NOT always cut the PMIC rails, so a
# "powered off" unit can still trickle the cell down. The load-shed step and the sync are what actually protect
# the card and buy time; a user who wants the rails truly dead should hold the power button after it halts.
SHED_NOTE = ("note: on this board poweroff halts the system but may not cut the AXP228 rails, so the cell can "
             "keep draining slowly; the sync and the load-shed are the real protection")


def shed_load(sdr_off: Callable[[], object] | None = None, dim: Callable[[], object] | None = None,
              governor: Callable[[], object] | None = None) -> list[str]:
    """The opt-in load-shed, first step of the countdown: SDR rail off, screen to minimum, governor powersave,
    then flush the card. Each step is injected so it is testable and best effort; nothing here is a rail the
    user did not already give the app. Returns the list of steps done."""
    done = []
    for name, fn in (("sdr", sdr_off), ("brightness", dim), ("governor", governor)):
        if fn is None:
            continue
        try:
            fn()
            done.append(name)
        except Exception:
            pass
    try:
        os.sync()
        done.append("sync")
    except Exception:
        pass
    return done


def set_backlight_percent(percent: float, base: GuardPath = '/sys/class/backlight') -> bool:
    """Set every backlight to `percent` of its maximum, best effort (needs write access to the sysfs node)."""
    try:
        names = os.listdir(base)
    except OSError:
        return False
    done = False
    for name in names:
        try:
            with open(Path(base) / name / "max_brightness") as f:
                mx = int(f.read().strip())
            value = max(1, min(mx, round(mx * max(0, min(100, percent)) / 100)))
            with open(Path(base) / name / "brightness", "w") as f:
                f.write(str(value))
            done = True
        except (OSError, ValueError):
            continue
    return done


def set_cpu_governor(governor: str, base: GuardPath = '/sys/devices/system/cpu') -> bool:
    """Set every CPU's scaling governor, best effort (needs root; it just eases peak draw while shedding)."""
    try:
        cpus = [n for n in os.listdir(base) if n.startswith("cpu") and n[3:].isdigit()]
    except OSError:
        return False
    done = False
    for cpu in cpus:
        try:
            with open(Path(base) / cpu / "cpufreq" / "scaling_governor", "w") as f:
                f.write(governor)
            done = True
        except OSError:
            continue
    return done


def battery_guard_lines(report: dict[str, Any]) -> list[str]:
    if not report.get("reading"):
        return ["Battery guard: no battery reading.", f"Safe shutdown: {'on' if report['safe_shutdown'] else 'off'}"]
    gauge = f"{report['gauge_percent']}%" + (" (overridden by the voltage estimate)" if report["gauge_overridden"] else "")
    pred = report.get("predicted_min_volts")
    return [f"Level shown    : {report['level']}",
            f"Gauge says     : {gauge}",
            f"Voltage        : {report['volts']} V ({report.get('volts_min')} V lowest) at {report['amps']:+.2f} A "
            f"(about {report['ocv']} V at rest)",
            f"Predicted dip  : {pred} V at the recent peak draw (floor {report.get('cutout_floor')} V)",
            f"Under-voltage  : {'yes, the Pi reports a brown-out now' if report.get('undervoltage') else 'no'}",
            f"Charger        : {'connected' if report['charger'] else 'not connected'}",
            f"Warning        : {report['warning']}" + (" (about to cut out)" if report["under_floor"] else ""),
            f"Safe shutdown  : {'on' if report['safe_shutdown'] else 'off'}"
            + (", load-shed on" if report.get("load_shed") else ""),
            f"Applied by     : {report['applied_by']}"] + (
            [f"Last unclean   : {blackbox_note(report['last_unclean'])}"] if report.get("last_unclean") else [])


BATTERY_GUARD_USAGE = ("Usage: aiov2_ctl --battery-guard status [--json] | on | off | shed on|off | "
                       "check [--json]\n"
                       "  status      the level shown, the gauge, volts, amps, the prediction and the settings\n"
                       "  on|off      shut down safely when the battery is about to cut out (off by default)\n"
                       "  shed on|off also free power first (SDR off, screen dim, governor), part of the opt-in\n"
                       "  check       one evaluation: says what it would do, and never shuts down by itself")


def battery_guard_command(args: Sequence[str],
                          power_fn: Callable[[], PowerSummary | None] | None = None,
                          config_path: GuardPath | None = None,
                          uptime_fn: Callable[[], float | None] = uptime_seconds,
                          runner: GuardRunner = subprocess.run,
                          undervoltage_fn: Callable[[], bool] | None = None,
                          shed_fn: Callable[[], object] = shed_load,
                          sdr_in_use_fn: Callable[[], bool] | None = None,
                          calibrate_fn: Callable[[], CalibrationResult] | None = None,
                          unclean_fn: Callable[[], dict[str, object] | None] | None = None,
                          out: Callable[[str], object] = print) -> int:
    """--battery-guard. `check --shutdown-now` is the one path that acts: the tray and the app call it at the
    end of their countdown, with --latched so a last-moment bounce above the floor cannot cancel it."""
    sub = args[0] if args else "status"
    uv = (undervoltage_fn or read_undervoltage)
    if sub in ("on", "off"):
        if not write_safe_shutdown(sub == "on", config_path):
            out(f"Could not write {config_path or USER_CONFIG_PATH}.")
            return 1
        out(f"Safe shutdown is {sub}." + (" It is applied by " + GUARD_APPLIED_BY + "." if sub == "on" else ""))
        if sub == "on" and not poweroff_permitted(runner):
            out("Warning: sudo will not run 'systemctl poweroff' without a password, so the safe shutdown "
                "cannot act. Run once: sudo aiov2_ctl --setup-sudoers")
        return 0
    if sub == "calibrate":
        if "--yes" not in args[1:]:
            out("Calibration briefly toggles the SDR rail to measure the pack's resistance. It is put back "
                "afterwards. Re-run with --yes to allow it: aiov2_ctl --battery-guard calibrate --yes")
            return 2
        if (sdr_in_use_fn or sdr_in_use)():
            out("The SDR is in use, and calibration would interrupt it. Stop the SDR first, then re-run.")
            return 1
        r, detail = (calibrate_fn or _calibrate_sdr)()
        if r is None:
            out(f"Calibration failed: {detail.get('error', 'no usable steps')}.")
            return 1
        try:
            saved = write_resistance(r) and load_config().get(RESISTANCE_KEY) == round(r, 3)
        except (OSError, AttributeError, TypeError, ValueError, RecursionError):
            saved = False
        if not saved:
            out(f"Measured pack resistance: {r} ohm. Could not confirm the saved calibration.")
            return 1
        _active_resistance[0] = round(r, 3)
        out(f"Measured pack resistance: {r} ohm, from {detail.get('usable')} steps "
            f"(default {CELL_RESISTANCE} ohm, {abs(r - CELL_RESISTANCE):.3f} ohm away). Stored and now in use.")
        return 0
    if sub == "shed":
        want = args[1] if len(args) > 1 else ""
        if want not in ("on", "off"):
            out(BATTERY_GUARD_USAGE)
            return 2
        if not write_load_shed(want == "on", config_path):
            out(f"Could not write {config_path or USER_CONFIG_PATH}.")
            return 1
        out(f"Load shedding is {want}. It is part of the opt-in safe shutdown.")
        return 0
    if sub not in ("status", "check"):
        out(BATTERY_GUARD_USAGE)
        return 2
    power = (power_fn or Telemetry.power_summary)()
    unclean = (unclean_fn or blackbox_unclean)()
    report = battery_guard_report(power, read_safe_shutdown(config_path), uptime_fn(), uv(runner),
                                  read_load_shed(config_path), unclean)
    if sub == "status":
        out(json.dumps(report, indent=2) if "--json" in args else "\n".join(battery_guard_lines(report)))
        return 0
    allowed, why = shutdown_allowed(report, latched="--latched" in args[1:])
    if "--shutdown-now" in args[1:]:
        if not allowed:
            out(f"Not shutting down: {why}.")
            return 1
        if report.get("load_shed"):
            shed_fn()
        ok, msg = safe_poweroff(runner)
        out(msg)
        return 0 if ok else 1
    verdict = {"warning": report.get("warning"), "would_shut_down": allowed, "would_sync_first": allowed,
               "would_shed_load": allowed and report.get("load_shed"), "why": why,
               "note": "a single check never shuts down"}
    out(json.dumps(verdict, indent=2) if "--json" in args else
        f"Warning: {report.get('warning')}. Shutdown: "
        f"{'would count down, sync the card, then power off' if allowed else 'no'} ({why}). "
        + ("It would free power first (SDR off, dim, governor). " if verdict["would_shed_load"] else "")
        + "This check does nothing by itself.")
    return 0


# ---- Brown-out check: read only. Each item gives the state, whether it is a risk, and the fix, shown not run.
BROWNOUT_COMMIT_MIN = 60             # seconds between journal commits we recommend on the card
BROWNOUT_SUMMARY = ("The most valuable single step is the voltage guard with a sync before shutdown "
                    "(aiov2_ctl --battery-guard on), then the card's mount options, then capping peak draw.")


def brownout_item(item: str, state: str, risk: bool, fix: str = '') -> BrownoutItem:
    return {"item": item, "state": state, "risk": bool(risk), "fix": fix}


def brownout_root_mount(mounts_text: str | None) -> BrownoutItem:
    """From /proc/mounts: is the root filesystem mounted with noatime and a long commit interval?"""
    for line in (mounts_text or "").splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[1] == "/":
            opts = parts[3].split(",")
            commit = next((o.split("=", 1)[1] for o in opts if o.startswith("commit=")), None)
            low = commit is None or not commit.isdigit() or int(commit) < BROWNOUT_COMMIT_MIN
            state = f"{parts[0]} {parts[2]} {parts[3]}"
            risk = low or "noatime" not in opts
            fix = ("In /etc/fstab, on the line for /, add to the options: noatime,commit=60 "
                   "(for example: PARTUUID=... / ext4 defaults,noatime,commit=60 0 1), then reboot. "
                   "A brown-out mid-write corrupts the card; fewer, batched writes narrow the window.")
            return brownout_item("SD card writes", state, risk, fix if risk else "")
    return brownout_item("SD card writes", "root filesystem not found in /proc/mounts", False)


def brownout_fsck(cmdline_text: str | None, fstab_text: str | None) -> BrownoutItem:
    """Will a browned-out card be repaired on the next boot? fsck.repair=yes, and a root fstab pass of 1."""
    from .status import boot_file
    repair = "fsck.repair=yes" in (cmdline_text or "").split()
    passno = None
    for line in (fstab_text or "").splitlines():
        parts = line.split()
        if len(parts) >= 6 and not parts[0].startswith("#") and parts[1] == "/":
            passno = parts[5]
    risk = not repair or passno != "1"
    fixes = []
    if not repair:
        fixes.append(f"add fsck.repair=yes to the single line in {boot_file('cmdline.txt')}")
    if passno != "1":
        fixes.append("set the last field of the / line in /etc/fstab to 1")
    state = f"fsck.repair={'yes' if repair else 'not set'}, root fsck pass {passno or 'not found'}"
    return brownout_item("Repair on boot", state, risk, ("; ".join(fixes) + ". Then a card hit by a brown-out "
                         "is checked and repaired at the next boot.") if fixes else "")


def brownout_logs(journald_text: str | None, log2ram_active: bool | None) -> BrownoutItem:
    """Are logs kept in RAM (log2ram, or journald Storage=volatile)?"""
    volatile = any(l.strip().replace(" ", "") == "Storage=volatile" for l in (journald_text or "").splitlines())
    in_ram = bool(log2ram_active) or volatile
    state = "log2ram running" if log2ram_active else "journald Storage=volatile" if volatile else "logs written to the card"
    return brownout_item("Logs in RAM", state, not in_ram, "" if in_ram else
                         "Keeping the journal in RAM cuts card writes: set Storage=volatile in "
                         "/etc/systemd/journald.conf (logs are then lost at shutdown), or install log2ram. "
                         "Suggested only; nothing is installed.")


def brownout_peak_draw(config_text: str | None, governor: str | None) -> BrownoutItem:
    """arm_freq and the CPU governor. Reported only; changing them belongs to --power-profile."""
    from .status import boot_file
    freq = None
    for line in (config_text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("arm_freq="):
            freq = line.split("=", 1)[1].strip()
    gov = (governor or "").strip() or "unknown"
    risk = freq is None and gov in ("performance", "ondemand", "schedutil", "unknown")
    state = f"arm_freq {freq or 'default (uncapped)'}, governor {gov}"
    return brownout_item("Peak draw", state, risk, "" if not risk else
                         "CM5 peak draw is what sags the cells into the freeze. Capping it helps: "
                         "aiov2_ctl --power-profile battery (where available), or arm_freq=1800 in "
                         f"{boot_file('config.txt')}.")


def brownout_upower(upower_text: str | None) -> BrownoutItem:
    """upower's critical action works on the percentage, which this unit's gauge gets wrong."""
    vals = {}
    for line in (upower_text or "").splitlines():
        key, _, val = line.strip().partition("=")
        if key in ("CriticalPowerAction", "PercentageAction", "PercentageCritical", "UsePercentageForPolicy"):
            vals[key] = val.strip()
    if not vals:
        return brownout_item("upower", "no upower settings found", False,
                             "")
    state = ", ".join(f"{k}={v}" for k, v in vals.items())
    pct = vals.get("UsePercentageForPolicy", "true").lower() != "false"
    return brownout_item("upower", state, pct,
                         "upower acts on the battery percentage, which this unit's gauge gets wrong (100% while "
                         "nearly flat). Do not rely on it: the voltage guard is the real protection "
                         "(aiov2_ctl --battery-guard on)." if pct else "")


def brownout_report(sources: dict[str, Any], safe_on: bool = False) -> BrownoutReport:
    """Every item from plain text sources: mounts, cmdline, fstab, journald, log2ram (bool), config, governor,
    upower. Nothing here reads or writes the system."""
    get = sources.get
    last = get("last_unclean")
    if last:
        items_extra = [brownout_item("Last freeze", blackbox_note(last), True, "")]
    else:
        items_extra = []
    guard = brownout_item("Voltage guard", f"safe shutdown {'on' if safe_on else 'off'}", not safe_on,
                          "" if safe_on else "aiov2_ctl --battery-guard on (it syncs the card, then powers off "
                          "when the battery is about to cut out, while the tray or the app is running)")
    items = [guard, brownout_root_mount(get("mounts")), brownout_fsck(get("cmdline"), get("fstab")),
             brownout_logs(get("journald"), get("log2ram")), brownout_peak_draw(get("config"), get("governor")),
             brownout_upower(get("upower"))]
    return {"items": items_extra + items, "risks": sum(i["risk"] for i in items_extra + items),
            "summary": BROWNOUT_SUMMARY, "applied": False}


def _read_text(path: GuardPath) -> str:
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def brownout_sources(runner: GuardRunner = subprocess.run) -> dict[str, Any]:
    """The real sources, read only."""
    from .status import DOCTOR_CONFIG_PATH, boot_file
    try:
        log2ram = runner(["systemctl", "is-active", "log2ram"], capture_output=True, text=True,
                         timeout=5).stdout.strip() == "active"
    except (OSError, subprocess.SubprocessError):
        log2ram = False
    return {"mounts": _read_text("/proc/mounts"),
            "cmdline": _read_text("/proc/cmdline") or _read_text(boot_file("cmdline.txt")),
            "fstab": _read_text("/etc/fstab"), "journald": _read_text("/etc/systemd/journald.conf"),
            "log2ram": log2ram, "config": _read_text(DOCTOR_CONFIG_PATH),
            "governor": _read_text("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor"),
            "upower": _read_text("/etc/UPower/UPower.conf"), "last_unclean": blackbox_unclean()}


def brownout_lines(report: BrownoutReport) -> list[str]:
    out = ["Brown-out check (read only: nothing is changed)"]
    for i in report["items"]:
        out.append(f"[{'RISK' if i['risk'] else ' ok '}] {i['item']}: {i['state']}")
        if i["fix"]:
            out.append(f"        fix: {i['fix']}")
    out.append(report["summary"])
    return out


def brownout_doctor(report: BrownoutReport) -> list[tuple[str, str]]:
    """One --doctor line."""
    risky = [i["item"] for i in report["items"] if i["risk"]]
    if not risky:
        return [("ok", "Brown-out: the card and the battery guard are set up to survive a flat battery.")]
    return [("info", f"Brown-out: {len(risky)} things to harden ({', '.join(risky)}). "
                     "See: aiov2_ctl --brownout-check. " + BROWNOUT_SUMMARY)]


def brownout_command(args: Sequence[str], sources_fn: Callable[[], dict[str, Any]] = brownout_sources,
                     out: Callable[[str], object] = print) -> int:
    report = brownout_report(sources_fn(), read_safe_shutdown())
    if "--json" in args:
        out(json.dumps(report, indent=2))
        return 0
    lines = brownout_lines(report)
    guard = _usb_guard_module()
    if guard and guard.is_affected():
        lines.append("Note: this unit is marked affected by the USB-rail brown-out issue (internal Wi-Fi/BT "
                     "card); the internal USB rail is kept off. See: aiov2_ctl --usb-rail-check.")
    out("\n".join(lines))
    return 0


def sample_battery_power(seconds: float = 3.0, interval: float = 0.2) -> dict[str, float] | None:
    currents, powers = [], []
    voltage = None

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        viw = Telemetry.battery_v_i_w()
        if viw:
            voltage = viw["voltage"]
            currents.append(viw["current"])
            powers.append(viw["power"])
        time.sleep(interval)

    if not currents:
        return None

    return {
        "voltage": voltage,
        "current_mean": round(mean(currents), 2),
        "power_mean": round(mean(powers), 2),
        "samples": len(currents),
    }

def measure_feature(feature: str, seconds: float = 3.0, settle: float = 1.0, interval: float = 0.2) -> int:
    feature = feature.upper()
    if feature not in GPIO_MAP:
        print(f"Unknown feature '{feature}'")
        return 2

    if not all(math.isfinite(x) for x in (seconds, interval, settle)) or seconds <= 0 or interval <= 0 or settle < 0:
        print("Measurement needs positive finite durations and a non-negative settling time.", file=sys.stderr)
        return 2

    pin = GPIO_MAP[feature]
    orig, source = GpioController.get_pin_state(pin)
    if source not in ("pinctrl", "gpiod"):
        print("Cannot confirm the original rail state. Measurement cancelled.", file=sys.stderr)
        return 1

    print(f"Measure: {feature} (GPIO{pin})")
    online = Telemetry.ac_online()
    print("Power source:", "unknown" if online is None else "AC online" if online else "Battery")
    print(f"Current state: {'ON' if orig else 'OFF'}")
    before = read_throttled()

    print(f"Before measurement ({feature} {'ON' if orig else 'OFF'}):")
    print_firmware_power(before)
    changed = False
    try:
        first = sample_battery_power(seconds, interval)
        if not first:
            print("Sampling failed.")
            return 1
        changed = True
        if GpioController.set_feature(feature, not orig):
            print("Could not switch the rail for measurement.", file=sys.stderr)
            return 1
        time.sleep(settle)
        second = sample_battery_power(seconds, interval)
        on, off = (first, second) if orig else (second, first)
        # A live under-voltage can clear as soon as the load is removed.
        print(f"After measurement ({feature} {'OFF' if orig else 'ON'}):")
        after = read_throttled()
        print_firmware_power(after)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return 130
    finally:
        if changed:
            restore_failed = GpioController.set_feature(feature, orig)
            if restore_failed:
                print(f"Could not restore {feature}. Check the rail state.", file=sys.stderr)

    if restore_failed:
        return 1
    if after is None:
        print("Under-voltage check: unavailable")
    elif after & 1:
        print("Warning: the Pi reports under-voltage now.")
    elif after & (1 << 16):
        if before is not None and not before & (1 << 16):
            print("Warning: under-voltage occurred during measurement.")
        else:
            print("Warning: under-voltage has occurred since boot.")

    if not on or not off:
        print("Sampling failed.")
        return 1

    print("\nResults")
    print("----------------")
    print(f"OFF: {off['power_mean']:.2f} W")
    print(f"ON : {on['power_mean']:.2f} W")
    print(f"Δ   {on['power_mean'] - off['power_mean']:+.2f} W")
    return 0
