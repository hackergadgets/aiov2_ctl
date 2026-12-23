"""
The Survey page: what the internal Wi-Fi radio hears around you, passively.

It runs `aiov2_ctl --wifi-survey` (root through an exact sudoers rule, monitor mode on wlan1, hops channels, never
transmits, always restores the radio) and shows access points, stations, probing devices, deauthentication bursts
(detection only) and how busy each channel is. Optionally it saves a capture (data frame payloads cut off) and keeps
a wardriving log: each network with the best position it was heard from, exported as a WiGLE CSV. Everything it
saves is private (mode 600).
The Survey log subtab is the wardrive screen on top of that same survey: start and stop the walk, see whether there
is a GPS fix (with none it says "no fix — writing nothing", because a row with no position is the point of the
file), how many networks are written, and open the logs in the Files tab. A walk keeps running in the background
when you leave the page, so it is stopped from here.
The helpers at the top are pure so they can be tested without a radio or a screen.
"""
import csv
import json
import math
import os
import time

from ops_agent import wardrive16
from ops_agent.persistence import atomic_write_text, sync_directory

from . import drones_view, flock_view, position, registry, sense

BANDS = (("all", "2.4 and 5 GHz"), ("2g", "2.4 GHz only"), ("5g", "5 GHz only"))
SECONDS = 3600
WIGLE_HEADER = ("WigleWifi-1.4,appRelease=uConsole-Ops,model=uConsole,release=1,device=uConsole,"
                "display=,board=,brand=ClockworkPi")
WIGLE_COLUMNS = ("MAC", "SSID", "AuthMode", "FirstSeen", "Channel", "RSSI", "CurrentLatitude", "CurrentLongitude",
                 "AltitudeMeters", "AccuracyMeters", "Type")
ALERT_EVERY = 60.0                       # one alert per access point a minute at most
REGISTRY_DEDUPE_SECONDS = 300.0          # one registry notice per (kind, BSSID) at most, so a repeat is not a stream


def registry_recently_told(told, event, now, window=REGISTRY_DEDUPE_SECONDS):
    """True (and records the time) when a registry event of this kind and BSSID has not been announced within
    the window; False to suppress a continuing event so it is one notice, not a stream. `told` is a dict kept
    by the caller."""
    key = (event.get("kind"), event.get("bssid", ""))
    last = told.get(key)
    if last is not None and (now - last) < window:
        return False
    told[key] = now
    if len(told) > 512:
        for k, t in list(told.items()):
            if now - t >= window:
                del told[k]
    return True


def survey_args(band="all", pcap=False):
    """The aiov2_ctl command, in exactly the form the sudoers rule allows."""
    if band not in dict(BANDS):
        band = "all"
    args = ["sudo", "-n", "aiov2_ctl", "--wifi-survey", "--iface", sense.AIR_IFACE, "--band", band, "--seconds", str(SECONDS)]
    return args + (["--pcap"] if pcap else []) + ["--json"]


def parse_snapshot(line):
    """One survey snapshot from the listener, or None for anything else."""
    try:
        snap = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(snap, dict) or not isinstance(snap.get("aps"), list) or not isinstance(snap.get("t"), (int, float)):
        return None
    for key in ("stations", "probes", "deauth", "remote_id"):
        if not isinstance(snap.get(key, []), list):
            return None
    if not isinstance(snap.get("channels", {}), dict):
        return None
    return snap


def ago(now, then):
    s = max(0, int(now - then))
    return f"{s}s" if s < 90 else f"{s // 60}m"


def dbm_text(value):
    """'-50 dBm', or '-' when there is no reading yet (None, not just a missing key)."""
    return f"{value:.0f} dBm" if value is not None else "-"


def ap_rows(snap, now=None):
    now = snap["t"] if now is None else now
    return [{**({"last": a["last"]} if "last" in a else {}), "ssid": a.get("ssid") or "<hidden>", "bssid": a.get("bssid", ""), "channel": str(a.get("channel") or "-"),
             "security": a.get("security", ""), "signal": dbm_text(a.get("rssi")), "seen": ago(now, a.get("last", now))}
            for a in snap["aps"]]


def row_of(rows, bssid):
    """Where an access point is in the table now, or -1. The table is refilled every second and rows move, so
    the one the user picked is remembered by its address, not by where it was."""
    return next((i for i, r in enumerate(rows or []) if bssid and r.get("bssid") == bssid), -1)


def sense_offer(row, available, levels):
    """What "Sense this network" would do for a picked access point row: ((bssid, channel) or None, what to say).
    None means the button is not offered, and the words say why. `available` and `levels` are the same two
    facts Sense itself checks before it listens (is the radio there, is it busy being connected)."""
    if not row:
        return None, ""
    name = row.get("ssid") if row.get("ssid") not in (None, "", "<hidden>") else (row.get("bssid") or "this network")
    channel = row.get("channel")
    if not sense.MAC_RE.match(str(row.get("bssid") or "").lower()):
        return None, "This row has no address to listen for."
    if not str(channel or "").isdigit():
        return None, f"The channel of {name} is not known yet, so Sense cannot be pointed at it."
    target = sense.air_target(row.get("bssid"), channel)
    if target is None:
        return None, f"Sense cannot listen on channel {channel}, so it cannot watch {name}."
    blocked = sense.air_blocker(available, levels)
    if blocked:
        return None, " ".join(blocked)
    return target, (f"Stops the survey and watches the signal of {name} on channel {target[1]} in Sense. "
                    "Nothing is sent.")


AIR_KEEP = 600.0                         # how long a device heard on the air stays matched to a wired host


def air_devices(snap, known=None):
    """{mac: {'network', 'rssi', 'last'}} for the devices in a snapshot that are using a network, added to what
    was already known. This is what lets the Network page say which of its hosts is on Wi-Fi and how strongly it
    is heard. Devices only probing are left out: they are not on a network to be matched with."""
    out = dict(known or {})
    names = {a.get("bssid"): (a.get("ssid") or a.get("bssid", "")) for a in snap.get("aps", [])}
    for s in snap.get("stations", []):
        mac = (s.get("mac") or "").lower()
        if mac:
            out[mac] = {"network": names.get(s.get("bssid"), s.get("bssid", "")), "rssi": s.get("rssi"),
                        "last": s.get("last", snap.get("t", 0.0))}
    return out


def device_label(mac, hosts):
    """A device's address, with the name or IP address the Network page knows it by, if it knows it."""
    host = (hosts or {}).get((mac or "").lower())
    known_as = (host or {}).get("name") or (host or {}).get("ip")
    return f"{known_as}  ({mac})" if known_as else mac


def station_rows(snap, now=None, hosts=None):
    """Every device heard: those seen using a network, then those only heard probing for one. With `hosts`
    ({mac: {'ip', 'name'}} from the Network page) a device that is also a known host is shown by that name."""
    now = snap["t"] if now is None else now
    names = {a.get("bssid"): (a.get("ssid") or a.get("bssid", "")) for a in snap["aps"]}
    rows = [{"mac": device_label(s.get("mac", ""), hosts), "network": names.get(s.get("bssid"), s.get("bssid", "")),
             "signal": dbm_text(s.get("rssi")), "frames": str(s.get("frames", 0)), "seen": ago(now, s.get("last", now))}
            for s in snap.get("stations", [])]
    known = {s.get("mac", "") for s in snap.get("stations", [])}
    for p in snap.get("probes", []):
        if p.get("mac") in known:
            continue
        asked = ", ".join(p.get("ssids", []))
        rows.append({"mac": p.get("mac", ""), "network": ("probing for " + asked) if asked else "probing (no network named)",
                     "signal": dbm_text(p.get("rssi")), "frames": str(p.get("count", 0)),
                     "seen": ago(now, p.get("last", now))})
    return rows


def probe_rows(snap):
    return [{"mac": p.get("mac", ""), "looking": ", ".join(p.get("ssids", [])) or "(any network)",
             "count": str(p.get("count", 0)), "signal": f"{p.get('rssi', 0):.0f} dBm"} for p in snap.get("probes", [])]


def channel_shares(snap):
    """[(channel, share 0..1 of the busiest)] in channel order, for the bars.

    The share is of frames per second of listening when the listener reports it, so a channel listened to for
    longer does not look busier. A channel it reports as not listened to has share None (no bar), not zero. An
    older listener without listening times is shown by raw frame counts, as before."""
    chans = {int(c): v for c, v in snap.get("channels", {}).items() if str(c).isdigit() and isinstance(v, dict)}
    rate = {}
    for c, v in chans.items():
        if "seconds" in v:
            rate[c] = v.get("per_second")
        else:
            rate[c] = v.get("frames", 0)
    top = max((r for r in rate.values() if r is not None), default=0)
    return [(c, None if r is None else (r / top if top else 0.0)) for c, r in sorted(rate.items())]


def summary(snap):
    deauth = snap.get("deauth", [])
    text = f"{len(snap['aps'])} access points, {len(station_rows(snap))} devices"
    return text + (f". {len(deauth)} deauthentication burst{'s' if len(deauth) != 1 else ''} now." if deauth else ".")


def deauth_alerts(snap, last_alert, now):
    """[(bssid, text)] for bursts not already announced in the last minute; updates last_alert."""
    names = {a.get("bssid"): a.get("ssid") for a in snap["aps"]}
    out = []
    for d in snap.get("deauth", []):
        b = d.get("bssid", "")
        if now - last_alert.get(b, -1e9) >= ALERT_EVERY:
            last_alert[b] = now
            out.append((b, f"{d.get('frames', 0)} deauthentication frames in a few seconds on "
                           f"{names.get(b) or b}. Someone may be knocking devices off it."))
    return out


def wigle_auth(security):
    """WiGLE's bracketed capability string for our security word. One table, shared with the
    wardrive16 backend, so the Survey export and the shared logger always agree on AuthMode."""
    return wardrive16.auth_from_security(security)


def good_fix(tpv):
    """True when a gpsd TPV is a usable fix. Shares wardrive16's one fix test so the GUI and the
    shared logger accept and reject exactly the same readings."""
    return wardrive16.fix_of(tpv) is not None


HEARD_NOW = 6.0                      # a sighting older than this was not heard "here"


def heard_now(item, snap_time, window=HEARD_NOW):
    """True when this network or device was heard in the last few seconds of its snapshot. A snapshot lists
    everything heard since the scan began; stamping all of it with the current position put things heard
    streets ago at the spot where the GPS happened to get its fix. With no time to go by, it counts as now."""
    last = item.get("last")
    if not isinstance(last, (int, float)) or not isinstance(snap_time, (int, float)):
        return True
    return snap_time - last <= window


RECOVERY_VERSION = 1
CHECKPOINT_EVERY = 15                     # seconds between rolling recovery checkpoints while logging a walk
# The numbers csv_text needs from every stored network. Altitude and accuracy are kept honest: a value when the
# fix really gave one, None when it did not, so they are not required here but are checked below when present.
_RECOVERY_NUMS = ("first", "rssi", "lat", "lon")
_RECOVERY_OPT = ("best", "alt", "acc")


def captures_dir(directory=None):
    """Where wardrive logs and their recovery checkpoint live, private (mode 700). The same
    directory the wardrive16 backend uses, so the GUI and the CLI write their walks side by side."""
    return wardrive16.captures_dir(directory)


def _num(v):
    """A real, finite number (not a bool, not NaN or infinity)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _net_ok(v):
    """True when a stored network has the numbers csv_text needs, so a checkpoint read back cannot crash the
    export of what a crashed walk gathered. Altitude and accuracy may be absent or None (unknown), but a value
    that is there must be a real number."""
    if not isinstance(v, dict):
        return False
    try:
        if any(not _num(v.get(k)) for k in _RECOVERY_NUMS):
            return False
        if any(v.get(k) is not None and not _num(v.get(k)) for k in _RECOVERY_OPT):
            return False
    except OverflowError:  # A JSON integer can exceed the range of math.isfinite.
        return False
    if not (-90 <= v["lat"] <= 90 and -180 <= v["lon"] <= 180):
        return False
    if not all(0 <= v[k] < 253402300800 for k in ("first", "best") if v.get(k) is not None):
        return False
    return all(k in v for k in ("ssid", "auth", "channel"))


def fix_altitude(tpv):
    """The altitude of a fix in metres, or None when the receiver did not give a real one. Kept honest rather
    than filled with a zero that would read as sea level."""
    alt = (tpv or {}).get("alt")
    return float(alt) if _num(alt) else None


def fix_accuracy(tpv):
    """The horizontal accuracy of a fix in metres (the worse of the two error estimates), or None when neither
    was given. Kept honest rather than filled with a fixed figure the fix never claimed."""
    err = max((tpv or {}).get("epx") or 0, (tpv or {}).get("epy") or 0)
    return float(err) if _num(err) and err > 0 else None


def net_fields(ssid, auth, channel, rssi, tpv, now, first, type="WIFI"):
    """One stored network at the position it was just heard strongest. `first` is when it was first heard (kept
    as metadata); `best` is the strongest-observation time this call records, the one that belongs with the
    stored position. Altitude and accuracy are the fix's own or None."""
    return {"ssid": ssid, "auth": auth, "type": type, "channel": channel, "rssi": rssi,
            "first": first, "best": now, "lat": tpv["lat"], "lon": tpv["lon"],
            "alt": fix_altitude(tpv), "acc": fix_accuracy(tpv)}


def heard_extras(rcoi=None, mfgr=None):
    """The two WiGLE 1.6 columns only some senders fill, holding just what was really heard: a Passpoint network's
    roaming consortium identifiers, or the company number in a Bluetooth advertisement."""
    out = {}
    if wardrive16.rcoi_text(rcoi):
        out["rcoi"] = wardrive16.rcoi_text(rcoi)
    if type(mfgr) is int and 0 <= mfgr <= 0xFFFF:
        out["mfgr"] = mfgr
    return out


def keep_heard(nets, addr, known, extras, stored):
    """Store one sighting: `stored` when it is the strongest yet (None otherwise), with whatever extras were heard
    now or before, as a weaker frame can be the one that carried them."""
    if stored is not None:
        nets[addr] = {**stored, **heard_extras((known or {}).get("rcoi"), (known or {}).get("mfgr")), **extras}
    else:
        known.update(extras)


def wigle_row(addr, n):
    """One WiGLE CSV row for a stored network. FirstSeen carries the strongest-observation time, the one that
    goes with the stored (strongest) position, not the earlier first-heard time. An unknown altitude or accuracy
    is left blank rather than filled with a made-up figure."""
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(n.get("best", n.get("first"))))
    alt = f"{n['alt']:.1f}" if _num(n.get("alt")) else ""
    acc = f"{n['acc']:.1f}" if _num(n.get("acc")) else ""
    return [addr.upper(), n["ssid"], n["auth"], when, n["channel"], int(round(n["rssi"])),
            f"{n['lat']:.6f}", f"{n['lon']:.6f}", alt, acc, n.get("type", "WIFI")]


def _shared_survey(nets):
    """Project the networks heard on this walk onto the shared ops_agent.wardrive16 backend, so the
    saved file is the one WigleWifi-1.6 log the CLI (`aiov2_ctl --wardrive`) writes too: the same
    logger, the same columns (Channel and Frequency so 6 GHz is never read as 5 GHz), the same
    private staged write. Each network becomes one placed device at the position it was strongest."""
    survey = wardrive16.Survey()
    for addr, n in sorted(nets.items(), key=lambda kv: kv[1]["first"]):
        key = addr.lower()
        wifi = n.get("type", "WIFI") == "WIFI"
        freq = wardrive16.frequency_of(n.get("channel")) if wifi else None
        when = n.get("best", n.get("first"))
        dev = {"a": key, "k": "wifi" if wifi else "ble", "n": n.get("ssid", ""),
               "f": int(freq) if freq else None, "r": float(n["rssi"]), "first": n.get("first"),
               "last": when, "rows": 1, "best": (round(n["lat"], 6), round(n["lon"], 6)),
               "best_r": float(n["rssi"]), "at": (n["lat"], n["lon"]), "auth": n.get("auth") or "",
               "rcoi": n.get("rcoi") or "", "mfgr": n.get("mfgr")}
        survey.devs[key] = dev
        fix = {"lat": n["lat"], "lon": n["lon"], "alt": n.get("alt"), "acc": n.get("acc")}
        survey.rows.append(wardrive16.row(dev, fix, when))
    return survey


class WigleLog:
    """Networks heard while the GPS had a fix, each kept with the position where it was strongest.

    The in-memory store and its rolling recovery checkpoint stay in this simple one-row-per-network
    shape so a walk a crash cut short is always recoverable; the export, though, goes through the one
    shared ops_agent.wardrive16 writer (see save) so the GUI and the CLI leave the same WiGLE file."""
    prefix = "wardrive"                  # the start of the saved file's name

    def __init__(self):
        self.nets = {}
        self.recovery_skipped = 0

    # ---- surviving a crash mid-walk
    def state(self):
        """The log as a plain dict that can be written out and read back: enough to rebuild it and export the
        same WiGLE CSV after a crash or a flat battery."""
        return {"kind": self.prefix, "v": RECOVERY_VERSION, "nets": self.nets}

    @classmethod
    def from_state(cls, state):
        """Rebuild a log from state(). None when the data is not one of ours or holds no usable network, so a
        stray or half-written file is quietly ignored rather than trusted."""
        if not isinstance(state, dict) or state.get("kind") != cls.prefix:
            return None
        nets = state.get("nets")
        if not isinstance(nets, dict):
            return None
        good = {}
        for k, v in nets.items():
            if not (isinstance(k, str) and _net_ok(v)):
                continue
            v = dict(v)
            if not _num(v.get("best")):            # an older checkpoint, before the strongest time was stored
                v["best"] = v["first"]
            extras = heard_extras(v.pop("rcoi", None), v.pop("mfgr", None))
            v.update(extras)
            good[k] = v
        if not good:
            return None
        log = cls()
        log.nets = good
        log.recovery_skipped = len(nets) - len(good)
        return log

    @classmethod
    def recovery_path(cls, directory=None):
        """The one private file this kind of log checkpoints to. Hidden so it does not look like a saved walk."""
        return os.path.join(captures_dir(directory), f".{cls.prefix}-recovery.json")

    def checkpoint(self, directory=None, path=None):
        """Overwrite the recovery checkpoint with the log as it stands, in place (a temp file then an atomic
        replace, so a crash during the write never leaves half a file). Best effort: returns the path, or None
        when there was nothing to keep or it could not be written. Never raises: a checkpoint that fails is not
        a reason to stop a walk."""
        if not self.nets:
            return None
        try:
            # Never replace the last private copy with records we cannot read back.
            if not all(isinstance(k, str) and _net_ok(v) for k, v in self.nets.items()):
                return None
            path = path or self.recovery_path(directory)
            raw = json.dumps(self.state(), separators=(",", ":"), allow_nan=False)
            atomic_write_text(path, raw, mode=0o600)
            return path
        except (OSError, ValueError, TypeError, RecursionError):
            return None

    @classmethod
    def recover(cls, directory=None, path=None):
        """The log left behind by a walk that did not finish, read back from its checkpoint, or None when there
        is no checkpoint, it cannot be read, or it is not ours."""
        try:
            path = path or cls.recovery_path(directory)
            with open(path) as f:
                state = json.load(f)
        except (OSError, ValueError, RecursionError):
            return None
        return cls.from_state(state)

    @classmethod
    def clear_recovery(cls, directory=None, path=None):
        """Confirm removal of the private copy separately from the success of the save."""
        try:
            path = path or cls.recovery_path(directory)
            try:
                os.remove(path)
            except FileNotFoundError:
                return True
            sync_directory(os.path.dirname(path) or ".")
        except OSError:
            return False
        return True

    def add(self, snap, tpv, now=None):
        """Record the access points in a snapshot at the current position. Returns how many are new."""
        if not good_fix(tpv):
            return 0
        now = time.time() if now is None else now
        new = 0
        for a in snap["aps"]:
            bssid, rssi = a.get("bssid"), a.get("rssi")
            if not bssid or rssi is None or not heard_now(a, snap.get("t")):
                continue
            known = self.nets.get(bssid)
            if known is None:
                new += 1
            best = known is None or rssi > known["rssi"]
            keep_heard(self.nets, bssid, known, heard_extras(rcoi=a.get("rcoi")), net_fields(
                a.get("ssid", ""), wigle_auth(a.get("security", "")), a.get("channel") or "", rssi, tpv, now,
                first=known["first"] if known else now) if best else None)
        return new

    def csv_text(self):
        import io
        out = io.StringIO()
        out.write(WIGLE_HEADER + "\n")
        w = csv.writer(out, lineterminator="\n")
        w.writerow(WIGLE_COLUMNS)
        for addr, n in sorted(self.nets.items(), key=lambda kv: kv[1]["first"]):
            w.writerow(wigle_row(addr, n))
        return out.getvalue()

    def save(self, directory=None, now=None):
        """Write the log to a new private file and return its path, through the shared wardrive16
        writer so the GUI saves the same WigleWifi-1.6 file the CLI does. The file is staged in full
        and claimed under its final name in one step, so a failed save leaves no partial log. Never
        overwrites an existing file, but two saves in the same second (Save, then Stop, say) get their
        own files."""
        from . import gps_track
        directory = captures_dir(directory)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        stamp = time.strftime(self.prefix + "-%Y%m%d-%H%M%S", time.localtime(now))
        names = [os.path.join(directory, f"{stamp}{suffix}.wigle.csv")
                 for suffix in [""] + [f"-{n}" for n in range(1, 100)]]
        return gps_track.publish_new(names, _shared_survey(self.nets).csv_text())


def wardrive_status(running, walking, fix_ok, count):
    """The Survey log screen's (headline, detail, level) for its state. level is one of "off", "wait" (running
    with no fix: nothing is being written) and "good" (writing). Pure, so the screen and the tests agree."""
    nets = f"{count} network{'s' if count != 1 else ''}"
    if not walking or not running:
        detail = ("Start a walk and every network heard is written down with the place it was heard, to a private "
                  "file in Files, Survey logs. Nothing is sent and nothing is uploaded. It needs a GPS fix.")
        if count:
            detail = f"{nets} from the last walk are kept until saved. " + detail
        return ("Survey log is off.", detail, "off")
    if not fix_ok:
        return ("No fix \u2014 writing nothing",
                f"Listening and counting, but nothing is written down until there is a GPS fix. {nets} written "
                "so far. Switch the GPS rail on and wait for a fix.", "wait")
    return (f"Logging: {nets} written",
            "GPS fix: every network heard is written down with its position. It keeps running while you use "
            "other screens; stop it here.", "good")


def survey_empty_note(running, rows, kind):
    """The placeholder for an empty survey subtab: off before the survey is started, listening once it is, and
    nothing at all once rows have arrived, so a not-yet-started tab is never mistaken for a dead one. `kind`
    names what the subtab lists (access points, devices, probe requests)."""
    if rows:
        return ""
    if not running:
        return f"Survey is off. Start it to list {kind}."
    return f"Listening. No {kind} heard yet."


def build_page(win, sense_network=None):
    """The Survey page. `sense_network(bssid, channel)` is what the Wi-Fi tab gives it to hand one access point
    over to the Sense page; without it the button is never shown."""
    from PyQt6.QtCore import QItemSelectionModel, QRectF, Qt, QTimer, pyqtSlot
    from PyQt6.QtGui import QColor, QPainter
    from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
                                 QPushButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
    from .foldertabs import FolderTabWidget

    def card():
        f = QFrame()
        f.setObjectName("card")
        lay = QVBoxLayout(f)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(3)
        return f, lay

    class Bars(QWidget):
        def __init__(self):
            super().__init__()
            self.shares = []
            self.setMinimumHeight(160)

        def paintEvent(self, _):
            p = QPainter(self)
            w, h = self.width(), self.height()
            if not self.shares:
                p.setPen(QColor("#9e9e9e"))
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Nothing heard yet.")
                return
            n = len(self.shares)
            slot = w / n
            for i, (ch, share) in enumerate(self.shares):
                if share is None:                     # not listened to: no bar, and the label greyed
                    p.setPen(QColor("#6e6e6e"))
                    p.drawText(QRectF(i * slot, h - 16, slot, 16), Qt.AlignmentFlag.AlignCenter, str(ch))
                    continue
                bar = max(2.0, share * (h - 28))
                p.fillRect(QRectF(i * slot + 2, h - 18 - bar, max(2.0, slot - 4), bar), QColor("#e95420"))
                p.setPen(QColor("#b9aec6"))
                p.drawText(QRectF(i * slot, h - 16, slot, 16), Qt.AlignmentFlag.AlignCenter, str(ch))

    class PlaceholderTable(QTableWidget):
        """A subtab table that shows a centred note while it has no rows, like the Channels bars, so an empty
        tab says whether the survey is off or simply listening rather than looking broken."""

        def __init__(self, columns):
            super().__init__(0, columns)
            self._note = QLabel("", self.viewport())
            self._note.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self._note.setWordWrap(True)
            self._note.setStyleSheet("color: #9e9e9e; font-size: 12pt; background: transparent;")
            self._note.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._note.hide()

        def resizeEvent(self, e):
            super().resizeEvent(e)
            self._note.setGeometry(self.viewport().rect())

        def set_note(self, text):
            self._note.setText(text or "")
            self._note.setGeometry(self.viewport().rect())
            self._note.setVisible(bool(text) and self.rowCount() == 0)
            if text:
                self._note.raise_()

    def table(headers, stretch=0):
        t = PlaceholderTable(len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.verticalHeader().setVisible(False)
        t.verticalHeader().setDefaultSectionSize(24)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        for c in range(len(headers)):
            t.horizontalHeader().setSectionResizeMode(
                c, QHeaderView.ResizeMode.Stretch if c == stretch else QHeaderView.ResizeMode.ResizeToContents)
        return t

    def fill(t, rows, keys):
        t.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, k in enumerate(keys):
                t.setItem(r, c, QTableWidgetItem(row[k]))

    def tokens():
        from . import style
        mode = "light" if getattr(win, "theme", "dark") == "light" else "dark"
        return mode, style.TOKENS[mode], style.good_colour(mode)

    class LogScreen(QWidget):
        """The wardrive screen: start/stop a walk on the survey above, its fix state, and open logs in Files."""

        def __init__(self, page):
            super().__init__()
            self.page = page
            lay = QVBoxLayout(self)
            lay.setContentsMargins(10, 10, 10, 10)
            lay.setSpacing(8)
            self.headline = QLabel("")
            self.headline.setWordWrap(True)
            self.info = QLabel("")
            self.info.setWordWrap(True)
            keys = QHBoxLayout()
            self.go = QPushButton("Start walk")
            self.logs = QPushButton("Open logs")
            for b, slot in ((self.go, self.toggle), (self.logs, self.open_logs)):
                b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                b.clicked.connect(slot)
                keys.addWidget(b)
            keys.addStretch(1)
            self.note = QLabel("")
            self.note.setWordWrap(True)
            lay.addWidget(self.headline)
            lay.addWidget(self.info)
            lay.addLayout(keys)
            lay.addWidget(self.note)
            lay.addStretch(1)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.refresh_visible)
            self.timer.start(1000)
            self.refresh()

        @pyqtSlot()
        def refresh_visible(self):
            # Bind the timeout to the widget so Qt disconnects it on destruction.
            if self.isVisible():
                self.refresh()

        def fix_ok(self):
            try:
                return good_fix(position.current(win))
            except Exception:
                return False

        def toggle(self):
            page = self.page
            if page.walking():
                page.stop()
                if page.feed:
                    self.note.setText(page.detail.text())
                elif page.log.nets:
                    self.note.setText(page.drive_note.text())
                else:
                    self.note.setText("Walk stopped. Nothing to save.")
            else:
                page.drive.setChecked(True)
                if not page.feed and page.start() is False:
                    self.note.setText(page.drive_note.text())
                else:
                    self.note.setText("" if page.feed else (page.state.text() + " " + page.detail.text()).strip())
            self.refresh()

        def open_logs(self):
            from . import files_panel
            ok, msg = files_panel.open_folder(win, files_panel.SURVEY_KEY)
            self.note.setText("" if ok else f"{msg} The logs are in {captures_dir()}.")

        def refresh(self):
            page = self.page
            walking = page.walking()
            head, detail, level = wardrive_status(bool(page.feed), walking, self.fix_ok(), len(page.log.nets))
            self.headline.setText(head)
            self.info.setText(detail)
            self.go.setText("Stop walk" if walking else "Start walk")
            mode, t, good = tokens()
            colour = {"good": good, "wait": t["toast_warn"]}.get(level, t["text"])
            self.headline.setStyleSheet(f"font-size: 14pt; font-weight: bold; color: {colour};")
            self.info.setStyleSheet(f"color: {t['muted']};")
            self.note.setStyleSheet(f"color: {t['muted']};")

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.feed, self.log, self.last_alert, self.saved_at = None, WigleLog(), {}, 0.0
            self.last_snap = None                      # the latest whole snapshot, for the Room check (Tools)
            self._reg_told = {}                        # (kind, bssid) -> last notify time, to dedupe registry events
            self._saved_walk = None
            self.checkpointed_at = 0.0                 # last rolling recovery checkpoint while logging a walk
            # A walk that did not finish (a crash, a flat battery) leaves a recovery checkpoint. Pick it up so it
            # can be saved or exported without starting a scan again; starting one saves it first (see start()).
            recovered = WigleLog.recover()
            self.recovered = bool(recovered and recovered.nets)
            if self.recovered:
                self.log = recovered
            self.snapshot_at, self.station_labels = None, ()
            self.ap_list, self.picked = [], ""        # the rows in the access point table, and the one picked
            self.sta_ids, self.probe_ids = [], []     # raw (address, network/asked) per device/probe row, for copying
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            root = QVBoxLayout(self)
            root.setContentsMargins(4, 2, 4, 2)
            root.setSpacing(3)
            head, hl = card()
            self.state = QLabel("Survey is off.")
            self.state.setStyleSheet("font-size: 14pt; font-weight: bold;")
            self.state.setWordWrap(True)
            self.detail = QLabel("Listens to every Wi-Fi network and device around the internal radio, hopping "
                                 "channels. Nothing is sent. Needs the USB rail on and wlan1 not connected.")
            self.detail.setWordWrap(True)
            self.detail.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            self.alert = QLabel("")
            self.alert.setWordWrap(True)
            self.alert.setStyleSheet("font-size: 13pt; color: #ff7a45; font-weight: bold;")
            hl.addWidget(self.detail)
            from . import usb_offer                                 # #525: wlan1 is on the USB rail
            self.usb_offer = usb_offer.build(win, "Survey", "Survey needs the internal Wi-Fi card (wlan1), and the "
                                             "USB rail that powers it is off.")
            hl.addWidget(self.usb_offer)
            hl.addWidget(self.alert)
            row = QHBoxLayout()
            row.setSpacing(6)
            self.go = QPushButton("Start survey")
            self.band = QComboBox()
            for key, label in BANDS:
                self.band.addItem(label, key)
            self.pcap = QCheckBox("Save a capture")
            self.drive = QCheckBox("Wardrive")
            self.drive.setToolTip("Needs a GPS fix")
            self.export = QPushButton("Save wardrive log")
            for w in (self.go, self.band, self.pcap, self.drive, self.export):
                w.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.go.clicked.connect(self.toggle)
            self.export.clicked.connect(self.save_log)
            row.addWidget(self.state, 1)
            for w in (self.go, self.band, self.pcap, self.drive, self.export):
                row.addWidget(w)
            hl.insertLayout(0, row)
            self.drive_note = QLabel("")
            self.drive_note.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            hl.addWidget(self.drive_note)
            self.drive_note.setVisible(False)
            self.alert.setVisible(False)
            root.addWidget(head)
            self.tabs = FolderTabWidget()
            self.tabs.setObjectName("subtabs")
            self.aps = table(["Network", "Address", "Ch", "Security", "Signal", "Seen"])
            self.stas = table(["Device", "Network", "Signal", "Frames", "Seen"], 1)
            self.probes = table(["Device", "Looking for", "Count", "Signal"], 1)
            self.bars = Bars()
            # one access point can be picked, to hand it to Sense. The row under the table only shows once one is.
            self.aps.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.aps.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.aps.itemSelectionChanged.connect(self.pick)
            ap_page = QWidget()
            al = QVBoxLayout(ap_page)
            al.setContentsMargins(0, 0, 0, 0)
            al.setSpacing(3)
            al.addWidget(self.aps, 1)
            self.offer = QWidget()
            ol = QHBoxLayout(self.offer)
            ol.setContentsMargins(6, 0, 6, 2)
            ol.setSpacing(6)
            self.offer_note = QLabel("")
            self.offer_note.setWordWrap(True)
            self.offer_note.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            self.sense_b = QPushButton("Sense this network")
            self.sense_b.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.sense_b.clicked.connect(self.sense_picked)
            ol.addWidget(self.offer_note, 1)
            ol.addWidget(self.sense_b)
            al.addWidget(self.offer)
            self.offer.setVisible(False)
            self.tabs.addTab(ap_page, "Access points")
            self.tabs.addTab(self.stas, "Devices")
            self.tabs.addTab(self.probes, "Probing")
            self.tabs.addTab(self.bars, "Channels")
            self.drones = drones_view.shared(win)      # Remote ID heard over Wi-Fi joins what the Bluetooth page hears
            self.drones_page = drones_view.build_view(win, self.drones)
            self.tabs.addTab(self.drones_page, "Drones")
            self.logscreen = LogScreen(self)
            self.tabs.addTab(self.logscreen, "Survey log")
            root.addWidget(self.tabs, 1)
            self.subtabs = ((self.aps, "access points"), (self.stas, "devices"), (self.probes, "probe requests"))
            self.note_subtabs(False)
            # Right-click a row for its menu. widgetAt returns each table's viewport, so the hooks live there and
            # the row is read with rowAt. The address under the cursor is remembered, not the row, as these tables
            # refill every second (see #220's table-hook pattern).
            for t, at, do in ((self.aps, self._ap_menu_target_at, self._ap_menu_do),
                              (self.stas, self._sta_menu_target_at, self._sta_menu_do),
                              (self.probes, self._probe_menu_target_at, self._probe_menu_do)):
                t.viewport().menu_target_at = at
                t.viewport().menu_do = do
            if self.recovered:
                n = len(self.log.nets)
                skipped = self.log.recovery_skipped
                warning = f"Skipped {skipped} damaged record{'s' if skipped != 1 else ''}. " if skipped else ""
                self.say(f"Recovered {n} network{'s' if n != 1 else ''} from a wardrive walk that did not finish. "
                         f"{warning}Use Save wardrive log to keep the recovered records before starting another walk.")

        def _ap_menu_target_at(self, pos):
            from . import sense as _sense
            r = self.aps.rowAt(pos.y())
            if not (0 <= r < len(self.ap_list)):
                return None
            row = self.ap_list[r]
            target, _w = sense_offer(row, _sense.air_available(), _sense.read_levels()) if sense_network else (None, "")
            ssid = row.get("ssid") or ""
            named = bool(ssid) and ssid != "<hidden>"
            self._ap_pick = {"bssid": row.get("bssid") or "", "ssid": ssid, "target": target}
            return ("survey_ap", {"can_sense": target is not None, "addr": bool(row.get("bssid")), "name": named})

        def _ap_menu_do(self, item_id):
            pick = getattr(self, "_ap_pick", None)
            if not pick:
                return
            if item_id == "sense" and pick["target"] is not None:
                self.picked = pick["bssid"]
                self.sense_picked()
            elif item_id == "copy_addr":
                win.copy_text(pick["bssid"], "Address copied.")
            elif item_id == "copy_name":
                win.copy_text(pick["ssid"], "Name copied.")

        def _sta_menu_target_at(self, pos):
            r = self.stas.rowAt(pos.y())
            if not (0 <= r < len(self.sta_ids)):
                return None
            addr, net = self.sta_ids[r]
            self._sta_pick = {"addr": addr or "", "net": net or ""}
            return ("survey_dev", {"addr": bool(addr), "net": bool(net)})

        def _sta_menu_do(self, item_id):
            pick = getattr(self, "_sta_pick", None)
            if not pick:
                return
            if item_id == "copy_addr":
                win.copy_text(pick["addr"], "Address copied.")
            elif item_id == "copy_net":
                win.copy_text(pick["net"], "Network name copied.")

        def _probe_menu_target_at(self, pos):
            r = self.probes.rowAt(pos.y())
            if not (0 <= r < len(self.probe_ids)):
                return None
            mac, asked = self.probe_ids[r]
            self._probe_pick = {"addr": mac or "", "asked": asked or ""}
            return ("survey_probe", {"addr": bool(mac), "asked": bool(asked)})

        def _probe_menu_do(self, item_id):
            pick = getattr(self, "_probe_pick", None)
            if not pick:
                return
            if item_id == "copy_addr":
                win.copy_text(pick["addr"], "Address copied.")
            elif item_id == "copy_asked":
                win.copy_text(pick["asked"], "Names copied.")

        def toggle(self):
            self.stop() if self.feed else self.start()

        def pick(self):
            """The user picked an access point row (or the selection went away)."""
            rows = self.aps.selectionModel().selectedRows()
            at = rows[0].row() if rows else -1
            self.picked = self.ap_list[at]["bssid"] if 0 <= at < len(self.ap_list) else ""
            self.show_offer()

        def show_offer(self):
            """Show, under the table, what can be done with the picked access point. The button is only there when
            Sense can really be pointed at it; otherwise the words say why not."""
            at = row_of(self.ap_list, self.picked)
            row = self.ap_list[at] if at >= 0 and sense_network else None
            target, words = sense_offer(row, sense.air_available(), sense.read_levels())
            self.offer_note.setText(words)
            self.sense_b.setEnabled(target is not None)
            self.offer.setVisible(row is not None)

        def keep_pick(self):
            """After the table is refilled: put the selection back on the picked access point, wherever its row is
            now, or drop it when that access point is no longer listed. Only the selection is touched, not the
            current cell, so the table does not jump while it is being scrolled."""
            at = row_of(self.ap_list, self.picked)
            self.aps.blockSignals(True)
            if at < 0:
                self.picked = ""
                self.aps.clearSelection()
            else:
                flags = QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows
                self.aps.selectionModel().select(self.aps.model().index(at, 0), flags)
            self.aps.blockSignals(False)
            self.show_offer()

        def sense_picked(self):
            """Hand the picked access point to Sense. Checked again here, as things may have changed since the
            button was drawn. The survey is stopped first, and waited for, so the radio is put back before Sense
            takes it; Sense then only listens on that one channel."""
            at = row_of(self.ap_list, self.picked)
            row = self.ap_list[at] if at >= 0 else None
            target, _words = sense_offer(row, sense.air_available(), sense.read_levels())
            if target is None or not sense_network:
                self.show_offer()
                return
            if self.feed:
                self.stop()
            sense_network(*target)

        def start(self):
            # Keep the previous walk and checkpoint until the final save is confirmed.
            if self.log.nets and self._saved_walk is not self.log and not self.save_log():
                return False
            blocked = sense.air_blocker(sense.air_available(), sense.read_levels())
            if blocked:
                self.state.setText(blocked[0])
                self.detail.setText(blocked[1])
                return
            if not win.request_wifi_monitor("Wi-Fi"):
                return
            try:
                self.feed = sense.AirFeed(args=survey_args(self.band.currentData(), self.pcap.isChecked()), parse=parse_snapshot)
            except OSError as exc:
                self.state.setText("Could not start the survey.")
                self.detail.setText(str(exc))
                return
            self._saved_walk = None
            self.last_alert, self.log, self._reg_told = {}, WigleLog(), {}
            self.recovered = False
            self.saved_at = self.checkpointed_at = time.time()
            self.timer.start(1000)
            self.go.setText("Stop survey")
            self.state.setText("Listening...")
            self.detail.setText("The first results appear after a couple of seconds and fill in as it hops channels.")
            self.note_subtabs(True)
            win.sync_wifi_monitor()
            win.activity.add("Wi-Fi survey started")

        def stop(self):
            self.timer.stop()
            if self.feed:
                restored = self.feed.stop()
                if not restored:
                    self.state.setText("Could not confirm the monitor was released.")
                    self.detail.setText("Stop the survey again before handing the radio over.")
                    return
                self.feed = None
                win.sync_wifi_monitor()
            self.go.setText("Start survey")
            self.state.setText("Survey is off.")
            self.note_subtabs(False)
            if self.log.nets:
                self.save_log()
            win.activity.add("Wi-Fi survey stopped")

        def walking(self):
            """True while a wardrive walk is on: the survey is running with the Wardrive log ticked."""
            return bool(self.feed) and self.drive.isChecked()

        def leaving(self):
            if self.feed and not self.walking():         # a wardrive walk keeps going in the background
                self.stop()

        def say(self, text):
            self.drive_note.setText(text)
            self.drive_note.setVisible(bool(text))

        def note_subtabs(self, running, rows=None):
            """Set the empty-state placeholder on each subtab table. `rows` maps a kind to its current rows so a
            tab that has filled shows no note."""
            rows = rows or {}
            for t, kind in self.subtabs:
                t.set_note(survey_empty_note(running, rows.get(kind, ()), kind))

        def save_log(self):
            if not self.log.nets:
                self.say("Nothing to save yet: no network has been heard with a GPS fix.")
                return False
            try:
                path = self.log.save()
            except (OSError, ValueError, OverflowError) as exc:
                # The save is staged, so nothing partial reached disk; the recovery checkpoint is left in place
                # so the walk can be saved again rather than lost.
                self.say(f"Could not save the wardrive log: {exc}. The walk is kept; try saving again.")
                return False
            if not self.feed:  # A periodic save during a walk is not its final copy.
                self._saved_walk = self.log
            self.recovered = False
            message = f"Saved {len(self.log.nets)} networks to {path} (private)."
            if not WigleLog.clear_recovery():
                message += " Could not confirm removal of the private recovery copy."
            self.say(message)
            win.activity.add(f"Wardrive log saved: {os.path.basename(path)}")
            return True

        def tick(self):
            done = bool(self.feed) and self.feed.finished()     # asked first, so its last snapshots are not missed
            snaps = self.feed.records() if self.feed else []
            if not snaps and done:
                msg = self.feed.problem() or "The survey stopped."
                self.timer.stop()
                if not self.feed.stop():
                    self.state.setText("Could not confirm the monitor was released.")
                    self.detail.setText("Stop the survey again to retry restoring the radio.")
                    return
                self.feed = None
                win.sync_wifi_monitor()
                self.go.setText("Start survey")
                self.state.setText("The survey stopped.")
                self.note_subtabs(False)
                if self.log.nets:                               # ended by itself: keep what the walk gathered
                    self.save_log()
                win.activity.add("Wi-Fi survey ended by itself")
                self.detail.setText(msg + "  (Needs the USB rail on, and 'sudo aiov2_ctl --setup-sudoers' once.)")
                return
            if not snaps:
                return
            for s in snaps:
                self.drones.feed_wifi(s)
                new, events = win.bssid_registry.observe_survey(s)
                if new:
                    win.bssid_registry.save()
                now_reg = s.get("t", time.time())
                for event in events:                                # a toast, if that kind is switched on in Settings
                    if registry_recently_told(self._reg_told, event, now_reg):
                        win.notifier.add(*registry.describe(event))
            snap = self.last_snap = snaps[-1]
            now = snap["t"]
            self.ap_list = ap_rows(snap, now)
            self.aps.blockSignals(True)        # a refill is not the user picking something else
            flock_hits = flock_view.check_wifi(win, snap["aps"], now)        # empty while the watch is off
            shown = [dict(r, ssid=f"{r['ssid']}  [{flock_view.mark(flock_hits[r['bssid']])}]")
                     if r["bssid"] in flock_hits else r for r in self.ap_list]
            fill(self.aps, shown, ("ssid", "bssid", "channel", "security", "signal", "seen"))
            self.aps.blockSignals(False)
            self.keep_pick()
            win.air_devices = air_devices(snap, getattr(win, "air_devices", None))     # for the Network page
            sta_rows = station_rows(snap, now, getattr(win, "net_hosts", None))
            self.snapshot_at, self.station_labels = now, tuple(row["mac"] for row in sta_rows)
            fill(self.stas, sta_rows, ("mac", "network", "signal", "frames", "seen"))
            probe_list = probe_rows(snap)
            fill(self.probes, probe_list, ("mac", "looking", "count", "signal"))
            self.note_subtabs(True, {"access points": self.ap_list, "devices": sta_rows, "probe requests": probe_list})
            # the raw address and network/asked-for of each device and probe row, in the same order the tables
            # were filled, so the right-click menu copies the real MAC and not the name the Network page knows it by
            names = {a.get("bssid"): (a.get("ssid") or a.get("bssid", "")) for a in snap["aps"]}
            sta_ids = [(s.get("mac", ""), names.get(s.get("bssid"), s.get("bssid", ""))) for s in snap.get("stations", [])]
            seen = {s.get("mac", "") for s in snap.get("stations", [])}
            for p in snap.get("probes", []):
                if p.get("mac") in seen:
                    continue
                asked = ", ".join(p.get("ssids", []))
                sta_ids.append((p.get("mac", ""), ("probing for " + asked) if asked else "probing (no network named)"))
            self.sta_ids = sta_ids
            self.probe_ids = [(p.get("mac", ""), ", ".join(p.get("ssids", []))) for p in snap.get("probes", [])]
            self.bars.shares = channel_shares(snap)
            self.bars.update()
            self.state.setText(summary(snap))
            self.detail.setText(f"Listening on channel {snap.get('channel')}. Nothing is sent.")
            alerts = deauth_alerts(snap, self.last_alert, now)
            self.alert.setText(" ".join(t for _b, t in alerts) if alerts else
                               (self.alert.text() if snap.get("deauth") else ""))
            self.alert.setVisible(bool(self.alert.text()))
            for _b, text in alerts:
                win.notify_user("survey", "Deauthentication burst", text, "warn")
            if self.drive.isChecked():
                # asked from gpsd in the background: the GPS tab's own reading is only fresh while it is showing
                tpv = position.current(win)
                if good_fix(tpv):
                    self.log.add(snap, tpv, now)
                    self.say(f"Wardrive: {len(self.log.nets)} networks with a position.")
                else:
                    self.say("Wardrive is waiting for a GPS fix (switch the GPS rail on and wait for a fix).")
                if self.log.nets and time.time() - self.checkpointed_at > CHECKPOINT_EVERY:
                    self.checkpointed_at = time.time()       # a crash now loses seconds, not the whole walk
                    self.log.checkpoint()
                if time.time() - self.saved_at > 300 and self.log.nets:
                    self.saved_at = time.time()
                    self.save_log()

    return Page()
