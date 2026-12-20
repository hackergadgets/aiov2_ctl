# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Bluetooth tether keeper: keeps the kit joined to the operator's phone over Bluetooth.

Ported and adapted from Spectral's bin/digi-phone-link. Runs as a service. When the NetworkManager
connection "iPhone Bluetooth" exists (the phone was paired earlier) and is not up, it tries to bring it
up. Once linked it pings the phone every 30 s (iOS drops a third-party device after 90 s of silence) and,
if the phone stops answering for a couple of minutes, takes the link down and joins again.

An Android phone works the same way through a connection named "Android Bluetooth" (used only when there
is no "iPhone Bluetooth" connection). It uses the same back-off logic with its own, gentler timings
(ANDROID_TIMING): Android does not drop an idle Bluetooth tether the way iOS does.

A join that fails is one of two quite different things, told apart by how long it took:

* the phone is not there (away, or Bluetooth off): the join sits for its full timeout. Nothing happens
  on the air and nothing shows on screen, so it is cheap to keep asking, backing off to at most two
  minutes so a phone coming back into range is picked up quickly;
* the phone is there and will not tether (Personal Hotspot off, or it refused): the link comes up and
  the phone drops it within a second or two. Each is a connect then a disconnect the desktop announces on
  screen, so this backs off much further and then STOPS, leaving the radio to the radar.

Ops mode (``--ops N``) is for a field session when this tether is the only admin link: it stays
persistent, retrying a refusing phone on a steady cadence and never giving up, and reverts on its own
when the minutes are up (the window lives on tmpfs, so a reboot clears it too).

The pure state machine (the Keeper) is split from all IO: NetworkManager, bluetoothctl, ip and ping are
reached only through an injected runner that takes an argv list, and the clock is injectable too, so the
whole ladder of back-offs and give-ups is testable without a phone, a radio or a screen. Logs and status
carry states, times and reasons only: no addresses and no device names, which is why the phone's address
is read from the connection each time and never written down.
"""

import fcntl
import stat
import signal
import json
import os
import re
import subprocess
import time

CON = "iPhone Bluetooth"
ANDROID_CON = "Android Bluetooth"
STATE = "/run/digitalis/bt-link"
WHY = "/run/digitalis/bt-link.why"
JOIN = "/run/digitalis/bt-link.join"
MEMORY = "/var/lib/digitalis/phone-link.json"
OFF = "/etc/digitalis/phone-link.off"
LOG = "/var/log/digitalis/phone-link.log"
OPS = "/run/digitalis/phone-link.ops"
# While either of these exists the keeper yields the radio: no join, no ping, and it counts as no failure.
BT_SCAN_BUSY = "/run/digitalis/bt-scan.busy"                  # aiov2_ctl --bt-scan writes its pid here
RADIO_SILENCE = "/usr/local/share/aiov2_ctl/radio-silence.json"   # aiov2_ctl --radio-silence on keeps it
YIELD_FILES = (BT_SCAN_BUSY, RADIO_SILENCE)
YIELD_LOOK = 10                                  # while yielding, look again this often

SCAN_LOCK = "/run/digitalis/phone-bluetooth.lock"



def _unique_settings(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate setting")
    return values


def read_settings(path):
    """Reject incomplete and ambiguous input before checking desktop opt-ins."""
    limit = 1024 * 1024
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {}
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return {}
        values = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_settings)
        return values if isinstance(values, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


BACKOFF = (20, 20, 30, 30, 60, 60, 120)          # the phone is not there: seconds after the 1st, 2nd... try
REFUSED = (120, 300, 600, 1800)                  # the phone is there and refuses, then it stops trying
QUICK_SECS = 8.0                                 # a join that fails faster than this is a refusal
GIVE_UP_LOOK = 60                                # having stopped, look this often for a reason to try again
GIVE_UP_RETRY = 6 * 3600                         # ...and try anyway this often, in case nothing is noticed
KEEPALIVE, MISSES = 30, 4
ACTIVE_RETRY = 45                                # ops mode: retry the tether this often, and never give up

# Android: the same ladders, its own timings. An Android phone keeps an idle tether, so the keepalive is
# slower, and a phone that refuses (Bluetooth tethering off) is asked less often.
ANDROID_BACKOFF = (30, 30, 60, 60, 120, 120, 180)
ANDROID_REFUSED = (300, 600, 1200, 1800)
ANDROID_KEEPALIVE = 60


class Timing:
    """One phone kind's waits: the not-there ladder, the refusal ladder and the keepalive."""

    def __init__(self, backoff, refused, keepalive):
        self.backoff, self.refused, self.keepalive = tuple(backoff), tuple(refused), keepalive


IPHONE_TIMING = Timing(BACKOFF, REFUSED, KEEPALIVE)
ANDROID_TIMING = Timing(ANDROID_BACKOFF, ANDROID_REFUSED, ANDROID_KEEPALIVE)
TIMINGS = {"iphone": IPHONE_TIMING, "android": ANDROID_TIMING}
LONGEST_KEEPALIVE = max(t.keepalive for t in TIMINGS.values())


def run(argv, timeout=30, runner=subprocess.run):
    """Run an external command and return (return_code, combined_output). Never raises."""
    try:
        r = runner(argv, capture_output=True, text=True, timeout=timeout, env=dict(os.environ, LC_ALL="C"))
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)


# ---- pure parsing of the external tools' output ----

def parse_link(ip_addr_output):
    """(interface, IPv4 address) for a bnep tether from ``ip -4 -o addr show`` output, or None."""
    m = re.search(r"\d+:\s+(bnep\d+)\s+inet\s+([\d.]+)/", ip_addr_output or "")
    return (m.group(1), m.group(2)) if m else None


def parse_gateway(route_output):
    """The default gateway from ``ip route show default`` output, or None."""
    m = re.search(r"via (\S+)", route_output or "")
    return m.group(1) if m else None


def parse_bdaddr(nmcli_output):
    """The phone's Bluetooth address from an nmcli field, or None. Used only to ask bluetoothd; never stored."""
    m = re.search(r"((?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2})", nmcli_output or "")
    return m.group(1) if m else None


def parse_connected(bluetoothctl_output):
    """True/False from ``bluetoothctl info`` Connected line, or None when it cannot be told."""
    m = re.search(r"Connected:\s*(yes|no)", bluetoothctl_output or "")
    return (m.group(1) == "yes") if m else None


def refused_join(elapsed, output):
    """Classify explicit unavailable-device failures before using the timing heuristic."""
    words = (output or "").lower()
    if any(reason in words for reason in ("no suitable device", "device not found", "not available",
                                           "not in range", "timed out", "timeout")):
        return False
    if any(reason in words for reason in ("refused", "rejected", "not authorized", "permission denied")):
        return True
    return elapsed < QUICK_SECS


def backoff_wait(fails, ops_left=0, ladder=BACKOFF):
    """Seconds to wait after a phone-not-there failure. Ops mode caps it at the steady cadence."""
    wait = ladder[min(max(fails, 1) - 1, len(ladder) - 1)]
    return min(wait, ACTIVE_RETRY) if ops_left else wait


# ---- small atomic file helpers ----

def _put(path, text):
    """Write a small file atomically, or remove it when there is nothing to say."""
    try:
        if text:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".new", "w") as f:
                f.write(text if text.endswith("\n") else text + "\n")
            os.replace(path + ".new", path)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


class Paths:
    """Where the keeper's files live. Defaults are the service paths; tests point them at a temp folder."""

    def __init__(self, state=STATE, why=WHY, join=JOIN, memory=MEMORY, off=OFF, log=LOG, ops=OPS,
                 yield_files=YIELD_FILES):
        self.state, self.why, self.join = state, why, join
        self.memory, self.off, self.log, self.ops = memory, off, log, ops
        self.yield_files = tuple(yield_files)


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def yield_reason(paths):
    """Why the keeper should leave the radio alone now, or None. A scan marker holding the pid of a process that
    has gone (a scan that crashed) is ignored; a marker with anything else in it counts while it exists."""
    for path in paths.yield_files:
        try:
            with open(path, encoding="ascii", errors="replace") as f:
                text = f.read(64).strip()
        except FileNotFoundError:
            continue
        except OSError:
            text = ""
            if not os.path.exists(path):
                continue
        if os.path.basename(path).startswith("bt-scan"):
            if text.isascii() and text.isdigit() and 0 < int(text) <= 2147483647 and not _pid_alive(int(text)):
                continue
            return "a Bluetooth scan is running"
        if "radio-silence" in os.path.basename(path):
            return "radio silence is on"
        return "%s is present" % os.path.basename(path)
    return None


class Net:
    """NetworkManager / Bluetooth / ip / ping, reached only through an injected argv runner."""

    def __init__(self, runner=subprocess.run):
        self.runner = runner
        self.con, self.kind = CON, "iphone"      # the iPhone's connection until exists() finds otherwise

    def _run(self, argv, timeout=30):
        return run(argv, timeout=timeout, runner=self.runner)

    def exists(self):
        """Is there a paired phone's Bluetooth connection to keep? The iPhone's is used when both exist."""
        rc, out = self._run(["nmcli", "-t", "-f", "NAME", "connection", "show"])
        names = out.splitlines() if rc == 0 else []
        for con, kind in ((CON, "iphone"), (ANDROID_CON, "android")):
            if con in names:
                self.con, self.kind = con, kind
                rc, got = self._run(["nmcli", "-g", "connection.type", "connection", "show", con])
                return rc == 0 and got.strip() == "bluetooth"
        self.con, self.kind = CON, "iphone"
        return False

    def link(self):
        """(interface, IPv4, gateway) when the connection is up, else None."""
        rc, out = self._run(["nmcli", "-t", "-f", "GENERAL.STATE", "connection", "show", self.con])
        if rc != 0 or not re.search(r"^GENERAL.STATE:activated$", out, re.M):
            return None
        rc, device = self._run(["nmcli", "-g", "GENERAL.DEVICES", "connection", "show", self.con])
        interface = device.strip()
        if rc != 0 or not re.fullmatch(r"bnep\d+", interface):
            return None
        rc, out = self._run(["ip", "-4", "-o", "addr", "show", "dev", interface])
        got = parse_link(out)
        if rc or not got or got[0] != interface:
            return None
        ifc, ip = got
        rc, r = self._run(["ip", "-4", "route", "show", "default", "dev", ifc])
        gateway = parse_gateway(r)
        if not gateway:
            rc, r = self._run(["nmcli", "-g", "IP4.GATEWAY", "connection", "show", self.con])
            if rc == 0 and re.fullmatch(r"[0-9.]+", r.strip()):
                gateway = r.strip()
        return ifc, ip, gateway

    def pause_reason(self):
        if os.path.exists(RADIO_SILENCE):
            return "radio silence"
        rc, out = self._run(["bluetoothctl", "show"], timeout=5)
        if rc != 0 or not re.search(r"Powered:\s*yes", out):
            return "Bluetooth unavailable"
        if re.search(r"Discovering:\s*yes", out):
            return "Bluetooth scan in progress"
        return ""

    def present(self):
        """Is the paired phone connected over Bluetooth now? None when it cannot be told.

        The address comes from the connection and is used here and nowhere else: never logged or printed.
        """
        rc, out = self._run(["nmcli", "-e", "no", "-t", "-f", "bluetooth.bdaddr", "connection", "show", self.con], timeout=10)
        addr = parse_bdaddr(out)
        if not addr:
            return None
        rc, out = self._run(["bluetoothctl", "info", addr], timeout=10)
        return parse_connected(out)

    def up(self):
        """Try to bring the connection up. Returns (return_code, combined_output)."""
        return self._run(["nmcli", "--wait", "20", "connection", "up", self.con], timeout=35)

    def down(self):
        self._run(["nmcli", "connection", "down", self.con], timeout=30)

    def ping(self, ifc, gw):
        rc, _ = self._run(["ping", "-n", "-q", "-c", "1", "-W", "3", "-I", ifc, gw], timeout=10)
        return rc


class Keeper:
    """The pure state machine. One step() returns how many seconds to wait before the next look."""

    def __init__(self, net=None, paths=None, now=time.time, monotonic=time.monotonic, logger=None, enabled=lambda: True):
        self.enabled = enabled
        self.net = net if net is not None else Net()
        self.paths = paths if paths is not None else Paths()
        self.now = now
        self.monotonic = monotonic
        self._logger = logger
        self.fails, self.misses, self.state = 0, 0, None
        self.refused, self.gave_up, self.stopped_at = 0, False, 0.0
        self.seen = None
        self.keepalive_link = None
        self.off_said = False
        self.ops_said = False
        self.yielding, self.said, self.why_before = False, "", ""
        ts = self.remembered()
        if ts is not None and 0 <= self.now() - ts < GIVE_UP_RETRY and not self.ops_secs():
            # It stopped trying not long ago (a restart or reboot). Give this run ONE try, then stop again
            # at the first refusal, rather than the whole flurry. Not in ops mode, which is persistent.
            self.refused = len(self.timing().refused)

    def timing(self):
        """The waits for the phone the connection belongs to (an iPhone unless the net says Android)."""
        return TIMINGS.get(getattr(self.net, "kind", "iphone"), IPHONE_TIMING)

    # -- IO the keeper owns: tmpfs/state files and the log --

    def log(self, msg):
        line = "%s %s" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now())), msg)
        if self._logger is not None:
            self._logger(line)
            return
        try:
            if os.path.exists(self.paths.log) and os.path.getsize(self.paths.log) > 1_000_000:
                os.replace(self.paths.log, self.paths.log + ".1")
            with open(self.paths.log, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def set_state(self, v):
        _put(self.paths.state, v)

    def why(self, text=""):
        self.said = text
        _put(self.paths.why, text)

    def remember(self, ts):
        _put(self.paths.memory, json.dumps({"gave_up_at": float(ts)}) if ts else "")

    def remembered(self):
        try:
            with open(self.paths.memory) as f:
                return float(json.load(f).get("gave_up_at"))
        except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
            return None

    def ops_secs(self):
        """Seconds left in the ops (persistent) window, or 0 when it is off or expired."""
        try:
            with open(self.paths.ops) as f:
                left = float(json.load(f).get("until", 0)) - self.now()
            return int(left) if left > 0 else 0
        except (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError):
            return 0

    # -- state transitions --

    def note(self, state, msg=None):
        if state != self.state and msg:
            self.log(msg)
        self.state = state
        self.set_state(state)

    def clear(self):
        """Start the ladders over. Not the keepalive misses, which belong to a link that is up."""
        self.fails, self.refused, self.gave_up = 0, 0, False
        self.ops_said = False
        self.why("")

    def resume_reason(self):
        """Why it should try again now, having stopped. None: keep waiting."""
        if self.ops_secs():
            return "ops mode is on"
        if os.path.exists(self.paths.join):
            try:
                os.remove(self.paths.join)
            except OSError:
                pass
            return "asked to"
        here = self.net.present()
        was, self.seen = self.seen, here
        if here and was is False:
            return "the phone is on Bluetooth again"
        if self.now() - self.stopped_at >= GIVE_UP_RETRY:
            return "%d hours have passed" % (GIVE_UP_RETRY // 3600)
        return None

    def refusal(self):
        """The phone was there and dropped the link at once. Back off hard, then stop trying."""
        self.fails = 0
        self.refused += 1
        if self.refused == 1:
            self.log("the phone is there but will not share its hotspot (Personal Hotspot off?): "
                     "trying again, less often")
        self.note("idle")
        left = self.ops_secs()
        if left:
            # Ops mode: do NOT give up, keep retrying on a steady cadence. The connect/disconnect notices
            # on the kit's own screen return while it retries a dead hotspot; that is the accepted cost.
            if not self.ops_said:
                self.log("ops mode on: staying persistent - retrying every %d s until the hotspot is back"
                         % ACTIVE_RETRY)
                self.ops_said = True
            self.why("ops mode: retrying the tether every %d s (%d min of ops left)"
                     % (ACTIVE_RETRY, (left + 59) // 60))
            return ACTIVE_RETRY
        if self.refused > len(self.timing().refused):
            self.gave_up, self.stopped_at = True, self.now()
            self.seen = self.net.present()
            self.remember(self.stopped_at)
            self.log("stopped trying: the phone keeps refusing. \"digi-phone-link --join\" tries at once; it "
                     "also tries by itself every %d hours, or when the phone turns up on Bluetooth"
                     % (GIVE_UP_RETRY // 3600))
            self.why("stopped trying: the phone would not share its hotspot. "
                     "\"digi-phone-link --join\" tries at once.")
            return GIVE_UP_LOOK
        return self.timing().refused[self.refused - 1]

    def _yielding_now(self):
        held = yield_reason(self.paths)
        if held:
            # Leave the radio to the scan / the silence: no join and no ping, and none of it is a failure, so
            # the back-off ladders, the give-up and the keepalive misses all stand as they were.
            self.note("yielding", "yielding the radio: %s" % held)
            if not self.yielding:
                self.why_before = self.said
            self.why("yielding: %s" % held)
            self.yielding = True
            return True
        return False

    def step(self):
        """One look; returns the seconds to wait before the next."""
        off = os.path.exists(self.paths.off)
        if not self.enabled():
            self.keepalive_link, self.misses = None, 0
            self.note("idle")
            self.clear()
            self.why("disabled in settings")
            return 30
        if not off and self._yielding_now():
            return YIELD_LOOK
        if off or not self.net.exists():
            self.keepalive_link, self.misses = None, 0
            if off and not self.off_said:
                self.log("off switch present: not joining")
            self.off_said = off
            self.note("idle", None if off else 'no "%s" or "%s" connection: nothing to join' % (CON, ANDROID_CON))
            self.fails, self.refused, self.gave_up = 0, 0, False
            self.why(("the off switch %s is on" % self.paths.off) if off
                     else ('there is no "%s" or "%s" connection to join' % (CON, ANDROID_CON)))
            return 30
        if self.off_said:
            self.log("off switch gone: joining again")
            self.off_said = False
            self.clear()
        if self.yielding:
            self.log("the radio is free again: carrying on")
            self.yielding = False
            self.why(self.why_before)          # whatever it was waiting on before, e.g. having stopped trying
        pause = getattr(self.net, "pause_reason", lambda: "")()
        if pause:
            self.note("paused")
            self.why(pause)
            return 5
        if os.path.exists(self.paths.join):
            _put(self.paths.join, "")
            self.clear()
        lk = self.net.link()
        # A new interface, address or gateway gets its own full keepalive window.
        if lk != self.keepalive_link:
            self.keepalive_link = lk
            self.misses = 0
        if lk:
            ifc, ip, gw = lk
            self.note("linked", "linked to the phone hotspot")
            self.clear()
            self.seen = True
            self.remember(0)
            if not gw:
                self.why("no gateway address for keepalive")
            elif self.enabled() and not yield_reason(self.paths):
                rc = self.net.ping(ifc, gw)
                if self._yielding_now():
                    return YIELD_LOOK
                self.misses = 0 if rc == 0 else self.misses + 1
                if self.misses >= MISSES and self.enabled() and not yield_reason(self.paths):
                    self.log("the phone has not answered for %d s: joining again" % (MISSES * self.timing().keepalive))
                    self.net.down()
                    self.misses = 0
                    self.note("idle")
                    return 5
            return self.timing().keepalive
        if self.gave_up:
            reason = self.resume_reason()
            if not reason:
                self.note("idle")
                return GIVE_UP_LOOK
            self.log("trying again: %s" % reason)
            self.clear()
        self.misses = 0
        if not self.enabled() or yield_reason(self.paths):
            return YIELD_LOOK
        self.note("connecting")
        t0 = self.monotonic()
        rc, out = self.net.up()
        if self._yielding_now():
            return YIELD_LOOK
        quick = refused_join(self.monotonic() - t0, out)
        if rc == 0 and self.net.link():
            self.clear()
            self.misses, self.seen = 0, True
            self.remember(0)
            self.note("linked", "joined the phone's hotspot")
            return self.timing().keepalive
        if quick:
            # Up and gone within a moment: the phone is there and will not tether. This shows on screen.
            return self.refusal()
        self.refused = 0
        self.fails += 1
        if self.fails == 1:
            self.log("the phone is not there (away, or its Bluetooth off): trying again, less often")
        self.note("idle")
        return backoff_wait(self.fails, self.ops_secs(), self.timing().backoff)


def set_ops(minutes, paths=None):
    """Turn ops mode on for N minutes (0 or less: off). The window lives on tmpfs, so a reboot clears it."""
    paths = paths if paths is not None else Paths()
    _put(paths.ops, json.dumps({"until": time.time() + minutes * 60}) if minutes and minutes > 0 else "")


def serve(keeper, sleep=time.sleep, steps=None):
    """The service loop: step, wait what the step says, forever (or ``steps`` times, for tests)."""
    n = 0
    while steps is None or n < steps:
        sleep(max(1, keeper.step()))
        n += 1
    return 0


def main(argv, net=None, paths=None, sleep=time.sleep, steps=None):
    """CLI: run (the service, aiov2-phone-link.service), --status, --join and --ops N."""
    paths = paths if paths is not None else Paths()
    net = net if net is not None else Net()
    if len(argv) == 2 and argv[0] == "--service":
        enabled = lambda: read_settings(argv[1]).get("tether_keeper") is True
        keeper = Keeper(net=net, paths=paths, enabled=enabled)
        def stop(_signum, _frame):
            keeper.note("idle")
            keeper.why("service stopped")
            raise SystemExit

        signal.signal(signal.SIGTERM, stop)
        while True:
            active = enabled()
            ops_active = bool(keeper.ops_secs())
            if active:
                os.makedirs(os.path.dirname(SCAN_LOCK), exist_ok=True)
                with open(SCAN_LOCK, "a") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        keeper.note("paused")
                        keeper.why("Bluetooth scan in progress")
                        delay = 5
                    else:
                        delay = keeper.step()
            else:
                keeper.note("idle")
                keeper.why("disabled in settings")
                delay = 30
            deadline = time.monotonic() + delay
            while time.monotonic() < deadline:
                time.sleep(min(5, max(0, deadline - time.monotonic())))
                if (enabled() != active or bool(keeper.ops_secs()) != ops_active
                        or (active and os.path.exists(paths.join))):
                    break
    if argv[:1] == ["run"]:
        k = Keeper(net=net, paths=paths)
        k.log("started")
        try:
            return serve(k, sleep=sleep, steps=steps)
        except KeyboardInterrupt:
            return 0
        finally:
            k.note("idle")
            k.why("service stopped")
    if "--status" in argv:
        try:
            st = open(paths.state).read().strip()
        except OSError:
            st = "no state (not running?)"
        try:
            waiting = open(paths.why).read().strip()
        except OSError:
            waiting = ""
        lk = net.link()
        k = Keeper(net=net, paths=paths)
        ops = k.ops_secs()
        opsnote = " [ops mode: %d min left]" % ((ops + 59) // 60) if ops else ""
        print("%s%s%s%s" % (
            st, " (connected)" if lk else "",
            " - " + waiting if waiting and not lk else "", opsnote))
        return 0
    if "--join" in argv:
        _put(paths.join, "join")
        if not os.path.exists(paths.join):
            print("could not ask it to join: %s cannot be written" % paths.join)
            return 1
        print("asked: it tries within %d s (sooner if it was already trying)" % GIVE_UP_LOOK)
        return 0
    if "--ops" in argv:
        i = argv.index("--ops")
        try:
            mins = int(argv[i + 1]) if i + 1 < len(argv) else 0
        except ValueError:
            print("usage: digi-phone-link --ops <minutes>   (0 to turn off)")
            return 1
        set_ops(mins, paths)
        if mins > 0:
            print("ops mode on for %d min: the tether stays persistent (retries ~every %d s, never gives "
                  "up), then reverts on its own." % (mins, ACTIVE_RETRY))
        else:
            print("ops mode off: back to the normal quiet-after-a-few-tries behaviour.")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
