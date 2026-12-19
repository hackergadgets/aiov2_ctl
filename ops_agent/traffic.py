# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Passive traffic picture for your own network: packets, protocols, app ports, top talkers, conversations.

From Spectral's share/wifisniff.py net mode (start_tcpdump, read_tcpdump, net_state, APP_PORTS). Listen only.
tcpdump (BSD licence, run as a stock external program, nothing bundled) is started with an argv list, never
a shell, and never with -w: nothing is saved here, the panel shows headers-derived counts only.

Ours over Spectral's:
- an authorisation gate: capture runs only when the subnet is one the interface is actually on AND is
  private (RFC 1918, link-local, ULA) or explicitly listed as authorised by the operator; the BPF filter
  is pinned to that subnet so traffic outside it is never even read;
- parsing is pure (parse_line) and the counters (Traffic) are a plain object, so they can be fed from our
  own capture pipeline as well as tcpdump text, and are tested without a capture;
- bounded memory (talker and conversation tables are capped), and the packet rate is a real rolling window.
"""
import collections
import ipaddress
import json
import re
import subprocess
import threading
import time

BANNER = "Your own network only. Listening on a network you are not authorised to monitor is interception."

APP_PORTS = {53: "DNS", 5353: "mDNS", 5355: "LLMNR", 67: "DHCP", 68: "DHCP", 1900: "SSDP", 123: "NTP",
             443: "HTTPS", 80: "HTTP", 22: "SSH", 445: "SMB", 137: "NetBIOS", 138: "NetBIOS", 139: "NetBIOS",
             3389: "RDP", 8443: "HTTPS", 8080: "HTTP", 1883: "MQTT", 8883: "MQTT", 5060: "SIP", 161: "SNMP",
             3478: "STUN", 853: "DNS over TLS", 25: "SMTP", 587: "SMTP", 993: "IMAP", 7000: "AirPlay",
             8009: "Cast", 554: "RTSP", 51820: "WireGuard", 500: "IPsec", 4500: "IPsec", 5683: "CoAP",
             631: "IPP", 9100: "Printer", 548: "AFP", 2049: "NFS", 3074: "Xbox Live"}

RE4 = re.compile(r"^\S+ IP (\d+\.\d+\.\d+\.\d+)(?:\.(\d+))? > (\d+\.\d+\.\d+\.\d+)(?:\.(\d+))?: (.*)$")
RE6 = re.compile(r"^\S+ IP6 ([0-9a-fA-F:]+?)(?:\.(\d+))? > ([0-9a-fA-F:]+?)(?:\.(\d+))?: (.*)$")
RELEN = re.compile(r"(?:length |tcp |UDP, length )(\d+)")
RETIME = re.compile(r"^\d\d:\d\d:\d\d\.\d+ ")
MAX_TABLE = 4096
RECENT = 60


class Refused(Exception):
    """A capture this module will not start, with the reason."""


# ------------------------------------------------------------------------------------------ the gate
def iface_networks(iface, run=subprocess.run):
    """The subnets `iface` is on, from `ip -j addr show dev IFACE`."""
    try:
        p = run(["ip", "-j", "addr", "show", "dev", iface], capture_output=True, text=True, timeout=5)
        data = json.loads(p.stdout or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    out = []
    for link in data:
        for a in link.get("addr_info") or []:
            try:
                out.append(ipaddress.ip_interface("%s/%s" % (a["local"], a["prefixlen"])).network)
            except (KeyError, ValueError):
                continue
    return out


def authorise(iface, subnet, authorised=(), run=subprocess.run):
    """The ip_network to capture on, or raise Refused. `authorised` is the operator's own list of
    non-private subnets they may monitor (for example a client network under a signed scope)."""
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", str(iface or "")):
        raise Refused("not an interface name")
    try:
        net = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        raise Refused("not a subnet: %r" % (subnet,))
    if net.prefixlen < (16 if net.version == 4 else 48):
        raise Refused("subnet too wide; give the network you are on")
    allowed = [ipaddress.ip_network(a, strict=False) for a in authorised]
    if not (net.is_private or any(net.subnet_of(a) for a in allowed if a.version == net.version)):
        raise Refused("%s is not a private network and is not on your authorised list" % net)
    on = iface_networks(iface, run)
    if not any(n.version == net.version and (net.subnet_of(n) or n.subnet_of(net)) for n in on):
        raise Refused("%s is not on %s" % (iface, net))
    return net


def tcpdump_argv(iface, net):
    """Listen only: no -w, no name lookups, line-buffered, quiet, pinned to the authorised subnet."""
    return ["tcpdump", "-i", iface, "-n", "-l", "-q", "-p", "net", str(net)]


# ------------------------------------------------------------------------------------------ parsing
def app_of(sport, dport):
    for port in (dport, sport):
        if port and int(port) in APP_PORTS:
            return APP_PORTS[int(port)]
    return None


def parse_line(line):
    """One tcpdump -q line to {fam, src, dst, sport, dport, proto, app, size}, {'proto': 'ARP'} or None."""
    line = line.rstrip()
    m = RE4.match(line) or RE6.match(line)
    if not m:
        if " ARP" in line[:30]:
            return {"proto": "ARP", "size": 0}
        return None
    src, sp, dst, dp, rest = m.groups()
    fam = "IP6" if RE6.match(line) and not RE4.match(line) else "IP"
    ln = RELEN.search(rest)
    head = rest.split(",")[0].split()
    if rest.startswith("tcp"):
        p = "TCP"
    elif rest.startswith("UDP"):
        p = "UDP"
    elif rest.upper().startswith("ICMP"):
        p = "ICMP6" if rest.upper().startswith("ICMP6") else "ICMP"
    else:
        p = head[0].upper()[:10] if head else "IP"
    return {"fam": fam, "src": src, "dst": dst, "sport": sp, "dport": dp,
            "proto": ("IPv6 " + p) if fam == "IP6" and not p.startswith("ICMP6") else p,
            "app": app_of(sp, dp), "size": int(ln.group(1)) if ln else 0}


class Traffic:
    """The counters behind the panel. Feed it lines (feed) or parsed packets (add)."""

    def __init__(self, net=None, clock=time.monotonic):
        self.net, self.clock = net, clock
        self.lock = threading.Lock()
        self.packets = self.bytes = 0
        self.proto, self.apps = collections.Counter(), collections.Counter()
        self.talk, self.talk_bytes = collections.Counter(), collections.Counter()
        self.convs = collections.Counter()
        self.recent = collections.deque(maxlen=RECENT)
        self.rate = collections.deque(maxlen=20)

    def _trim(self, c):
        if len(c) > MAX_TABLE:
            for k, _ in c.most_common()[MAX_TABLE // 2:]:
                del c[k]

    def add(self, pkt, text=None):
        with self.lock:
            self.packets += 1
            if pkt is None:
                self.proto["other"] += 1
            else:
                size = pkt.get("size") or 0
                self.bytes += size
                self.proto[pkt["proto"]] += 1
                if pkt.get("app"):
                    self.apps[pkt["app"]] += 1
                if pkt.get("src"):
                    for a in (pkt["src"], pkt["dst"]):
                        self.talk[a] += 1
                        self.talk_bytes[a] += size
                    self.convs[tuple(sorted((pkt["src"], pkt["dst"])))] += 1
                    if len(self.talk) > MAX_TABLE or len(self.convs) > MAX_TABLE:
                        self._trim(self.talk)
                        for k in list(self.talk_bytes):
                            if k not in self.talk:
                                del self.talk_bytes[k]
                        self._trim(self.convs)
            if text is not None:
                self.recent.append(text[16:120] if RETIME.match(text) else text[:104])
            now = self.clock()
            if not self.rate or now - self.rate[-1][0] >= 0.5:
                self.rate.append((now, self.packets))

    def feed(self, line):
        self.add(parse_line(line), line.rstrip())

    def local(self, addr):
        try:
            return self.net is not None and ipaddress.ip_address(addr) in self.net
        except ValueError:
            return False

    def state(self):
        with self.lock:
            pps = 0.0
            if len(self.rate) > 1:
                (t0, n0), (t1, n1) = self.rate[0], self.rate[-1]
                pps = round((n1 - n0) / max(0.5, t1 - t0), 1)
            return {"net": str(self.net) if self.net else "", "banner": BANNER,
                    "packets": self.packets, "bytes": self.bytes, "pps": pps,
                    "proto": self.proto.most_common(8), "apps": self.apps.most_common(8),
                    "talkers": [[a, n, self.talk_bytes[a], self.local(a)] for a, n in self.talk.most_common(10)],
                    "convs": [[a, b, n] for (a, b), n in self.convs.most_common(8)],
                    "recent": list(self.recent)[::-1]}


def summary(state):
    """A few short lines for a panel from Traffic.state(): totals, protocols, apps and the top talkers."""
    st = state or {}
    lines = ["%d packets, %d bytes, %s a second on %s" % (st.get("packets", 0), st.get("bytes", 0),
                                                         st.get("pps", 0.0), st.get("net") or "no subnet")]
    if st.get("proto"):
        lines.append("Protocols: " + ", ".join("%s %d" % (k, n) for k, n in st["proto"]))
    if st.get("apps"):
        lines.append("Apps: " + ", ".join("%s %d" % (k, n) for k, n in st["apps"]))
    if st.get("talkers"):
        lines.append("Top talkers: " + ", ".join("%s%s %d" % (a, "" if local else " (outside)", n)
                                                 for a, n, _b, local in st["talkers"][:5]))
    return lines


# ------------------------------------------------------------------------------------------ the capture
class Capture:
    """tcpdump on an authorised subnet, read on a thread into a Traffic. stop() ends it."""

    def __init__(self, iface, subnet, authorised=(), popen=subprocess.Popen, run=subprocess.run):
        self.net = authorise(iface, subnet, authorised, run)
        self.iface, self.popen = iface, popen
        self.traffic = Traffic(self.net)
        self.proc, self.thread = None, None

    def start(self):
        if self.running():
            return self        # already capturing; a second start would orphan the first tcpdump
        self.proc = self.popen(tcpdump_argv(self.iface, self.net), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
                               start_new_session=True)
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        return self

    def _read(self):
        for line in self.proc.stdout:
            self.traffic.feed(line)

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        if self.running():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)   # confirm tcpdump is reaped, not left a zombie
                except subprocess.TimeoutExpired:
                    pass
        if self.thread is not None:
            self.thread.join(timeout=2)
