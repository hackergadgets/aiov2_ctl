"""Which Bluetooth item trackers say they are away from their owner, and which of those stay near. Pure: no radio.

Every value here is published, and is read from advertisements the passive scan already heard:
  * DULT, the shared Apple and Google unwanted-tracker format: service data FCB2, network number, then a byte whose
    lowest bit is 1 near its owner (IETF draft-ietf-dult-accessory-protocol-01, sections 3.6 to 3.9).
  * Apple Find My: company 004C, type 12. Length 19 is the form sent away from the owner, and bits 3 and 4 of the
    next byte say tag, AirPods or another Apple device (AirGuard: AppleFindMy.kt, AirTag.kt, AirPods.kt,
    AppleDevice.kt, github.com/seemoo-lab/AirGuard).
  * Google Find Hub: service data FEAA, frame 41 in unwanted tracking protection mode, 40 otherwise (Google's Find
    Hub Network Accessory Specification, developers.google.com/nearby/fast-pair/specifications/extensions/fmdn).
  * Samsung SmartTag: service data FD5A, state in the lowest three bits of the first byte (AirGuard: SamsungTracker.kt).
  * Tile: service data FEED or FEEC (Bluetooth SIG member numbers). It has no published away mark.

An address is followed only while it stays the same. The draft lets a separated tracker keep one address for 24
hours and one near its owner only 15 minutes; two addresses are never joined up by guesswork.
"""
import math

STAY_SECONDS = 8 * 60       # our own figure, not a standard: one ten minute scan can reach it
MIN_HEARD = 5               # and it must have been heard in this many separate minutes
GAP_SECONDS = 30 * 60       # not heard for this long: it starts again from nothing
HERE_SECONDS = 120          # heard this recently counts as still here
MAX_WATCHED = 500

AWAY, NEAR, UNKNOWN = "away", "near", "unknown"
STATE_TEXT = {AWAY: "Away from its owner", NEAR: "With its owner, or only just left", UNKNOWN: "Does not say"}

CAUTION = ("This is not proof that anything is following you. A neighbour's lost keys look the same, and a tracker "
           "that changes its address, is asleep or uses another format is missed. An empty list is not an all clear.")
WHAT_TO_DO = (
    "1. Walk somewhere else and look again. One that is still here after you have moved is worth finding; one that "
    "stays behind is probably someone's lost keys.\n"
    "2. Watch the signal while you check bags, coat pockets, the car's wheel arches, seats and boot. Stronger usually "
    "means closer.\n"
    "3. An iPhone or a recent Android phone has its own unwanted tracker alerts and can often make the tracker play a "
    "sound. The shared Apple and Google specification gives a finder that sound control while the tracker is away from "
    "its owner. This app only listens, so it never connects to a tracker or sounds it.\n"
    "4. If you find one you do not know, photograph it where it is. Holding a phone that reads NFC to it often shows "
    "its serial number and how to switch it off. If you feel unsafe, go somewhere public and call the police before "
    "you remove it: taking it out can tell its owner that you know.")


def _data(device, group, key):
    values = device.get(group) if isinstance(device, dict) else None
    value = values.get(key) if isinstance(values, dict) else None
    try:
        return bytes.fromhex(value) if isinstance(value, str) else b""
    except ValueError:
        return b""


def read(device):
    """{'label', 'state', 'basis'} for an item tracker, or None. The state is only what the advertisement says."""
    d = _data(device, "service_data", "fcb2")
    if len(d) >= 2:
        return {"label": "Tracker (shared Apple and Google format)", "state": NEAR if d[1] & 1 else AWAY,
                "basis": "service data FCB2, near-owner bit"}
    d = _data(device, "mfr_data", "004c")
    if len(d) >= 3 and d[0] == 0x12:
        if d[1] != 0x19:
            return {"label": "Apple Find My device", "state": NEAR, "basis": "Find My, short form"}
        kind = d[2] >> 3 & 3
        if kind == 0:                   # a phone, tablet or computer, not something hidden in a bag
            return None
        return {"label": "AirPods" if kind == 3 else "Apple Find My tracker (AirTag or similar)", "state": AWAY,
                "basis": "Find My, separated form"}
    d = _data(device, "service_data", "feaa")
    if d and d[0] in (0x40, 0x41):
        return {"label": "Google Find Hub tracker", "state": AWAY if d[0] == 0x41 else UNKNOWN,
                "basis": f"service data FEAA, frame {d[0]:02X}"}
    d = _data(device, "service_data", "fd5a")
    if d and d[0] & 0xF8 == 0x10:
        state = d[0] & 7
        return {"label": "Samsung SmartTag", "state": AWAY if state in (2, 3) else NEAR,
                "basis": f"service data FD5A, state {state}"}
    for key in ("feed", "feec"):
        if _data(device, "service_data", key):
            return {"label": "Tile tracker", "state": UNKNOWN, "basis": f"service data {key.upper()}"}
    return None


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


class Watch:
    """How long each tracker address has been heard here. In memory only."""

    def __init__(self):
        self.seen = {}

    def clear(self):
        self.seen = {}

    def feed(self, snap):
        now = snap.get("t") if isinstance(snap, dict) else None
        if not _number(now):
            return
        for device in snap.get("devices") or []:
            found = read(device)
            addr = str(device.get("addr") or "").lower() if found else ""
            when = device.get("last") if found else None
            if not addr or not _number(when) or when > now + 5:
                continue
            row = self.seen.get(addr)
            if row is not None and when == row["last"]:
                continue
            if row is None or when - row["last"] > GAP_SECONDS or when < row["first"]:
                row = self.seen[addr] = {"addr": addr, "first": when, "away_since": None, "minutes": set()}
            row.update(found, last=when, rssi=device.get("rssi") if _number(device.get("rssi")) else None)
            if found["state"] != AWAY:      # only the time spent away counts towards staying near
                row["away_since"], row["minutes"] = None, set()
                continue
            if row["away_since"] is None:
                row["away_since"] = when
            row["minutes"].add(int(when // 60))
        for addr in [a for a, r in self.seen.items() if now - r["last"] > GAP_SECONDS]:
            del self.seen[addr]
        if len(self.seen) > MAX_WATCHED:
            newest = sorted(self.seen.values(), key=lambda r: r["last"], reverse=True)[:MAX_WATCHED]
            self.seen = {r["addr"]: r for r in newest}

    def rows(self, now, mine=lambda addr: False):
        """What to show, the ones that stayed first. `mine` leaves out trackers marked as your own."""
        out = []
        for row in self.seen.values():
            if mine(row["addr"]):
                continue
            seconds = row["last"] - row["away_since"] if row["away_since"] is not None else 0
            here = now - row["last"] <= HERE_SECONDS
            out.append({**row, "here": here, "seconds": seconds,
                        "stayed": here and seconds >= STAY_SECONDS and len(row["minutes"]) >= MIN_HEARD})
        order = {AWAY: 0, UNKNOWN: 1, NEAR: 2}
        rank = [(not r["stayed"], order[r["state"]], -r["seconds"], r["addr"]) for r in out]
        return [row for _, row in sorted(zip(rank, out), key=lambda pair: pair[0])]


def near_text(row):
    if row["state"] != AWAY:
        return "-"
    minutes = int(row["seconds"] // 60)
    if not row["here"]:
        return "Not heard now"
    return f"Stayed near for {minutes} min" if row["stayed"] else f"{minutes} min so far"


def summary(rows):
    stayed, away = sum(r["stayed"] for r in rows), sum(r["state"] == AWAY and r["here"] for r in rows)
    if stayed:
        return f"{stayed} tracker{'s' if stayed != 1 else ''} away from {'their' if stayed != 1 else 'its'} owner " \
               f"stayed near you for {STAY_SECONDS // 60} minutes or more. Worth a look."
    if away:
        return (f"{away} tracker{'s' if away != 1 else ''} away from {'their' if away != 1 else 'its'} owner heard "
                f"now. Keep the scan on for {STAY_SECONDS // 60} minutes to see whether any stays.")
    return "No tracker that says it is away from its owner is heard now."
