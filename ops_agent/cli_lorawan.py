"""`aiov2_ctl --lorawan`: listen for LoRaWAN frames and read their open headers (#478).

Receive only. The board has one LoRa radio, so Meshtastic is paused while this listens and started again after, and
only with --yes. The LoRa rail is powered directly, because the normal switch would also start the mesh."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time

from . import cli_common, lora_probe, lorawan
from .meshcore_engine import RadioLock

EXIT_OK, EXIT_USAGE, EXIT_BUSY, EXIT_ERROR = 0, 2, 4, 5
DEFAULT_SECONDS, DEFAULT_DWELL = 180, 30
MIN_DWELL = 10                      # the longest frames last a few seconds
MESH_CHECK_S = 5
POLL_S = 0.01
SERVICE = "meshtasticd"

USAGE = cli_common.usage_text(
    "--lorawan [--region NAME] [--channel first|all|MHZ] [--sf all|7-12] [--down] [--dwell N] [--seconds N] [--yes]",
    "Listen for LoRaWAN frames and read their open headers. Receive only. Payloads stay encrypted.\n"
    "One radio hears one channel at one spreading factor at a time, so this is a sample and not a gateway.",
    [("--region NAME", ", ".join(lorawan.REGIONS) + " (default eu868)."),
     ("--channel", "The region's first channel (default), all in turn, or one in MHz."),
     ("--sf", "One spreading factor, or all in turn (default)."),
     ("--down", "Hear networks answering devices, not devices sending."),
     ("--dwell N", f"Seconds on each when taking turns, {MIN_DWELL} to 600 (default {DEFAULT_DWELL})."),
     ("--seconds N", f"How long to listen, 1 to 86400 (default {DEFAULT_SECONDS})."),
     ("--yes", "Pause Meshtastic if it is running, and start it again after."),
     ("--with-deveui", "Keep device identities (DevEUI) in --json or piped output.")])


class ListenError(Exception):
    def __init__(self, message, code=EXIT_ERROR, event="error"):
        super().__init__(message)
        self.code, self.event = code, event


def usage(message):
    return ListenError(message, EXIT_USAGE)


def parse(args):
    text, rest = cli_common.take_seconds(args, usage)
    opts = {"seconds": cli_common.parse_seconds(text, DEFAULT_SECONDS, usage, whole=True, minimum=1, maximum=86400),
            "region": "eu868", "channel": "first", "sf": "all", "dwell": DEFAULT_DWELL}
    for flag in ("json", "live", "yes", "down", "with-deveui"):
        opts[flag], rest = cli_common.take_flag(rest, "--" + flag)
    while rest:
        name, value, *rest = [*rest, None] if len(rest) == 1 else rest
        if name not in ("--region", "--channel", "--sf", "--dwell"):
            raise usage(f"unexpected argument: {name}")
        if value is None:
            raise usage(f"{name} needs a value")
        opts[name[2:]] = value.lower()
    try:
        opts["dwell"] = int(opts["dwell"])
        opts["slots"] = lorawan.plan(opts["region"], opts["down"], opts["channel"], opts["sf"])
    except ValueError as exc:
        raise usage(str(exc)) from exc
    if not MIN_DWELL <= opts["dwell"] <= 600:
        raise usage(f"--dwell must be {MIN_DWELL} to 600 seconds")
    return opts


def started_at(pid):
    """When a process began, in the kernel's ticks, so a number used again is not taken for it. None once it has gone."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            fields = f.read().rpartition(")")[2].split()
    except OSError:
        return None
    return None if fields[0] in ("Z", "X") else fields[19]


class Watcher:
    """Outside this process, for a kill -9 that no finally survives: a unit of the user's own systemd that starts the
    mesh again once this process has gone. As ops_agent/csi.py does for the Wi-Fi, it carries all it needs."""

    def __init__(self, run=subprocess.run):
        self.run, self.unit = run, f"aiov2-lorawan-watch-{os.getpid()}"

    def _do(self, *argv):
        try:
            return self.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def start(self, owner):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return self._do("systemd-run", "--user", "--collect", "--quiet", f"--unit={self.unit}",
                        f"--working-directory={root}", sys.executable, "-B", "-m", "ops_agent.cli_lorawan", "watch",
                        str(os.getpid()), started_at(os.getpid()) or "", owner)

    def stop(self):
        return self._do("systemctl", "--user", "stop", f"{self.unit}.service")


def give_back(ctl, owner, lock, say=print):
    """Start the mesh a killed listener left stopped, unless the radio is off, silenced or somebody else's by now.
    None while another part of the kit has the radio: a listener started since does not know the mesh was running."""
    gpio = ctl.GpioController
    if gpio._service_active(SERVICE) is not False:
        return 0
    if not lock.take():
        return None
    try:
        stacks = ctl.lora_stacks()
        if ctl.radio_silence_status()["engaged"]:
            say("Radio silence is on, so Meshtastic was left stopped.")
        elif gpio.rail_state(ctl.GPIO_MAP.get("LORA")) != "on":
            say("The LoRa rail is not on, so Meshtastic was left stopped.")
        elif ctl.lora_owner() != owner or owner not in ("meshtastic", "none") or any(
                stacks[n]["running"] for n in ("meshcore", "reticulum")):
            say("The LoRa radio belongs to something else, so Meshtastic was left stopped.")
        elif gpio._run_service("start", SERVICE + ".service") == 0:
            say("The LoRaWAN listener was killed. Meshtastic is running again.")
        else:
            say("Meshtastic did not start again. Start it with: sudo systemctl start meshtasticd")
            return 1
    finally:
        lock.drop()
    return 0


def watch(pid, began, owner, ctl=None, lock=None, sleep=time.sleep, alive=started_at):
    while alive(pid) == began:
        sleep(2)
    sleep(2)                                # a stop it had just asked for finishes first
    ctl, lock = ctl or controller(), lock or RadioLock()
    while (code := give_back(ctl, owner, lock)) is None:
        sleep(5)
    return code


@contextlib.contextmanager
def borrowed(ctl, yes, lock, say, sleep=time.sleep, watcher=None):
    """The LoRa radio, powered and with no mesh on it. Whatever was running and powered before is put back after.
    Yields a function that says whether the radio is still ours."""
    gpio, pin = ctl.GpioController, ctl.GPIO_MAP.get("LORA")

    def mesh_up():
        return gpio._service_active(SERVICE) is True

    if ctl.radio_silence_status()["engaged"]:
        raise ListenError("Radio silence is on, so the LoRa radio stays off. End it first", EXIT_BUSY)
    if not lock.take():
        raise ListenError("Another part of the kit has the LoRa radio, for example MeshCore in the Ops app", EXIT_BUSY)
    paused = powered = watched = False
    watcher = watcher or Watcher()
    try:
        stacks, rail, owner = ctl.lora_stacks(), gpio.rail_state(pin), ctl.lora_owner()
        others = [ctl.LORA_OWNER_TITLES[n] for n in ("meshcore", "reticulum") if stacks[n]["running"]]
        if others:
            raise ListenError(f"{' and '.join(others)} has the LoRa radio. Close it first", EXIT_BUSY)
        if rail == "unknown":
            raise ListenError("The state of the LoRa rail could not be read")
        if stacks["meshtastic"]["running"]:
            if not yes:
                raise ListenError("Meshtastic is running and has the LoRa radio. Add --yes to pause it while this "
                                  "listens. It is started again after", EXIT_BUSY, "mesh")
            if rail == "on":                    # otherwise it is not to be started again
                watched = watcher.start(owner)
                if not watched:
                    say("The safety watcher did not start. If this is killed outright, start Meshtastic again with: "
                        "sudo systemctl start meshtasticd")
            paused = True
            gpio._run_service("stop", SERVICE + ".service")
            if gpio._service_active(SERVICE) is not False:
                raise ListenError("Meshtastic could not be stopped, so the radio was left alone")
            say("Meshtastic is paused.")
        if rail == "off":
            powered = True
            if gpio.set_gpio(pin, True) != 0:
                raise ListenError("The LoRa rail could not be switched on")
            sleep(0.5)
        heed()
        yield lambda: not mesh_up()
    finally:
        held = {}
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):       # nothing may cut this part short
            with contextlib.suppress(ValueError):                           # not the main thread
                held[number] = signal.signal(number, signal.SIG_IGN)
        try:
            up = mesh_up()
            if powered and not up and gpio.set_gpio(pin, False) != 0:
                say("The LoRa rail could not be switched off again. Switch it off with: aiov2_ctl LORA off")
            if paused and not up:
                # Something else may have been asked of the radio in the meantime, and that wins.
                if ctl.radio_silence_status()["engaged"]:
                    say("Radio silence came on, so Meshtastic was left stopped.")
                elif gpio.rail_state(pin) != rail or ctl.lora_owner() != owner:
                    say("The LoRa rail or its owner was changed while listening, so Meshtastic was left stopped.")
                elif gpio._run_service("start", SERVICE + ".service") == 0 and mesh_up():
                    say("Meshtastic is running again.")
                else:
                    say("Meshtastic did not start again. Start it with: sudo systemctl start meshtasticd")
        finally:
            lock.drop()
            if watched:
                watcher.stop()                  # all is put back, or left as it is for a reason
            for number, handler in held.items():
                signal.signal(number, handler)


def command_output(args, timeout=5):
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ListenError("The radio's reset line could not be reached. It needs pinctrl, from raspi-utils") from exc
    if done.returncode:
        raise ListenError("The radio's reset line could not be reached with pinctrl")
    return done.stdout


def listen(opts, radio, tell, ours=lambda: True, clock=time.monotonic, sleep=time.sleep, now=time.strftime):
    """Take turns over the slots until time is up. tell(event, **facts) gets everything heard."""
    slots, turn = opts["slots"], -1
    begun = clock()
    moved = checked = beat = None
    while (at := clock()) - begun < opts["seconds"]:
        if moved is None or len(slots) > 1 and at - moved >= opts["dwell"] + (5 if radio.pending else 0):
            turn, moved = turn + 1, at                      # a frame that has begun gets 5 seconds to finish
            mhz, sf, khz = slots[turn % len(slots)]
            radio.tune(mhz, sf, khz, opts["down"])
            tell("tuned", mhz=mhz, sf=sf)
        got = radio.poll()
        if got == "bad":
            tell("bad")
        elif got:
            frame = lorawan.decode(got["raw"], got["crc"])
            if frame is None:
                tell("other")
            else:
                tell("frame", frame={"time": now("%H:%M:%S"), "mhz": mhz, "sf": sf, "rssi": got["rssi"], "snr": got["snr"],
                                     **frame})
        if checked is None:
            checked = beat = at
        if at - checked >= MESH_CHECK_S:
            checked = at
            if not ours():
                raise ListenError("The mesh was started again, so listening stopped", EXIT_BUSY)
        if at - beat >= 1:
            beat = at
            tell("beat", left=int(opts["seconds"] - (at - begun)))
            if not radio.listening():
                raise ListenError("The radio stopped answering. The LoRa rail may have been switched off")
        sleep(POLL_S)


def controller():
    from ops_gui import battery_guard
    ctl = battery_guard.controller()
    if ctl is None:
        raise ListenError("The controller could not be loaded")
    return ctl


def run(opts, tell, say, ctl=None, lock=None, output=command_output, receiver=lora_probe.Receiver, sleep=time.sleep,
        clock=time.monotonic):
    with borrowed(ctl or controller(), opts["yes"], lock or RadioLock(), say, sleep) as ours, \
            lora_probe.out_of_reset(output, sleep, restart=True, ours=ours):
        def still():
            heed()
            return ours()
        sleep(0.05)
        radio = receiver(sleep=sleep)
        try:
            radio.start()
            listen(opts, radio, tell, still, clock, sleep)
        finally:
            radio.close(quiet=ours())


asked = threading.Event()


def stop(*_):
    asked.set()
    raise KeyboardInterrupt


def heed():
    """Stop now if a stop was asked for. While a command runs through sudo, subprocess may not end it, and the
    OSError that gives takes the place of the KeyboardInterrupt."""
    if asked.is_set():
        raise KeyboardInterrupt


def main(argv, **deps):
    argv = list(argv)[1:]
    if any(arg in cli_common.HELP_FLAGS for arg in argv):
        print(USAGE)
        return EXIT_OK
    try:
        opts = parse(argv)
    except ListenError as exc:
        return cli_common.argument_error(exc, lambda text: print(text, file=sys.stderr))
    if os.geteuid() == 0:
        print("Run this as your desktop user, without sudo. It asks for what it needs.", file=sys.stderr)
        return EXIT_USAGE
    log, live, text = lorawan.Log(), opts["live"], not (opts["json"] or opts["live"])
    show_eui = opts["with-deveui"] or text and sys.stdout.isatty()

    def tell(event, **facts):
        if event == "frame":
            log.add(facts["frame"])
            if not show_eui:
                facts["frame"] = {k: v for k, v in facts["frame"].items() if k != "dev_eui"}
        elif event in ("bad", "other"):
            setattr(log, event, getattr(log, event) + 1)
        if live:
            print(json.dumps({"event": event, **facts}), flush=True)
        elif text and event == "frame":
            print(lorawan.frame_line(facts["frame"]), flush=True)
        elif text and event == "tuned":
            print(f"Listening on {facts['mhz']:g} MHz at SF{facts['sf']}", flush=True)

    def say(words):
        """Never raises: this also speaks while things are being put back."""
        with contextlib.suppress(OSError, ValueError):
            tell("note", text=words) if live else print(words, file=sys.stderr, flush=True)

    asked.clear()
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        with contextlib.suppress(ValueError):
            if number != signal.SIGINT or signal.getsignal(number) != signal.SIG_IGN:
                signal.signal(number, stop)
    if text:
        print(lorawan.coverage(opts["slots"]))
    code = EXIT_OK
    try:
        run(opts, tell, say, **deps)
    except KeyboardInterrupt:
        pass
    except BrokenPipeError:                                 # whoever was reading has gone; everything is put back by now
        with contextlib.suppress(OSError):
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_ERROR
    except (ListenError, lora_probe.RadioError) as exc:
        code = getattr(exc, "code", EXIT_ERROR)
        words = str(exc)
        if live:
            with contextlib.suppress(OSError):
                tell(getattr(exc, "event", "error"), text=words)
        else:
            print(words[:1].upper() + words[1:] + ".", file=sys.stderr)
    if opts["json"]:
        print(json.dumps({"region": opts["region"], "direction": "down" if opts["down"] else "up",
                          "listened_on": [{"mhz": m, "sf": s} for m, s, _ in opts["slots"]],
                          "complete": code == EXIT_OK, **log.export(opts["with-deveui"])}, indent=2))
    elif text and (code == EXIT_OK or log.heard):
        print(log.summary())
    return code


if __name__ == "__main__" and sys.argv[1:2] == ["watch"]:       # the watcher's unit; its words go to the journal
    sys.exit(watch(int(sys.argv[2]), *sys.argv[3:5]))
