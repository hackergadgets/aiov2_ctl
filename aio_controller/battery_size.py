from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
import os
import re
import signal
import subprocess
import sys
import time
from .config import _rewrite_firmware_config
from .power import PT_SUPPLIES, _pt_int, battery_supply, charger_state, read_battery, read_temperature
from .status import boot_file


# ---- the battery's size and the gauge calibration: --battery-size and --battery-calibrate (#545)
#
# The overlay is PeterCxy's, in the uConsole kernel: https://forum.clockworkpi.com/t/16382/42. It sets only the two
# design figures. At boot the kernel's battery driver gives the first to the AXP228's gauge and shows the second as
# the full energy. Charge voltage, charge current and the cut-off voltage are not touched by anything here.

BATTERY_BEGIN = "# BEGIN aiov2_ctl battery"
BATTERY_END = "# END aiov2_ctl battery"
BATTERY_OVERLAY = "clockworkpi-custom-battery"
CELL_MAH = (1000, 4000)                 # one 18650 cell; labels far above this are not believable
CELL_COUNT = (1, 4)
CELL_VOLTS = 3.6                        # the typical voltage the overlay's author works with
BATTERY_SIZE_USAGE = "Usage: aiov2_ctl --battery-size [status | <mAh of one cell> x<how many> | normal] [--yes]"

BatterySize = tuple[int, int]           # charge in uAh, energy in uWh


def battery_size(mah: int, count: int) -> BatterySize:
    """The overlay's two numbers for `count` cells of `mah` side by side, as the uConsole wires them."""
    for value, (low, high), what in ((mah, CELL_MAH, "mAh for one 18650 cell"), (count, CELL_COUNT, "cells")):
        if not low <= value <= high:
            raise ValueError(f"{value} is outside the range I allow: {low} to {high} {what}")
    charge = mah * count * 1000
    return charge, round(charge * CELL_VOLTS)


def battery_size_line(size: BatterySize) -> str:
    return f"dtoverlay={BATTERY_OVERLAY},charge_full_design_uah={size[0]},energy_full_design_uwh={size[1]}"


def _battery_size_split(text: str) -> tuple[str, BatterySize | None]:
    """The file without our block, and the size that block held."""
    lines = re.findall(r"[^\r\n]*(?:\r\n?|\n)|[^\r\n]+\Z", text)
    starts = [i for i, line in enumerate(lines) if line.strip() == BATTERY_BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == BATTERY_END]
    if not starts and not ends:
        return text, None
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise ValueError("incomplete or duplicate AIO battery markers")
    inside = [line.strip() for line in lines[starts[0] + 1:ends[0]]]
    match = re.fullmatch(rf"dtoverlay={BATTERY_OVERLAY},charge_full_design_uah=(\d+),energy_full_design_uwh=(\d+)",
                         inside[1] if len(inside) == 3 else "")
    if not match or inside[0] != "[all]" or inside[2] != "dtoverlay=":
        raise ValueError("unexpected settings inside AIO battery markers")
    below = [line.strip() for line in lines[ends[0] + 1:] if line.strip() and not line.lstrip().startswith("#")]
    # settings added below our block rely on its two resets, unless they begin with their own
    keep = [lines[starts[0] + 1], lines[starts[0] + 3]] if below and below[:2] != ["[all]", "dtoverlay="] else []
    lines[starts[0]:ends[0] + 1] = keep
    return "".join(lines), (int(match[1]), int(match[2]))


def battery_size_by_hand(rest: str) -> str:
    """A battery overlay line somebody else put in, or ''."""
    return next((line.strip() for line in re.split(r"\r\n?|\n", rest)
                 if re.match(rf"\s*dtoverlay\s*=\s*{BATTERY_OVERLAY}\b", line)), "")


def battery_size_text(text: str, size: BatterySize | None) -> str:
    """Replace just our battery block, or remove it for None. Refuses when someone has set it by hand."""
    rest, _ = _battery_size_split(text)
    if size is None:
        return rest
    hand = battery_size_by_hand(rest)
    if hand:
        raise ValueError(f"the battery size is already set by hand: {hand}")
    if not re.search(r"^\s*dtoverlay\s*=\s*clockworkpi-uconsole", rest, re.MULTILINE):
        raise ValueError("there is no clockworkpi-uconsole overlay here for the battery line to follow")
    newline = "\r\n" if "\r\n" in text else "\n"
    if rest and not rest.endswith(("\n", "\r")):
        rest += newline
    # the empty dtoverlay ends ours, so a setting added below does not go to it
    return rest + newline.join([BATTERY_BEGIN, "[all]", battery_size_line(size), "dtoverlay=", BATTERY_END]) + newline


def battery_overlay_problem(boot: Path) -> str:
    """Why the overlay cannot be used on this machine, or ''."""
    path = boot / "overlays" / f"{BATTERY_OVERLAY}.dtbo"
    try:
        blob = path.read_bytes()
    except OSError:
        return (f"This system has no {path}, so there is nothing for the line to load. It comes with Rex's uConsole "
                "kernel.")
    if b"charge_full_design_uah" not in blob or b"energy_full_design_uwh" not in blob:
        return f"{path} does not take the two settings this needs."
    return ""


def set_battery_size(size: BatterySize | None, path: str | Path | None = None) -> bool:
    return _rewrite_firmware_config(lambda text: battery_size_text(text, size), "battery", "battery size",
                                    size is None, path)


def _battery_size_words(size: BatterySize) -> str:
    return f"{size[0] // 1000} mAh, {size[1] / 1e6:.2f} Wh"


def battery_size_command(args: Sequence[str], root: str | Path = "", path: str | Path | None = None) -> int:
    """--battery-size: shows the change, and makes it with --yes. Answers go to stdout, where the app reads them."""
    rest = [a for a in args if a != "--yes"]
    word = " ".join(rest).strip().lower()
    match = re.fullmatch(r"(\d{1,6})\s*(?:mah)?(?:\s*x\s*|\s+)(\d{1,3})", word)
    if word not in ("", "status", "normal") and not match:
        print(BATTERY_SIZE_USAGE)
        return 2
    size: BatterySize | None = None
    if match:
        try:
            size = battery_size(int(match[1]), int(match[2]))
        except ValueError as exc:
            print(f"Refused: {exc}.")
            return 2
    where = Path(path or boot_file("config.txt"))
    try:
        text = where.read_bytes().decode("latin-1")
        others, now = _battery_size_split(text)
    except (OSError, ValueError) as exc:
        print(f"Could not read {where}: {exc}")
        return 1
    hand = battery_size_by_hand(others)
    problem = battery_overlay_problem(where.parent)
    running = read_battery(root)["design_wh"] if battery_supply(root) else None
    if hand:
        print(f"Battery size: set by hand in {where}, left alone\n  {hand}")
    elif now:
        print(f"Battery size: {_battery_size_words(now)}\n  {battery_size_line(now)}")
    else:
        print("Battery size: normal, whatever the kernel assumes")
    if running:
        print(f"In use now: {running:.2f} Wh" + ("" if not now or abs(running - now[1] / 1e6) < 0.02 else
                                                 ", until you restart the uConsole"))
    if word in ("", "status"):
        if problem:
            print(problem)
        return 0
    if match and problem:
        print(f"{problem} Nothing has been changed.")
        return 1
    if hand:
        print("Remove that line first if you want this to manage it. Nothing has been changed.")
        return 1
    if now == size:
        print("Nothing to change.")
        return 0
    try:
        battery_size_text(text, size)
    except ValueError as exc:
        print(f"{where}: {exc}. Nothing has been changed.")
        return 1
    if size:
        print(f"\n{match[2]} x {match[1]} mAh is {_battery_size_words(size)} at {CELL_VOLTS} V. "
              f"This adds to {where}:\n  {battery_size_line(size)}")
        again = f"{match[1]} x{match[2]}"
    else:
        print(f"\nThis removes the battery line aiov2_ctl added to {where}.")
        again = "normal"
    if "--yes" not in args:
        print(f"\nNothing has been changed. To do it: sudo aiov2_ctl --battery-size {again} --yes")
        return 0
    if os.geteuid() != 0:
        print(f"\nThat needs root. Run: sudo aiov2_ctl --battery-size {again} --yes")
        return 1
    if not set_battery_size(size, path):
        print("The change did not finish. In a terminal, run the same command to see why.")
        return 1
    print("Restart the uConsole for it to take effect.")
    return 0


# The calibrate control is yatli's, carried by Rex's kernel: https://forum.clockworkpi.com/t/9318. Writing 1 sets
# two bits in the AXP228's gauge register and 0 clears them. Reading gives 0 off, 32 on and waiting, 48 on and running.
CALIBRATE_ON = 32
CALIBRATE_RUNNING = 16
CALIBRATE_FULL_VOLTS = 4.10             # lower than this is not a full cell
CALIBRATE_FULL_AMPS = 0.3               # still taking more than this is not full either
CALIBRATE_HOT = 80.0                    # rest the load at this, before the processor slows itself at 85 C
CALIBRATE_COOL = 70.0
CALIBRATE_USAGE = "Usage: aiov2_ctl --battery-calibrate [status | start | load | stop] [--yes]"
CALIBRATE_STEPS = """Calibrating takes a full charge, a full discharge and another full charge. If your cells are not
the standard ones, set their size first with --battery-size and restart.

  1. Charge until it is full, and leave the charger in.
  2. Start:  sudo aiov2_ctl --battery-calibrate start --yes
  3. Unplug the charger and use it properly until it switches off. Letting it sit idle has failed for people.
     Play a video, or run:  aiov2_ctl --battery-calibrate load --yes
  4. Charge it to full again without stopping.

It runs until the battery is flat, so save your work first. If you have the safe shutdown on, it powers off
tidily just before that. I do not know if the gauge misses that last part. You can stop at any time:
  sudo aiov2_ctl --battery-calibrate stop"""
CALIBRATE_LOAD = ("import os,sys\np=int(sys.argv[1])\nwhile os.getppid()==p:\n"
                  " for i in range(300000): i*i")        # ends by itself if the command that started it is gone


def calibrate_words(value: int | None) -> str:
    if value is None:
        return "this kernel has no calibrate control. Rex's uConsole kernel has one"
    if not value & (CALIBRATE_ON | CALIBRATE_RUNNING):
        return "off"
    return "on and running" if value & CALIBRATE_RUNNING else "on, waiting to begin"


def calibrate_not_ready(root: str | Path = "") -> str:
    """Why a calibration should not start now, or ''. It has to begin with a full battery."""
    bat = read_battery(root)
    volts, amps = bat["volts"], bat["amps"]
    if volts is None:
        return "The battery voltage cannot be read."
    if charger_state(root)[0] is not True:
        return "Connect the charger first. It has to begin with a full battery."
    if volts < CALIBRATE_FULL_VOLTS:
        return f"The battery is at {volts:.2f} V, which is not full. Charge it first."
    if bat["direction"] == "in" and amps is not None and amps >= CALIBRATE_FULL_AMPS:
        return f"The battery is still taking {amps:.1f} A, so it is not full yet."
    return ""


def calibrate_load(root: str | Path = "", spawn: Callable[..., Any] = subprocess.Popen,
                   sleep: Callable[[float], object] = time.sleep) -> int:
    """Keep half the cores busy until the charger goes in, Ctrl+C or the power goes. Changes no settings."""
    workers: list[Any] = []

    def rest() -> None:
        while workers:
            worker = workers.pop()
            worker.kill()
            worker.wait()

    def interrupted(*_: object) -> None:
        raise KeyboardInterrupt

    before = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGTERM, signal.SIGHUP)}
    turns, hot = 0, False
    try:
        while charger_state(root)[0] is False:
            heat = read_temperature(root)
            hot = heat is None or heat >= (CALIBRATE_COOL if hot else CALIBRATE_HOT)
            if hot:
                rest()
            while not hot and len(workers) < max(1, (os.cpu_count() or 2) // 2):
                workers.append(spawn([sys.executable, "-c", CALIBRATE_LOAD, str(os.getpid())],
                                     stdin=subprocess.DEVNULL, start_new_session=True))
            if turns % 12 == 0:
                volts = read_battery(root)["volts"]
                print(("unknown" if volts is None else f"{volts:.2f}") + " V, " +
                      ("temperature unknown" if heat is None else f"{heat:.0f} C") +
                      (", resting to cool down" if hot else ""), flush=True)
                os.sync()               # the power goes without warning at the end
            turns += 1
            sleep(5)
        print("Stopped the load: the charger is in, or it cannot be read.")
    except KeyboardInterrupt:
        print("\nStopped the load. The calibration itself is still on: finish it by using the uConsole, or turn it "
              "off with sudo aiov2_ctl --battery-calibrate stop")
    finally:
        rest()
        for sig, handler in before.items():
            signal.signal(sig, handler)
    return 0


def battery_calibrate_command(args: Sequence[str], root: str | Path = "",
                              load: Callable[..., int] = calibrate_load) -> int:
    rest = [a for a in args if a != "--yes"]
    what = rest[0].lower() if rest else "status"
    if len(rest) > 1 or what not in ("status", "start", "load", "stop"):
        print(CALIBRATE_USAGE)
        return 2
    name = battery_supply(root)
    control = Path(root or "/") / PT_SUPPLIES.lstrip("/") / (name or "none") / "calibrate"
    value = _pt_int(root, Path(PT_SUPPLIES) / name / "calibrate") if name else None
    if what == "status" or value is None:
        print(f"Gauge calibration: {calibrate_words(value)}.")
        if what == "status" and value is not None:
            print("\n" + CALIBRATE_STEPS)
        return 0 if what == "status" else 1
    on = bool(value & (CALIBRATE_ON | CALIBRATE_RUNNING))
    if what == "stop" and not on:
        print("Gauge calibration is already off.")
        return 0
    if what == "start":
        if on:
            print(f"Gauge calibration: {calibrate_words(value)}.")
            return 0
        why = calibrate_not_ready(root)
        if why:
            print(why + " Nothing has been changed.")
            return 1
    if what == "load":
        if not on:
            print("Start the calibration first: sudo aiov2_ctl --battery-calibrate start --yes")
            return 1
        if charger_state(root)[0] is not False:
            print("Unplug the charger first. This only makes sense on battery.")
            return 1
    if what != "stop" and "--yes" not in args:
        if what == "start":
            print(CALIBRATE_STEPS)
        else:
            print("This keeps the processor busy until the battery is flat and the uConsole switches off. "
                  "Save your work first. Ctrl+C stops it.")
        print(f"\nNothing has been changed. To go ahead: {'sudo ' if what == 'start' else ''}"
              f"aiov2_ctl --battery-calibrate {what} --yes")
        return 0
    if what == "load":
        return load(root)
    if os.geteuid() != 0:
        print(f"That needs root. Run: sudo aiov2_ctl --battery-calibrate {what}{' --yes' if what == 'start' else ''}")
        return 1
    try:
        control.write_text("1\n" if what == "start" else "0\n")
    except OSError as exc:
        print(f"The gauge did not take it: {exc}")
        return 1
    value = _pt_int(root, Path(PT_SUPPLIES) / (name or "") / "calibrate")
    if value is None or bool(value & (CALIBRATE_ON | CALIBRATE_RUNNING)) != (what == "start"):
        print(f"The gauge did not take it. It reads {value}.")
        return 1
    print("Calibration is on. Now unplug the charger and use the uConsole properly until it switches off, then charge "
          "it to full without stopping." if what == "start" else "Calibration is off.")
    return 0
