# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""WigleWifi-1.6 wardrive log with Wi-Fi, BT and BLE rows, from Spectral's share/wardrive.py.

Receive only: rows come from what passive listeners already heard. Nothing here transmits or uploads.

The format is WiGLE's published 1.6: a metadata line, then fourteen columns. 1.6 adds Frequency, RCOIs and
MfgrId to 1.4, and Frequency is the reason to move: 6 GHz channel numbers collide with 5 GHz ones, so a
channel alone does not say where a network is.

Ours over Spectral's:
- channel 2 at 6 GHz (5935 MHz, the odd one out like 2.4 GHz channel 14) is handled; Spectral missed it;
- frequency_of goes the other way (channel plus band to MHz), so our survey, which reports channels, can
  fill the Frequency column, and a 6 GHz channel is never taken for a 5 GHz one;
- RCOIs and MfgrId are filled when the source gives them (Passpoint roaming consortium OIs, the BLE company id);
- the recovery checkpoint from our 1.4 log is kept: a crash or flat battery loses seconds, not the walk;
- files are written to a mode-700 directory, mode 600, staged then published, never overwriting.
"""
import csv
import io
import json
import math
import os
import re
import time

from ops_agent.persistence import atomic_write_text

FORMAT = "WigleWifi-1.6"
COLUMNS = ("MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "Frequency", "RSSI",
           "CurrentLatitude", "CurrentLongitude", "AltitudeMeters", "AccuracyMeters",
           "RCOIs", "MfgrId", "Type")
STEP_M = 25.0          # another row once the kit has moved this far from a device's last row
BETTER_DB = 6          # ...or once it is heard this much more strongly than its best row
MIN_MODE = 2
MAX_DEVS = 20000
MAX_ROWS = 200000
TRACK_M = 10.0
MAX_TRACK = 3000
FIX_FRESH = 20.0
RECOVERY_VERSION = 1
PREFIX = "wardrive16"


# ------------------------------------------------------------------------------------------ the radio side
def channel_of(mhz):
    """Centre frequency in MHz to a channel number, or None."""
    try:
        f = int(round(float(mhz)))
    except (TypeError, ValueError):
        return None
    if f == 2484:
        return 14                                   # 12 MHz above 13, not 5
    if 2412 <= f <= 2472 and (f - 2412) % 5 == 0:
        return (f - 2407) // 5
    if 5160 <= f <= 5885 and (f - 5000) % 5 == 0:
        return (f - 5000) // 5
    if f == 5935:
        return 2                                    # 6 GHz channel 2 sits below channel 1
    if 5955 <= f <= 7115 and (f - 5955) % 5 == 0:
        return (f - 5950) // 5
    return None


def band_of(mhz):
    try:
        f = float(mhz)
    except (TypeError, ValueError):
        return ""
    if f < 2400 or f >= 7200:
        return ""
    return "2.4" if f < 3000 else "5" if f < 5925 else "6"


def frequency_of(channel, band=None):
    """Channel (and band, '2.4', '5' or '6') to MHz, or None. Without a band, 1 to 14 is 2.4 GHz and higher
    numbers are 5 GHz: a 6 GHz channel must say so, since the numbers collide."""
    try:
        ch = int(channel)
    except (TypeError, ValueError):
        return None
    b = str(band or "").lower().replace("ghz", "").replace("g", "").strip()
    if b == "6":
        if ch == 2:
            return 5935
        return 5950 + 5 * ch if 1 <= ch <= 233 else None
    if b in ("", "2.4", "2"):
        if ch == 14:
            return 2484
        if 1 <= ch <= 13:
            return 2407 + 5 * ch
        if b:
            return None
    if 32 <= ch <= 177:
        return 5000 + 5 * ch
    return None


def _cipher(val):
    out = []
    for w in str(val or "").replace("-128", "").replace("-256", "").split():
        w = w.strip("()").upper()
        if w in ("CCMP", "TKIP", "GCMP", "WEP40", "WEP104") and w not in out:
            out.append(w)
    return "+".join(out)


def _suites(val):
    s = str(val or "").upper()
    out = []
    for name, keys in (("EAP_SUITE_B_192", ("SUITE-B-192",)), ("EAP", ("802.1X", "EAP")), ("PSK", ("PSK",)),
                       ("SAE", ("SAE",)), ("OWE", ("OWE",))):
        if any(k in s for k in keys) and name not in out:
            if name == "EAP" and "EAP_SUITE_B_192" in out and "802.1X" not in s:
                continue
            out.append(name)
    return out or ["PSK"]


def auth_mode(x):
    """AuthMode for a Wi-Fi row in Android's ScanResult spelling. `x` holds sec {RSN, WPA}, cap and wps."""
    x = x or {}
    sec = x.get("sec") or {}
    cap = str(x.get("cap") or "")
    out = []
    if "WPA" in sec:
        c = _cipher(sec["WPA"].get("Pairwise ciphers")) or "TKIP"
        out += ["[WPA-%s-%s]" % (k, c) for k in _suites(sec["WPA"].get("Authentication suites"))]
    if "RSN" in sec:
        c = _cipher(sec["RSN"].get("Pairwise ciphers")) or "CCMP"
        for k in _suites(sec["RSN"].get("Authentication suites")):
            wpa3 = k in ("SAE", "OWE", "EAP_SUITE_B_192")
            out.append("[%s-%s-%s]" % ("WPA3" if wpa3 else "WPA2", k, c))
    if not out and "Privacy" in cap:
        out.append("[WEP]")
    if x.get("wps"):
        out.append("[WPS]")
    out.append("[IBSS]" if "IBSS" in cap else "[ESS]")
    return "".join(out)


SECURITY_AUTH = {
    "Open": "[ESS]", "WEP": "[WEP][ESS]", "WPA": "[WPA-PSK-TKIP][ESS]", "WPA2": "[WPA2-PSK-CCMP][ESS]",
    "WPA3": "[WPA3-SAE-CCMP][ESS]", "WPA2/WPA3": "[WPA2-PSK-CCMP][WPA3-SAE-CCMP][ESS]",
    "WPA2-Enterprise": "[WPA2-EAP-CCMP][ESS]", "WPA3-Enterprise": "[WPA3-EAP-CCMP][ESS]",
    "OWE": "[WPA3-OWE-CCMP][ESS]",
}


def auth_from_security(word):
    """Our survey's one-word security to AuthMode, for rows fed from ops_gui/survey.py snapshots."""
    return SECURITY_AUTH.get(word, "[ESS]")


BLE_WORD = {"find-my": "Find My", "apple": "Apple", "beacon": "Beacon", "ble": "Misc"}


def ble_auth(kind, classic=False):
    """AuthMode for a Bluetooth row, in the published 'Misc [LE]' shape."""
    return "%s [%s]" % (BLE_WORD.get(kind, "Misc"), "BT" if classic else "LE")


def mfgr_of(dev):
    """The Bluetooth company number a --bt-scan device sent first, or None. The file wants it in decimal."""
    cid = next(iter(dev.get("mfr_data") or {}), None)
    try:
        n = cid if type(cid) is int else int(str(cid), 16)
    except ValueError:
        return None
    return n if 0 <= n <= 0xFFFF else None


def rcoi_text(value):
    """Passpoint roaming consortium identifiers as the file wants them: hex, separated by spaces. "" for none."""
    words = value.split() if isinstance(value, str) else value if isinstance(value, (list, tuple)) else ()
    return " ".join(w.upper() for w in words if isinstance(w, str) and re.fullmatch(r"(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{10})", w))


def metres(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(a)))


def stamp(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t))


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def fix_of(tpv):
    """gpsd TPV to a usable fix or None. Altitude only on a 3D fix; accuracy from eph, acc or epx/epy."""
    g = tpv or {}
    try:
        mode = int(g.get("mode") or 0)
    except (TypeError, ValueError):
        return None
    if mode < MIN_MODE or not _num(g.get("lat")) or not _num(g.get("lon")):
        return None
    acc = g.get("acc") if _num(g.get("acc")) else g.get("eph")
    if not _num(acc):
        e = max(g.get("epx") or 0, g.get("epy") or 0)
        acc = e if _num(e) and e > 0 else None
    alt = g.get("alt") if mode >= 3 and _num(g.get("alt")) else None
    return {"lat": float(g["lat"]), "lon": float(g["lon"]), "mode": mode,
            "alt": float(alt) if alt is not None else None, "acc": round(float(acc), 1) if acc is not None else None}


# ------------------------------------------------------------------------------------------------ the file
def preheader(kit=None):
    k = dict(kit or {})

    def v(key, default):
        return str(k.get(key) or default).replace(",", " ").replace("\n", " ")[:48]
    return ("%s,appRelease=%s,model=%s,release=%s,device=%s,display=%s,board=%s,brand=%s,star=Sol,body=3,subBody=0"
            % (FORMAT, v("app", "uConsole-Ops"), v("model", "uConsole"), v("release", "1"), v("device", "uConsole"),
               v("display", "1280x480"), v("board", "cm4"), v("brand", "ClockworkPi")))


def _clean(s, n=64):
    return str(s or "").replace("\r", " ").replace("\n", " ")[:n]


def row(dev, fix, seen):
    """One fourteen-column row for `dev` heard at `fix` at time `seen`."""
    wifi = dev["k"] == "wifi"
    f = dev.get("f") if wifi else None
    typ = "WIFI" if wifi else "BT" if dev["k"] == "bt" else "BLE"
    return [dev["a"].upper(), _clean(dev.get("n"), 32), dev.get("auth") or "", stamp(seen),
            (channel_of(f) or 0) if wifi else 0, int(f) if f else "", int(round(dev["r"])),
            "%.6f" % fix["lat"], "%.6f" % fix["lon"],
            "%.1f" % fix["alt"] if _num(fix.get("alt")) else "",
            "%.1f" % fix["acc"] if _num(fix.get("acc")) else "",
            _clean(dev.get("rcoi")) if wifi else "", "" if wifi or dev.get("mfgr") is None else int(dev["mfgr"]),
            typ]


def csv_text(rows, kit=None):
    out = io.StringIO()
    out.write(preheader(kit) + "\n")
    w = csv.writer(out, lineterminator="\n")
    w.writerow(COLUMNS)
    for r in rows:
        w.writerow(["" if c is None else c for c in r])
    return out.getvalue()


def captures_dir(directory=None):
    return directory or os.path.join(os.path.expanduser("~"), "aiov2-captures")


def _private_dir(directory):
    os.makedirs(directory, mode=0o700, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


# ---------------------------------------------------------------------------------------------- the survey
class Survey:
    """Everything heard, where, and the rows kept. Rows are held in memory, checkpointed, then saved."""

    def __init__(self, kit=None, now=None):
        now = time.time() if now is None else now
        self.kit = kit
        self.devs, self.rows, self.track = {}, [], []
        self.since, self.fix, self.fix_t = now, None, 0.0
        self.heard_n = self.nofix_n = 0
        self.full = False

    def gps(self, tpv, now=None):
        now = time.time() if now is None else now
        f = fix_of(tpv)
        if f is None:
            return False
        self.fix, self.fix_t = f, now
        p = self.track[-1] if self.track else None
        if p is None or metres(p[0], p[1], f["lat"], f["lon"]) >= TRACK_M:
            self.track.append((round(f["lat"], 6), round(f["lon"], 6), round(now)))
            del self.track[:-MAX_TRACK]
        return True

    def have_fix(self, now=None):
        return self.fix is not None and (time.time() if now is None else now) - self.fix_t < FIX_FRESH

    def heard(self, o, now=None):
        """One sighting: a (address), k ('wifi', 'ble' or 'bt'), r (dBm), and optionally n (name), f (MHz),
        or ch plus band, x (beacon security) or security (our word), t (BLE kind), mfgr, rcoi.
        Returns True when it wrote a row."""
        now = time.time() if now is None else now
        a = str(o.get("a") or "").lower()
        if not a or not _num(o.get("r")):
            return False
        kind = o.get("k") if o.get("k") in ("wifi", "bt") else "ble"
        self.heard_n += 1
        d = self.devs.get(a)
        if d is None:
            if len(self.devs) >= MAX_DEVS:
                self.full = True
                return False
            d = self.devs[a] = {"a": a, "k": kind, "n": "", "f": None, "r": float(o["r"]), "first": now,
                                "last": now, "rows": 0, "best": None, "best_r": None, "at": None, "auth": "",
                                "rcoi": "", "mfgr": None}
        d["last"], d["r"] = now, float(o["r"])
        if o.get("n"):
            d["n"] = _clean(o["n"], 32)
        if kind == "wifi":
            f = o.get("f") or frequency_of(o.get("ch"), o.get("band"))
            if f:
                d["f"] = int(f)
            if o.get("x") is not None:
                d["auth"] = auth_mode(o.get("x"))
            elif o.get("security") is not None:
                d["auth"] = auth_from_security(o.get("security"))
            elif not d["auth"]:
                d["auth"] = "[ESS]"
            d["rcoi"] = rcoi_text(o.get("rcoi")) or d["rcoi"]
        else:
            if not d["auth"]:
                d["auth"] = ble_auth(o.get("t"), kind == "bt")
            if _num(o.get("mfgr")):
                d["mfgr"] = int(o["mfgr"])
        if not self.have_fix(now):
            self.nofix_n += 1
            return False
        return self._maybe_row(d, now)

    def _maybe_row(self, d, now):
        if len(self.rows) >= MAX_ROWS:
            self.full = True
            return False
        f, r = self.fix, float(d["r"])
        moved = d["at"] is None or metres(d["at"][0], d["at"][1], f["lat"], f["lon"]) >= STEP_M
        better = d["best_r"] is None or r >= d["best_r"] + BETTER_DB
        if not (moved or better):
            return False
        self.rows.append(row(d, f, now))
        d["rows"] += 1
        d["at"] = (f["lat"], f["lon"])
        if d["best_r"] is None or r > d["best_r"]:
            d["best_r"], d["best"] = r, (round(f["lat"], 6), round(f["lon"], 6))
        return True

    def counts(self):
        c = {"wifi": 0, "ble": 0, "bt": 0, "open": 0, "wep": 0, "wpa": 0, "wpa3": 0, "placed": 0, "6ghz": 0}
        for d in self.devs.values():
            c[d["k"]] += 1
            if d["best"] is not None:
                c["placed"] += 1
            if d["k"] != "wifi":
                continue
            if band_of(d["f"]) == "6":
                c["6ghz"] += 1
            c[security(d["auth"])] += 1
        return c

    def csv_text(self):
        return csv_text(self.rows, self.kit)

    # ---- surviving a crash mid-walk (ours, not in Spectral)
    def state(self):
        return {"kind": PREFIX, "v": RECOVERY_VERSION, "since": self.since, "rows": self.rows,
                "devs": self.devs, "track": self.track}

    @classmethod
    def from_state(cls, st, kit=None):
        if not isinstance(st, dict) or st.get("kind") != PREFIX or not isinstance(st.get("rows"), list):
            return None
        rows = [r for r in st["rows"] if isinstance(r, list) and len(r) == len(COLUMNS)]
        if not rows:
            return None
        s = cls(kit, now=st.get("since") if _num(st.get("since")) else None)
        s.rows = rows
        for a, d in (st.get("devs") or {}).items():
            if isinstance(d, dict) and d.get("k") in ("wifi", "ble", "bt") and _num(d.get("r")):
                if d.get("at") is not None:
                    d["at"] = tuple(d["at"])
                if d.get("best") is not None:
                    d["best"] = tuple(d["best"])
                s.devs[a] = d
        s.track = [tuple(p) for p in st.get("track") or [] if isinstance(p, (list, tuple)) and len(p) == 3]
        return s

    @staticmethod
    def recovery_path(directory=None):
        return os.path.join(captures_dir(directory), ".%s-recovery.json" % PREFIX)

    def checkpoint(self, directory=None):
        """Atomic, mode 600, best effort: the path or None. Never raises."""
        if not self.rows:
            return None
        path = self.recovery_path(directory)
        try:
            _private_dir(os.path.dirname(path))
            atomic_write_text(path, json.dumps(self.state(), separators=(",", ":"), default=str), mode=0o600)
            return path
        except (OSError, TypeError, ValueError):
            return None

    @classmethod
    def recover(cls, directory=None, kit=None):
        try:
            with open(cls.recovery_path(directory), encoding="utf-8") as fh:
                return cls.from_state(json.load(fh), kit)
        except (OSError, ValueError):
            return None

    @classmethod
    def clear_recovery(cls, directory=None):
        try:
            os.remove(cls.recovery_path(directory))
        except OSError:
            pass

    def save(self, directory=None, now=None):
        """Write a new private .wigle.csv (never overwriting) and clear the checkpoint. Returns the path."""
        directory = _private_dir(captures_dir(directory))
        base = time.strftime("wardrive-%Y%m%d-%H%M%S", time.localtime(now))
        text = self.csv_text()
        for suffix in [""] + ["-%d" % n for n in range(1, 100)]:
            path = os.path.join(directory, base + suffix + ".wigle.csv")
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                continue
            os.close(fd)                    # claim the name, then publish the whole file over it atomically
            atomic_write_text(path, text, mode=0o600)
            self.clear_recovery(directory)
            return path
        raise OSError("no free wardrive file name")


def security(auth):
    s = auth or ""
    return "wpa3" if "WPA3" in s else "wpa" if "WPA" in s else "wep" if "WEP" in s else "open"
