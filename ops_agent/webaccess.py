"""
Phone web access: a small HTTPS status page and JSON API so a phone can see the kit's status
(battery, power rails, GPS fix, recent decoder events). Off by default.

The security layer is Stephen Paul's from Spectral's digi-phone-web, kept as he built it:
  * an access window: nothing is served unless the window is open, and it closes by itself;
  * chosen adapters only: Ethernet and the Bluetooth phone link by default, Wi-Fi only when chosen,
    never loopback, monitor, bridge or virtual interfaces; it follows address changes;
  * a 6-digit pairing code shown on the kit's own screen for 2 minutes (5 tries a code, a 15 minute
    lockout after 3 used-up codes); the pass is an HttpOnly SameSite=Strict cookie and only its
    SHA-256 is stored;
  * a kit password as a PBKDF2 hash (0600), compared in constant time, 5 tries then 15 minutes locked;
  * its own certificate authority whose key is destroyed once it has signed the leaf (820 days for iOS),
    with a /cert install-help page;
  * a Host header check against the address being served.
Added here: a CSRF check (every POST must carry a matching Origin, or Sec-Fetch-Site same-origin), a
per-IP rate limit on every request and a stricter one on /pair/start. Only private IPv4 addresses are served.
The app can separately allow five display preferences, and separately again the GPS, SDR and USB rails, for one
window. LoRa is left out because switching it on starts Meshtastic, which transmits. The headless service has
neither callback and stays read only.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.

Everything above WebAccess is pure or file based and is tested without a network. WebAccess runs the
servers in threads; the app gives it a snapshot() callable returning the status dict.
"""
import collections
import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time

from .gps import GPSD_HOST, GPSD_PORT, fix_is_valid
from .persistence import atomic_write_bytes, atomic_write_text
from .preferences import PREFERENCES_DIR

STATE_DIR = os.path.join(PREFERENCES_DIR, "webaccess")
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ops_gui", "web")
PORT = 8443
COOKIE = "opa"
CODE_SECS, CODE_TRIES = 120, 5
LOCK_CODES, LOCK_SECS = 3, 900
PBKDF2_ITERS = 240000
LOGIN_TRIES, LOGIN_LOCK = 5, 900
MIN_PASS = 8
LEAF_DAYS = 820                      # Apple accepts a server certificate for at most 825 days
CA_DAYS = 3650
NO_NAME = "ops-kit.invalid"          # the one website name the installed authority may vouch for: none that exists
MAX_SAN = 8
DEFAULT_WINDOW_S = 30 * 60
MAX_WINDOW_S = 12 * 3600
RATE_PER_MIN = 120                   # requests a minute from one address
PAIR_START_PER_MIN = 4               # "show a code" taps a minute from one address
MAX_EVENTS = 50
RAILS_PER_MIN = 12                   # rail requests a minute from one address

WIRED = re.compile(r"^(eth|en)[0-9a-z]*$")
WIFI = re.compile(r"^wl[0-9a-z]*$")
SKIP_IFC = re.compile(r"^(lo|docker|veth|br-|virbr|tap|tun|nm-|p2p-|ww|ppp)|mon$")   # ww and ppp are mobile data
PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
SERVICES = ("gpsd", "meshtasticd", "readsb", "rnsd")


def boot_clock():
    """Seconds since boot, counting sleep. Setting the time from GPS or the network must not stretch a window."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


TAILSCALE = ipaddress.ip_network("100.64.0.0/10")           # carriers use this range too, so only on Tailscale's own link


def private_addr(addr, ifc=""):
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.version == 4 and (any(ip in net for net in PRIVATE_NETS)
                                or ifc.startswith("tailscale") and ip in TAILSCALE)


def _same(given, wanted):
    return bool(given and wanted) and hmac.compare_digest(str(given).encode(), str(wanted).encode())

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/pair": ("pair.html", "text/html; charset=utf-8"),
    "/login": ("login.html", "text/html; charset=utf-8"),
    "/cert": ("cert.html", "text/html; charset=utf-8"),
    "/off": ("off.html", "text/html; charset=utf-8"),
    "/phone.css": ("phone.css", "text/css; charset=utf-8"),
    "/phone.js": ("phone.js", "text/javascript; charset=utf-8"),
    "/pair.js": ("pair.js", "text/javascript; charset=utf-8"),
    "/login.js": ("login.js", "text/javascript; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
}
PUBLIC = {"/pair", "/pair.js", "/cert", "/off", "/phone.css", "/icon.svg", "/manifest.webmanifest", "/cert.pem"}


def log(msg):
    print("%s webaccess: %s" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), msg), file=sys.stderr, flush=True)


def _write_private(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# ------------------------------------------------------------------ passes (only their SHA-256 is kept)
class Passes:
    def __init__(self, state_dir=STATE_DIR):
        self.path = os.path.join(state_dir, "tokens.json")
        self.lock = threading.Lock()

    @staticmethod
    def token_hash(cookie_header):
        m = re.search(r"(?:^|;\s*)%s=([A-Za-z0-9_-]{20,80})" % COOKIE, cookie_header or "")
        return hashlib.sha256(m.group(1).encode()).hexdigest() if m else None

    def new(self, kind):
        tok = secrets.token_urlsafe(32)
        with self.lock:
            d = _read_json(self.path)
            d[hashlib.sha256(tok.encode()).hexdigest()] = {"t": int(time.time()), "kind": kind}
            _write_private(self.path, d)
        return tok

    def paired(self, cookie_header):
        h = self.token_hash(cookie_header)
        with self.lock:
            return bool(h) and h in _read_json(self.path)

    def full(self, cookie_header):
        return self.full_hash(self.token_hash(cookie_header))

    def full_hash(self, h):
        """Recheck a queued change without handing a browser cookie to the UI."""
        with self.lock:
            rec = _read_json(self.path).get(h) if h else None
        return isinstance(rec, dict) and bool(rec.get("full"))

    def mark_full(self, cookie_header):
        h = self.token_hash(cookie_header)
        with self.lock:
            d = _read_json(self.path)
            if not h or not isinstance(d.get(h), dict):
                return False
            d[h]["full"] = int(time.time())
            _write_private(self.path, d)
        return True

    def count(self):
        with self.lock:
            return len(_read_json(self.path))

    def forget_all(self):
        with self.lock:
            _write_private(self.path, {})


# ------------------------------------------------------------------ the kit password (a PBKDF2 hash)
class AdminPassword:
    def __init__(self, state_dir=STATE_DIR):
        self.path = os.path.join(state_dir, "adminpass.json")
        self.lock = threading.Lock()

    def is_set(self):
        d = _read_json(self.path)
        return bool(d.get("salt") and d.get("hash"))

    def set(self, pw):
        if len(pw or "") < MIN_PASS:
            raise ValueError("use at least %d characters" % MIN_PASS)
        salt = secrets.token_bytes(16)
        h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, PBKDF2_ITERS)
        _write_private(self.path, {"salt": salt.hex(), "hash": h.hex(), "iters": PBKDF2_ITERS})

    def set_initial(self, pw):
        """Set the first password under a lock so two clients cannot each create a different one and both
        be let in. Returns True when this call set it, False when a password already existed."""
        with self.lock:
            if self.is_set():
                return False
            self.set(pw)
            return True

    def check(self, pw):
        d = _read_json(self.path)
        try:
            salt, want, iters = bytes.fromhex(d["salt"]), bytes.fromhex(d["hash"]), int(d.get("iters", PBKDF2_ITERS))
        except (KeyError, ValueError, TypeError):
            return False
        return hmac.compare_digest(hashlib.pbkdf2_hmac("sha256", (pw or "").encode(), salt, iters), want)


class Login:
    """LOGIN_TRIES wrong in a row closes login for LOGIN_LOCK seconds."""
    def __init__(self, clock=boot_clock):
        self.clock, self.fails, self.locked_until = clock, 0, 0.0
        self.lock = threading.Lock()

    def locked(self):
        return max(0, int(self.locked_until - self.clock()))

    def wrong(self):
        with self.lock:
            self.fails += 1
            if self.fails >= LOGIN_TRIES:
                self.locked_until, self.fails = self.clock() + LOGIN_LOCK, 0

    def ok(self):
        with self.lock:
            self.fails = 0


# ------------------------------------------------------------------ the pairing code (shown on the kit's screen)
class Pairing:
    def __init__(self, clock=boot_clock):
        self.clock = clock
        self.code, self.until, self.tries, self.last = None, 0.0, 0, -1e9
        self.burnt, self.locked_until = [], 0.0
        self.lock = threading.Lock()

    def showing(self):
        """(code, seconds left) for the kit's screen, or (None, 0)."""
        with self.lock:
            left = int(self.until - self.clock())
            return (self.code, left) if self.code and left > 0 else (None, 0)

    def start(self):
        with self.lock:
            now = self.clock()
            if now < self.locked_until:
                return False, -int(self.locked_until - now)
            if self.code and now < self.until:
                return True, int(self.until - now)
            if now - self.last < 5:
                return False, 0
            self.code, self.until, self.tries, self.last = "%06d" % secrets.randbelow(10 ** 6), now + CODE_SECS, 0, now
            return True, CODE_SECS

    def finish(self, code):
        with self.lock:
            now = self.clock()
            if not self.code or now > self.until:
                self.code = None
                return False, 'no code is showing: tap "Show a code" again'
            self.tries += 1
            candidate = str(code)
            if not re.fullmatch(r"[0-9]{6}", candidate):
                # Only six ASCII digits can match: reject anything else (e.g. full-width Unicode digits)
                # before compare_digest, which raises on non-ASCII strings.
                if self.tries >= CODE_TRIES:
                    self.code = None
                    self.burnt = [t for t in self.burnt if now - t < LOCK_SECS] + [now]
                    if len(self.burnt) >= LOCK_CODES:
                        self.locked_until, self.burnt = now + LOCK_SECS, []
                        return False, "too many wrong codes: pairing is closed for %d minutes" % (LOCK_SECS // 60)
                    return False, 'wrong %d times: that code is gone; tap "Show a code" again' % CODE_TRIES
                return False, "not that code: %d tries left" % (CODE_TRIES - self.tries)
            if secrets.compare_digest(candidate, self.code):
                self.code = None
                return True, ""
            if self.tries >= CODE_TRIES:
                self.code = None
                self.burnt = [t for t in self.burnt if now - t < LOCK_SECS] + [now]
                if len(self.burnt) >= LOCK_CODES:
                    self.locked_until, self.burnt = now + LOCK_SECS, []
                    return False, "too many wrong codes: pairing is closed for %d minutes" % (LOCK_SECS // 60)
                return False, 'wrong %d times: that code is gone; tap "Show a code" again' % CODE_TRIES
            return False, "not that code: %d tries left" % (CODE_TRIES - self.tries)


# ------------------------------------------------------------------ the access window, rate limit, CSRF
class AccessWindow:
    """Closed by default. open_for() opens it; it closes by itself when the time is up."""
    def __init__(self, clock=boot_clock):
        self.clock, self.until = clock, 0.0
        self.generation = 0
        self.display_grant = self.rail_grant = None  # only the local panel can grant permission

    def open_for(self, secs=DEFAULT_WINDOW_S):
        self.generation += 1
        self.display_grant = self.rail_grant = None
        self.until = self.clock() + max(0, min(int(secs), MAX_WINDOW_S))

    def close(self):
        self.until = 0.0
        self.display_grant = self.rail_grant = None

    def is_open(self):
        return self.clock() < self.until

    def left(self):
        return max(0, int(self.until - self.clock()))


class RateLimit:
    """A sliding one minute window per source address."""
    def __init__(self, per_min, clock=time.monotonic):
        self.per_min, self.clock = per_min, clock
        self.hits = collections.defaultdict(collections.deque)
        self.lock = threading.Lock()

    def allow(self, ip):
        now = self.clock()
        with self.lock:
            q = self.hits[ip]
            while q and now - q[0] >= 60:
                q.popleft()
            if len(q) >= self.per_min:
                return False
            q.append(now)
            if len(self.hits) > 1024:
                # Expire stale timestamps across every entry first, so inactive addresses whose deques
                # were never revisited drop out instead of lingering for ever.
                for k in list(self.hits):
                    dq = self.hits[k]
                    while dq and now - dq[0] >= 60:
                        dq.popleft()
                    if not dq:
                        del self.hits[k]
            return True


def host_ok(host_header, addr, port):
    return (host_header or "") in (addr, "%s:%d" % (addr, port))


def csrf_ok(method, headers, scheme, host_header):
    """True unless a state-changing request comes from another site. GET and HEAD are read only."""
    if method in ("GET", "HEAD"):
        return True
    origin = headers.get("Origin")
    if origin:
        return origin == "%s://%s" % (scheme, host_header or "")
    return headers.get("Sec-Fetch-Site") == "same-origin"


# ------------------------------------------------------------------ adapters
def menu_label(ifc):
    if ifc.startswith("bnep"):
        base = "Phone link"
    elif WIFI.match(ifc):
        base = "Wi-Fi"
    elif WIRED.match(ifc):
        base = "Ethernet"
    elif ifc.startswith("usb"):
        base = "USB"
    else:
        base = "Adapter"
    return "%s (%s)" % (base, ifc)


def iface_rank(ifc):
    return 0 if WIRED.match(ifc) else 1 if ifc.startswith("bnep") else 2 if WIFI.match(ifc) else 3


def all_ifaces(out=None):
    """Every adapter that could carry web access now: [{'ifc','addr','label'}], Ethernet first."""
    if out is None:
        try:
            out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return []
    found = []
    for m in re.finditer(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)/", out, re.M):
        ifc, addr = m.group(1).split("@")[0], m.group(2)
        if SKIP_IFC.search(ifc) or "." in ifc or not private_addr(addr, ifc):
            continue
        found.append({"ifc": ifc, "addr": addr, "label": menu_label(ifc)})
    found.sort(key=lambda a: (iface_rank(a["ifc"]), a["ifc"]))
    return found


def default_adapters(cands):
    """The wired Ethernet then the phone link; never Wi-Fi unless chosen."""
    eth = next((c["ifc"] for c in cands if iface_rank(c["ifc"]) == 0), "")
    bnep = next((c["ifc"] for c in cands if iface_rank(c["ifc"]) == 1), "")
    return [x for x in (eth, bnep) if x]


def link_addrs(chosen, out=None):
    """{IPv4: interface} for the chosen adapters (None means the default pick) that have an address now."""
    cands = all_ifaces(out)
    by = {c["ifc"]: c["addr"] for c in cands}
    pick = default_adapters(cands) if chosen is None else list(chosen)
    return {by[i]: i for i in pick if i in by}


# ------------------------------------------------------------------ certificates
def _destroy(path):
    """Overwrite a key file and remove it. On flash this is not a forensic wipe; it is the most a program can do."""
    try:
        n = os.path.getsize(path)
        with open(path, "r+b") as f:
            f.write(os.urandom(n))
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    try:
        os.unlink(path)
    except OSError:
        pass


def fingerprint(path):
    try:
        with open(path) as f:
            der = ssl.PEM_cert_to_DER_cert(f.read())
    except (OSError, ValueError):
        return None
    return ":".join("%02X" % b for b in hashlib.sha256(der).digest())


class Certs:
    def __init__(self, state_dir=STATE_DIR, run=subprocess.run):
        self.dir, self.run = state_dir, run
        self.cert = os.path.join(state_dir, "tls-cert.pem")
        self.key = os.path.join(state_dir, "tls-key.pem")
        self.ca = os.path.join(state_dir, "tls-ca.pem")

    def _openssl(self, *args):
        return self.run(["openssl"] + list(args), check=True, capture_output=True, text=True, timeout=60,
                        env=dict(os.environ, HOME=self.dir))

    def san_ips(self):
        try:
            out = self._openssl("x509", "-in", self.cert, "-noout", "-ext", "subjectAltName").stdout
        except (OSError, subprocess.SubprocessError):
            return []
        return re.findall(r"IP Address:([0-9.]+)", out or "")

    def days_left(self):
        try:
            out = self._openssl("x509", "-in", self.cert, "-noout", "-enddate").stdout
            return int((ssl.cert_time_to_seconds(out.strip().split("=", 1)[1]) - time.time()) // 86400)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return -1

    def make(self, ips):
        """A signing authority limited to these addresses, one leaf it signs, then its key destroyed."""
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        ips = sorted(set(ips)) or ["127.0.0.1"]
        san = ",".join("IP:%s" % ip for ip in ips)
        constr = ",".join(["permitted;IP:%s/255.255.255.255" % ip for ip in ips] + ["permitted;DNS:" + NO_NAME])
        work = tempfile.mkdtemp(prefix="cert-", dir=self.dir)
        p = lambda name: os.path.join(work, name)
        try:
            self._openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                          "-keyout", p("ca.key"), "-out", p("ca.pem"), "-days", str(CA_DAYS),
                          "-subj", "/O=Ops Agent/CN=Ops kit",
                          "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                          "-addext", "keyUsage=critical,keyCertSign",
                          "-addext", "extendedKeyUsage=serverAuth",
                          "-addext", "nameConstraints=critical," + constr)
            self._openssl("req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                          "-keyout", p("leaf.key"), "-out", p("leaf.csr"), "-subj", "/O=Ops Agent/CN=Ops kit web access")
            with open(p("leaf.ext"), "w") as f:
                f.write("subjectAltName=%s\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                        "extendedKeyUsage=serverAuth\n" % san)
            self._openssl("x509", "-req", "-in", p("leaf.csr"), "-CA", p("ca.pem"), "-CAkey", p("ca.key"),
                          "-CAcreateserial", "-days", str(LEAF_DAYS), "-extfile", p("leaf.ext"), "-out", p("leaf.pem"))
            _destroy(p("ca.key"))
            os.chmod(p("leaf.key"), 0o600)
            os.replace(p("leaf.key"), self.key)
            os.replace(p("leaf.pem"), self.cert)
            os.replace(p("ca.pem"), self.ca)
        finally:
            if os.path.exists(p("ca.key")):
                _destroy(p("ca.key"))
            shutil.rmtree(work, ignore_errors=True)

    def ensure(self, addrs):
        """Reuse the certificate (so installed devices keep trusting it); remake it only when missing, near expiry
        or not covering an address to serve on. Old addresses are kept up to MAX_SAN."""
        have = os.path.exists(self.cert) and os.path.exists(self.key) and os.path.exists(self.ca)
        covered = self.san_ips() if have else []
        if have and self.days_left() >= 30 and all(a in covered for a in addrs):
            return False
        now = list(dict.fromkeys(addrs))
        self.make((now + [a for a in covered if a not in now])[:MAX_SAN])
        return True

    def context(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.cert, self.key)
        return ctx


# ------------------------------------------------------------------ the read-only status shape
def make_snapshot(battery=None, rails=None, gps=None, events=None, now=None):
    """Only plain, known fields go to the phone: battery {percent, volts, charging}, rails {name: bool},
    gps {fix, lat, lon, alt, sats, speed}, events [{t, kind, text}] newest first."""
    def num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    b = battery or {}
    g = gps or {}
    out = {
        "t": int(now if now is not None else time.time()),
        "battery": {"percent": num(b.get("percent")), "volts": num(b.get("volts")),
                    "charging": bool(b["charging"]) if b.get("charging") is not None else None},
        "rails": {str(k): bool(v) for k, v in (rails or {}).items()},
        "gps": {"fix": bool(g.get("fix")), "lat": num(g.get("lat")), "lon": num(g.get("lon")),
                "alt": num(g.get("alt")), "sats": num(g.get("sats")), "speed": num(g.get("speed"))},
        "events": [],
    }
    for e in list(events or [])[:MAX_EVENTS]:
        if isinstance(e, dict):
            out["events"].append({"t": num(e.get("t")), "kind": str(e.get("kind", ""))[:40],
                                  "text": str(e.get("text", ""))[:200]})
    return out


def _system_health(status):
    """Allow only measured counts and named guard fields from this status sample."""
    health = {}
    gauge = status.get("gauge_ignored")
    if isinstance(gauge, dict):
        ignored, taken = gauge.get("ignored"), gauge.get("taken")
        # The controller takes a burst of eight samples. Zero taken means no data.
        if type(ignored) is int and type(taken) is int and 0 <= ignored <= taken <= 8 and taken:
            health.update(gauge_ignored=ignored, gauge_taken=taken)
    guard = status.get("battery_guard")
    if isinstance(guard, dict) and guard.get("reading") is True:
        uptime = guard.get("uptime")
        if type(uptime) in (int, float) and 0 <= uptime <= 2**32 - 1:
            health["uptime_seconds"] = int(uptime)
        for key in ("volts_min", "predicted_min_volts", "cutout_floor"):
            value = guard.get(key)
            if type(value) in (int, float) and 0 < value <= 5:
                health[key] = value
        # This is the controller's cut-out decision, including predicted sag.
        if type(guard.get("under_floor")) is bool:
            health["under_floor"] = guard["under_floor"]
    return health


def _services(root="/proc"):
    """{name: running} for the radio services, from /proc, or {} when it cannot be read."""
    try:
        pids = [p for p in os.listdir(root) if p.isdigit()]
    except OSError:
        return {}
    running = set()
    for pid in pids:
        try:
            with open(os.path.join(root, pid, "comm"), encoding="utf-8", errors="replace") as f:
                running.add(f.read(64).strip())
        except OSError:
            continue
    return {name: name in running for name in SERVICES} if running else {}


def _cpu_temperature(path="/sys/class/thermal/thermal_zone0/temp"):
    try:
        with open(path) as f:
            value = int(f.read(16)) / 1000
    except (OSError, ValueError):
        return None
    return round(value, 1) if 0 < value < 150 else None


def _gps_fix(wait):
    """True or False from gpsd's latest report, None when it says nothing in time. Never returns a position."""
    end, data = time.monotonic() + wait, b""
    try:
        with socket.create_connection((GPSD_HOST, GPSD_PORT), timeout=min(wait, 0.5)) as s:
            s.sendall(b'?WATCH={"enable":true,"json":true}\n')
            while (left := end - time.monotonic()) > 0 and len(data) < 65536:
                s.settimeout(left)
                chunk = s.recv(4096)
                if not chunk:
                    break
                *lines, data = (data + chunk).split(b"\n")
                for line in lines:
                    try:
                        report = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if isinstance(report, dict) and report.get("class") == "TPV":
                        return fix_is_valid(report)
    except OSError:
        pass
    return None


def default_snapshot():
    """The controller's status with the kit's temperature and services, and whether GPS has a fix."""
    began = time.monotonic()
    snap = _controller_snapshot()
    snap["services"] = _services()
    temperature = _cpu_temperature()
    if temperature is not None:
        snap["temperature_c"] = temperature
    wait = min(1.5, 4.4 - (time.monotonic() - began))      # the page gives up after five seconds
    if snap["rails"].get("GPS") and wait > 0.2:
        fix = _gps_fix(wait)
        if fix is not None:
            snap["gps_fix"] = fix
    return snap


def _controller_snapshot():
    """Read battery and rails together. Never forward the full controller response."""
    try:
        result = subprocess.run(["aiov2_ctl", "--status", "--json"], check=True, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4)
        status = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError):
        return make_snapshot()
    if not isinstance(status, dict):
        return make_snapshot()
    rails = status.get("rails")
    states = {}
    if isinstance(rails, dict):
        states = {key: value == "on" for key, value in rails.items()
                  if key in ("GPS", "LORA", "SDR", "USB") and value in ("on", "off")}
    power = status.get("power")
    battery = {}
    if isinstance(power, dict):
        for field, key, limit in (("percent", "capacity", 100), ("volts", "voltage", 20)):
            value = power.get(key)
            if type(value) in (int, float) and 0 <= value <= limit:
                battery[field] = value
        if power.get("direction") in ("charging", "discharging", "idle"):
            battery["charging"] = power["direction"] == "charging"
    snap = make_snapshot(battery=battery, rails=states)
    guard = status.get("battery_guard")
    if isinstance(guard, dict):
        summary = {key: guard[key] for key in ("reading", "safe_shutdown", "load_shed")
                   if type(guard.get(key)) is bool}
        if summary.get("reading") and guard.get("warning") in ("ok", "low", "critical", "cutout"):
            summary["warning"] = guard["warning"]
        snap["guard"] = summary
    if isinstance(power, dict):
        battery = snap["battery"]
        for field, key, limit in (("watts", "power", 200), ("amps", "current", 20)):
            value = power.get(key)
            if type(value) in (int, float) and 0 <= value <= limit:
                battery[field] = value
        if type(status.get("gauge_warning")) is bool:
            battery["gauge_warning"] = status["gauge_warning"]
        percent = battery["percent"]
        if percent is not None:
            source = power.get("capacity_source")
            if source in ("voltage", "gauge"):
                battery["estimated"] = source == "voltage"
            elif (isinstance(guard, dict) and guard.get("reading") is True
                  and type(guard.get("estimated")) is bool and type(guard.get("percent")) in (int, float)
                  and guard.get("percent") == percent):
                battery["estimated"] = guard["estimated"]
        # Estimate at the present draw only, using the desktop's known pack-size range.
        wh, watts = power.get("energy_full_wh"), battery.get("watts", 0)
        if (power.get("direction") == "discharging" and percent is not None
                and status.get("gauge_warning", False) is False and type(wh) in (int, float)
                and 2 <= wh <= 200 and watts >= 0.01):
            minutes = round(60 * wh * percent / (100 * watts))
            if minutes <= 7 * 24 * 60:
                battery["runtime_minutes"] = minutes
    health = _system_health(status)
    if health:
        snap["health"] = health
    firmware = status.get("firmware_power")
    if isinstance(firmware, dict):
        snap["supply"] = {key: firmware[key] for key in ("undervoltage_now", "undervoltage_since_boot")
                          if type(firmware.get(key)) is bool}
    return snap


# ------------------------------------------------------------------ the HTTP layer
DISPLAY_PATHS = {"/api/display/reduce-motion": "reduce_motion", "/api/display/edge-glow": "edge_glow",
                 "/api/display/high-contrast": "high_contrast",
                 "/api/display/depth-controls": "depth_controls",
                 "/api/display/glow-theme": "edge_glow_theme"}
# No LORA: its on path starts meshtasticd, which transmits.
RAIL_PATHS = {"/api/rail/gps": "GPS", "/api/rail/sdr": "SDR", "/api/rail/usb": "USB"}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "ops-web"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 60

    def setup(self):
        if isinstance(self.request, ssl.SSLSocket):
            self.request.settimeout(self.timeout)
            self.request.do_handshake()
        super().setup()

    def log_message(self, *a):
        pass

    @property
    def wa(self):
        return self.server.wa

    def send(self, code, body, ctype, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; frame-ancestors 'none'; "
                         "object-src 'none'; base-uri 'none'; form-action 'none'")
        if self.command not in ("GET", "HEAD"):
            self.send_header("Connection", "close")     # a refused body must not be read as the next request
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        """The library's own refusals (an unknown method, a bad request line), with the same headers."""
        self.close_connection = True
        if code == 501:
            return self.send(405, "method not allowed", "text/plain", {"Allow": "GET, HEAD, POST"})
        return self.send(code, "bad request", "text/plain")

    def json(self, code, obj, extra=None):
        return self.send(code, json.dumps(obj), "application/json", extra)

    def body(self, limit):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if not 0 <= n <= limit:
            return None
        return self.rfile.read(n)

    def gate(self):
        """Common checks; returns True when the request may go on (a reply has been sent otherwise)."""
        if not host_ok(self.headers.get("Host"), self.server.addr, self.server.server_address[1]):
            self.send(403, "forbidden", "text/plain")
            return False
        if not self.wa.rate.allow(self.client_address[0]):
            self.json(429, {"ok": False, "msg": "too many requests: wait a minute"}, {"Retry-After": "60"})
            return False
        if not csrf_ok(self.command, self.headers, self.server.scheme, self.headers.get("Host")):
            self.send(403, "forbidden", "text/plain")
            return False
        return True

    def static(self, path):
        name, ctype = STATIC[path]
        try:
            with open(os.path.join(self.wa.web_dir, name), "rb") as f:
                body = f.read()
        except OSError:
            return self.send(404, "not found", "text/plain")
        if name == "cert.html":
            body = body.replace(b"__FP__", (fingerprint(self.wa.certs.ca) or "unavailable").encode())
        return self.send(200, body, ctype)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.gate():
            return
        path = self.path.partition("?")[0]
        generation = self.wa.window.generation
        if not self.wa.window.is_open():
            if path in ("/phone.css", "/icon.svg"):
                return self.static(path)
            return self.static("/off") if not path.startswith("/api/") else self.json(503, {"ok": False, "off": True})
        cookie = self.headers.get("Cookie")
        if path == "/cert.pem":
            try:
                with open(self.wa.certs.ca, "rb") as f:
                    return self.send(200, f.read(), "application/x-x509-ca-cert",
                                     {"Content-Disposition": 'attachment; filename="ops-kit.crt"'})
            except OSError:
                return self.send(404, "not found", "text/plain")
        if path in PUBLIC and path in STATIC:
            return self.static(path)
        if not self.wa.passes.paired(cookie):
            if path.startswith("/api/"):
                return self.json(401, {"ok": False, "pair": True})
            return self.send(303, "", "text/plain", {"Location": "/pair"})
        if path == "/login/state":
            return self.json(200, {"full": self.wa.passes.full(cookie), "setup": not self.wa.admin.is_set(),
                                   "locked": self.wa.login.locked()})
        if path in ("/login", "/login.js"):
            return self.static(path)
        if not self.wa.passes.full(cookie):
            if path.startswith("/api/"):
                return self.json(401, {"ok": False, "login": True})
            return self.send(303, "", "text/plain", {"Location": "/login"})
        if path == "/api/status":
            try:
                snap = self.wa.snapshot()
            except Exception as e:
                log("snapshot failed: %s" % e.__class__.__name__)
                return self.json(500, {"ok": False, "msg": "status unavailable"})
            # The controller read can outlast either grant, even across a close and reopen.
            if not self.wa.window.is_open() or generation != self.wa.window.generation:
                return self.json(503, {"ok": False, "off": True})
            if not self.wa.passes.paired(cookie):
                return self.json(401, {"ok": False, "pair": True})
            if not self.wa.passes.full(cookie):
                return self.json(401, {"ok": False, "login": True})
            result = dict(snap, ok=True, window_left=self.wa.window.left())
            result.pop("display_grant", None)
            result.pop("display_state", None)
            result.pop("rail_grant", None)
            result.pop("rail_state", None)
            if self.server.scheme == "https" and self.wa.display_allowed():
                grant = self.wa.window.display_grant
                result["display_grant"] = grant
                token, when, flags = self.wa.display_snapshot
                if grant and token == grant and 0 <= self.wa.window.clock() - when < 4:
                    result["display_state"] = flags
            if self.server.scheme == "https" and self.wa.rails_allowed():
                result["rail_grant"] = self.wa.window.rail_grant
                result["rail_state"] = self.wa.rail_state()
            return self.json(200, result)
        if path in STATIC:
            return self.static(path)
        return self.send(404, "not found", "text/plain")

    def do_POST(self):
        if not self.gate():
            return
        path = self.path.partition("?")[0]
        if not self.wa.window.is_open():
            return self.json(503, {"ok": False, "off": True, "msg": "web access is off: open it on the kit"})
        if path == "/pair/start":
            if not self.wa.pair_rate.allow(self.client_address[0]):
                return self.json(429, {"ok": False, "msg": "one moment, then tap again"})
            ok, secs = self.wa.pairing.start()
            if ok:
                self.wa.notify_code()
            msg = "" if ok else ("too many wrong codes: pairing is closed for %d more minutes" % (-secs // 60 + 1)
                                 if secs < 0 else "one moment, then tap again")
            return self.json(200 if ok else 429, {"ok": ok, "secs": max(secs, 0), "msg": msg})
        if path == "/pair/finish":
            try:
                code = json.loads(self.body(200) or b"{}").get("code", "")
            except (ValueError, AttributeError):
                code = ""
            ok, why = self.wa.pairing.finish(re.sub(r"[^0-9]", "", str(code))[:6])
            self.wa.notify_code()
            if not ok:
                log("pairing: a wrong or late code")
                return self.json(200, {"ok": False, "msg": why})
            ua = self.headers.get("User-Agent") or ""
            kind = "iPhone" if "iPhone" in ua else "phone" if "Mobile" in ua else "computer"
            tok = self.wa.passes.new(kind)
            log("pairing: a %s paired" % kind)
            return self.json(200, {"ok": True}, {"Set-Cookie": "%s=%s; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict%s"
                                                 % (COOKIE, tok, "; Secure" if self.server.scheme == "https" else "")})
        cookie = self.headers.get("Cookie")
        if not self.wa.passes.paired(cookie):
            return self.json(401, {"ok": False, "pair": True})
        if path == "/login":
            return self.do_login(cookie)
        if self.path in DISPLAY_PATHS:
            return self.change_display(cookie, DISPLAY_PATHS[self.path])
        if self.path in RAIL_PATHS:
            return self.change_rail(cookie, RAIL_PATHS[self.path])
        return self.send(404, "not found", "text/plain")

    def granted(self, cookie, allowed, given, wanted):
        """The checks every change shares. Replies and returns False when one fails."""
        # A stricter origin check than pairing. A Fetch Metadata header alone is insufficient.
        h = self.headers
        if (self.server.scheme != "https" or h.get("Origin") != "https://" + h.get("Host", "")
                or not allowed or "Transfer-Encoding" in h):
            self.json(403, {"ok": False})
        elif not self.wa.passes.full(cookie):
            self.json(401, {"ok": False, "login": True})
        elif not _same(given, wanted):
            self.json(403, {"ok": False})
        else:
            return True
        return False

    def change_rail(self, cookie, rail):
        """Queue one rail for the app's own switch. The phone sends back the warning it showed, if there was one."""
        grant = self.headers.get("X-Ops-Rail")
        if not self.granted(cookie, self.wa.rails_allowed(), grant, self.wa.window.rail_grant):
            return None
        if not self.wa.rail_rate.allow(self.client_address[0]):
            return self.json(429, {"ok": False, "msg": "too many rail changes: wait a minute"}, {"Retry-After": "60"})
        try:
            asked = json.loads(self.body(4000) or b"") if self.headers.get("Content-Type") == "application/json" else None
        except (ValueError, RecursionError):
            asked = None
        if (not isinstance(asked, dict) or set(asked) != {"on", "warning"} or type(asked["on"]) is not bool
                or not isinstance(asked["warning"], str)):
            return self.json(400, {"ok": False})
        now = self.wa.rail_state().get(rail)
        if not now or now["on"] == asked["on"]:
            return self.json(409, {"ok": False, "msg": "The rail has changed or cannot be read. Check it and try again."})
        if now["warning"] != asked["warning"]:
            return self.json(409, {"ok": False, "msg": now["warning"] or "The warning has changed. Try again."})
        digest = self.wa.passes.token_hash(cookie)
        if not self.wa.can_apply_rail(grant, digest):
            return self.json(403, {"ok": False})
        self.wa.on_rail(grant, digest, rail, asked["on"], asked["warning"])
        return self.json(202, {"ok": True})

    def change_display(self, cookie, preference):
        h = self.headers
        grant = h.get("X-Ops-Display")
        if not self.granted(cookie, self.wa.display_allowed(), grant, self.wa.window.display_grant):
            return None
        if h.get("Content-Type") != "application/json" or h.get("Content-Length") not in ("4", "5"):
            return self.json(400, {"ok": False})
        body = self.body(5)
        if body not in (b"true", b"false") or len(body) != int(h["Content-Length"]):
            return self.json(400, {"ok": False})
        digest = self.wa.passes.token_hash(cookie)
        if not self.wa.can_apply_display(grant, digest):
            return self.json(403, {"ok": False})
        self.wa.on_display(grant, digest, preference, body == b"true")
        return self.json(202, {"ok": True})

    def do_login(self, cookie):
        try:
            j = json.loads(self.body(400) or b"{}")
            pw, create = str(j.get("pw", "")), bool(j.get("create"))
        except (ValueError, AttributeError):
            pw, create = "", False
        lk = self.wa.login.locked()
        if lk:
            return self.json(200, {"ok": False, "msg": "too many wrong tries: wait %d min" % (lk // 60 + 1)})
        if not self.wa.admin.is_set():
            if not create:
                return self.json(200, {"ok": False, "setup": True, "msg": "no password set yet"})
            try:
                created = self.wa.admin.set_initial(pw)
            except ValueError as e:
                return self.json(200, {"ok": False, "setup": True, "msg": str(e)})
            if created:
                self.wa.passes.mark_full(cookie)
                log("a kit password was set from a paired device")
                return self.json(200, {"ok": True})
            # Another client set the password first between our check and now: it must be entered, not reset.
        if self.wa.admin.check(pw):
            self.wa.login.ok()
            self.wa.passes.mark_full(cookie)
            log("a paired device logged in")
            return self.json(200, {"ok": True})
        self.wa.login.wrong()
        lk = self.wa.login.locked()
        return self.json(200, {"ok": False, "msg": "too many wrong tries: wait %d min" % (lk // 60 + 1) if lk else "wrong password"})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    addr, ifc, scheme, wa = "", "", "https", None

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if isinstance(e, (ssl.SSLError, ConnectionError, socket.timeout, TimeoutError)):
            return
        log("a request failed: %s" % e.__class__.__name__)


def _adapter_list(names):
    return (isinstance(names, list) and len(names) <= 4
            and all(isinstance(n, str) and n and n.isprintable() for n in names)
            and len(set(names)) == len(names))


def _adapter_choice(path):
    """Only a missing file means the user has not made a choice."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, None
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Invalid adapter settings file")
        raw = stream.read(16385)
        if len(raw) > 16384:
            raise OSError("Adapter settings file too large")
    try:
        data = json.loads(raw.decode("utf-8"))
        if isinstance(data, dict) and _adapter_list(data.get("adapters")):
            return data["adapters"], None
    except (RecursionError, ValueError):
        pass
    return [], raw


class WebAccess:
    """Owns the security state and one server per chosen adapter. Off until open_for() is called.

    snapshot: a callable returning make_snapshot(...); on_code(code, secs) is called when the pairing code
    changes so the app can show it on screen (code None means hide it)."""
    def __init__(self, snapshot=default_snapshot, state_dir=STATE_DIR, web_dir=WEB_DIR, port=PORT,
                 adapters=None, on_code=None, tls=True, clock=boot_clock):
        self.snapshot, self.web_dir, self.port, self.on_code, self.tls = snapshot, web_dir, port, on_code, tls
        self.state_dir = state_dir
        self.settings_path = os.path.join(state_dir, "adapters.json")
        try:
            saved, damaged = _adapter_choice(self.settings_path)
            self.adapter_error = adapters is None and damaged is not None
        except OSError:
            saved = []
            self.adapter_error = adapters is None
        self.adapters = adapters if adapters is not None else saved
        self.passes, self.admin = Passes(state_dir), AdminPassword(state_dir)
        self.login, self.pairing, self.window = Login(clock), Pairing(clock), AccessWindow(clock)
        self.certs = Certs(state_dir)
        self.rate, self.pair_rate = RateLimit(RATE_PER_MIN), RateLimit(PAIR_START_PER_MIN)
        self.rail_rate = RateLimit(RAILS_PER_MIN)
        self.servers = {}
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self._watch = self._job = None
        self.on_display = None
        self.display_snapshot = (None, 0, {})
        self.on_rail = None
        self.rail_snapshot = (None, 0, {})

    def allow_rails(self, enabled):
        """Called on the GUI thread by the tick on the kit. Never by a request."""
        self.rail_snapshot = (None, 0, {})
        self.window.rail_grant = (secrets.token_urlsafe(24) if enabled and self.tls
                                  and self.window.is_open() and callable(self.on_rail) else None)

    def rails_allowed(self):
        return bool(self.tls and self.window.is_open() and self.window.rail_grant and callable(self.on_rail))

    def sample_rails(self, states):
        """Called on the GUI thread with {rail: {"on": bool, "warning": what switching it over would do}}."""
        grant = self.window.rail_grant
        if grant and self.rails_allowed():
            self.rail_snapshot = (grant, self.window.clock(), {k: v for k, v in states.items() if k in RAIL_PATHS.values()})

    def rail_state(self):
        """The last sample while it is fresh and belongs to this permission, else {}."""
        grant, when, states = self.rail_snapshot
        return states if grant and grant == self.window.rail_grant and 0 <= self.window.clock() - when < 4 else {}

    def can_apply_rail(self, grant, digest):
        return self.passes.full_hash(digest) and self.rails_allowed() and _same(grant, self.window.rail_grant)

    def sample_display(self, read_flag):
        """Called on the GUI thread. Only publish complete snapshots for this grant."""
        grant = self.window.display_grant
        if grant and self.display_allowed():
            values = {key: read_flag(key) for key in DISPLAY_PATHS.values()}
            flags = {key: value for key, value in values.items() if type(value) is bool}
            self.display_snapshot = (grant, self.window.clock(), flags)

    def allow_display(self, enabled):
        self.display_snapshot = (None, 0, {})
        self.window.display_grant = (secrets.token_urlsafe(24) if enabled and self.tls
                                     and self.window.is_open() and callable(self.on_display) else None)

    def display_allowed(self):
        return bool(self.tls and self.window.is_open() and self.window.display_grant and callable(self.on_display))

    def can_apply_display(self, grant, digest):
        # Check the deadline after reading the saved pass in case storage was slow.
        return (self.passes.full_hash(digest) and self.display_allowed()
                and _same(grant, self.window.display_grant))

    def notify_code(self):
        if self.on_code:
            try:
                self.on_code(*self.pairing.showing())
            except Exception:
                pass

    def _later(self):
        """reconcile() on a thread of its own: it runs ip and openssl, which a window must not wait for."""
        self._job = threading.Thread(target=self.reconcile, name="webaccess-start", daemon=True)
        self._job.start()

    def working(self):
        """Whether a start or change asked for with wait=False is still going."""
        return self._job is not None and self._job.is_alive()

    def set_adapters(self, names, wait=True):
        chosen = [str(n) for n in names]
        try:
            if not _adapter_list(chosen):
                raise ValueError("Choose up to four adapters.")
            _, damaged = _adapter_choice(self.settings_path)
            if damaged is not None:
                atomic_write_bytes(self.settings_path + ".corrupt", damaged, mode=0o600)
            atomic_write_text(self.settings_path, json.dumps({"adapters": chosen}), mode=0o600)
            self.adapters = chosen
            self.adapter_error = False
            if self.window.is_open():
                self.reconcile() if wait else self._later()
        except (OSError, ValueError):
            # The directory sync may have failed after replacement. Trust neither
            # selection for this window and require a fresh, explicit start.
            self.adapters = []
            self.adapter_error = True
            self.close()
            raise

    def serving(self):
        """[(addr, ifc)] now served, for the app's settings to show. Takes no lock, which openssl may be running under:
        list() copies the dict in one step."""
        return [(a, s.ifc) for a, s in list(self.servers.items())]

    def url(self):
        s = self.serving()
        return ("%s://%s:%d/" % ("https" if self.tls else "http", s[0][0], self.port)) if s else ""

    def _start_one(self, addr, ifc):
        if not private_addr(addr, ifc) and not addr.startswith("127."):
            raise OSError("not a private address")
        srv = Server((addr, self.port), Handler)
        srv.addr, srv.ifc, srv.wa = addr, ifc, self
        srv.scheme = "https" if self.tls else "http"
        if self.tls:
            srv.socket = self.certs.context().wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
        threading.Thread(target=srv.serve_forever, name="webaccess-%s" % ifc, daemon=True).start()
        return srv

    def reconcile(self, want=None):
        """Serve exactly the wanted addresses: start new ones, stop ones that went away or the window closed."""
        selection = self.adapters
        if want is None:
            want = link_addrs(selection) if self.window.is_open() else {}
        with self.lock:
            # Discard a watcher lookup that predates a newer adapter selection.
            if selection is not self.adapters:
                return
            if not self.window.is_open():
                want = {}
            for addr in [a for a in self.servers if a not in want]:
                srv = self.servers.pop(addr)
                srv.shutdown()
                srv.server_close()
            new = [a for a in want if a not in self.servers]
            if new and self.tls:
                try:
                    regenerated = self.certs.ensure(list(want))
                except (OSError, subprocess.SubprocessError) as e:
                    log("could not make the certificate: %s" % e.__class__.__name__)
                    return
                if not self.window.is_open():       # closed while the certificate was being made
                    new = []
                elif regenerated:
                    # The certificate changed, so /cert.pem now serves a new authority. Restart the
                    # listeners already running or they would keep presenting the old, now-untrusted cert.
                    for addr in [a for a in self.servers if a in want]:
                        srv = self.servers.pop(addr)
                        srv.shutdown()
                        srv.server_close()
                    new = [a for a in want if a not in self.servers]
            for addr in new:
                try:
                    self.servers[addr] = self._start_one(addr, want[addr])
                except OSError as e:
                    log("could not serve on %s: %s" % (want[addr], e.__class__.__name__))
        if self.servers and not self.window.is_open():      # close() does not wait for a start that was under way
            self.reconcile({})

    def open_for(self, secs=DEFAULT_WINDOW_S, wait=True):
        if self.adapter_error:
            return
        self.window.open_for(secs)
        self.reconcile() if wait else self._later()
        if not self._watch or not self._watch.is_alive() or self._stop.is_set():
            # A watcher told to stop may still be busy, so it keeps its own word to stop and a new one takes over.
            self._stop = threading.Event()
            self._watch = threading.Thread(target=self._loop, args=(self._stop,), name="webaccess-watch", daemon=True)
            self._watch.start()

    def close(self):
        self.window.close()
        self._stop.set()
        # The window is closed now. A reconcile() that is under way sees that and stops what it started.
        if self.lock.acquire(blocking=False):
            self.lock.release()
            self.reconcile({})
        with self.pairing.lock:
            self.pairing.code = None
        self.notify_code()

    def _loop(self, stop):
        while not stop.wait(5):
            if not self.window.is_open():
                self.close()
                return
            self.reconcile()
