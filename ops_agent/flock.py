# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
#
# Signature lists and scoring method follow flock-you (github.com/colonelpanichacks/flock-you) and its
# field-tested fork flock-you-esp32 (github.com/simeononsecurity/flock-you-esp32), Copyright 2024 SimeonOnSecurity,
# licensed under the Apache License, Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0). No code was copied
# from those projects; this is a separate Python implementation of the published method. Those lists remain
# under their own terms and are credited here and in flock_signatures.json. Distributed on an "AS IS" basis,
# without warranties or conditions of any kind.
"""Flock Safety camera watch: signs of licence plate cameras and their accessories (Raven sensors, battery modules)
in what they broadcast over Bluetooth and Wi-Fi. Receive only: nothing here transmits.

Pure logic. It is fed from the data the app already gathers:
  - Bluetooth: the BLE snapshot dict per device ({"addr", "name", "kind", "mfr_data", "service_uuids",
    "service_data"}), or raw advert hex as Spectral used.
  - Wi-Fi: Survey access point rows ({"ssid", "bssid"}).
  - Monitor mode (optional): radiotap + 802.11 frames, only when a monitor capable radio and CAP_NET_RAW are present
    (see monitor_ready). The frame parser is here; no capture loop runs unless the app starts one.

A match is a hint, not proof. Most prefixes belong to radio module makers that other products use too.
Scores: under 30 low (shown quietly, no alert), 30 to 59 probable, 60 and over high. Each result carries its
reasons as [[text, points], ...] so the app can show why, the way bt_trackers shows its basis.

Changes from the published method (from Spectral, kept): a NAMED access point that only has a Flock prefix scores 20,
not 40, so smart home gear on those modules is not flagged, while a HIDDEN network on a Flock prefix keeps 40; the
prefix registered to Flock Safety itself (b4:1e:52) adds 40; damaged frames (bad FCS) are ignored; the probe IE
pattern is matched as a subsequence.

The signature lists are time sensitive (Flock changed its radios in Dec 2025 and spring 2026), so they live in
flock_signatures.json with a dated version and can be updated without a code change.
"""
import json
import os
import re
import shutil
import subprocess
import time

HIGH, PROBABLE, CAP = 60, 30, 100
CROSS = 20                       # a Bluetooth sign while a Wi-Fi sign (probable or high) was heard recently
CROSS_WINDOW = 60.0              # seconds
SIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "flock_signatures.json")
SIG_BASE = "00001000800000805f9b34fb"     # the Bluetooth base UUID tail, without dashes

SSID_STRICT = re.compile(r"^flock-[0-9a-f]{6}$", re.I)   # the provisioning hotspot's exact form (strong)
SSID_RE = re.compile(r"^flock-[0-9a-z]+$", re.I)
BLE_FS = re.compile(r"^fs-[0-9a-f]{4,}$", re.I)          # "FS-<hex>": a Flock accessory's name form
TN_SERIAL = re.compile(rb"TN\d{10,16}")                  # a Flock serial ("TN" + digits) in the 0x09C8 data
# The camera's wildcard probe: these IEs appear in this order (a subsequence; vendor IEs by their first bytes).
IE_PATTERN = (127, bytes.fromhex("506f9a16030103"), 45, 191, bytes.fromhex("0050f208000000"))

SRC = {"probe": "Wi-Fi probe", "beacon": "Wi-Fi network", "hidden": "hidden Wi-Fi network",
       "answer": "answered by an access point", "traffic": "Wi-Fi traffic", "ble": "Bluetooth", "wifi": "Wi-Fi network"}

NOTE = ("A match is a hint, not proof: most of these prefixes and names belong to common radio modules "
        "that other products use too.")


class Signatures:
    """The dated signature lists, loaded once (frozensets, so per frame checks stay cheap on a CM4)."""

    def __init__(self, data):
        self.version = str(data.get("version", "unknown"))
        self.oui_high = frozenset(x.lower() for x in data["oui_high"])
        self.oui_maker = frozenset(x.lower() for x in data["oui_maker"])
        self.factory = frozenset(x.lower() for x in data["factory"])
        self.flock_own = data["flock_own"].lower()
        self.ssid_exact = data["ssid_exact"].lower()
        self.ssid_test = data["ssid_test"].lower()
        self.ssid_sub = tuple(data["ssid_sub"])
        self.ble_name_sub = tuple(data["ble_name_sub"])
        self.ble_makers = {int(k, 16): v for k, v in data["ble_makers"].items()}
        self.raven = {int(k, 16): v for k, v in data["raven"].items()}
        self.flock_gatt = data["flock_gatt"].lower()
        self.nordic_dfu = data["nordic_dfu"].replace("-", "").lower()


def load_signatures(path=SIG_FILE):
    with open(path, encoding="utf-8") as f:
        return Signatures(json.load(f))


SIGS = load_signatures()


def level(score):
    return "high" if score >= HIGH else "probable" if score >= PROBABLE else "low"


def norm(mac):
    return (mac or "").strip().lower().replace("-", ":")


def laa(mac):
    """A locally administered (private, made up) address: the second lowest bit of the first byte."""
    try:
        return bool(int(norm(mac)[:2], 16) & 0x02)
    except ValueError:
        return False


def _total(why):
    return min(CAP, sum(p for _, p in why))


def hidden(ssid):
    """A hidden network's name: empty, NUL bytes (raw, or as iw prints them), or our Survey's "<hidden>"."""
    s = (ssid or "").replace("\x00", "").replace("\\x00", "").strip()
    return not s or s == "<hidden>"


def _own(why, addr, sigs):
    if norm(addr)[:8] == sigs.flock_own:
        why.append(["address prefix registered to Flock Safety itself (%s)" % sigs.flock_own, 40])


def with_cross(score, why):
    """A Bluetooth match while a Wi-Fi Flock sign was heard in the last minute: +20 (as published)."""
    if score <= 0:
        return score, why
    why = why + [["a Wi-Fi Flock sign was heard in the last minute", CROSS]]
    return _total(why), why


# ---------------------------------------------------------------- Wi-Fi network names

def ssid_match(ssid, bssid=None, sigs=None):
    """Points for an access point's network name and address. Returns (score, [[why, points], ...])."""
    sigs = sigs or SIGS
    s = "" if hidden(ssid) else (ssid or "").strip()
    low, why = s.lower(), []
    if low == sigs.ssid_exact:
        why.append(['network name "Flock Camera net."', 45])
    elif SSID_STRICT.match(s):
        why.append(['network name "Flock-" + 6 hex (the provisioning hotspot)', 60])
    elif sigs.ssid_test in low:
        why.append(['network name "test_flck" (CVE-2025-59409)', 60])
    elif SSID_RE.match(s):
        why.append(['network name like "Flock-XXXXXX"', 32])
    else:
        hit = next((w for w in sigs.ssid_sub if w in low), None)
        if hit:
            why.append(['network name contains "%s"' % hit, 32])
    m = norm(bssid)
    if why and m and laa(m):
        why.append(["private (locally administered) address on that network", 12])
    if m and m[:8] in sigs.oui_high:
        if why:
            why.append(["access point address has a Flock prefix", 12])
        elif hidden(ssid):
            why.append(["hidden network (no name) on a Flock prefix", 40])
        else:
            why.append(["access point address has a Flock prefix", 20])
        _own(why, m, sigs)
    return _total(why), why


def wifi_row_match(row, sigs=None):
    """A Survey access point row ({"ssid", "bssid"}) -> (score, why)."""
    return ssid_match(row.get("ssid"), row.get("bssid"), sigs)


# ---------------------------------------------------------------- Bluetooth

def ad_fields(raw):
    """A BLE advert's AD structures: [(type, bytes), ...]."""
    out, i = [], 0
    while i < len(raw):
        n = raw[i]
        if n == 0 or i + 1 + n > len(raw):
            break
        out.append((raw[i + 1], bytes(raw[i + 2:i + 1 + n])))
        i += 1 + n
    return out


def _hex(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    try:
        return bytes.fromhex(str(value))
    except ValueError:
        return None


def _uuid_parts(value):
    """A service UUID from our snapshot (int, 'fd5a', '0x3100' or full 128 bit) -> (16 bit int or None, 128 hex or None)."""
    if isinstance(value, bool):
        return None, None
    if isinstance(value, int):
        return (value, None) if 0 <= value <= 0xFFFF else (None, None)
    t = str(value).strip().lower().replace("-", "")
    if t.startswith("0x"):
        t = t[2:]
    if not t or any(c not in "0123456789abcdef" for c in t):
        return None, None
    if len(t) <= 4:
        return int(t, 16), None
    if len(t) == 8:
        t = t + SIG_BASE
    if len(t) != 32:
        return None, None
    if t.startswith("0000") and t.endswith(SIG_BASE):
        return int(t[4:8], 16), t
    return None, t


def _score_ble(names, makers, mdata, u16, u128, addr, public, sigs):
    why = []
    joined = " ".join(names).lower()
    sub = next((w for w in sigs.ble_name_sub if w in joined), None)
    if sub:
        why.append(['Bluetooth name contains "%s"' % sub, 35])
    elif any(BLE_FS.match(x.strip()) for x in names):
        why.append(['Bluetooth name "FS-<hex>" (a Flock accessory form)', 35])
    elif any(x.strip().lower().startswith("raven") for x in names):
        why.append(['Bluetooth name "Raven" (the Flock gunshot sensor)', 35])
    elif any(re.fullmatch(r"\d{10}", x.strip()) for x in names):
        why.append(["Bluetooth name is a bare 10 digit serial", 20])
    elif any(x.strip() == "DfuTarg" for x in names):
        why.append(['Bluetooth name "DfuTarg" (a Nordic chip updating its firmware)', 20])
    for cid, text in sigs.ble_makers.items():
        if cid in makers:
            why.append([text, 45])
    if any(TN_SERIAL.search(d) for d in mdata):
        why.append(['a Flock serial ("TN" + digits) in the 0x09C8 maker data', 35])
    raven = sorted(u for u in u16 if u in sigs.raven)
    if raven:
        why.append(["Raven sensor service%s %s" % ("s" if len(raven) > 1 else "",
                    ", ".join("0x%04X (%s)" % (u, sigs.raven[u]) for u in raven)), 45])
    elif any(0x3100 <= u <= 0x3500 for u in u16):
        why.append(["a service in the Raven range 0x3100 to 0x3500", 20])
    if any(u.startswith(sigs.flock_gatt) for u in u128):
        why.append(["the Flock accessory service", 45])
    if sigs.nordic_dfu in u128:
        why.append(["Nordic's firmware update service (Raven updates use it; so do many gadgets)", 20])
    m = norm(addr)
    if public and m[:8] in sigs.oui_high:
        why.append(["Bluetooth address has a Flock prefix", 20])
        _own(why, m, sigs)
    return _total(why), why


def ble_match(name, adverts_hex, addr=None, public=False, sigs=None):
    """Spectral's form: a name and raw advert hex strings. A random address's prefix means nothing, so the address
    only counts when public is True. Returns (score, why)."""
    makers, u16, u128, names, mdata = set(), set(), set(), [name or ""], []
    for h in adverts_hex or []:
        try:
            raw = bytes.fromhex(h)
        except (TypeError, ValueError):
            continue
        for t, v in ad_fields(raw):
            if t == 0xFF and len(v) >= 2:
                cid = int.from_bytes(v[:2], "little")
                makers.add(cid)
                if cid == 0x09C8:
                    mdata.append(v[2:])
            elif t in (0x02, 0x03):
                u16.update(int.from_bytes(v[i:i + 2], "little") for i in range(0, len(v) - 1, 2))
            elif t == 0x16 and len(v) >= 2:
                u16.add(int.from_bytes(v[:2], "little"))
            elif t in (0x06, 0x07):
                u128.update(v[i:i + 16][::-1].hex() for i in range(0, len(v) - 15, 16))
            elif t == 0x21 and len(v) >= 16:
                u128.add(v[:16][::-1].hex())
            elif t in (0x08, 0x09):
                names.append(v.decode("utf-8", "replace"))
    for u in list(u128):                 # a 16 bit service sent in its full 128 bit form counts the same
        if u.startswith("0000") and u.endswith(SIG_BASE):
            u16.add(int(u[4:8], 16))
    return _score_ble(names, makers, mdata, u16, u128, addr, public, sigs or SIGS)


def ble_device_match(dev, sigs=None):
    """Our BLE snapshot dict ({"addr", "name", "kind", "mfr_data", "service_uuids", "service_data"}) -> (score, why).
    The address prefix only counts when "kind" says the address is public."""
    makers, mdata, u16, u128 = set(), [], set(), set()
    for cid, data in (dev.get("mfr_data") or {}).items():
        try:
            c = cid if isinstance(cid, int) else int(str(cid), 16)
        except ValueError:
            continue
        makers.add(c)
        b = _hex(data)
        if c == 0x09C8 and b is not None:
            mdata.append(b)
    for u in list(dev.get("service_uuids") or []) + list((dev.get("service_data") or {}).keys()):
        a, b = _uuid_parts(u)
        if a is not None:
            u16.add(a)
        if b is not None:
            u128.add(b)
    public = "public" in str(dev.get("kind") or "").lower()
    return _score_ble([dev.get("name") or ""], makers, mdata, u16, u128, dev.get("addr"), public, sigs or SIGS)


# ---------------------------------------------------------------- monitor mode (optional): radiotap + 802.11

def radiotap(buf):
    """(header length, signal dBm or None, FCS at the end?, damaged (bad FCS)?); None if not radiotap."""
    if len(buf) < 8 or buf[0] != 0:
        return None
    hlen = int.from_bytes(buf[2:4], "little")
    if hlen < 8 or hlen > len(buf):
        return None
    off, words = 4, []
    while True:                          # the present bitmaps (bit 31: another follows)
        if off + 4 > hlen:
            return None
        w = int.from_bytes(buf[off:off + 4], "little")
        words.append(w)
        off += 4
        if not w & 0x80000000:
            break
    flags, dbm = 0, None
    for bit, (align, size) in enumerate(((8, 8), (1, 1), (1, 1), (2, 4), (2, 2), (1, 1))):   # TSFT to antenna signal
        if words[0] & (1 << bit):
            off = (off + align - 1) & ~(align - 1)
            if off + size > hlen:
                return hlen, None, False, False
            if bit == 1:
                flags = buf[off]
            elif bit == 5:
                dbm = buf[off] - 256 if buf[off] > 127 else buf[off]
            off += size
    return hlen, dbm, bool(flags & 0x10), bool(flags & 0x40)


def mac(b):
    return ":".join("%02x" % x for x in b)


def ies(b):
    out, i = [], 0
    while i + 2 <= len(b):
        t, n = b[i], b[i + 1]
        if i + 2 + n > len(b):
            break
        out.append((t, bytes(b[i + 2:i + 2 + n])))
        i += 2 + n
    return out


def hdr(frame):
    """A management (0) or data (2) frame's (type, subtype, addr1, addr2, addr3); None for control frames."""
    if len(frame) < 24:
        return None
    ftype = (frame[0] >> 2) & 3
    if ftype not in (0, 2):
        return None
    return ftype, (frame[0] >> 4) & 0xF, mac(frame[4:10]), mac(frame[10:16]), mac(frame[16:22])


def mgmt(frame):
    """A probe request (4), probe response (5) or beacon (8): (subtype, addr1, addr2, addr3, ies); None otherwise."""
    if len(frame) < 24 or (frame[0] >> 2) & 3 != 0:
        return None
    sub = (frame[0] >> 4) & 0xF
    if sub == 4:
        body = frame[24:]
    elif sub in (5, 8):
        body = frame[36:]                # after the timestamp, interval and capability fields
    else:
        return None
    return sub, mac(frame[4:10]), mac(frame[10:16]), mac(frame[16:22]), ies(body)


def ie_pattern(elements):
    """True when the probe's IEs carry the camera's pattern, in order (other IEs may sit between)."""
    i = 0
    for t, v in elements:
        if i == len(IE_PATTERN):
            break
        w = IE_PATTERN[i]
        if (isinstance(w, int) and t == w) or (isinstance(w, bytes) and t == 221 and v.startswith(w)):
            i += 1
    return i == len(IE_PATTERN)


def frame_match(sub, a1, a2, a3, elements, sigs=None):
    """Points for one management frame. Returns (score, why, device address, source, network name or '')."""
    sigs = sigs or SIGS
    ssid = next((v for t, v in elements if t == 0), None)
    name = ssid.decode("utf-8", "replace")[:32] if ssid else ""
    a1, a2 = norm(a1), norm(a2)
    why = []
    if sub == 4:                         # a probe request: the device asking is a2
        wild = ssid is not None and len(ssid) == 0
        if a2 in sigs.factory:
            why.append(["the camera radio's factory default address", 55])
        elif a2[:8] in sigs.oui_high:
            if wild:
                why.append(["wildcard probe from a Flock prefix", 62])
                if ie_pattern(elements):
                    why.append(["probe fields match the camera's pattern", 18])
            else:
                why.append(["probe from a Flock prefix", 40])
            _own(why, a2, sigs)
        elif a2[:8] in sigs.oui_maker and wild:
            why.append(["wildcard probe from the camera radio maker's prefix", 20])
        return _total(why), why, a2, "probe", ""
    score, why = ssid_match(name, a2, sigs)
    if a2 in sigs.factory:
        why.append(["the camera radio's factory default address", 55])
        score = _total(why)
    if score:
        hid = hidden(name)
        return score, why, a2, "hidden" if hid else "beacon", "" if hid else name
    if sub == 5 and a1[:8] in sigs.oui_high:
        return 18, [["an access point answered a Flock prefix", 18]], a1, "answer", ""
    return 0, [], a2, "beacon", name


def traffic_match(a1, a2, a3=None, sigs=None):
    """Any other management or data frame: a unicast Flock prefix as sender, receiver or third address (weak, 20)."""
    sigs = sigs or SIGS
    for addr, what in ((a2, "from"), (a1, "to"), (a3, "naming")):
        m = norm(addr)
        if len(m) == 17 and m[:8] in sigs.oui_high and not int(m[:2], 16) & 1:
            why = [["Wi-Fi traffic %s a Flock prefix" % what, 20]]
            _own(why, m, sigs)
            return _total(why), why, m, "traffic", ""
    return 0, [], "", "traffic", ""


def from_radio(buf, sigs=None):
    """One captured frame (radiotap + 802.11) -> (score, why, address, source, name, dBm) or None."""
    rt = radiotap(buf)
    if rt is None:
        return None
    hlen, dbm, fcs, bad = rt
    if bad:
        return None                      # a damaged frame: its addresses cannot be trusted
    frame = buf[hlen:len(buf) - 4] if fcs and len(buf) - hlen > 4 else buf[hlen:]
    h = hdr(frame)
    if h is None:
        return None
    if h[0] == 0 and h[1] in (4, 5, 8):
        m = mgmt(frame)
        if m is None:
            return None
        score, why, addr, src, name = frame_match(*m, sigs=sigs)
    else:
        score, why, addr, src, name = traffic_match(h[2], h[3], h[4], sigs)
    if score <= 0:
        return None
    return score, why, addr, src, name, dbm


def monitor_ready(iface="wlan0", run=subprocess.run, which=shutil.which):
    """(ok, why) for the optional monitor mode path: needs iw, root or CAP_NET_RAW, and a radio that lists monitor
    among its supported interface modes. Nothing is switched; this only asks."""
    if which("iw") is None:
        return False, "iw is not installed"
    if os.geteuid() != 0 and not _has_net_raw():
        return False, "needs root or CAP_NET_RAW"
    try:
        out = run(["iw", "list"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return False, "iw list failed: %s" % e
    if "monitor" not in _interface_modes(out):
        return False, "this radio does not offer monitor mode"
    return True, "monitor mode available on %s" % iface


def _interface_modes(iw_list):
    """The modes listed under "Supported interface modes:" in `iw list` output."""
    modes, inside = set(), False
    for line in iw_list.splitlines():
        s = line.strip()
        if s.startswith("Supported interface modes:"):
            inside = True
        elif inside and s.startswith("* "):
            modes.add(s[2:].strip().lower())
        elif inside:
            inside = False
    return modes


def _has_net_raw():
    try:
        with open("/proc/self/status", encoding="ascii") as f:
            for line in f:
                if line.startswith("CapEff:"):
                    return bool(int(line.split()[1], 16) & (1 << 13))
    except (OSError, ValueError):
        pass
    return False


# ---------------------------------------------------------------- the watch: rate limit, TTL, cross radio

class Watch:
    """Holds recent matches across both feeds, adds the cross radio bonus and rate limits alerts per address.
    Every map is pruned by age, so a long walk does not grow memory without bound (Spectral's maps did)."""

    def __init__(self, ttl=600.0, repeat=60.0, clock=time.time, sigs=None):
        self.ttl, self.repeat, self.clock, self.sigs = ttl, repeat, clock, sigs or SIGS
        self.seen = {}                   # address -> latest hit dict
        self.alerted = {}                # address -> time of the last alert
        self.last_wifi = None            # time of the last probable or high Wi-Fi sign

    def _prune(self, now):
        cut = now - self.ttl
        for d in (self.seen, self.alerted):
            for k in [k for k, v in d.items() if (v["t"] if isinstance(v, dict) else v) < cut]:
                del d[k]

    def _record(self, addr, score, why, src, now, extra):
        if score <= 0:
            return None
        if src != "ble" and score >= PROBABLE:
            self.last_wifi = now
        hit = dict(extra, addr=norm(addr), score=score, level=level(score), why=why, src=src,
                   source=SRC.get(src, src), t=now)
        self.seen[hit["addr"]] = hit
        last = self.alerted.get(hit["addr"])
        hit["alert"] = score >= PROBABLE and (last is None or now - last >= self.repeat)
        if hit["alert"]:
            self.alerted[hit["addr"]] = now
        self._prune(now)
        return hit

    def ble(self, dev, now=None):
        now = self.clock() if now is None else now
        score, why = ble_device_match(dev, self.sigs)
        if score and self.last_wifi is not None and now - self.last_wifi <= CROSS_WINDOW:
            score, why = with_cross(score, why)
        return self._record(dev.get("addr"), score, why, "ble", now,
                            {"name": dev.get("name") or "", "rssi": dev.get("rssi")})

    def wifi(self, row, now=None):
        now = self.clock() if now is None else now
        score, why = wifi_row_match(row, self.sigs)
        src = "hidden" if hidden(row.get("ssid")) else "wifi"
        return self._record(row.get("bssid"), score, why, src, now,
                            {"name": "" if hidden(row.get("ssid")) else row.get("ssid") or "", "rssi": row.get("rssi")})

    def frame(self, buf, now=None):
        now = self.clock() if now is None else now
        r = from_radio(buf, self.sigs)
        if r is None:
            return None
        score, why, addr, src, name, dbm = r
        return self._record(addr, score, why, src, now, {"name": name, "rssi": dbm})

    def hits(self, minimum=1):
        return sorted((h for h in self.seen.values() if h["score"] >= minimum), key=lambda h: -h["score"])
