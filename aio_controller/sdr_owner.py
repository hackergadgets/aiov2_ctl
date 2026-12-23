from collections.abc import Callable, Mapping
from pathlib import Path
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from .adsb_feed import ADSB_FEED_SERVICE, adsb_problem
from .config import GPIO_MAP, INSTALLED_PATH
from .gpio import GpioController


# ==============================
# Which program has the SDR dongle
# ==============================
# One dongle, and several programs that want it (#549). Nothing is saved here: the owner is whatever is running. A
# change stops and starts things once, when asked, and never again by itself.
SDR_OWNERS = ("app", "adsb", "ais", "sdrpp")
SDR_OWNER_TITLES = {"app": "the app", "adsb": "ADS-B (readsb)", "ais": "AIS-catcher", "sdrpp": "SDR++"}
SDR_OWNER_UNITS = {"adsb": "readsb.service", "ais": "ais-catcher.service"}
SDR_OWNER_PROGRAMS = {"readsb": "adsb", "AIS-catcher": "ais", "sdrpp": "sdrpp"}
# What else opens the dongle, as the app's own busy checks list it. Named on screen before it is ever stopped.
SDR_OTHER_PROGRAMS = ("dump1090-fa", "dump1090", "rtl_tcp", "rtl_fm", "rtl_sdr", "rtl_433", "cubic_sdr", "gqrx",
                      "satdump", "acarsdec", "dumpvdl2", "dumphfdl", "welle-cli")
SDR_WINDOW_PROGRAMS = ("sdrpp", "gqrx", "cubic_sdr")     # opened from the app's launcher, but never its own receiver


def sdr_unit_state(unit: str) -> tuple[bool, str] | None:
    """(installed, ActiveState) for a service, or None when systemd did not answer."""
    out = GpioController.run(["systemctl", "show", unit, "-p", "LoadState", "-p", "ActiveState"])
    found = dict(line.split("=", 1) for line in (out or "").splitlines() if "=" in line)
    if "LoadState" not in found or "ActiveState" not in found:
        return None
    return found["LoadState"] == "loaded", found["ActiveState"]


def sdr_process_list(proc: str | Path = "/proc") -> list[dict]:
    """Every process as {pid, ppid, name, args}. Arguments stay here: they are never printed."""
    out = []
    for folder in Path(proc).iterdir():
        if not folder.name.isdecimal():
            continue
        try:
            stat = (folder / "stat").read_text(errors="replace")
            args = (folder / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:                          # it finished while we were looking
            continue
        name, _, rest = stat.partition("(")[2].rpartition(")")
        fields = rest.split()
        if len(fields) > 1 and fields[0] != "Z":
            out.append({"pid": int(folder.name), "ppid": int(fields[1]), "name": name, "args": args})
    return out


def _sdr_app_started(process: dict, by_pid: dict[int, dict]) -> bool:
    """Whether the Ops app or an aiov2_ctl command started this process."""
    seen = set()
    parent = by_pid.get(process["ppid"])
    while parent is not None and parent["pid"] not in seen:
        seen.add(parent["pid"])
        if any(arg in ("ops_gui", "ops_agent") or arg.startswith(("ops_gui.", "ops_agent."))
               or os.path.basename(arg) in ("aiov2_ctl", "aiov2_ctl.py", "ops.py")
               or os.path.basename(os.path.dirname(arg)) in ("ops_gui", "ops_agent") for arg in parent["args"][:4]):
            return True
        parent = by_pid.get(parent["ppid"])
    return False


def sdr_holders(units: dict[str, tuple[bool, str] | None], processes: list[dict]) -> list[dict]:
    """Who has the dongle, or is waiting to take it: [{id, owner, title, kind}]. Pure.

    kind is 'service', 'program' or 'app' (a receiver the app itself started, which only the app may stop)."""
    from .install import readsb_uses_rtlsdr
    by_pid = {p["pid"]: p for p in processes}
    out = []
    in_service = set()
    # A readsb that cannot read the dongle has it read by its own feed service, which starts and stops with it.
    feed = units.get(ADSB_FEED_SERVICE)
    fed = feed is not None and feed[1] in ("active", "activating", "reloading")
    # The app and --decode run a feed of their own too, which is not the service's.
    feeders = {p["pid"] for p in processes if "--adsb-feed" in p["args"][:4] and not _sdr_app_started(p, by_pid)}
    for owner, unit in SDR_OWNER_UNITS.items():
        state = units.get(unit)
        # A service that keeps failing on a busy dongle sits in "activating" and would grab it once it is free.
        if state is None or state[1] not in ("active", "activating", "reloading"):
            continue
        program = "readsb" if owner == "adsb" else "AIS-catcher"
        running = [p for p in processes if p["name"] == program and not _sdr_app_started(p, by_pid)]
        # the service's own process is a child of systemd, not of somebody's terminal
        in_service.update(p["pid"] for p in running if p["ppid"] == 1)
        if owner == "adsb" and fed:
            in_service.update(p["pid"] for p in processes if p["ppid"] in feeders)
        elif owner == "adsb" and running and not any(readsb_uses_rtlsdr(p["args"]) for p in running):
            continue                             # fed over the network, so the dongle is not its business
        out.append({"id": unit, "owner": owner, "title": unit, "kind": "service"})
    for p in processes:
        name = p["name"]
        if p["pid"] in in_service or name not in (*SDR_OWNER_PROGRAMS, *SDR_OTHER_PROGRAMS):
            continue
        if name == "readsb" and not readsb_uses_rtlsdr(p["args"]):
            continue
        title = "SDR++" if name == "sdrpp" else name
        if name not in SDR_WINDOW_PROGRAMS and _sdr_app_started(p, by_pid):
            out.append({"id": f"{name}:{p['pid']}", "owner": "app", "title": title, "kind": "app"})
        else:
            out.append({"id": f"{name}:{p['pid']}", "owner": SDR_OWNER_PROGRAMS.get(name, ""),
                        "title": f"{title} (process {p['pid']})", "kind": "program"})
    return out


def sdr_owner_state() -> dict:
    """Everything a change is decided from. Read only."""
    units = {unit: sdr_unit_state(unit) for unit in (*SDR_OWNER_UNITS.values(), ADSB_FEED_SERVICE)}
    built = Path.home() / ".local/share/aiov2_ctl/ais/current/bin/AIS-catcher"      # the app's own build
    pin = GPIO_MAP.get("SDR")
    try:
        processes = sdr_process_list()
    except OSError:
        processes = None
    return {
        "readable": processes is not None and None not in units.values(),
        "holders": sdr_holders(units, processes or []),
        "units": units,
        "sdrpp": bool(shutil.which("sdrpp")),
        "ais": bool(shutil.which("AIS-catcher")) or os.access(built, os.X_OK),
        "rail": "unknown" if pin is None else GpioController.rail_state(pin),
        "display": bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),
        "root": os.geteuid() == 0,
    }


def sdr_owner_plan(owner: str, state: dict) -> dict:
    """What giving the dongle to `owner` would do. Pure.

    {stops: holders to stop, app: the app's own receivers in the way, rail: switch it on, start: 'service',
    'program' or '', after: what is left for the app to start, problem: why it cannot be done}"""
    unit = SDR_OWNER_UNITS.get(owner)
    installed, active = (state["units"].get(unit) or (False, "")) if unit else (False, "")
    plan = {"owner": owner, "stops": [], "app": [], "rail": state["rail"] == "off", "start": "", "after": "",
            "problem": ""}
    if not state["readable"]:
        plan["problem"] = "Could not read what is running, so nothing can be changed safely."
    elif owner == "adsb" and not installed:
        plan["problem"] = "readsb is not installed as a service. Add the aircraft receiver in the installer first."
    elif owner == "ais" and not (installed or state["ais"]):
        plan["problem"] = "AIS-catcher is not installed. Set it up from the AIS card on the Decoders tab first."
    elif owner == "sdrpp" and not state["sdrpp"]:
        plan["problem"] = "SDR++ is not installed. Add it with: sudo aiov2_ctl --add-apps"
    has_it = [h for h in state["holders"] if h["owner"] == owner]
    if owner == "adsb" and not has_it and (state["units"].get(ADSB_FEED_SERVICE) or (False, ""))[0]:
        active = ""                              # running with nothing to hear: starting it brings its feed back
    if owner == "ais" and any(h["kind"] == "app" and h["title"] == "AIS-catcher" for h in state["holders"]):
        # the app's own AIS decoder is AIS-catcher too
        has_it = [h for h in state["holders"] if h["kind"] == "app" and h["title"] == "AIS-catcher"]
    for h in state["holders"]:
        if h not in has_it:
            plan["app" if h["kind"] == "app" else "stops"].append(h)
    if owner == "app":
        plan["after"] = "app"
    elif unit and installed:
        if active != "active" and not has_it:
            plan["start"] = "service"
    elif owner == "ais":
        plan["after"] = "" if has_it else "ais"
    elif owner == "sdrpp" and not has_it:
        plan["start"] = "program"
        if state["root"] and not plan["problem"]:
            plan["problem"] = "SDR++ has to be started by your own user. Run this again without sudo."
        elif not state["display"] and not plan["problem"]:
            plan["problem"] = "SDR++ needs the desktop. Run this from a terminal on the uConsole's own screen."
    return plan


def sdr_plan_lines(plan: dict) -> list[str]:
    """The plan in words, everything it would stop by name."""
    owner = plan["owner"]
    out = [f"Stops {h['title']}." for h in plan["stops"]]
    if plan["rail"]:
        out.append("Switches the SDR rail on.")
    if plan["start"] == "service":
        out.append(f"Starts {SDR_OWNER_UNITS[owner]}.")
    elif plan["start"] == "program":
        out.append("Opens SDR++.")
    return out


SDRPP_SINK = "linux_pulseaudio_sink"
SDRPP_SINK_NAME = "PulseAudio Sink"


def sdrpp_config() -> Path | None:
    """The person's own SDR++ settings, or None before its first run. SDR++ Brown, which the installer adds, keeps them
    in sdrpp-brown and the original in sdrpp. With both there, the one written last is the one in use."""
    found = []
    for folder in ("sdrpp-brown", "sdrpp"):
        path = Path.home() / ".config" / folder / "config.json"
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            pass
    return max(found)[1] if found else None


def sdrpp_sound_text(text: str) -> tuple[str, Path]:
    """(the settings with the PulseAudio sink added, the module file it needs). Raises ValueError with the reason. The
    layout is SDR++'s own: moduleInstances holds {name: {"module", "enabled"}} and modulesDirectory its modules."""
    try:
        conf = json.loads(text)
        made, folder = conf["moduleInstances"], conf["modulesDirectory"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("its settings could not be understood") from None
    if not isinstance(made, dict) or not isinstance(folder, str) or not folder.startswith("/"):
        raise ValueError("its settings could not be understood")
    if SDRPP_SINK_NAME in made:
        raise ValueError(f"it already has something called {SDRPP_SINK_NAME}")
    made[SDRPP_SINK_NAME] = {"enabled": True, "module": SDRPP_SINK}
    return json.dumps(conf, indent=4, ensure_ascii=False), Path(folder) / f"{SDRPP_SINK}.so"


def sdrpp_sound_problem(config: Path | None, processes: list[dict]) -> str:
    """Why the sink cannot be added just now, or ""."""
    if any(p["name"] == "sdrpp" for p in processes):
        return "SDR++ is running and would write over the change. Close it first."
    if config is None:
        return "SDR++ has no settings yet. Open it once, close it, then try again."
    try:
        _, module = sdrpp_sound_text(config.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"The sink could not be added to SDR++: {exc}."
    if not module.is_file():
        return f"This SDR++ does not have the module it needs ({module})."
    return ""


def sdrpp_sound_offer() -> bool:
    """Whether adding the sink would help and can be done now."""
    if not sdr_sound_note() or os.geteuid() == 0:
        return False
    try:
        return not sdrpp_sound_problem(sdrpp_config(), sdr_process_list())
    except OSError:
        return False


def sdrpp_sound_command(args: list[str]) -> int:
    """--sdrpp-sound [--yes]: add SDR++'s PulseAudio sink to your own settings. Shows the change, and makes it with
    --yes, keeping a copy."""
    from .install import _atomic_write
    if args not in ([], ["--yes"]):
        print("Usage: aiov2_ctl --sdrpp-sound [--yes]", file=sys.stderr)
        return 2
    if os.geteuid() == 0:
        print("These are your own SDR++ settings. Run this again without sudo.", file=sys.stderr)
        return 1
    if not sdr_sound_note():
        print("Nothing to do. SDR++ already has the sink, or this system does not need it.")
        return 0
    config = sdrpp_config()
    try:
        problem = sdrpp_sound_problem(config, sdr_process_list())
        if problem:
            print(f"{problem} Nothing was changed.", file=sys.stderr)
            return 1
        config = config.resolve()
        print(f"This adds one module to {config}:")
        print(f'  "{SDRPP_SINK_NAME}": {{"enabled": true, "module": "{SDRPP_SINK}"}}')
        if not args:
            print("Nothing has been changed. To do it: aiov2_ctl --sdrpp-sound --yes")
            return 0
        original = config.read_bytes()
        updated, _ = sdrpp_sound_text(original.decode("utf-8"))
        mode = stat.S_IMODE(config.stat().st_mode)
        backup = config.with_name(f"{config.name}.aio-backup-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
        _atomic_write(backup, original, mode=mode, binary=True)
        if any(p["name"] == "sdrpp" for p in sdr_process_list()):
            print("SDR++ has just been opened. Close it and try again. Nothing was changed.", file=sys.stderr)
            return 1
        _atomic_write(config, updated.encode("utf-8"), mode=mode, binary=True, expected_original=original)
    except (OSError, ValueError) as exc:
        print(f"SDR++ was not changed: {exc}", file=sys.stderr)
        return 1
    print(f"Added. Your settings from before are in {backup}")
    print("In SDR++, pick PulseAudio under Sinks. It is remembered after that.")
    return 0


def sdr_sound_note(info: Mapping[str, str] | None = None, config: Path | None = None) -> str:
    """What SDR++ needs on Debian 13 before it makes a sound, or "" when it is set up or does not apply."""
    from .install import read_os_release
    info = read_os_release() if info is None else info
    if info.get("ID") not in ("debian", "raspbian") or info.get("VERSION_ID") != "13":
        return ""
    config = config or sdrpp_config()
    try:
        if config and SDRPP_SINK in config.read_text(encoding="utf-8", errors="replace"):
            return ""
    except OSError:
        pass
    return ("SDR++ is silent on Debian 13 until you add its PulseAudio sink. In SDR++ open Module Manager, add "
            "linux_pulseaudio_sink, then pick your output under Sinks. It is remembered after that.")


def print_sdr_owner_status() -> int:
    state = sdr_owner_state()
    if not state["readable"]:
        print("Could not read what is running.", file=sys.stderr)
        return 1
    holders = state["holders"]
    names = [("the app or an aiov2_ctl command (" + h["title"] + ")") if h["kind"] == "app" else h["title"]
             for h in holders]
    print("SDR dongle: " + (" and ".join(names) if names else "free, no radio program is running"))
    if len(holders) > 1:
        print("Only one program can use the dongle at a time.")
    print(f"SDR rail:   {state['rail']}")
    print("Change it with: aiov2_ctl --sdr-owner app|adsb|ais|sdrpp")
    return 0


def _sdr_stop(holder: dict) -> bool:
    if holder["kind"] == "service":
        return GpioController._run_service("stop", holder["id"]) == 0
    import signal
    name, _, pid = holder["id"].rpartition(":")
    # Ask again right before the signal: a process number can be used again by something else.
    if not any(p["pid"] == int(pid) and p["name"] == name for p in sdr_process_list()):
        return True
    try:
        os.kill(int(pid), signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return True


def _sdr_rail_on() -> bool:
    if GpioController.set_feature("SDR", True) == 0:
        return True
    if os.geteuid() == 0:
        return False
    try:
        return subprocess.run(["sudo", "-n", INSTALLED_PATH, "SDR", "on"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, check=False, timeout=40).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _sdr_adsb_wait(tries: int = 30) -> str:
    """"" once readsb, and the feed when it has one, is up and aircraft.json has been written, or what is wrong."""
    from .install import readsb_json_present
    settled = 0
    unit = SDR_OWNER_UNITS["adsb"]
    for _ in range(tries):
        time.sleep(1)
        up = (sdr_unit_state(unit) or (False, ""))[1] == "active"
        feed = sdr_unit_state(ADSB_FEED_SERVICE)
        fed = feed is None or not feed[0] or feed[1] == "active"
        settled = settled + 1 if up and fed and readsb_json_present() else 0
        if settled == 2:                         # a service that keeps failing is up for a moment too
            return ""
    if not up:
        return f"{unit} started but did not stay up. See: systemctl status {unit}"
    if not fed:
        return f"readsb is up but the feed that reads the dongle for it is not. See: systemctl status {ADSB_FEED_SERVICE}"
    return f"{unit} is up but has not written aircraft.json. See: systemctl status {unit}"


def _sdr_start(plan: dict) -> str:
    """Start the new owner. "" when it is running a moment later, or what went wrong."""
    if plan["start"] == "service":
        unit = SDR_OWNER_UNITS[plan["owner"]]
        if GpioController._run_service("start", unit) != 0:
            return f"Could not start {unit}. Try: sudo systemctl start {unit}"
        if plan["owner"] == "adsb":
            return _sdr_adsb_wait()
        time.sleep(2)
        if (sdr_unit_state(unit) or (False, ""))[1] != "active":
            return f"{unit} started but did not stay up. See: systemctl status {unit}"
        return ""
    try:
        opened = subprocess.Popen(["sdrpp"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return f"Could not open SDR++: {exc.strerror or exc}"
    time.sleep(2)
    return "" if opened.poll() is None else "SDR++ closed again straight away. Run sdrpp in a terminal to see why."


def _sdr_wait(owner: str, blocked: Callable[[dict], object], tries: int = 12) -> dict:
    """Read the plan again until `blocked(plan)` is empty, for up to six seconds."""
    for attempt in range(tries):
        plan = sdr_owner_plan(owner, sdr_owner_state())
        if plan["problem"] or not blocked(plan):
            break
        if attempt < tries - 1:
            time.sleep(0.5)
    return plan


def sdr_owner_apply(owner: str, expected: list[str] | None = None) -> int:
    """Make the change, naming each thing before it is stopped. Whatever fails, nothing is put back by itself."""
    plan = _sdr_wait(owner, lambda p: p["app"])           # the app may still be letting go
    if owner == "adsb":
        plan["problem"] = plan["problem"] or adsb_problem()
    if plan["problem"]:
        print(plan["problem"], file=sys.stderr)
        return 1
    if plan["app"]:
        names = ", ".join(sorted({h["title"] for h in plan["app"]}))
        print(f"The app or an aiov2_ctl command is using the dongle ({names}). Stop it there first. "
              "Nothing was changed.", file=sys.stderr)
        return 1
    if expected is not None:
        extra = [h["title"] for h in plan["stops"] if h["id"] not in expected]
        if extra:
            print(f"{' and '.join(extra)} started using the dongle since you were asked. Nothing was changed. "
                  "Choose again.", file=sys.stderr)
            return 1
    for holder in plan["stops"]:
        print(f"Stopping {holder['title']}.")
        if not _sdr_stop(holder):
            way = f" Stop it yourself: sudo systemctl stop {holder['id']}" if holder["kind"] == "service" else \
                " It may belong to another user."
            print(f"Could not stop {holder['title']}.{way} Nothing was started.", file=sys.stderr)
            return 1
    if plan["stops"]:
        left = _sdr_wait(owner, lambda p: p["stops"] + p["app"])
        still = left["stops"] + left["app"]
        if left["problem"] or still:
            why = left["problem"] or (" and ".join(h["title"] for h in still) + " still has the dongle.")
            print(f"{why} Nothing was started.", file=sys.stderr)
            return 1
    if plan["rail"]:
        print("Switching the SDR rail on.")
        if not _sdr_rail_on():
            print("Could not switch the SDR rail on. Nothing was started.", file=sys.stderr)
            return 1
        time.sleep(2)                                       # the dongle takes a moment to appear on USB
    if plan["start"]:
        wrong = _sdr_start(plan)
        if wrong:
            print(wrong, file=sys.stderr)
            return 1
    if plan["after"] == "app":
        print("The dongle is free for the app. Open the SDR tab to use it.")
    elif plan["after"] == "ais":
        print("The dongle is free for AIS-catcher. Start it from the AIS card on the Decoders tab.")
    else:
        print(f"The dongle now belongs to {SDR_OWNER_TITLES[owner]}.")
    if owner == "sdrpp":
        note = sdr_sound_note()
        if note:
            print(note)
    return 0


def sdr_owner_command(state: str, yes: bool = False, as_json: bool = False, expected: str | None = None) -> int:
    """--sdr-owner: show who has the dongle, or hand it over. Without --yes it only says what would happen."""
    if state == "status":
        return print_sdr_owner_status()
    if yes:
        return sdr_owner_apply(state, None if expected is None else [e for e in expected.split(",") if e])
    plan = sdr_owner_plan(state, sdr_owner_state())
    if state == "adsb":
        plan["problem"] = plan["problem"] or adsb_problem()
    lines = sdr_plan_lines(plan)
    if as_json:
        print(json.dumps({"stops": [h["id"] for h in plan["stops"]], "app": bool(plan["app"]), "lines": lines,
                          "after": plan["after"], "problem": plan["problem"],
                          "note": sdr_sound_note() if state == "sdrpp" else "",
                          "sound": state == "sdrpp" and sdrpp_sound_offer()}))
        return 0
    if plan["problem"]:
        print(plan["problem"], file=sys.stderr)
        return 1
    print(f"Giving the SDR dongle to {SDR_OWNER_TITLES[state]}:")
    if plan["app"]:
        names = ", ".join(sorted({h["title"] for h in plan["app"]}))
        print(f"  The app or an aiov2_ctl command is using it ({names}). Stop it there first.")
    for line in lines:
        print(f"  {line}")
    if plan["after"] == "ais":
        print("  AIS-catcher is then started from the AIS card on the Decoders tab.")
    if not (lines or plan["app"] or plan["after"] == "ais"):
        print("  Nothing to do.")
        return 0
    if state == "sdrpp" and sdr_sound_note():
        print(f"  {sdr_sound_note()}")
        if sdrpp_sound_offer():
            print("  This adds it for you, best done first: aiov2_ctl --sdrpp-sound")
    print(f"Nothing has been changed. To do it: aiov2_ctl --sdr-owner {state} --yes")
    return 0
