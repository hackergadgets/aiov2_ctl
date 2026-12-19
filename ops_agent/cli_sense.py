"""Headless sensing commands for the aiov2_ctl CLI: Wi-Fi CSI, wardriving, passive traffic, BLE
advertisements, drone Remote ID and Flock camera watch.

    aiov2_ctl --csi        check | status | run [--minutes N] [--json]
    aiov2_ctl --wardrive   [--ble | --wifi] [--seconds N] [--json]
    aiov2_ctl --traffic    --iface IFACE --subnet CIDR [--authorise CIDR ...] [--seconds N] [--json]
    aiov2_ctl --ble-adv    [--seconds N] [--json]
    aiov2_ctl --remote-id  [--seconds N] [--json]
    aiov2_ctl --flock      [--ble | --wifi] [--seconds N] [--json]

Authorised use: these commands listen only. Wardriving, traffic, BLE advertisement and Remote ID
sensing are receive only and never transmit; the traffic view will not start outside a private network
or one you have named as authorised to monitor. Listen only on radios and networks you are allowed to.

Qt is never imported on this path. Every command drives an already tested ops_agent backend and never
re-implements it:

* --csi drives ops_agent.csi: its read only checks run unprivileged; a run takes csi's own single
  session lock and the privileged ops-csi helper, and fails closed when sensing is already on.
* --traffic drives ops_agent.traffic.Capture, whose authorise() gate refuses a public or off-interface
  subnet before tcpdump is ever started.
* --wardrive, --ble-adv, --remote-id and --flock drive ops_agent.wardrive16.Survey, ops_agent.bleadv,
  ops_agent.remoteid.DroneTracker and ops_agent.flock.Watch. Their capture comes from the existing
  passive scanners the GUI already uses through the exact sudoers rules: `aiov2_ctl --bt-scan` (passive
  BLE) and `aiov2_ctl --wifi-survey` (monitor mode). Those scanners own the radio and fail closed when
  it is busy or when root is refused; we surface their plain one line reason, never a stack trace.

None of these use the shared RTL-SDR dongle, so there is no SDR lock to take here; the Wi-Fi and
Bluetooth radios are guarded by the scanners and backends themselves, and a busy radio stops us cleanly.

The pure parts (argument parsing, the snapshot to backend mapping, and output formatting) are plain
functions, tested with the scanner and backends faked; see tests/test_cli_sense.py.
"""

import json

from . import cli_common
import subprocess
import sys
import time

# The sudoers rules allow only the fixed scanner forms below; we run exactly those and stop early at our
# own --seconds by terminating the process, so an arbitrary duration never breaks the sudo -n match.
BT_SCAN_ARGV = ["sudo", "-n", "aiov2_ctl", "--bt-scan", "--adapter", "hci1", "--seconds", "600", "--json"]
WIFI_SURVEY_ARGV = ["sudo", "-n", "aiov2_ctl", "--wifi-survey", "--iface", "wlan1", "--band", "all",
                    "--seconds", "3600", "--json"]

DEFAULT_SECONDS = 20
MIN_SECONDS = 1
MAX_SECONDS = 3600
OPEN_DRONE_ID_UUID = "fffa"          # the 16 bit BLE service that carries Open Drone ID messages

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_MISSING_TOOL = 3
EXIT_BUSY = 4
EXIT_ERROR = 5


class SenseError(Exception):
    """A clean, reportable failure: printed as one line, never a stack trace."""

    def __init__(self, message, code=EXIT_ERROR):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# small pure argument helpers (tested)
# ---------------------------------------------------------------------------

_take_flag = cli_common.take_flag


def _take_value(args, name):
    out = list(args)
    if name not in out:
        return None, out
    i = out.index(name)
    if i + 1 >= len(out):
        raise SenseError("%s needs a value" % name, EXIT_USAGE)
    value = out[i + 1]
    del out[i:i + 2]
    return value, out


def _take_values(args, name):
    """Remove every `name VALUE` pair; return (list of values, remaining args)."""
    out, values = list(args), []
    while name in out:
        i = out.index(name)
        if i + 1 >= len(out):
            raise SenseError("%s needs a value" % name, EXIT_USAGE)
        values.append(out[i + 1])
        del out[i:i + 2]
    return values, out


def parse_seconds(text, default=DEFAULT_SECONDS):
    return cli_common.parse_seconds(
        text, default, lambda message: SenseError(message, EXIT_USAGE),
        whole=True, minimum=MIN_SECONDS, maximum=MAX_SECONDS)


def _no_extra(rest):
    if rest:
        raise SenseError("unexpected argument: %s" % rest[0], EXIT_USAGE)


def _radio_choice(args):
    """(sources, remaining). --ble and --wifi select a radio; neither means both."""
    ble, rest = _take_flag(args, "--ble")
    wifi, rest = _take_flag(rest, "--wifi")
    if ble and not wifi:
        return ("ble",), rest
    if wifi and not ble:
        return ("wifi",), rest
    return ("ble", "wifi"), rest


# ---------------------------------------------------------------------------
# bytes helpers for the advertisement reconstruction (pure, tested)
# ---------------------------------------------------------------------------

def as_bytes(value):
    """A scanner field that may be a hex string, a list of ints or bytes -> bytes, or b'' on nonsense."""
    if value is None:
        return b""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str):
        try:
            return bytes.fromhex(value)
        except ValueError:
            return b""
    if isinstance(value, (list, tuple)):
        try:
            return bytes(value)
        except (ValueError, TypeError):
            return b""
    return b""


def device_advert_hex(dev):
    """Rebuild an advertisement's AD structures from a --bt-scan device dict, as hex, so the bleadv
    decoder (which reads the Spectral style raw advert) can describe it. Lossless for the maker and
    service data bleadv cares about; a best effort for the name and listed service UUIDs. The raw AD
    bytes the scanner kept (dev['adv']) win when present and valid."""
    raw = dev.get("adv")
    if isinstance(raw, str) and raw:
        try:
            return bytes.fromhex(raw).hex()
        except ValueError:
            pass                                      # bad hex: rebuild instead
    out = bytearray()
    name = dev.get("name")
    if name:
        nb = str(name).encode("utf-8", "replace")[:29]
        out += bytes([len(nb) + 1, 0x09]) + nb
    for u in dev.get("service_uuids") or []:
        try:
            n = int(str(u), 16)
        except ValueError:
            continue
        if n <= 0xFFFF:
            out += bytes([3, 0x03]) + n.to_bytes(2, "little")
    for cid, data in (dev.get("mfr_data") or {}).items():
        try:
            c = cid if isinstance(cid, int) else int(str(cid), 16)
        except ValueError:
            continue
        payload = c.to_bytes(2, "little") + as_bytes(data)
        out += bytes([len(payload) + 1, 0xFF]) + payload
    for u, data in (dev.get("service_data") or {}).items():
        try:
            n = int(str(u), 16)
        except ValueError:
            continue
        if n > 0xFFFF:
            continue
        payload = n.to_bytes(2, "little") + as_bytes(data)
        out += bytes([len(payload) + 1, 0x16]) + payload
    return out.hex()


# ---------------------------------------------------------------------------
# the passive scanners, run as the exact sudoers forms (hardware; kept thin)
# ---------------------------------------------------------------------------

def _classify_scanner_error(text):
    low = (text or "").lower()
    if "password" in low or "sudo" in low or "a terminal is required" in low:
        return SenseError("the passive scanner needs the sudoers rule; run --install to add it", EXIT_ERROR)
    if "not found" in low or "no such file" in low:
        return SenseError("aiov2_ctl is not on PATH for sudo (install it to /usr/local/bin)", EXIT_MISSING_TOOL)
    if "busy" in low or "already listening" in low or "already scanning" in low or "disallowed" in low:
        return SenseError("Busy: the radio is in use by something else", EXIT_BUSY)
    if "needs root" in low:
        return SenseError("the passive scanner needs root through the sudoers rule", EXIT_ERROR)
    return SenseError(text.strip() if text else "the passive scanner would not start", EXIT_ERROR)


def scanner_snapshots(argv, seconds, popen=subprocess.Popen, clock=time.monotonic, sleep=time.sleep):
    """Yield each JSON snapshot the scanner prints on stdout, stopping at `seconds`, then terminate it.

    FAILS CLOSED: if the scanner exits before any snapshot, its stderr is classified into a plain
    busy / missing-tool / error message. A missing sudo or aiov2_ctl is reported, not a stack trace.
    """
    import select
    try:
        proc = popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                     text=True, bufsize=1, start_new_session=True)
    except FileNotFoundError:
        raise SenseError("sudo not found; cannot run the passive scanner", EXIT_MISSING_TOOL)
    except OSError as exc:
        raise SenseError("could not start the passive scanner: %s" % exc, EXIT_ERROR)
    seen_any = False
    deadline = clock() + seconds
    try:
        while clock() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], min(0.5, max(0.0, deadline - clock())))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if not line:
                break
            try:
                snap = json.loads(line)
            except ValueError:
                continue
            if isinstance(snap, dict):
                seen_any = True
                yield snap
    finally:
        _terminate(proc, sleep)
    if not seen_any:
        stderr = ""
        try:
            stderr = proc.stderr.read() or ""
        except (OSError, ValueError):
            pass
        if proc.returncode not in (0, None) or stderr.strip():
            raise _classify_scanner_error(stderr)


def _terminate(proc, sleep):
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        for _ in range(30):
            if proc.poll() is not None:
                return
            sleep(0.1)
        proc.kill()
    except OSError:
        pass


def _last(snapshots):
    """Drain a snapshot stream and keep only the final one; the scanners send a cumulative snapshot."""
    final = None
    for snap in snapshots:
        final = snap
    return final


def _bt_feed(seconds, **kw):
    return scanner_snapshots(BT_SCAN_ARGV, seconds, **kw)


def _wifi_feed(seconds, **kw):
    return scanner_snapshots(WIFI_SURVEY_ARGV, seconds, **kw)


# ---------------------------------------------------------------------------
# --csi : drive ops_agent.csi
# ---------------------------------------------------------------------------

def parse_csi(args):
    as_json, rest = _take_flag(args, "--json")
    minutes_text, rest = _take_value(rest, "--minutes")
    cmd = "status"
    extra = []
    for a in rest:
        if a.startswith("-"):
            raise SenseError("unknown option %s" % a, EXIT_USAGE)
        extra.append(a)
    if extra:
        cmd = extra[0]
        if len(extra) > 1:
            raise SenseError("unexpected argument: %s" % extra[1], EXIT_USAGE)
    if cmd not in ("check", "status", "run"):
        raise SenseError("--csi takes check, status or run (got %r)" % cmd, EXIT_USAGE)
    minutes = None
    if minutes_text is not None:
        try:
            minutes = int(minutes_text)
        except ValueError:
            raise SenseError("--minutes must be a whole number", EXIT_USAGE)
    return {"cmd": cmd, "minutes": minutes, "json": as_json}


def run_csi(opts, csi=None):
    if csi is None:
        from . import csi as csi
    runner = csi.Runner()
    if opts["cmd"] == "check":
        ok, why = csi.support(runner)
        return {"ok": ok, "reason": why}, (EXIT_OK if ok else EXIT_ERROR)
    if opts["cmd"] == "status":
        fw = csi.fwid(runner)
        return ({"sensing": csi._session_locked(), "csi_firmware": csi.is_csi_firmware(fw),
                 "wlan0": csi.nmstate(runner)}, EXIT_OK)
    # run: csi's own session lock fails closed, and it needs root through the sudoers rule.
    argv = ["run"]
    if opts["minutes"] is not None:
        argv += ["--minutes", str(opts["minutes"])]
    rc = csi.main(argv, runner=runner)
    return (None, EXIT_OK if rc == 0 else EXIT_BUSY if rc == 1 else EXIT_ERROR)


def format_csi(opts, result):
    if result is None:
        return ""
    if opts["json"]:
        return json.dumps(result, sort_keys=True)
    if opts["cmd"] == "check":
        return "CSI sensing supported." if result["ok"] else "CSI sensing not available: %s" % result["reason"]
    return "sensing %s; CSI firmware %s; wlan0 %s" % (
        "on" if result["sensing"] else "off",
        "loaded" if result["csi_firmware"] else "not loaded", result["wlan0"])


# ---------------------------------------------------------------------------
# --traffic : drive ops_agent.traffic.Capture
# ---------------------------------------------------------------------------

def parse_traffic(args):
    as_json, rest = _take_flag(args, "--json")
    iface, rest = _take_value(rest, "--iface")
    subnet, rest = _take_value(rest, "--subnet")
    authorised, rest = _take_values(rest, "--authorise")
    secs, rest = cli_common.take_seconds(rest, lambda message: SenseError(message, EXIT_USAGE))
    _no_extra(rest)
    if not iface:
        raise SenseError("--traffic needs --iface IFACE", EXIT_USAGE)
    if not subnet:
        raise SenseError("--traffic needs --subnet CIDR (the private network you are on)", EXIT_USAGE)
    return {"iface": iface, "subnet": subnet, "authorised": tuple(authorised),
            "seconds": parse_seconds(secs), "json": as_json}


def run_traffic(opts, make_capture=None, sleep=time.sleep, clock=time.monotonic):
    if make_capture is None:
        from . import traffic
        def make_capture(iface, subnet, authorised):
            try:
                return traffic.Capture(iface, subnet, authorised)
            except traffic.Refused as exc:
                raise SenseError("refused: %s" % exc, EXIT_ERROR)
    cap = make_capture(opts["iface"], opts["subnet"], opts["authorised"])
    try:
        cap.start()
    except FileNotFoundError:
        raise SenseError("tcpdump not found (apt install tcpdump)", EXIT_MISSING_TOOL)
    except OSError as exc:
        raise SenseError("could not start tcpdump: %s" % exc, EXIT_ERROR)
    try:
        deadline = clock() + opts["seconds"]
        while clock() < deadline:
            sleep(min(0.5, max(0.0, deadline - clock())))
    finally:
        cap.stop()
    return cap.traffic.state()


def format_traffic(opts, state):
    if opts["json"]:
        return json.dumps(state, sort_keys=True, default=str)
    lines = [state.get("banner", ""),
             "net %s: %d packets, %d bytes, %.1f pkt/s" % (state.get("net", ""), state.get("packets", 0),
                                                           state.get("bytes", 0), state.get("pps", 0.0))]
    if state.get("proto"):
        lines.append("protocols: " + ", ".join("%s %d" % (p, n) for p, n in state["proto"]))
    if state.get("apps"):
        lines.append("services: " + ", ".join("%s %d" % (a, n) for a, n in state["apps"]))
    for addr, n, nbytes, local in state.get("talkers", [])[:10]:
        lines.append("  %-39s %7d pkt %10d B%s" % (addr, n, nbytes, "  (local)" if local else ""))
    return "\n".join(l for l in lines if l)


# ---------------------------------------------------------------------------
# --ble-adv : drive ops_agent.bleadv against the passive BLE scan
# ---------------------------------------------------------------------------

def parse_capture(args):
    """The shared tail for the scan driven commands: [--seconds N] [--json]."""
    as_json, rest = _take_flag(args, "--json")
    secs, rest = cli_common.take_seconds(rest, lambda message: SenseError(message, EXIT_USAGE))
    _no_extra(rest)
    return {"seconds": parse_seconds(secs), "json": as_json}


def devices_from(snapshot):
    """The device list from a --bt-scan snapshot dict, or []."""
    if isinstance(snapshot, dict) and isinstance(snapshot.get("devices"), list):
        return snapshot["devices"]
    return []


def run_ble_adv(opts, feed):
    from . import bleadv
    final = _last(feed)
    out = []
    for dev in devices_from(final):
        advert = device_advert_hex(dev)
        hint = bleadv.hint([advert]) if advert else None
        row = {"addr": dev.get("addr"), "name": dev.get("name") or "", "rssi": dev.get("rssi"),
               "maker": dev.get("maker") or "", "hint": hint,
               "advert": [list(t) for t in bleadv.describe_hex(advert)] if advert else []}
        out.append(row)
    out.sort(key=lambda r: (-(r["rssi"] if r["rssi"] is not None else -999), r["addr"] or ""))
    return out


def format_ble_adv(opts, rows):
    if opts["json"]:
        return json.dumps(rows, sort_keys=True, default=str)
    if not rows:
        return "No BLE advertisements heard."
    lines = []
    for r in rows:
        sig = "%d dBm" % r["rssi"] if r["rssi"] is not None else "-"
        head = "%-17s %8s  %s" % (r["addr"] or "?", sig, r["name"] or "-")
        if r["maker"]:
            head += "  [%s]" % r["maker"]
        if r["hint"]:
            head += "  (%s)" % r["hint"]
        lines.append(head)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# --remote-id : drive ops_agent.remoteid.DroneTracker against the passive BLE scan
# ---------------------------------------------------------------------------

def run_remote_id(opts, feed, tracker=None):
    from . import remoteid
    if tracker is None:
        tracker = remoteid.DroneTracker()
    final = _last(feed)
    for dev in devices_from(final):
        payload = (dev.get("service_data") or {}).get(OPEN_DRONE_ID_UUID)
        if payload is None:
            continue
        messages = remoteid.parse_ble_service_data(payload)
        if messages:
            tracker.update(dev.get("addr"), messages, rssi=dev.get("rssi"), transport="ble")
    return tracker.records()


def format_remote_id(opts, records):
    if opts["json"]:
        return json.dumps(records, sort_keys=True, default=str)
    if not records:
        return "No drone Remote ID broadcasts heard."
    lines = []
    for r in records:
        bits = ["drone %s" % (r.get("serial") or r.get("source") or "?")]
        if r.get("lat") is not None and r.get("lon") is not None:
            bits.append("at %.5f,%.5f" % (r["lat"], r["lon"]))
        if r.get("height_m") is not None:
            bits.append("%.0f m" % r["height_m"])
        if r.get("operator_id"):
            bits.append("operator %s" % r["operator_id"])
        if r.get("rssi") is not None:
            bits.append("%d dBm" % r["rssi"])
        lines.append("; ".join(bits))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# --wardrive : drive ops_agent.wardrive16.Survey against the passive scans
# ---------------------------------------------------------------------------

def sightings_from_bt(snapshot):
    """A --bt-scan snapshot -> wardrive16 sightings (one per device)."""
    out = []
    for dev in devices_from(snapshot):
        if dev.get("rssi") is None:
            continue
        mfgr = None
        for cid in (dev.get("mfr_data") or {}):
            try:
                mfgr = cid if isinstance(cid, int) else int(str(cid), 16)
            except ValueError:
                mfgr = None
            break
        out.append({"a": dev.get("addr"), "k": "ble", "r": dev.get("rssi"),
                    "n": dev.get("name") or "", "t": dev.get("kind"), "mfgr": mfgr})
    return out


def sightings_from_wifi(snapshot):
    """A --wifi-survey snapshot -> wardrive16 sightings (one per access point)."""
    out = []
    if not isinstance(snapshot, dict):
        return out
    for ap in snapshot.get("aps") or []:
        if ap.get("rssi") is None:
            continue
        out.append({"a": ap.get("bssid"), "k": "wifi", "r": ap.get("rssi"), "n": ap.get("ssid") or "",
                    "ch": ap.get("channel"), "security": ap.get("security")})
    return out


def run_wardrive(opts, feed, source, survey=None, gps=None):
    """`feed` is the snapshot stream; `source` is 'ble' or 'wifi' and picks the sighting mapper. `gps`,
    when given, is pumped each snapshot so rows get a position; without a fix, devices are still counted."""
    from . import wardrive16
    if survey is None:
        survey = wardrive16.Survey()
    mapper = sightings_from_bt if source == "ble" else sightings_from_wifi
    for snap in feed:
        if gps is not None:
            _pump_gps(gps, survey)
        for o in mapper(snap):
            survey.heard(o)
    return survey


def _pump_gps(gps, survey):
    try:
        gps.read()
        tpv = getattr(gps, "last_valid_tpv", None)
        if tpv:
            survey.gps(tpv)
    except (OSError, ValueError, AttributeError):
        pass


def format_wardrive(opts, survey):
    counts = survey.counts()
    result = {"counts": counts, "rows": len(getattr(survey, "rows", []))}
    if opts["json"]:
        return json.dumps(result, sort_keys=True)
    c = counts
    return ("Wardrive: %d Wi-Fi, %d BLE, %d classic Bluetooth heard; %d placed on the map; "
            "%d rows logged (open %d, WEP %d, WPA %d, WPA3 %d)." % (
                c.get("wifi", 0), c.get("ble", 0), c.get("bt", 0), c.get("placed", 0), result["rows"],
                c.get("open", 0), c.get("wep", 0), c.get("wpa", 0), c.get("wpa3", 0)))


# ---------------------------------------------------------------------------
# --flock : drive ops_agent.flock.Watch against the passive scans
# ---------------------------------------------------------------------------

def run_flock(opts, feeds, watch=None):
    """`feeds` maps a source ('ble'|'wifi') to its snapshot stream. Each is drained into one shared Watch
    so the cross radio bonus can apply."""
    from . import flock
    if watch is None:
        watch = flock.Watch()
    if "wifi" in feeds:
        for snap in feeds["wifi"]:
            if isinstance(snap, dict):
                for ap in snap.get("aps") or []:
                    watch.wifi({"bssid": ap.get("bssid"), "ssid": ap.get("ssid"), "rssi": ap.get("rssi")})
    if "ble" in feeds:
        for snap in feeds["ble"]:
            for dev in devices_from(snap):
                watch.ble(dev)
    return watch.hits()


def format_flock(opts, hits):
    if opts["json"]:
        return json.dumps(hits, sort_keys=True, default=str)
    if not hits:
        return "No Flock camera signatures heard."
    lines = []
    for h in hits:
        lines.append("%-17s %-8s %s: %s" % (h.get("addr") or "?", h.get("level") or "",
                                            h.get("source") or h.get("src") or "", h.get("why") or ""))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def _make_gps():
    try:
        from . import gps
        return gps.GPS()
    except Exception:
        return None


def _do_csi(opts, deps):
    result, code = run_csi(opts, csi=deps.get("csi"))
    return format_csi(opts, result), code


def _do_traffic(opts, deps):
    state = run_traffic(opts, make_capture=deps.get("make_capture"))
    return format_traffic(opts, state), EXIT_OK


def _do_ble_adv(opts, deps):
    feed = deps["bt_feed"](opts["seconds"])
    return format_ble_adv(opts, run_ble_adv(opts, feed)), EXIT_OK


def _do_remote_id(opts, deps):
    feed = deps["bt_feed"](opts["seconds"])
    return format_remote_id(opts, run_remote_id(opts, feed)), EXIT_OK


def _do_wardrive(opts, deps):
    source = opts["sources"][0]
    feed = (deps["bt_feed"] if source == "ble" else deps["wifi_feed"])(opts["seconds"])
    gps = deps.get("gps_factory", _make_gps)()
    survey = run_wardrive(opts, feed, source, gps=gps)
    return format_wardrive(opts, survey), EXIT_OK


def _do_flock(opts, deps):
    feeds = {}
    if "wifi" in opts["sources"]:
        feeds["wifi"] = deps["wifi_feed"](opts["seconds"])
    if "ble" in opts["sources"]:
        feeds["ble"] = deps["bt_feed"](opts["seconds"])
    return format_flock(opts, run_flock(opts, feeds)), EXIT_OK


def _parse_wardrive(args):
    sources, rest = _radio_choice(args)
    opts = parse_capture(rest)
    opts["sources"] = (sources[0],) if sources else ("wifi",)   # wardrive reads one radio stream at a time
    return opts


def _parse_flock(args):
    sources, rest = _radio_choice(args)
    opts = parse_capture(rest)
    opts["sources"] = sources
    return opts


COMMANDS = {
    "--csi": (parse_csi, _do_csi),
    "--traffic": (parse_traffic, _do_traffic),
    "--ble-adv": (parse_capture, _do_ble_adv),
    "--remote-id": (parse_capture, _do_remote_id),
    "--wardrive": (_parse_wardrive, _do_wardrive),
    "--flock": (_parse_flock, _do_flock),
}

HELP_LINES = [
    "  --csi check|status|run [--minutes N] [--json]   Wi-Fi CSI sensing (listen only; run needs the sudoers rule)",
    "  --wardrive [--ble|--wifi] [--seconds N] [--json] passive wardriving log (WiGLE), one radio at a time",
    "  --traffic --iface IF --subnet CIDR [--authorise CIDR] [--seconds N] [--json]  own-network traffic picture (listen only)",
    "  --ble-adv [--seconds N] [--json]                decode nearby BLE advertisements (passive)",
    "  --remote-id [--seconds N] [--json]              decode drone Remote ID broadcasts (passive, BLE)",
    "  --flock [--ble|--wifi] [--seconds N] [--json]   watch for Flock camera signatures (passive)",
    "  Authorised use: listen only, on radios and networks you are allowed to monitor.",
]


_HELP = {
    "--csi": ("[check | status | run] [--minutes N] [--json]",
              "Wi-Fi CSI sensing (listen only, default status).",
              [("check, status, run", "Check support, report status or start sensing."),
               ("--minutes N", "Duration for run (requires the sudoers rule).")]),
    "--traffic": ("--iface IF --subnet CIDR [--authorise CIDR]", "Passively monitor your own network.",
                  [("--iface IF", "Network interface to monitor."),
                   ("--subnet CIDR", "Private network you are on."),
                   ("--authorise CIDR", "Additional authorised network (repeatable).")]),
    "--ble-adv": ("", "Decode nearby BLE advertisements (passive).", []),
    "--remote-id": ("", "Decode drone Remote ID broadcasts (passive BLE).", []),
    "--wardrive": ("[--ble | --wifi]", "Log passive wardriving sightings, one radio at a time.",
                   [("--ble, --wifi", "Select a radio (default Wi-Fi).")]),
    "--flock": ("[--ble | --wifi]", "Watch for Flock camera signatures (passive).",
                [("--ble, --wifi", "Select a radio (default both).")]),
}


def _help(flag):
    syntax, description, options = _HELP[flag]
    if flag != "--csi":
        syntax += " [--seconds N] [--json]"
        options = options + [("--seconds N", "Listen for 1 to 3600 whole seconds (default 20).")]
    return cli_common.usage_text(flag + " " + syntax.strip(), description, options)


def _default_deps():
    return {"bt_feed": _bt_feed, "wifi_feed": _wifi_feed, "make_capture": None, "csi": None,
            "gps_factory": _make_gps}


def main(argv, deps=None):
    """Run one sensing command. argv[0] is the mode flag (--csi, --wardrive, ...). `deps` injects the
    scanners and backends for tests; left out, the real radios are driven."""
    argv = list(argv)
    emit = lambda message: print(message, file=sys.stderr)
    if not argv or argv[0] in cli_common.HELP_FLAGS:
        print("\n\n".join(_help(flag) for flag in COMMANDS))
        return EXIT_OK
    if argv[0] not in COMMANDS:
        return cli_common.argument_error("unknown sensing command (listen only)", emit)
    if any(arg in cli_common.HELP_FLAGS for arg in argv[1:]):
        print(_help(argv[0]))
        return EXIT_OK
    parse, do = COMMANDS[argv[0]]
    merged = _default_deps()
    if deps:
        merged.update(deps)
    try:
        opts = parse(argv[1:])
        text, code = do(opts, merged)
    except SenseError as exc:
        if exc.code == EXIT_USAGE:
            return cli_common.argument_error(exc, emit)
        print(str(exc), file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return EXIT_ERROR
    if text:
        print(text)
    return code
