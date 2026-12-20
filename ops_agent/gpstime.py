"""
GPS time: let chrony discipline the clock from gpsd (and an explicitly selected PPS line), report how well it is
doing, and optionally serve NTP to reviewed client networks on one chosen adapter.

gpsd already publishes its time through shared memory segment 0 (coarse NMEA time) and segment 1 (PPS
time, when gpsd sees a PPS line). chrony reads those through its SHM refclock driver, so the whole job is
a small fragment in /etc/chrony/conf.d. Direct use of /dev/pps0 requires explicit selection. Its presence
alone cannot identify which clock supplies the pulses.

Everything above apply_fragment is pure (building the fragment, parsing chronyc output), so it can be tested
without chrony, gpsd or a GPS. apply_fragment takes a runner (a callable taking an argv list) so the
privileged steps can be mocked. Nothing here transmits on radio; serving NTP is off unless asked for.
"""
import ipaddress
import os
import stat
import math
import re
import subprocess

FRAGMENT_PATH = "/etc/chrony/conf.d/ops-agent-gps.conf"
PPS_DEVICE = "/dev/pps0"
PPS_NAME = "/sys/class/pps/pps0/name"
PPS_UNAVAILABLE = "No /dev/pps0 GPS input detected. PTP clocks and test timers are excluded."
NMEA_OFFSET_S = 0.5          # typical serial NMEA latency; tune from chronyc sourcestats
NMEA_DELAY_S = 0.2


def valid_adapter(name):
    """One literal Linux interface name, safe as a single chrony directive argument."""
    return (isinstance(name, str) and name != "lo"
            and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,14}", name) is not None)


def build_fragment(pps_device=None, allow_networks=(), nmea_offset=NMEA_OFFSET_S, *, adapter=None):
    """Return the chrony fragment text. pps_device is a kernel PPS path or None; allow_networks are CIDRs
    to serve NTP to. Bad CIDRs raise ValueError so a typo never reaches chrony."""
    if pps_device is not None and pps_device != PPS_DEVICE:
        raise ValueError("Select the verified /dev/pps0 input or use gpsd only.")
    if not math.isfinite(nmea_offset):
        raise ValueError("Invalid NMEA offset")
    shm0 = "refclock SHM 0 refid GPS precision 1e-1 offset %.3f delay %.1f" % (nmea_offset, NMEA_DELAY_S)
    lines = ["# Written by ops-agent GPS time. Edits here are overwritten."]
    if pps_device:
        # NMEA alone is too rough to select once PPS exists; PPS locks to it for the second number.
        lines += [shm0 + " noselect", "refclock PPS %s refid PPS lock GPS prefer" % pps_device]
    else:
        lines += [shm0, "refclock SHM 1 refid GPPS precision 1e-7 prefer"]
    if adapter is not None:
        if not valid_adapter(adapter) or not allow_networks:
            raise ValueError("Choose one adapter with a valid client network.")
        lines.append("binddevice " + adapter)
    for net in allow_networks:
        network = ipaddress.ip_network(net, strict=False)
        if not network.prefixlen or network.is_multicast or network.is_loopback or network.is_link_local:
            raise ValueError("Invalid NTP client network")
        lines.append("allow %s" % network)
    return "\n".join(lines) + "\n"


def adapter_networks(addresses):
    """addresses: {adapter: ['192.168.4.1/24', ...]} (as from `ip -j addr`). Returns {adapter: [CIDR]}
    with loopback and link local dropped, for the per adapter allow list in settings."""
    out = {}
    for name, addrs in addresses.items():
        if not valid_adapter(name):
            continue
        nets = []
        for a in addrs:
            try:
                iface = ipaddress.ip_interface(a)
            except ValueError:
                continue
            if (iface.is_loopback or iface.is_link_local or iface.is_multicast
                    or iface.is_unspecified or not iface.network.prefixlen):
                continue
            if str(iface.network) not in nets:
                nets.append(str(iface.network))
        if nets:
            out[name] = nets
    return out


def parse_ip_addr_json(text):
    """Parse `ip -j addr` into {adapter: ['addr/prefix', ...]} (IPv4 and IPv6). Bad JSON gives {}."""
    import json
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return {}
    out = {}
    for link in data if isinstance(data, list) else ():
        name = link.get("ifname") if isinstance(link, dict) else None
        if not valid_adapter(name) or link.get("operstate") in ("DOWN", "LOWERLAYERDOWN"):
            continue
        addrs = []
        for info in link.get("addr_info") or ():
            if not isinstance(info, dict):
                continue
            local, plen = info.get("local"), info.get("prefixlen")
            if info.get("tentative") or info.get("dadfailed") or info.get("deprecated"):
                continue
            if isinstance(local, str) and type(plen) is int:
                addrs.append("%s/%s" % (local, plen))
        out[name] = addrs
    return out


def read_adapter_networks(runner=None):
    """{adapter: [CIDR]} for the adapters that could serve NTP right now, from `ip -j addr`."""
    runner = runner or default_runner
    try:
        r = runner(["ip", "-j", "addr"])
    except (OSError, subprocess.SubprocessError):
        return {}
    return {} if r.returncode else adapter_networks(parse_ip_addr_json(r.stdout or ""))


SERVE_PREF = "gpstime_serve_adapters"


def chosen_adapters(prefs):
    """The adapters the user picked to serve NTP on, from the preferences dict; junk gives []."""
    value = (prefs or {}).get(SERVE_PREF)
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and v]


def toggle_adapter(prefs, name):
    """Return a copy of prefs with `name` added to or removed from the serve list."""
    chosen = chosen_adapters(prefs)
    chosen = [c for c in chosen if c != name] if name in chosen else chosen + [name]
    out = dict(prefs or {})
    out[SERVE_PREF] = chosen
    return out


def serve_text(chosen, networks_by_adapter):
    """Short line for the GPS tab: where NTP is (or would be) served."""
    if not chosen:
        return "Next Apply: no NTP client networks"
    bits = []
    for name in chosen:
        nets = networks_by_adapter.get(name)
        bits.append("%s (%s)" % (name, ", ".join(nets)) if nets else "%s (no address)" % name)
    if len(chosen) > 1:
        return "Select just one adapter before applying: " + "; ".join(bits)
    if not networks_by_adapter.get(chosen[0]):
        return "Cannot apply: " + bits[0]
    return "Next Apply: bind chrony to " + bits[0]


def allow_list(networks_by_adapter, chosen):
    """CIDRs to allow for the adapters the user ticked, deduplicated, in order."""
    seen = []
    for name in chosen:
        for n in networks_by_adapter.get(name, ()):
            if n not in seen:
                seen.append(n)
    return seen


def checked_fragment(chosen, reviewed, current, pps_device=None):
    """Permit only the exact client networks shown at confirmation, including after a DHCP change."""
    if len(chosen) > 1:
        raise ValueError("Chrony can bind to only one adapter. Review the saved choices.")
    for name in chosen:
        if not reviewed.get(name) or set(reviewed[name]) != set(current.get(name, ())):
            raise ValueError("Adapter addresses changed or unavailable. Refresh and review the networks.")
    return build_fragment(pps_device=pps_device, allow_networks=allow_list(reviewed, chosen),
                          adapter=chosen[0] if chosen else None)


def read_fragment(path=FRAGMENT_PATH):
    """Only accept a complete fragment generated by this app, including older subnet-only rules."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("GPS time fragment must be a regular file.")
            text = stream.read(65537)
    except FileNotFoundError:
        return None
    if len(text) > 65536:
        raise ValueError("GPS time fragment too large to review.")
    lines = text.splitlines()
    adapter = next((line[11:] for line in lines if line.startswith("binddevice ")), None)
    networks = [line[6:] for line in lines if line.startswith("allow ")]
    pps = PPS_DEVICE if any(line.startswith("refclock PPS ") for line in lines) else None
    if text != build_fragment(pps, networks, adapter=adapter):
        raise ValueError("Unrecognised GPS time fragment. Review it manually before replacing.")
    return {"adapter": adapter, "networks": networks, "pps": pps}


def fragment_text(config):
    """Describe only this file. Other chrony directives and runtime state are separate."""
    if config is None:
        return "No GPS time fragment on disk"
    source = "gpsd + direct PPS" if config["pps"] else "gpsd"
    target = config["adapter"] or "no device binding"
    clients = ", ".join(config["networks"]) or "no client rules"
    return f"On disk: {source}, {target}, {clients}"


def preserve_clients(config, pps_device=None):
    """A CLI clock update must not infer client permissions from current addresses or preferences."""
    return build_fragment(pps_device, config["networks"] if config else (),
                          adapter=config["adapter"] if config else None)


def parse_tracking(text):
    """Parse `chronyc tracking` into a dict: ref_id, ref_name, stratum, offset_s (system time error, positive
    means fast), rms_offset_s, frequency_ppm, skew_ppm, root_delay_s, root_dispersion_s, leap_status."""
    raw = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            raw[k.strip()] = v.strip()
    res = {}
    m = re.match(r"([0-9A-Fa-f]+)\s*\(([^)]*)\)", raw.get("Reference ID", ""))
    if m:
        res["ref_id"], res["ref_name"] = m.group(1), m.group(2)
    if raw.get("Stratum", "").isdigit():
        res["stratum"] = int(raw["Stratum"])
    m = re.match(r"([\d.eE+-]+) seconds (fast|slow)", raw.get("System time", ""))
    if m:
        res["offset_s"] = float(m.group(1)) * (1 if m.group(2) == "fast" else -1)
    for key, name in (("RMS offset", "rms_offset_s"), ("Root delay", "root_delay_s"),
                      ("Root dispersion", "root_dispersion_s")):
        m = re.match(r"([\d.eE+-]+)", raw.get(key, ""))
        if m:
            res[name] = float(m.group(1))
    m = re.match(r"([\d.eE+-]+) ppm (fast|slow)", raw.get("Frequency", ""))
    if m:
        res["frequency_ppm"] = float(m.group(1)) * (1 if m.group(2) == "fast" else -1)
    m = re.match(r"([\d.eE+-]+)", raw.get("Skew", ""))
    if m:
        res["skew_ppm"] = float(m.group(1))
    if "Leap status" in raw:
        res["leap_status"] = raw["Leap status"]
    return res


_UNITS = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1.0}
STATE_NAMES = {"*": "selected", "+": "combined", "-": "not combined", "?": "unusable",
               "x": "falseticker", "~": "too variable"}
MODE_NAMES = {"^": "server", "=": "peer", "#": "refclock"}


def _seconds(token):
    m = re.match(r"([+-]?[\d.]+)(ns|us|ms|s)$", token)
    return float(m.group(1)) * _UNITS[m.group(2)] if m else None


def parse_sources(text):
    """Parse `chronyc sources` into a list of dicts: mode, state, name, stratum, poll, reach (int),
    last_rx, offset_s, error_s, plus readable mode_name and state_name."""
    rows = []
    rx = re.compile(r"^([\^=#])([*+\-?x~ ])\s+(\S+)\s+(\d+)\s+(-?\d+)\s+([0-7]+)\s+(\S+)\s+"
                    r"([+-]?[\d.]+\w+)\[\s*([+-]?[\d.]+\w+)\]\s+\+/-\s+([\d.]+\w+)")
    for line in text.splitlines():
        m = rx.match(line)
        if not m:
            continue
        rows.append({
            "mode": m.group(1), "mode_name": MODE_NAMES[m.group(1)],
            "state": m.group(2).strip(), "state_name": STATE_NAMES.get(m.group(2), "unknown"),
            "name": m.group(3), "stratum": int(m.group(4)), "poll": int(m.group(5)),
            "reach": int(m.group(6), 8), "last_rx": m.group(7),
            "offset_s": _seconds(m.group(9)), "error_s": _seconds(m.group(10)),
        })
    return rows


def selected_source(tracking, sources):
    """Do not claim a lock when the tracking sample explicitly contradicts the source list."""
    leap = tracking.get("leap_status", "").lower()
    stratum = tracking.get("stratum")
    if leap.startswith("not sync") or type(stratum) is not int or not 1 <= stratum <= 15:
        return None
    chosen = [s for s in sources if s.get("state") == "*"]
    if len(chosen) != 1 or chosen[0].get("reach") == 0:
        return None
    source = chosen[0]
    # The two chronyc queries are separate. A switch between refclocks can
    # otherwise attribute the last clock's offset to the new selection.
    ref = tracking.get("ref_name")
    if source.get("mode") == "#" and ref and ref != source.get("name"):
        return None
    return source


def source_kind(source):
    if source.get("mode") != "#":
        return "network"
    return "GPS" if source.get("name") in ("GPS", "GPPS", "PPS") else "reference clock"


def summarise(tracking, sources):
    """One line status for the screen."""
    sel = selected_source(tracking, sources)
    if not sel:
        return "Not synchronised"
    off = tracking.get("offset_s")
    off_txt = "" if off is None else ", off by %.1f us" % (off * 1e6)
    kind = source_kind(sel)
    return "Synchronised to %s (%s)%s" % (sel["name"], kind, off_txt)


def default_runner(argv, input_text=None):
    return subprocess.run(argv, input=input_text, capture_output=True, text=True, timeout=20)


def read_status(runner=default_runner):
    """Run chronyc and parse. Returns (tracking, sources) or ({}, []) when chronyc is missing."""
    try:
        t = runner(["chronyc", "-n", "tracking"])
        s = runner(["chronyc", "-n", "sources"])
    except (OSError, subprocess.SubprocessError):
        return {}, []
    if t.returncode or s.returncode:
        return {}, []
    try:
        tracking = parse_tracking(t.stdout or "")
        sources = parse_sources(s.stdout or "")
    except (ValueError, OverflowError):
        return {}, []
    offset = tracking.get("offset_s")
    if offset is not None and not math.isfinite(offset * 1e6):
        tracking.pop("offset_s")
    return (tracking, sources) if "stratum" in tracking else ({}, [])


def detect_pps(path=PPS_DEVICE):
    try:
        if not stat.S_ISCHR(os.stat(path, follow_symlinks=False).st_mode):
            return None
    except OSError:
        return None
    # On the CM5 the first PPS device can belong to a PTP hardware clock.
    # Unknown wiring still needs explicit verification by the operator.
    try:
        with open(PPS_NAME, encoding="ascii", errors="replace") as source:
            name = source.read(128).strip()
    except OSError:
        return path
    return None if re.fullmatch(r"ptp[0-9]+|ktimer", name) else path


def apply_fragment(text, runner=default_runner, path=FRAGMENT_PATH):
    """Write the fragment as root (sudo tee) and restart chrony. Returns (ok, message)."""
    steps = (["sudo", "-n", "tee", path], ["sudo", "-n", "systemctl", "restart", "chrony"])
    for i, argv in enumerate(steps):
        try:
            r = runner(argv, text) if i == 0 else runner(argv)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, ("Fragment written but restart unconfirmed: %s" % exc if i else
                           "Could not write GPS time fragment: %s" % exc)
        if r.returncode != 0:
            prefix = "Fragment written but chrony restart failed" if i else "GPS time fragment write failed"
            return False, "%s: %s" % (prefix, (r.stderr or "").strip() or "exit %s" % r.returncode)
    return True, "GPS time configured. Check chrony for synchronisation."


def remove_fragment(runner=default_runner, path=FRAGMENT_PATH):
    for argv in (["sudo", "-n", "rm", "-f", path], ["sudo", "-n", "systemctl", "restart", "chrony"]):
        r = runner(argv)
        if r.returncode != 0:
            return False, "%s failed: %s" % (argv[2], (r.stderr or "").strip())
    return True, "GPS time removed from chrony"
