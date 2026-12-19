"""
Network scans of your own network, in tiers, plus a speed test.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
The tier policy, the packet budget, the nmap arguments, the script lists and the target checks come from
Spectral's share/netscan.py; the device profiles and flags are his share/netprofile.py (ops_agent/netprofile.py).
nmap and iperf3 are run, not bundled; they keep their own licences (see Spectral's THIRD_PARTY.md).

Tiers (only on the network this device is connected to, and only once the owner has confirmed it is theirs):
  quick     find the devices on the connected range and check their 100 most common ports
  profile   the same range, then each device: 1,000 ports, what software answers, a system guess, a few
            read-only scripts and a few UDP ports
  deep      chosen devices (by default the flagged ones, at most 16): all ports, full version check, nmap's
            safe scripts, more UDP ports. Slow on a CM4: hours, not minutes.
Spectral's "others" and "inside" tiers (probing beyond the connected range) are left out on purpose.

Rules kept whatever is asked:
  * at most 500 probe packets a second (100 when gentle). nmap's --max-rate is only an average, so the
    search for devices is split into parts that each fit inside one second's budget, and a port scan takes
    at most eight devices at a time, each paced to its share
  * this device's own addresses and the never-touch list are always excluded. Unlike Spectral a missing
    list is not a refusal: the safe default is own addresses only (plus the gateway when asked)
  * targets only on the connected private range; public ranges are refused
  * no sign-in attempts, no weakness tests: discovery, ports, versions and nmap's safe scripts only

The speed test uses an iperf3 client against a server you name when iperf3 is installed, otherwise it
times an ordinary HTTP download from a configurable address.

Everything above NmapRunner is pure, so it can be tested without nmap or a network.
"""
import ipaddress
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request

from . import netprofile

STATE_DIR = os.path.expanduser("~/.config/ops-agent/netscan")
NEVER_FILE = os.path.expanduser("~/.config/ops-agent/never-touch")

RATE, RATE_GENTLE = 500, 100             # probe packets a second: the cap
NMAP_SHARE = 0.9                         # nmap's own --max-rate is set a little under the cap
PART_SHARE = 0.8                         # one part of a search for devices may hold this share of a second's packets
GROUP = 8                                # devices port-scanned side by side
MAX_SCOPE = 1024                         # quick and profile cover at most this many addresses
MAX_DEEP = 16                            # devices in one deep run
TIERS = ("quick", "profile", "deep")
RFC1918 = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]

PING = ["-PE", "-PS22,80,443,445,3389", "-PA80"]
PING_COST = 7 * 2 + 5                    # packets one silent address can cost: 7 probes, tried twice, and 5 resets
ARP_COST = 3                             # on the connected range nmap asks by ARP: at most 3 per address
QUICK_TCP_SCRIPTS = "http-title,http-server-header,ssl-cert,ssh-hostkey"
QUICK_UDP_PORTS = "53,67,123,137,161,500,1900,5353,10001"
QUICK_UDP_SCRIPTS = "nbstat,snmp-info,snmp-sysdescr,upnp-info,dns-service-discovery,ubiquiti-discovery"
DEEP_UDP_PORTS = "53,67,69,111,123,137,161,500,514,520,623,1194,1900,2049,3702,4500,5060,5351,5353,5355,10001"
NOT_THESE = ("smb-os-discovery or smb-security-mode or ftp-* or snmp-interfaces or snmp-netstat or "
             "snmp-processes or snmp-win32-* or snmp-hh3c-logins")
DEEP_SCRIPTS = ("((default and safe) or ssh2-enum-algos or http-security-headers or smb-protocols or "
                "rdp-enum-encryption) and not (auth or broadcast or external or brute or dos or exploit or "
                "fuzzer or intrusive or malware or vuln) and not (%s)" % NOT_THESE)

TIER_TITLE = {"quick": "Quick scan", "profile": "Profile scan", "deep": "Deep scan"}
TIER_DID = {
    "quick": "found the devices on the connected range and checked their 100 most common TCP ports",
    "profile": "found the devices, then checked 1,000 TCP ports and a few UDP ports on each, asked what software "
               "answers, and guessed the system",
    "deep": "checked all 65,535 TCP ports and a list of UDP ports on the chosen devices, with full version checks "
            "and nmap's safe scripts",
}

RE_STATS = re.compile(r"(\d+) hosts? completed \((\d+) up\), (\d+) undergoing (.+)")
RE_TIMING = re.compile(r"Timing: About ([\d.]+)% done")

DEFAULT_SPEED_URL = "https://speed.cloudflare.com/__down?bytes=25000000"


class Refused(Exception):
    """A scan the rules do not allow, with the reason in plain words."""


# ------------------------------------------------------------------------------------------ the policy

def ipkey(a):
    return tuple(int(x) for x in str(a).split("/")[0].split("."))


def private(net):
    return any(net.subnet_of(r) for r in RFC1918)


def parse_never(text):
    """The never-touch ranges from the text of the list: one address or range a line, # starts a comment."""
    nets = []
    for n, line in enumerate((text or "").splitlines(), 1):
        t = line.split("#", 1)[0].split()
        if not t:
            continue
        try:
            if len(t) != 1:
                raise ValueError(line)
            net = ipaddress.ip_network(t[0], strict=False)
        except ValueError:
            raise Refused("the never-touch list has a line that cannot be read (line %d): no scan until it is fixed" % n)
        if net.version == 4:
            nets.append(net)
    return nets


def read_never(path=None):
    """The never-touch list. Missing means empty (own addresses are still excluded); unreadable lines refuse."""
    try:
        with open(path or NEVER_FILE, encoding="utf-8") as f:
            return parse_never(f.read())
    except FileNotFoundError:
        return []


def exclude_lines(never=(), own=(), gateway=None):
    """The lines of nmap's --excludefile: the never-touch ranges, our own addresses and the gateway if asked."""
    out = [str(n) for n in never] + [str(a) for a in own]
    if gateway:
        out.append(str(gateway))
    return sorted(set(out), key=lambda x: (ipkey(x), x))


def check_link(link):
    """The connected network must be a private IPv4 range small enough to scan."""
    try:
        net = ipaddress.ip_network(link["net"], strict=False)
    except (KeyError, TypeError, ValueError):
        raise Refused("no connected IPv4 network to scan")
    if net.version != 4 or not private(net):
        raise Refused("%s is not a private range: only your own home or office network can be scanned" % net)
    return net


def check_target(text, link, never, own):
    """One address for a deep scan: on the connected network, not ours, not never-touch."""
    try:
        a = ipaddress.ip_address(str(text).strip())
    except ValueError:
        raise Refused("%r is not an address" % text)
    if a.version != 4:
        raise Refused("%s: IPv4 addresses only" % a)
    if any(a in n for n in never):
        raise Refused("%s is on the never-touch list" % a)
    if str(a) in set(own):
        raise Refused("%s is this device itself" % a)
    net = check_link(link)
    if a not in net:
        raise Refused("%s is not on the connected network (%s)" % (a, net))
    if net.prefixlen < 31 and a in (net.network_address, net.broadcast_address):
        raise Refused("%s is not a device address" % a)
    return str(a)


def scope(link, never=(), own=(), limit=MAX_SCOPE):
    """The addresses quick and profile search: the connected range around this device, capped at limit."""
    net = check_link(link)
    if net.num_addresses > limit:
        here = net.network_address
        if own:
            first = ipaddress.ip_address(own[0])
            if first in net:                         # only centre on our own address when it is on this network
                here = first
        net = ipaddress.ip_network("%s/%d" % (here, 32 - (limit.bit_length() - 1)), strict=False)
    skip = set(own)
    return [str(a) for a in (net.hosts() if net.prefixlen < 31 else net)
            if str(a) not in skip and not any(a in n for n in never)]


def rate_for(gentle):
    return RATE_GENTLE if gentle else RATE


def base_args(nmap, rate, iface, xfile, out):
    args = [nmap, "-n", "--max-rate", str(int(rate * NMAP_SHARE))]
    if iface:
        args += ["-e", iface]
    if xfile:
        args += ["--excludefile", xfile]
    return args + ["-oX", out, "--stats-every", "2s"]


def pace(n, rate, udp=False):
    """A port scan's hard limit: at most GROUP devices at a time, each probed no faster than its share."""
    g = max(1, min(GROUP, n))
    delay = -(-g * 1000 // rate)                               # milliseconds, rounded up
    return (["--max-hostgroup", str(g), "--scan-delay", "%dms" % delay]
            + ([] if udp else ["--max-scan-delay", "%dms" % max(delay, 20)]))


def part_size(rate, cost):
    """Addresses per part of a search for devices, so one part fits inside one second's budget."""
    return max(1, int(rate * PART_SHARE) // cost)


def sweep_parts(addrs, rate, cost=ARP_COST):
    size = part_size(rate, cost)
    return [addrs[k:k + size] for k in range(0, len(addrs), size)]


def sweep_args(rate, cost=ARP_COST, slow=False):
    args = ["-sn"] + ([] if cost == ARP_COST else PING)
    args += ["--max-retries", "2" if cost == ARP_COST else "1", "--min-rate", str(int(rate * NMAP_SHARE))]
    return args + (["--min-rtt-timeout", "500ms"] if slow else ["-T4", "--min-rtt-timeout", "300ms"])


def timing(gentle):
    return ["-T3"] if gentle else ["-T4"]


def tier_args(tier, n_hosts, rate, gentle, os_guess=True, target=None):
    """The nmap arguments of each port stage of a tier, after the search for devices. Returns (name, args)."""
    osg = ["-O", "--osscan-limit"] if os_guess else []
    if tier == "quick":
        return [("quick", ["-sS", "-Pn"] + timing(gentle) + pace(n_hosts, rate)
                 + ["--top-ports", "100", "--host-timeout", "5m"])]
    if tier == "profile":
        return [("profile-tcp", ["-sS", "-Pn"] + timing(gentle) + pace(n_hosts, rate)
                 + ["--top-ports", "1000", "--host-timeout", "10m", "-sV", "--version-light"] + osg
                 + ["--script", QUICK_TCP_SCRIPTS]),
                ("profile-udp", ["-sU", "-Pn"] + timing(gentle) + pace(n_hosts, rate, udp=True)
                 + ["-p", QUICK_UDP_PORTS, "--host-timeout", "5m", "-sV", "--version-light",
                    "--script", QUICK_UDP_SCRIPTS])]
    if tier == "deep":
        return [("deep-tcp-%s" % target, ["-sS", "-Pn", "-p-"] + timing(gentle) + ["--max-retries", "1"]
                 + pace(1, rate) + ["--host-timeout", "40m", "-sV"] + osg + ["--script", DEEP_SCRIPTS, target]),
                ("deep-udp-%s" % target, ["-sU", "-Pn", "-p", DEEP_UDP_PORTS] + timing(gentle)
                 + ["--max-retries", "1"] + pace(1, rate, udp=True)
                 + ["--host-timeout", "8m", "-sV", "--version-light", "--script", DEEP_SCRIPTS, target])]
    raise Refused("unknown tier %r: quick, profile or deep" % tier)


def plan(tier, link, confirmed, own=(), never=(), targets=None, gentle=False, nmap="nmap",
         xfile="(exclude file)", outdir=STATE_DIR):
    """The whole scan as a list of steps {name, label, argv, targets}. Nothing runs here.

    confirmed must be True: the owner has said this network is theirs (the same gate as the sweep and the
    port check). For quick and profile the port stages run on the devices the search finds, so their
    targets are filled in by the runner ('live')."""
    if not confirmed:
        raise Refused("confirm this is your own network first")
    if tier not in TIERS:
        raise Refused("unknown tier %r: quick, profile or deep" % tier)
    check_link(link)
    rate = rate_for(gentle)
    iface = link.get("iface")
    out = lambda name: os.path.join(outdir, name + ".xml")     # noqa: E731
    steps = []
    if tier in ("quick", "profile"):
        addrs = scope(link, never, own)
        if not addrs:
            raise Refused("nothing left to scan once your own and never-touch addresses are left out")
        for k, part in enumerate(sweep_parts(addrs, rate)):
            steps.append({"name": "sweep-%d" % k, "label": "Finding devices (%d addresses)" % len(part),
                          "argv": base_args(nmap, rate, iface, xfile, out("sweep-%d" % k)) + sweep_args(rate) + part,
                          "targets": part, "pause": 1.0})
        n = len(addrs)
        for name, args in tier_args(tier, n, rate, gentle):
            steps.append({"name": name, "label": TIER_TITLE[tier], "targets": "live",
                          "argv": base_args(nmap, rate, iface, xfile, out(name)) + args})
        return steps
    picked = sorted({check_target(t, link, never, own) for t in (targets or [])}, key=ipkey)
    if not picked:
        raise Refused("name the devices for a deep scan, or run Profile first and pick the flagged ones")
    if len(picked) > MAX_DEEP:
        raise Refused("%d devices: a deep run takes %d at most" % (len(picked), MAX_DEEP))
    for ip in picked:
        for name, args in tier_args("deep", 1, rate, gentle, target=ip):
            steps.append({"name": name, "label": "%s: all ports, versions, safe scripts" % ip,
                          "argv": base_args(nmap, rate, iface, xfile, out(name)) + args, "targets": [ip]})
    return steps


def deep_candidates(profiles, limit=MAX_DEEP):
    """The flagged devices worth a deep scan, most flags first, never this device."""
    c = [p for p in profiles or [] if p.get("flags") and not p.get("is_kit")]
    c.sort(key=lambda p: (-len(p["flags"]), ipkey(p["ip"])))
    return [p["ip"] for p in c[:limit]]


def scan_warning(tier, link, gentle=False):
    """The confirmation the app shows before a scan."""
    net = (link or {}).get("net", "this network")
    slow = " A deep scan can take hours on this device." if tier == "deep" else ""
    return ("Run a %s of %s? It sends up to %d probe packets a second to devices on your own network to see "
            "which ports are open and what software answers. No sign-in attempts and no weakness tests.%s Only "
            "do this on a network you own or have permission to scan."
            % (TIER_TITLE.get(tier, tier).lower(), net, rate_for(gentle), slow))


def parse_progress(line):
    """Progress from one line of nmap's --stats-every output: {'pct': float} or {'done','up','left','task'} or None."""
    m = RE_TIMING.search(line or "")
    if m:
        return {"pct": float(m.group(1))}
    m = RE_STATS.search(line or "")
    if m:
        return {"done": int(m.group(1)), "up": int(m.group(2)), "left": int(m.group(3)), "task": m.group(4).strip()}
    return None


def live_hosts(xml_paths):
    """The addresses that answered in the search files."""
    hosts = {}
    for p in xml_paths:
        if os.path.exists(p):
            netprofile.read_xml(p, hosts)
    return sorted(hosts, key=ipkey)


def profiles(xml_paths, never=(), own=()):
    return netprofile.build([p for p in xml_paths if os.path.exists(p)], never, own)


def findings(profs):
    """The device flags as findings in ops_gui.assess's shape, so they sit in the same severity list."""
    out = []
    for p in profs or []:
        who = p["ip"] + (" (%s)" % (p.get("guess") or p.get("maker")) if (p.get("guess") or p.get("maker")) else "")
        for f in p.get("flags") or []:
            high = f.startswith(("open to the network: Telnet", "SSLv2", "SSH protocol 1", "old file-sharing"))
            sev = "high" if high else "warn" if f.startswith(("open to the network", "weak", "old", "certificate",
                                                               "Remote Desktop")) else "info"
            out.append({"what": "%s: %s." % (who, f),
                        "why": "Found by the network scan; a rule of thumb, so check the device yourself.",
                        "fix": "Update the device's firmware, turn the service off if unused, or isolate it.",
                        "severity": sev, "subject": p["ip"]})
    return out


# ------------------------------------------------------------------------------------------ the speed test

def iperf3_argv(server, seconds=10, reverse=True, port=None, udp=False, iperf3="iperf3"):
    argv = [iperf3, "-c", server, "-t", str(int(seconds)), "-J"]
    if port:
        argv += ["-p", str(int(port))]
    if reverse:
        argv.append("-R")                                       # the server sends: download speed
    if udp:
        argv += ["-u", "-b", "0"]
    return argv


def parse_iperf3(text):
    """Mbit/s, jitter and loss from iperf3 -J output."""
    d = json.loads(text)
    if d.get("error"):
        raise OSError("iperf3: %s" % d["error"])
    end = d.get("end", {})
    s = end.get("sum_received") or end.get("sum") or {}
    out = {"method": "iperf3", "mbps": round(s.get("bits_per_second", 0) / 1e6, 2),
           "seconds": round(s.get("seconds", 0), 2), "bytes": s.get("bytes", 0)}
    if "jitter_ms" in s:
        out["jitter_ms"] = round(s["jitter_ms"], 3)
        out["lost_percent"] = round(s.get("lost_percent", 0), 2)
    sent = end.get("sum_sent") or {}
    if "retransmits" in sent:
        out["retransmits"] = sent["retransmits"]
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise OSError("the download redirected to another address")


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("speed test cancelled")


def _run_speed(argv, seconds, cancel):
    deadline = time.monotonic() + seconds + 30
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        try:
            while True:
                _check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise TimeoutError("iperf3 timed out")
                try:
                    stdout, _ = proc.communicate(timeout=0.2)
                    if proc.returncode:
                        raise OSError("iperf3 failed (exit %d)" % proc.returncode)
                    return stdout
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def http_download(url=DEFAULT_SPEED_URL, max_seconds=15, opener=None, clock=time.monotonic,
                  chunk=65536, cancel=None):
    """Time an ordinary download: Mbit/s from the bytes read after the first byte arrives."""
    _check_cancel(cancel)
    if opener is None:
        opener = urllib.request.build_opener(_NoRedirect()).open
    start = clock()
    with opener(urllib.request.Request(url, headers={"User-Agent": "ops-agent-speedtest"}), timeout=10) as r:
        _check_cancel(cancel)
        first = r.read(1)
        t0 = clock()
        got = 0
        while clock() - t0 < max_seconds and got + len(first) < 25_000_000:
            _check_cancel(cancel)
            b = getattr(r, "read1", r.read)(min(chunk, 25_000_000 - got - len(first)))
            if not b:
                break
            got += len(b)
        t1 = clock()
    _check_cancel(cancel)
    if not got or t1 <= t0:
        raise OSError("no measurable download")
    secs = t1 - t0
    return {"method": "http", "url": url, "mbps": round(got * 8 / secs / 1e6, 2), "seconds": round(secs, 2),
            "bytes": got + len(first), "first_byte_ms": round((t0 - start) * 1000, 1)}


def speed_test(server=None, url=DEFAULT_SPEED_URL, seconds=10, which=shutil.which, run=subprocess.run,
               download=http_download, cancel=None):
    """Pass url="" to restrict a run to the named server. Cancellable runs never retry failed iperf3."""
    _check_cancel(cancel)
    exe = which("iperf3") if server else None
    if server and not exe and not url:
        raise OSError("iperf3 is not installed")
    if exe and cancel is not None:
        result = parse_iperf3(_run_speed(iperf3_argv(server, seconds, iperf3=exe), seconds, cancel))
        if result["seconds"] <= 0 or result["bytes"] <= 0:
            raise OSError("no measurable iperf3 result")
        return result
    if exe:
        r = run(iperf3_argv(server, seconds, iperf3=exe), capture_output=True, text=True, timeout=seconds + 30)
        try:
            return parse_iperf3(r.stdout)
        except (ValueError, OSError):
            if not url:
                raise
    if not url:
        raise OSError("no iperf3 server and no download address set")
    if cancel is not None:
        return download(url, max_seconds=seconds, cancel=cancel)
    return download(url, max_seconds=seconds)


# ------------------------------------------------------------------------------------------ the runner

class NmapRunner:
    """Runs a plan one step at a time on a thread, reading progress from nmap's stdout over a pipe.

    on_progress(dict) gets {'step', 'steps', 'label', 'pct'}; on_done(result) gets {'profiles', 'findings',
    'error'}. One scan at a time; stop() ends the current nmap."""

    def __init__(self, tier, link, own=(), never=(), targets=None, gentle=False, outdir=STATE_DIR,
                 nmap=None, popen=subprocess.Popen, sleep=time.sleep):
        self.tier, self.link, self.own, self.never = tier, link, list(own), list(never)
        self.targets, self.gentle, self.outdir = targets, gentle, outdir
        self.nmap = nmap or shutil.which("nmap")
        self.popen, self.sleep = popen, sleep
        self.proc, self.stopped, self.thread = None, False, None
        self._proc_lock = threading.Lock()         # guards stop() against subprocess creation

    def start(self, confirmed, on_progress=None, on_done=None):
        if not self.nmap:
            raise Refused("nmap is not installed: sudo apt install nmap")
        os.makedirs(self.outdir, exist_ok=True)
        fd, xfile = tempfile.mkstemp(prefix="exclude-", suffix=".txt", dir=self.outdir)
        try:
            with os.fdopen(fd, "w") as f:
                f.write("\n".join(exclude_lines(self.never, self.own)) + "\n")
            steps = plan(self.tier, self.link, confirmed, self.own, self.never, self.targets, self.gentle,
                         self.nmap, xfile, self.outdir)
        except Exception:
            os.unlink(xfile)
            raise
        self.thread = threading.Thread(target=self._run, args=(steps, xfile, on_progress, on_done), daemon=True)
        self.thread.start()
        return steps

    def stop(self):
        with self._proc_lock:
            self.stopped = True
            proc = self.proc
        # Escalate outside the lock so a slow wait does not block _run's next Popen. nmap that ignores
        # SIGTERM is killed, and we wait either way so the child is reaped rather than left running.
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass

    def _run(self, steps, xfile, on_progress, on_done):
        tell = on_progress or (lambda d: None)
        err, xmls, sweeps, live = None, [], [], None
        try:
            for n, st in enumerate(steps, 1):
                if self.stopped:
                    raise Refused("stopped")
                argv = list(st["argv"])
                if st["targets"] == "live":
                    if live is None:
                        live = live_hosts(sweeps)
                    if not live:
                        break
                    argv += live
                tell({"step": n, "steps": len(steps), "label": st["label"], "pct": 0.0})
                # Create the process under the lock and re-check stopped, so a Stop between the check
                # at the top of the loop and Popen cannot launch a whole stage after cancellation.
                with self._proc_lock:
                    if self.stopped:
                        raise Refused("stopped")
                    self.proc = self.popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, text=True)
                tail = []
                for line in self.proc.stdout:
                    tail = (tail + [line.strip()])[-3:]
                    p = parse_progress(line)
                    if p and "pct" in p:
                        tell({"step": n, "steps": len(steps), "label": st["label"], "pct": p["pct"]})
                rc = self.proc.wait()
                if rc != 0 and not self.stopped:
                    raise Refused("nmap stopped with an error: %s" % " / ".join(tail)[:300])
                xml = argv[argv.index("-oX") + 1]
                (sweeps if st["name"].startswith("sweep-") else xmls).append(xml)
                if st.get("pause"):
                    self.sleep(st["pause"])
        except (Refused, OSError) as e:
            err = str(e)
        finally:
            self.proc = None
            try:
                os.unlink(xfile)
            except OSError:
                pass
        profs = profiles(sweeps + xmls, self.never, self.own)
        if on_done:
            on_done({"profiles": profs, "findings": findings(profs), "error": err})
