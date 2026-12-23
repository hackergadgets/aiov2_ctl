from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TypedDict
import socket
import sys
import time
import subprocess
from .common import call_command
from .config import GPIO_MAP, load_config, read_boot_flag, save_config


def apply_mesh_on_boot(enabled: bool, update_config: bool = True, announce: bool = True) -> bool:
    from .gpio import GpioController
    if update_config:
        config = load_config()
        config["mesh_on_boot"] = bool(enabled)
        if not save_config(config):
            if announce:
                print("Could not save the Meshtastic boot setting.", file=sys.stderr)
            return False

    action = ["enable"] if enabled else ["disable", "--now"]
    status = call_command(
        ["sudo", "-n", "systemctl", *action, "meshtasticd"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # Read the service's state back rather than trust the call: a sudo -n that could not get root, or a systemd
    # that refused, would otherwise be announced as a change that never happened (#267).
    observed = GpioController._service_enabled("meshtasticd")
    took = status == 0 and observed is bool(enabled)
    if announce:
        if observed is None:
            print("Could not verify Meshtastic autostart. Check systemctl is-enabled meshtasticd.")
        elif took and enabled:
            print("Meshtastic will start on boot.")
        elif took:
            print("Meshtastic will not start on boot (LORA controls startup).")
        else:
            print(f"Meshtastic autostart was not changed (needs root, or systemd refused). "
                  f"Try: sudo systemctl {' '.join(action)} meshtasticd")
    return took

def disable_mesh_autostart_if_default(announce: bool = True) -> bool:
    from .gpio import GpioController
    config = load_config()
    enabled = read_boot_flag(config, "mesh_on_boot")
    if enabled is None:
        if announce:
            print("Invalid mesh_on_boot setting. Leaving Meshtastic unchanged.", file=sys.stderr)
        return False
    if enabled:
        return False
    if not GpioController._service_enabled("meshtasticd"):
        return False
    # Only report it as disabled if reading the state back confirms it (#267): a sudo -n with no root leaves it
    # enabled, and claiming otherwise would be wrong.
    return apply_mesh_on_boot(False, update_config=False, announce=announce)


class MeshBootStatus(TypedDict):
    """An invalid preference and an unavailable systemd reading are independent."""

    config_enabled: bool | None
    service_enabled: bool | None


def get_mesh_on_boot_status() -> MeshBootStatus:
    from .gpio import GpioController
    config = load_config()
    config_enabled = read_boot_flag(config, "mesh_on_boot")
    service_enabled = GpioController._service_enabled("meshtasticd")
    return {
        "config_enabled": config_enabled,
        "service_enabled": service_enabled,
    }

def format_mesh_on_boot_status(status: MeshBootStatus) -> str:
    config_state = "on" if status["config_enabled"] else "off"
    service_state = "enabled" if status["service_enabled"] else "disabled"
    if status["service_enabled"] is None:
        service_state = "unknown"
    if status["config_enabled"] is None:
        config_state = "invalid"
        mode = "set mesh_on_boot to true or false"
    elif status["config_enabled"]:
        mode = "override enabled"
    else:
        mode = "default (LORA controls startup)"
    return f"Meshtastic autostart: {service_state} | mesh_on_boot: {config_state} ({mode})"

def print_mesh_on_boot_status() -> None:
    print(format_mesh_on_boot_status(get_mesh_on_boot_status()))

def report_and_disable_mesh_autostart_if_default(context_label: str | None = None) -> bool:
    if context_label:
        print(f"\n{context_label}")
    else:
        print("\nMeshtastic boot config status:")

    print_mesh_on_boot_status()
    meshtastic_disabled = disable_mesh_autostart_if_default(announce=False)
    if meshtastic_disabled:
        print("\nMeshtastic autostart disabled (LORA controls startup).")
        print("Override: aiov2_ctl --mesh-on-boot")
        print("Meshtastic boot config status:")
        print_mesh_on_boot_status()
    return meshtastic_disabled

def print_mesh_on_boot_status_hint(context_label: str | None = None) -> None:
    if context_label:
        print(f"\n{context_label}")
    else:
        print("\nMeshtastic boot config status:")
    print_mesh_on_boot_status()
    print("Override: aiov2_ctl --mesh-on-boot")


# ==============================
# How often the tray asks systemd about a service
# ==============================
# The tray used to ask "is readsb running?" on every one second tick. Each
# ask is a new process (and, when the answer was no, a sudo line in the
# journal), all to redraw a status line that changes a few times a day.
# Ten seconds is plenty for a status line.
SERVICE_CHECK_INTERVAL_S = 10


def service_check_due(rail_on: bool, visible: bool, last_asked: float | None, now: float,
                      forced: bool = False, interval: float = SERVICE_CHECK_INTERVAL_S) -> bool:
    """
    Should the tray ask systemd about a service now?

    rail_on     the power rail the service needs is on
    visible     the menu or window that shows the answer is open
    last_asked  when we last asked (same clock as now), None if never
    forced      the user just opened the menu or pressed start/stop, so
                the answer must be fresh

    A service whose rail is off cannot be running usefully, and nobody
    can see the answer while the menu is shut, so then we do not ask at
    all. Otherwise we ask at most once per interval.
    """
    if forced:
        return True
    if not rail_on and not visible:
        return False
    if last_asked is None:
        return True
    if now < last_asked:
        # The clock went backwards. Ask rather than wait an unknown time.
        return True
    return now - last_asked >= interval


# ==============================
# Which mesh program owns the LoRa radio
# ==============================
# The board has one SX1262 and only one program can drive it. The tool used to assume that program was
# meshtasticd and start it whenever the LORA rail came on, which fights anything else the owner runs on the radio.
LORA_OWNERS = ("meshtastic", "meshcore", "reticulum", "none")
LORA_OWNER_TITLES = {"meshtastic": "Meshtastic", "meshcore": "MeshCore", "reticulum": "Reticulum",
                     "none": "nothing managed by this tool"}
LORA_OWNER_KEY = "lora_owner"
MESHCORE_DESKTOP_PATH = "/usr/share/applications/meshcore-console.desktop"


def lora_owner(config: dict[str, object] | None = None) -> str:
    """The mesh program the LoRa radio is set to belong to. Meshtastic unless a valid other choice was saved."""
    if config is None:
        config = load_config()
        if LORA_OWNER_KEY not in config:
            config = _sudo_user_config()
    value = config.get(LORA_OWNER_KEY)
    return value if isinstance(value, str) and value in LORA_OWNERS else "meshtastic"


def _sudo_user_config(environ: Mapping[str, str] | None = None, euid: int | None = None,
                      home_of: Callable[[str], str] | None = None) -> dict[str, object]:
    """Under sudo, the settings of the user who ran it. A choice saved without root lands in that user's own
    settings, and the app switches rails through sudo, so root has to look there or it would start meshtasticd
    on a radio that was handed to something else. Only the owner name is ever taken from it, from a fixed list."""
    import json
    import os
    import pwd
    environ = os.environ if environ is None else environ
    user = environ.get("SUDO_USER")
    if (os.geteuid() if euid is None else euid) != 0 or not user or user == "root":
        return {}
    try:
        home = (home_of or (lambda name: pwd.getpwnam(name).pw_dir))(user)
        with open(Path(home) / ".config" / "aiov2_ctl" / "config.json") as f:
            data = json.load(f)
    except (KeyError, OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _quiet_ok(argv: list[str]) -> bool:
    try:
        return subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
                              timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def lora_stacks(ok: Callable[[list[str]], bool] = _quiet_ok, which: Callable[[str], str | None] | None = None,
                exists: Callable[[str], bool] | None = None) -> dict[str, dict[str, bool]]:
    """{'meshtastic' | 'meshcore' | 'reticulum': {'installed': bool, 'running': bool}}. Read only.

    Meshtastic is its service. MeshCore is the uConsole MeshCore console (meshcore-console), seen by its
    program or launcher and by a running process of that name; the Ops app's own built in MeshCore engine runs
    inside the app and is not seen here. Reticulum is rnsd."""
    import os
    import shutil
    which = which or shutil.which
    exists = exists or os.path.exists
    return {
        "meshtastic": {"installed": bool(which("meshtasticd")) or ok(["systemctl", "cat", "meshtasticd.service"]),
                       "running": ok(["systemctl", "is-active", "--quiet", "meshtasticd"])},
        "meshcore": {"installed": bool(which("meshcore-console")) or exists(MESHCORE_DESKTOP_PATH),
                     "running": ok(["pgrep", "-f", "meshcore[-_]console"])},
        "reticulum": {"installed": bool(which("rnsd")),
                      "running": ok(["pgrep", "-x", "rnsd"]) or ok(["systemctl", "is-active", "--quiet", "rnsd"])},
    }


def lora_owner_findings(owner: str, stacks: dict[str, dict[str, bool]]) -> list[tuple[str, str]]:
    """[(level, words)] about who has the radio against who it is set to belong to. Pure."""
    title = LORA_OWNER_TITLES.get(owner, owner)
    running = [name for name, s in stacks.items() if s.get("running")]
    out: list[tuple[str, str]] = []
    if len(running) > 1:
        names = " and ".join(LORA_OWNER_TITLES[n] for n in running)
        out.append(("warn", f"LoRa: {names} are running at once. The board has one radio and only one program "
                            "can drive it, so stop all but one."))
    for name in running:
        if name != owner:
            out.append(("warn", f"LoRa: {LORA_OWNER_TITLES[name]} is running, but the radio is set to belong to "
                                f"{title}. Stop it, or change the setting: aiov2_ctl --lora-owner {name}"))
    if owner in stacks and not stacks[owner].get("installed"):
        out.append(("info", f"LoRa: the radio is set to belong to {title}, which does not look installed."))
    if not out:
        if owner in running:
            out.append(("ok", f"LoRa: the radio belongs to {title}, and it is the only mesh program running."))
        else:
            out.append(("info", f"LoRa: the radio is set to belong to {title}. No mesh program is running."))
    return out


def print_lora_owner_status() -> int:
    owner, stacks = lora_owner(), lora_stacks()
    print(f"LoRa radio belongs to: {LORA_OWNER_TITLES[owner]} ({owner})")
    for name, s in stacks.items():
        state = "running" if s["running"] else "stopped"
        print(f"  {LORA_OWNER_TITLES[name]:<11} {'installed' if s['installed'] else 'not found':<10} {state}")
    tags = {"ok": "OK  ", "info": "INFO", "warn": "WARN"}
    for level, msg in lora_owner_findings(owner, stacks):
        print(f"{tags[level]}  {msg}")
    print("Change it with: aiov2_ctl --lora-owner meshtastic|meshcore|reticulum|none")
    return 0


def lora_owner_command(state: str) -> int:
    """--lora-owner: show or set which mesh program the LoRa radio belongs to.

    Setting it away from Meshtastic stops meshtasticd, because you asked, and from then on switching the LORA
    rail on leaves meshtasticd stopped. Nothing is ever started here, so nothing transmits as a side effect."""
    from .gpio import GpioController
    if state == "status":
        return print_lora_owner_status()
    config = load_config()
    config[LORA_OWNER_KEY] = state
    if not save_config(config):
        print("Could not save the LoRa owner setting.", file=sys.stderr)
        return 1
    title = LORA_OWNER_TITLES[state]
    print(f"The LoRa radio now belongs to {title}.")
    stacks = lora_stacks()
    if state != "meshtastic":
        if stacks["meshtastic"]["running"]:
            stopped = GpioController._run_service("stop", "meshtasticd.service") == 0
            print("Stopped meshtasticd so it lets go of the radio." if stopped else
                  "Could not stop meshtasticd. Stop it yourself: sudo systemctl stop meshtasticd")
            if not stopped:
                return 1
        print("Switching the LORA rail on will now leave meshtasticd stopped.")
        if GpioController._service_enabled("meshtasticd"):
            print("meshtasticd is still set to start at boot. Turn that off with: aiov2_ctl --mesh-on-boot off")
        if state != "none":
            print(f"This tool does not start {title} for you. Start it yourself once the LORA rail is on.")
    else:
        others = [LORA_OWNER_TITLES[n] for n in ("meshcore", "reticulum") if stacks[n]["running"]]
        if others:
            print(f"{' and '.join(others)} still running: close it before switching the LORA rail on, or the "
                  "two will fight over the radio.")
        print("meshtasticd starts the next time the LORA rail is switched on. Nothing was started now.")
    return 0


# ---- which satellites the GPS listens to (#541) -------------------------------------------------------------------
# The board's receiver starts on GPS with GLONASS and forgets anything else as soon as its rail goes off. OXOOOOX
# shared the command that moves it to GPS with BeiDou, and vileer worked out why it starts where it does:
# https://forum.clockworkpi.com/t/uconsole-aio-v2-rtl-sdr-lora-gps-rtc-usb-hub-usb-3-0-rj45-ethernet/20800?page=5
# The choice is saved here and sent again after each power on.
GPS_SYSTEMS_KEY = "gps_systems"
GPS_SYSTEMS_DEVICE = "/dev/ttyAMA0"
GPS_SYSTEMS = {"glonass": ("GPS with GLONASS", 5, "GL"), "beidou": ("GPS with BeiDou", 3, "BD")}
# OXOOOOX also restarted the receiver afterwards. On mine it changes over within seconds without that, so the restart,
# which throws the fix away, is left out.


def nmea_sentence(body: str) -> bytes:
    """`body` as the receiver wants it: a dollar sign, the checksum and a line ending."""
    checksum = 0
    for char in body.encode("ascii"):
        checksum ^= char
    return f"${body}*{checksum:02X}\r\n".encode("ascii")


def gps_systems_choice(config: dict[str, object] | None = None) -> str | None:
    """'glonass' or 'beidou' when that has been chosen, or None: then the receiver is never sent anything."""
    if config is None:
        config = load_config()
        if GPS_SYSTEMS_KEY not in config:
            config = _sudo_user_config()
    value = config.get(GPS_SYSTEMS_KEY)
    return value if isinstance(value, str) and value in GPS_SYSTEMS else None


def gps_systems_heard(lines: Iterable[str]) -> str | None:
    """Which choice these receiver lines belong to, going by who the satellites in view reports are about."""
    seen = {line[1:3] for line in lines if line[3:6] == "GSV"}
    if seen & {"BD", "GB"}:
        return "beidou"
    return "glonass" if "GL" in seen else None


def gps_systems_talk(choice: str | None, wait: float = 25.0, settle: float = 12.0,
                     connect: Callable[..., socket.socket] | None = None,
                     clock: Callable[[], float] = time.monotonic) -> tuple[str | None, str | None]:
    """Listen through gpsd, send `choice` if it is given and different, and listen again.
    Returns (systems heard, None) or (systems heard, what went wrong). Never prints or keeps a position."""
    try:
        conn = (connect or socket.create_connection)(("127.0.0.1", 2947), timeout=2)
    except OSError:
        return None, "gpsd is not running, and this goes through gpsd"
    pending = b""

    def listen(until: float, done: Callable[[list[str]], object]) -> list[str]:
        nonlocal pending
        lines: list[str] = []
        while clock() < until and not done(lines):
            try:
                chunk = conn.recv(8192)
            except TimeoutError:
                continue
            if not chunk:
                break
            *whole, pending = (pending + chunk).split(b"\n")
            lines += [line.decode("latin-1").strip() for line in whole if line.startswith(b"$")]
        return lines

    try:
        with conn:
            conn.settimeout(0.5)
            # json has to be on: without it gpsd acknowledged the command and the receiver never acted on it
            conn.sendall(b'?WATCH={"enable":true,"json":true,"nmea":true};\n')
            now = gps_systems_heard(listen(clock() + wait, gps_systems_heard))
            if now is None:
                return None, "the receiver was not heard"
            if choice is None or now == choice:
                return now, None
            data = nmea_sentence(f"PCAS04,{GPS_SYSTEMS[choice][1]}").hex()
            until = clock() + settle
            while clock() < until:
                conn.sendall(f'?DEVICE={{"path":"{GPS_SYSTEMS_DEVICE}","hexdata":"{data}"}};\n'.encode("ascii"))
                heard = [gps_systems_heard([line]) for line in listen(
                    clock() + 4, lambda got: any(gps_systems_heard([line]) == choice for line in got))]
                if choice in heard:
                    now = choice
                    return now, None
            return now, "the receiver did not change over"
    except OSError as exc:
        return None, f"gpsd stopped answering ({exc.strerror or exc})"


GPS_BAUD = 9600                     # what the board's receiver talks at from power on


def gps_help_gpsd(tries: int = 4, connect: Callable[..., socket.socket] | None = None,
                  clock: Callable[[], float] = time.monotonic) -> bool | None:
    """After the GPS rail comes on: if gpsd does not hear the receiver at once, tell gpsd the speed.

    With the rail off gpsd keeps guessing at a silent port, and was seen to stay lost for over half a minute after
    power came back. Told the speed, it heard the receiver in about a second. True when heard, None without gpsd."""
    try:
        conn = (connect or socket.create_connection)(("127.0.0.1", 2947), timeout=2)
    except OSError:
        return None
    try:
        with conn:
            conn.settimeout(0.3)
            conn.sendall(b'?WATCH={"enable":true,"json":true,"nmea":true};\n')
            for attempt in range(tries):
                until, pending = clock() + (2 if attempt == 0 else 3), b""
                while clock() < until:
                    try:
                        chunk = conn.recv(8192)
                    except TimeoutError:
                        continue
                    if not chunk:
                        return False
                    pending = (pending + chunk)[-16384:]
                    if b"$G" in pending:
                        return True
                conn.sendall(f'?DEVICE={{"path":"{GPS_SYSTEMS_DEVICE}","bps":{GPS_BAUD}}};\n'.encode("ascii"))
    except OSError:
        pass
    return False


def gps_systems_after_power_on() -> None:
    """Send a saved choice again. Does nothing at all unless one has been made."""
    choice = gps_systems_choice()
    if choice is None:
        return
    title = GPS_SYSTEMS[choice][0]
    _, wrong = gps_systems_talk(choice, wait=10.0, settle=9.0)
    print(f"GPS: set to {title} again." if wrong is None else
          f"GPS: could not set {title} again: {wrong}. Switch the GPS rail off and on to try again.")


def gps_systems_command(state: str) -> int:
    """--gps-systems: show or choose which satellites the GPS listens to alongside GPS itself."""
    from .gpio import GpioController
    pin = GPIO_MAP.get("GPS")
    rail_on = pin is not None and GpioController.rail_state(pin) == "on"
    if state == "status":
        choice = gps_systems_choice()
        print("Chosen:  " + (GPS_SYSTEMS[choice][0] if choice else "nothing, so the receiver is left alone"))
        if not rail_on:
            print("Now:     the GPS rail is off")
            return 0
        now, wrong = gps_systems_talk(None)
        print("Now:     " + (GPS_SYSTEMS[now][0] if now else f"not known: {wrong}"))
        return 0
    config = load_config()
    if state == "default":
        config.pop(GPS_SYSTEMS_KEY, None)
    else:
        config[GPS_SYSTEMS_KEY] = state
    if not save_config(config):
        print("Could not save the choice.", file=sys.stderr)
        return 1
    if state == "default":
        print("The receiver is left alone from now on. It goes back to its own setting when the GPS rail is next "
              "switched off and on.")
        return 0
    title = GPS_SYSTEMS[state][0]
    if not rail_on:
        print(f"Saved. The receiver is set to {title} each time the GPS rail comes on.")
        return 0
    print(f"Changing to {title}. The fix can drop out for a moment.")
    _, wrong = gps_systems_talk(state)
    if wrong:
        # Seen on the real one: while gpsd is still working out what the receiver is, commands are ignored until the
        # next power on, and then they work.
        print(f"Saved, but not changed yet: {wrong}. Switch the GPS rail off and on and it is set then.",
              file=sys.stderr)
        return 1
    print(f"The receiver is on {title}, and is set to it each time the GPS rail comes on.")
    return 0
