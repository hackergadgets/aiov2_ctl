"""Checking a room (#475): what each step of the guided sweep makes of what was heard, and the report. Pure.

Nothing here can find "a bug". It picks out things worth a look and says why; most will turn out to be a neighbour's
or your own. The thresholds are our own working figures, not a standard, and the report says what was not checked.
"""
import json
import math
import re
import time

from . import macmakers, trackers
from .occupancy import BANDS, DB_STEP, NO_DATA, SURVEY_OVER, is_spur

STEPS = (
    ("wifi", "Wi-Fi", "Stay in the room. The internal card listens for a minute for networks and devices, and picks "
     "out the ones registered to a camera maker."),
    ("bt", "Bluetooth walk", "Carry the uConsole. Listen in the room for a minute, walk out and well away for a "
     "minute, then come back for a minute. What fades outside and returns with you is something that stays in the room."),
    ("trackers", "Trackers", "Uses what the Bluetooth walk heard: item trackers that say they are away from their owner."),
    ("radio", "Radio carriers", "The SDR sweeps the FM, PMR446, 433 and 868 MHz bands four times. A steady carrier "
     "only stands out against another look, so take one in another room first, or use one saved earlier."),
    ("wired", "Network", "Reads the devices this uConsole has already talked to on its network, often only the router. "
     "Nothing is sent. A camera on the same network may not be listed."),
)
STEP_KEYS = tuple(s[0] for s in STEPS)
TITLES = {key: title for key, title, _ in STEPS}

# Names as the IEEE registers them (standards-oui.ieee.org, the list macmakers holds), for companies whose own
# site says they make cameras. Several also make recorders, doorbells or switches, so a match is only a maker.
CAMERA_MAKERS = (
    (r"hikvision", "Hikvision", "hikvision.com"), (r"dahua (?:tech|zhilian)", "Dahua", "dahuasecurity.com"),
    (r"ezviz", "EZVIZ", "ezviz.com"), (r"uniview", "Uniview", "uniview.com"), (r"tiandy", "Tiandy", "tiandy.com"),
    (r"axis communications", "Axis", "axis.com"), (r"reolink", "Reolink", "reolink.com"),
    (r"vivotek", "Vivotek", "vivotek.com"), (r"hanwha vision", "Hanwha Vision", "hanwhavision.com"),
    (r"mobotix", "Mobotix", "mobotix.com"), (r"verkada", "Verkada", "verkada.com"),
    (r"arlo technology", "Arlo", "arlo.com"), (r"amcrest", "Amcrest", "amcrest.com"),
    (r"swann communications", "Swann", "swann.com"), (r"^lorex", "Lorex", "lorex.com"),
    (r"^ring llc", "Ring", "ring.com"), (r"^blink by amazon", "Blink", "blinkforhome.com"),
    (r"^wyze", "Wyze", "wyze.com"), (r"^gopro", "GoPro", "gopro.com"),
)

WIRED_LIMIT = "Only devices this uConsole has talked to are known, so a camera may be missing."
LEGS = ("in", "out", "back")
LEG_SECONDS = 60
SETTLE = 10                 # the first seconds of a leg still hold what was heard on the way
FADE_DB = 10.0              # weaker outside than in the room by this much
MIN_READINGS = 3            # in each of the two times in the room
SWEEP_BANDS = ("fm", "pmr446", "ism433", "ism868")
SWEEP_PASSES = 4
STANDS_OUT_DB = 10.0        # stronger than in the other look by this much
STANDS_OUT_FM_DB = 20.0     # broadcast stations fade: one moved by 11 dB in a minute on a uConsole that had not moved
KEEP_LOOKS = 5

LIMITS = ("This check cannot show that a room is clear. It misses anything switched off, wired, recording to a card, "
          "sending only now and then, using a private address or an ordinary Wi-Fi module, and anything above the "
          "SDR's range, such as mobile data and 2.4 or 5.8 GHz video.")


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def finding(step, what, why, name="", strength=None):
    """`name` is what a thing calls itself. It is shown on screen and only reaches the report when ticked."""
    return {"step": step, "what": what, "why": why, "name": " ".join(str(name or "").split())[:60],
            "strength": strength if _number(strength) else None}


# ---- makers

def camera_maker(registered):
    """The short name of a camera maker from the registered one, or ''."""
    return next((short for pattern, short, _ in CAMERA_MAKERS if re.search(pattern, registered or "", re.I)), "")


def camera_findings(step, devices, where, lookup=macmakers.lookup):
    """`devices`: {'mac', 'name', 'rssi'}. One finding for each address registered to a camera maker."""
    best = {}
    for d in devices or []:
        mac = str(d.get("mac") or "").lower()
        if not mac:
            continue
        old = best.setdefault(mac, {"name": "", "rssi": None})
        old["name"] = old["name"] or d.get("name") or ""
        if _number(d.get("rssi")) and (old["rssi"] is None or d["rssi"] > old["rssi"]):
            old["rssi"] = d["rssi"]
    out = []
    for mac, d in best.items():
        maker = camera_maker(lookup(mac))
        if maker:
            out.append(finding(step, f"A device made by {maker}, {where}",
                               f"{maker} makes cameras. The address says who made it, not what it is or which room it is "
                               "in. It may be a neighbour's, a doorbell or a camera you were told about.",
                               d["name"], d["rssi"]))
    return sorted(out, key=lambda f: -(f["strength"] if f["strength"] is not None else -999))


def wifi_devices(snap, since=0):
    """Access points, stations and probing devices in one survey snapshot, heard at or after `since`."""
    out = []
    for key, mac, name in (("aps", "bssid", "ssid"), ("stations", "mac", ""), ("probes", "mac", "")):
        for row in (snap or {}).get(key) or []:
            if isinstance(row, dict) and (not _number(row.get("last")) or row["last"] >= since):
                out.append({"mac": row.get(mac), "name": row.get(name) if name else "", "rssi": row.get("rssi")})
    return out


# ---- the Bluetooth walk

class Walk:
    """The signal of each Bluetooth address on each leg. An address that changes on the way is simply lost."""

    def __init__(self):
        self.leg, self.began, self.devices, self.heard = None, 0.0, {}, dict.fromkeys(LEGS, 0)

    def start(self, leg, now):
        self.leg, self.began = leg, now

    def feed(self, snap):
        if self.leg is None or not isinstance(snap, dict):
            return
        fresh = False
        for d in snap.get("devices") or []:
            when = d.get("rssi_at", d.get("last"))
            if not d.get("addr") or not _number(when) or when < self.began + SETTLE or not _number(d.get("rssi")):
                continue
            row = self.devices.setdefault(d["addr"], {"legs": {leg: {} for leg in LEGS}, "name": "", "maker": "", "advert": d})
            fresh |= when not in row["legs"][self.leg]
            row["legs"][self.leg][when] = d["rssi"]
            row["name"], row["maker"], row["advert"] = d.get("name") or row["name"], d.get("maker") or row["maker"], d
        self.heard[self.leg] += fresh

    def complete(self):
        """Outside counts only when the scan heard something there: silence could be a scan that had stopped."""
        return all(self.heard[leg] for leg in LEGS)


def _median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2] if ordered else None


def moves(row):
    """'stays' in the room, 'with you', or '' when the walk does not say."""
    legs = [list(row["legs"][leg].values()) for leg in LEGS]
    if min(len(legs[0]), len(legs[2])) < MIN_READINGS:
        return ""
    room = min(_median(legs[0]), _median(legs[2]))
    if not legs[1] or _median(legs[1]) <= room - FADE_DB:
        return "stays"
    return "with you"


def walk_findings(walk, mine=lambda addr: False):
    if not walk.complete():
        return []
    out = []
    for addr, row in walk.devices.items():
        if mine(addr) or moves(row) != "stays" or trackers.read(row["advert"]):
            continue
        maker = f" from {row['maker']}" if row["maker"] else ""
        level = max(v for leg in ("in", "back") for v in row["legs"][leg].values())
        out.append(finding("bt", f"A Bluetooth device{maker} that stays in or near the room",
                           "It faded when you walked out and was back when you returned. Televisions, speakers, "
                           "lights and thermostats do the same. Look for one you cannot account for.", row["name"], level))
    return sorted(out, key=lambda f: -f["strength"])


def tracker_findings(walk, mine=lambda addr: False):
    out = []
    for addr, row in walk.devices.items():
        found = trackers.read(row["advert"])
        if not found or found["state"] != trackers.AWAY or mine(addr):
            continue
        way = {"stays": "It stayed in or near the room when you walked out.",
               "with you": "It stayed near you on all three parts of the walk, so check what you carry."}.get(
                   moves(row), "The walk does not say whether it stays in the room.")
        levels = [v for leg in LEGS for v in row["legs"][leg].values()]
        out.append(finding("trackers", f"{found['label']}, away from its owner",
                           f"{way} It may be lost keys. Trackers on the Bluetooth page says what to do.",
                           "", max(levels, default=None)))
    return out


# ---- the radio look

def levels(session):
    """One number a column: dB over the floor for a carrier there in at least half the passes, else 0. None: not read."""
    out = []
    for c in range(session.cols):
        seen = [row[c] * DB_STEP for _, _, row in session.rows if row[c] != NO_DATA]
        busy = [v for v in seen if v >= SURVEY_OVER]
        spur = is_spur(session.column_mhz(c) * 1e6, (session.hi - session.lo) * 1e6 / session.cols)
        out.append(None if not seen or spur else _median(busy) if len(busy) * 2 >= len(seen) else 0.0)
    return out


def make_look(sessions, where, now=None):
    """`sessions`: {band key: occupancy Session}."""
    return {"t": time.time() if now is None else now, "where": where,
            "bands": {key: {"lo": s.lo, "hi": s.hi, "levels": levels(s)} for key, s in sessions.items() if s.rows}}


def carriers(look, other):
    """[(band key, MHz, dB here, dB there)] for steady carriers much stronger here than in the other look."""
    out = []
    for key, band in look["bands"].items():
        ref = other["bands"].get(key)
        here = band["levels"]
        if not ref or (ref["lo"], ref["hi"], len(ref["levels"])) != (band["lo"], band["hi"], len(here)):
            continue
        hits = []
        enough = STANDS_OUT_FM_DB if key == "fm" else STANDS_OUT_DB
        for c, level in enumerate(here):
            near = [v for v in ref["levels"][max(0, c - 1):c + 2] if v is not None]
            if level and near and level - max(near) >= enough:
                hits.append((c, level, max(near)))
        group = []
        for hit in hits + [None]:
            if group and (hit is None or hit[0] != group[-1][0] + 1):       # neighbouring columns are one carrier
                c, level, there = max(group, key=lambda h: h[1])
                width = (band["hi"] - band["lo"]) / len(here)
                out.append((key, band["lo"] + (c + 0.5) * width, level, there))
                group = []
            if hit is not None:
                group.append(hit)
    return sorted(out, key=lambda r: -r[2])


def carrier_findings(look, other):
    """Nothing is picked out without another look: a room full of ordinary signals has plenty of carriers."""
    if not other:
        return []
    out = []
    for key, mhz, level, there in carriers(look, other):
        was = f"{there:.0f} dB there" if there else "not steady there"
        out.append(finding("radio", f"A steady carrier near {mhz:.2f} MHz ({BANDS[key][0]})",
                           f"{level:.0f} dB over the background here, {was}, compared with {other['where']}. Baby monitors, "
                           "headphones, alarms and broadcast stations do this. Fox hunt on the SDR tab helps you walk to it."))
    return out


def clean_looks(raw):
    """Saved looks read from disk, with anything damaged left out."""
    out = []
    for look in raw if isinstance(raw, list) else []:
        if not isinstance(look, dict) or not _number(look.get("t")) or not isinstance(look.get("bands"), dict):
            continue
        bands = {k: b for k, b in look["bands"].items() if k in SWEEP_BANDS and isinstance(b, dict)
                 and _number(b.get("lo")) and _number(b.get("hi")) and isinstance(b.get("levels"), list) and b["levels"]
                 and all(v is None or _number(v) for v in b["levels"])}
        if bands:
            out.append({"t": float(look["t"]), "where": str(look.get("where") or "an earlier look")[:60], "bands": bands})
    return sorted(out, key=lambda look: look["t"])[-KEEP_LOOKS:]


def looks_text(looks):
    return json.dumps([{**look, "bands": {k: {**b, "levels": [None if v is None else round(v, 1) for v in b["levels"]]}
                                          for k, b in look["bands"].items()}} for look in clean_looks(looks)])


# ---- the network

def wired_findings(rows, lookup=macmakers.lookup):
    return camera_findings("wired", [{"mac": r.get("mac"), "name": r.get("name")} for r in rows or []
                                     if isinstance(r, dict)], "on the network", lookup)


# ---- the sweep and its report

class Sweep:
    """Where each step stands: 'todo', 'done' or 'skipped', with what it said."""

    def __init__(self):
        self.state = {key: ("todo", "") for key in STEP_KEYS}
        self.found = {key: [] for key in STEP_KEYS}
        self.named = set()          # (step, index) the person ticked

    def done(self, step, note, findings=()):
        self._set(step, "done", note, findings)

    def skip(self, step, why):
        self._set(step, "skipped", why, ())

    def _set(self, step, state, note, findings):
        self.state[step], self.found[step] = (state, note), list(findings)
        self.named = {pair for pair in self.named if pair[0] != step}

    def next(self):
        return next((key for key in STEP_KEYS if self.state[key][0] == "todo"), None)

    def findings(self):
        return [(key, i, f) for key in STEP_KEYS for i, f in enumerate(self.found[key])]

    def name(self, step, index, on):
        (self.named.add if on else self.named.discard)((step, index))

    def report(self, now=None):
        """Plain text. No address ever goes in, and a name only when it was ticked."""
        found = self.findings()
        lines = ["Room check", time.strftime("%d %B %Y, %H:%M", time.localtime(now)), ""]
        lines.append(f"{len(found)} thing{'s' if len(found) != 1 else ''} worth a look." if found
                     else "Nothing was picked out in the steps that ran.")
        lines += [LIMITS, ""]
        for key in STEP_KEYS:
            state, note = self.state[key]
            lines.append(f"{TITLES[key]}: " + {"todo": "not run.", "skipped": "skipped. "}.get(state, "") + note)
            for i, f in enumerate(self.found[key]):
                level = f" Strongest {f['strength']:.0f} dBm." if f["strength"] is not None else ""
                called = f' It calls itself "{f["name"]}".' if f["name"] and (key, i) in self.named else ""
                lines.append(f"  Worth a look: {f['what']}.{called}{level}\n    Why: {f['why']}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"
