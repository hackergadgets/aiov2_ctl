# SPDX-License-Identifier: MIT
# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Extra motion sources and states for the Sense view, designed to plug into sense.py and sense_dsp.py.

Ported and adapted from Spectral's share/motion.py:
  * level-shift test: the median of the last 3 s against the previous 10 s, a step of 2 dB or more reads as
    someone stopped in the path, which band power alone misses (#496);
  * three-step sensitivity (high/normal/low) mapped onto our MOTION_ON_DB/MOTION_OFF_DB lines (#496);
  * BLE RSSI of steadily heard devices fed in as extra links, so SharedSense's agreement covers Bluetooth, with
    carried devices left out (#497);
  * a kit-moved state from gpsd fixes and, where fitted, the accelerometer, a settle test when there is no fix,
    and a relearn of every link that keeps their readings instead of restarting the engine (#498).

Receive only: nothing here sends anything. Device addresses stay in memory; only a short suffix is shown.
Pure logic plus numpy and the standard library; the accelerometer is read from sysfs (IIO) when present.
"""
import glob
import json
import os
import statistics
import time

from . import sense_dsp as dsp

# -- #496: sensitivity and the level-shift test --------------------------------------------------------------------
SENS = {"high": 0.8, "normal": 1.2, "low": 1.8}           # Spectral's multipliers; normal is the reference
ENGINE_NAME = {"high": "High", "normal": "Medium", "low": "Low"}   # the names sense.SENSITIVITY uses
SHORT, REF = 3.0, 10.0                                     # the window judged, and the level it is compared with
SHIFT_MIN_DB = 2.0


def gate_lines(sens="normal"):
    """(on, off) dB lines for a three-step sensitivity: our tuned lines scaled by Spectral's step, normal unchanged."""
    k = SENS.get(sens, SENS["normal"]) / SENS["normal"]
    return dsp.MOTION_ON_DB * k, dsp.MOTION_OFF_DB * k


def gate_offset(sens="normal"):
    """The same step as a dB offset for sense.Engine (which adds one offset to both lines)."""
    return gate_lines(sens)[0] - dsp.MOTION_ON_DB


def level_shift(times, values, now, short=SHORT, ref=REF, min_db=SHIFT_MIN_DB, spread=None):
    """(shift dB, score) for one link. shift is |median(last `short` s) - median(the `ref` s before)|; 0.0 below
    min_db or without enough readings. score is Spectral's z: shift / (2 * still-time spread) - 1, never below 0,
    with spread the link's quiet wobble in dB (default 1.0)."""
    s = [v for t, v in zip(times, values) if v is not None and 0 <= now - t <= short]
    r = [v for t, v in zip(times, values) if v is not None and short < now - t <= short + ref]
    if len(s) < 3 or len(r) < max(6, len(s)):
        return 0.0, 0.0
    shift = abs(statistics.median(s) - statistics.median(r))
    if shift < min_db:
        return 0.0, 0.0
    base = max(0.35, spread if spread else 1.0)
    return shift, max(0.0, shift / (2 * base) - 1)


def link_shift(link, now, sens="normal"):
    """level_shift() on a sense_dsp.LinkSense, scaled by sensitivity: >= 1.0 reads as presence."""
    # Measure quiet spread before the step, never across the change itself.
    reference = [v for t, v in zip(link.times, link.values)
                 if v is not None and SHORT < now - t <= SHORT + REF]
    # A step gradually enters the reference window. Use the median absolute
    # deviation so its leading edge cannot suppress the four-second hold.
    spread = None
    if len(reference) >= 6:
        centre = statistics.median(reference)
        spread = max(0.35, 1.4826 * statistics.median(abs(v - centre) for v in reference))
    shift, z = level_shift(link.times, link.values, now, spread=spread)
    return shift, z / SENS.get(sens, SENS["normal"])


def _pstdev_tail(values, n):
    v = [x for x in values[-n:] if x is not None]
    return statistics.pstdev(v) if len(v) >= 2 else 0.0


# -- #497: Bluetooth beacons as extra links ------------------------------------------------------------------------
BLE_STEADY_S, BLE_MIN_POINTS, BLE_QUIET_S = 90.0, 40, 60.0
BLE_MAX_DEVICES = 400
CARRIED_SLOPE = 0.25         # dB a second, sustained over the last 30 s: the device is moving with someone
CARRIED_RANGE = 18.0         # dB: a range this wide in 30 s is a carried phone, not a still beacon wobbling
BLE_NATIVE = 0.5             # BtScan emits a snapshot every two seconds: LinkSense uses its slow band


def short_id(addr):
    """As the radar names its dots: the last two bytes, no colons."""
    return str(addr)[-5:].replace(":", "")


def carried(times, values, now, span=30.0):
    """True when a device's own RSSI implies it is being carried: a steady trend or a very wide swing."""
    pts = [(t, v) for t, v in zip(times, values) if now - t <= span]
    if len(pts) < 8:
        return False
    vs = [v for _t, v in pts]
    if max(vs) - min(vs) >= CARRIED_RANGE:
        return True
    ts = [t for t, _v in pts]
    mt, mv = statistics.mean(ts), statistics.mean(vs)
    den = sum((t - mt) ** 2 for t in ts)
    slope = sum((t - mt) * (v - mv) for t, v in pts) / den if den else 0.0
    return ts[-1] - ts[0] >= span / 2 and abs(slope) >= CARRIED_SLOPE


class BleLinks:
    """Collects beacon RSSI from the tracker scanner (no second listener) and feeds steady devices to sense.Engine
    as links named 'ble:<suffix>'. A device is steady once heard for 90 s with 40 readings; it is dropped when quiet
    for 60 s or when it looks carried."""

    PREFIX = "ble:"

    def __init__(self):
        self.seen = {}           # addr -> [times, values]
        self.fed = {}            # addr -> index of the next reading to hand over

    def beacon(self, addr, rssi, t=None):
        if rssi is None:
            return
        t = time.time() if t is None else t
        got = self.seen.get(addr)
        if got is None:
            if len(self.seen) >= BLE_MAX_DEVICES:
                return
            got = self.seen[addr] = [[], []]
        got[0].append(t)
        got[1].append(float(rssi))
        cut = t - 180.0
        while got[0] and got[0][0] < cut:
            got[0].pop(0)
            got[1].pop(0)
            self.fed[addr] = max(0, self.fed.get(addr, 0) - 1)

    def steady(self, now):
        """{addr: (times, values)} for devices that count as links now."""
        out = {}
        for addr, (ts, vs) in self.seen.items():
            if len(ts) < BLE_MIN_POINTS or ts[-1] - ts[0] < BLE_STEADY_S or now - ts[-1] > BLE_QUIET_S:
                continue
            if carried(ts, vs, now):
                continue
            out[addr] = (ts, vs)
        return out

    def feed(self, engine, now):
        """Hand new readings of steady devices to engine.add() and drop links that stopped counting. Returns the
        link names now fed."""
        for addr in [a for a, (ts, _v) in self.seen.items() if not ts or now - ts[-1] > BLE_QUIET_S]:
            self.seen.pop(addr, None)
            self.fed.pop(addr, None)
        keep = self.steady(now)
        names = set()
        for addr, (ts, vs) in keep.items():
            name = self.PREFIX + short_id(addr)
            names.add(name)
            start = self.fed.get(addr, 0)
            for t, v in zip(ts[start:], vs[start:]):
                engine.add(name, t, v, BLE_NATIVE)
            self.fed[addr] = len(ts)
        for name in [n for n in engine.links if n.startswith(self.PREFIX) and n not in names]:
            engine.links.pop(name, None)
        for addr in [a for a in self.fed if a not in keep]:
            self.fed[addr] = 0                      # if it counts again later it is handed over afresh
        return names


# -- #498: the kit itself moving -----------------------------------------------------------------------------------
KIT_WALK, KIT_WALK_MIN, KIT_FAST = 0.9, 0.6, 2.0
KIT_STOP, KIT_STOP_MAX, KIT_LOST = 0.45, 1.0, 20.0
SETTLE_DB, SETTLE_PART, SETTLE_MIN = 4.0, 0.75, 4
ACCEL_MOVING_G, ACCEL_STILL_S = 0.06, 5.0     # spread of |a| in g over a second; still once quiet this long


def parse_tpv(line):
    """(mode, speed m/s, speed error or None, time) from one gpsd JSON line, or None when it is not a TPV report."""
    try:
        d = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(d, dict) or d.get("class") != "TPV":
        return None
    sp = d.get("speed")
    return int(d.get("mode") or 0), (float(sp) if isinstance(sp, (int, float)) else None), \
        (float(d["eps"]) if isinstance(d.get("eps"), (int, float)) else None), d.get("time")


def kit_judge(fixes, now, moving):
    """Spectral's GPS rule. fixes: [(t, mode, speed, eps)]. Returns ('moving' | 'still', speed) with a fix in the
    last 10 s, else (None, None). Reports are taken a second at a time (median), a fix's speed error counts half
    against it, moving needs 5 seconds averaging a walk (none of the last 3 slow) or 2 with the last clearly fast;
    still again needs 8 averaging a shuffle, none fast."""
    g = [x for x in fixes if now - x[0] <= 15 and x[1] >= 2 and x[2] is not None]
    if not g or now - g[-1][0] > 10:
        return None, None
    secs = []
    for t, _m, v, e in g:
        if not secs or t - secs[-1][0] >= 0.9:
            secs.append([t, [], []])
        secs[-1][1].append(v)
        if e is not None:
            secs[-1][2].append(e)
    sp = [max(0.0, statistics.median(v) - statistics.median(e) / 2) if e else statistics.median(v) for _t, v, e in secs]
    speed = statistics.median([x[2] for x in g if g[-1][0] - x[0] < 1.0])
    if not moving:
        go = (len(sp) >= 2 and sp[-1] >= KIT_FAST and sp[-2] >= KIT_WALK_MIN) or \
            (len(sp) >= 5 and statistics.mean(sp[-5:]) >= KIT_WALK and min(sp[-3:]) >= KIT_WALK_MIN)
        return ("moving" if go else "still"), speed
    stop = len(sp) >= 8 and statistics.mean(sp[-8:]) < KIT_STOP and max(sp[-8:]) < KIT_STOP_MAX
    return ("still" if stop else "moving"), speed


def accel_moving(samples, now, span=1.0):
    """True / False from accelerometer samples [(t, |a| in g)] over the last second, None without enough."""
    a = [g for t, g in samples if now - t <= span]
    if len(a) < 5:
        return None
    return statistics.pstdev(a) >= ACCEL_MOVING_G


def read_accel(root="/sys/bus/iio/devices"):
    """|a| in g from the first IIO accelerometer under root, or None when none is fitted (most uConsoles)."""
    for dev in sorted(glob.glob(os.path.join(root, "iio:device*"))):
        try:
            axes = []
            for ax in "xyz":
                with open(os.path.join(dev, "in_accel_%s_raw" % ax)) as f:
                    axes.append(float(f.read().strip()))
            scale = 1.0
            sp = os.path.join(dev, "in_accel_scale")
            if os.path.exists(sp):
                with open(sp) as f:
                    scale = float(f.read().strip())
        except (OSError, ValueError):
            continue
        return (sum((v * scale) ** 2 for v in axes) ** 0.5) / 9.80665
    return None


def settled_elsewhere(before, after, db=SETTLE_DB, part=SETTLE_PART, least=SETTLE_MIN):
    """No fix: after a movement, did nearly every steady signal settle clearly away from where it was? before and
    after are {link: median level}. True means the kit itself probably moved."""
    both = [k for k in before if k in after]
    shifted = [k for k in both if abs(after[k] - before[k]) >= db]
    return len(both) >= least and len(shifted) >= part * len(both)


def link_levels(links, now, a, b, least=8):
    """{name: median level between a and b seconds ago} for LinkSense-like objects with enough readings."""
    out = {}
    for name, link in links.items():
        v = [x for t, x in zip(link.times, link.values) if x is not None and a <= now - t <= b]
        if len(v) >= least:
            out[name] = statistics.median(v)
    return out


def relearn(engine, now):
    """Learn the room again without throwing the readings away: every link's quiet level and the shared baseline
    are cleared and the engine goes back to calibrating from now. Gates are rebuilt when learning ends."""
    for link in engine.links.values():
        link.floor, link.smooth, link.powers, link.quiet, link.db = None, None, [], [], 0.0
    engine.shared = dsp.SharedSense()
    engine.sharp = dsp.SharpChange()
    engine.state, engine.started, engine.db, engine.fusion = "calibrating", now, 0.0, None


class KitMotion:
    """The kit-moved state. Feed gps_fix() and accel(), call update(engine, now) after engine.step(now).

    state: 'moving' (carried: the Sense card and room3d should show 'kit moving' and not light bars), 'still'
    (a fix or the accelerometer says so) or 'unknown'. When a move ends, or the settle test says the kit moved
    without a fix, the engine is relearnt via relearn()."""

    def __init__(self):
        self.fixes, self.acc = [], []
        self.state, self.since, self.speed = "unknown", None, None
        self.acc_last_move = None
        self.before, self.check_at = None, 0.0
        self.relearns = 0

    def gps_fix(self, mode, speed, eps=None, t=None):
        t = time.time() if t is None else t
        self.fixes = [x for x in self.fixes if t - x[0] <= 20] + [(t, mode, speed, eps)]

    def accel(self, g, t=None):
        if g is None:
            return
        t = time.time() if t is None else t
        self.acc = [x for x in self.acc if t - x[0] <= 3] + [(t, g)]
        if accel_moving(self.acc, t):
            self.acc_last_move = t

    def _judge(self, now):
        moving = self.state == "moving"
        acc = accel_moving(self.acc, now)
        gps, self.speed = kit_judge(self.fixes, now, moving)
        if not moving:
            if acc or gps == "moving":
                return "moving"
            return "still" if (gps == "still" or acc is False) else "unknown"
        acc_still = acc is False and now - (self.acc_last_move if self.acc_last_move is not None else self.since) >= ACCEL_STILL_S
        if (gps == "still" and not acc) or (gps is None and acc_still):
            return "still"
        if gps is None and acc is None:
            last = max([x[0] for x in self.fixes if x[1] >= 2] or [self.since or now])
            if now - last > KIT_LOST:
                return "unknown"
        return "moving"

    def update(self, engine, now, events=()):
        return self.observe(engine, now) + self.settle(engine, now, events)

    def observe(self, engine, now):
        """Returns the events this added: 'kit_moving', 'kit_still', 'kit_moved' (settle test), 'relearn'."""
        out = []
        new = self._judge(now)
        if new == "moving" and self.state != "moving":
            self.state, self.since = "moving", now
            self.before, self.check_at = None, 0.0
            out.append("kit_moving")
        elif self.state == "moving" and new != "moving":
            self.state, self.since = new, now
            relearn(engine, now)
            self.relearns += 1
            out += ["kit_still", "relearn"]
        elif self.state != "moving":
            self.state = new
        return out

    def settle(self, engine, now, events):
        """Check a completed movement against stable links only when GPS is absent."""
        out = []
        has_fix = kit_judge(self.fixes, now, False)[0] is not None
        if has_fix or self.state == "moving":
            self.before, self.check_at = None, 0.0
            return out
        if "movement_start" in events:
            self.check_at = 0.0
            self.before = link_levels(engine.links, now, 3, 33)
        elif "movement_end" in events and isinstance(self.before, dict):
            self.check_at = now + 10
        elif self.check_at and now >= self.check_at:
            if settled_elsewhere(self.before or {}, link_levels(engine.links, now, 0, 8)):
                relearn(engine, now)
                self.relearns += 1
                out += ["kit_moved", "relearn"]
            self.before, self.check_at = None, 0.0
        return out

    def label(self):
        """For the Sense card and room3d: 'kit moving' when carried, else None."""
        return "kit moving" if self.state == "moving" else None
