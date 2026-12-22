"""The alert watch (#538): one place any decoder can raise an alert, whatever screen is showing.

A decoder reads its own kind of message. The adapters here turn the ones that matter into one Alert record, and
the store keeps the alerts in force, drops repeats, lets each one go when its time is up and remembers the last
few heard. The watch only listens to what a decoder has already read: it starts nothing, tunes nothing and sends
nothing. There is one receiver, so `listening` says plainly when no decoder is running and why.

Other features read the watch through `alert_in_force()` and never need the store itself.

Pure Python: no Qt, no radio and no network, so all of it can be tested with recorded decoder output.
"""
import json
import time
import zlib
from dataclasses import asdict, dataclass, replace

from .persistence import atomic_write_text

HISTORY = 20                            # the short list of alerts heard before
HOLD_S = {"beacon": 3600.0, "navtex": 12 * 3600.0}      # how long an alert that gives no end time stays up
DEFAULT_HOLD_S = 3600.0
RANK = {"warning": 0, "watch": 1, "statement": 2, "other": 3, "test": 4}
LEVELS = {"warning": "hot", "watch": "warn"}            # severity -> notification level; the rest are "info"
# NAVTEX subject letters worth an alert. Forecasts, ice reports and the rest stay in the Decoders list.
NAVTEX_SEVERITY = {"B": "warning", "D": "warning", "A": "watch", "L": "watch"}
MAX_DETAIL = 2000
PART = "Only part was received. "

OFF_TEXT = "The alert watch is off."
IDLE_TEXT = "Start SAME or NAVTEX in Decoders."
UNTESTED_SAME = ("SAME is carried by NOAA Weather Radio in the United States only. It is untested on the air: "
                 "so far it has only read made-up signals.")
BEACON_NOTE = "406 MHz beacons are read from recordings only, so the watch cannot hear one live."


@dataclass(frozen=True)
class Alert:
    """One alert. Times are seconds since 1970, or None when the message does not give one."""
    kind: str                           # "same", "beacon" or "navtex"
    source: str                         # where it came from, in words
    headline: str
    area: str = ""
    starts: float | None = None
    ends: float | None = None
    severity: str = "other"             # a key of RANK
    key: str = ""                       # the same alert heard again has the same key
    detail: str = ""
    heard: float = 0.0                  # when it was last heard here

    @property
    def until(self):
        """When the watch lets it go: its own end, or a fixed hold for a kind that never gives one."""
        return self.ends if self.ends is not None else self.heard + HOLD_S.get(self.kind, DEFAULT_HOLD_S)

    @property
    def level(self):
        return LEVELS.get(self.severity, "info")


# ---- decoder events into alerts

def from_same(fields, now):
    """An Alert from ops_agent.same.parse()'s dict. The same alert sent by two stations is one alert."""
    try:
        areas = [str(a) for a in fields.get("areas") or ()]
        issued, ends = float(fields["issued"]), float(fields["expires"])
        states = ", ".join(str(s) for s in fields.get("states") or ())
        severity = fields.get("kind")
        station = str(fields.get("station") or "").strip()
        return Alert(
            kind="same", headline=str(fields["event_name"]),
            source="SAME, " + str(fields["org_name"]) + (f", {station}" if station else ""),
            area=states + (f" ({len(areas)} areas)" if len(areas) > 1 else ""), starts=issued, ends=ends,
            severity=severity if severity in RANK else "other",
            key="same|%s|%s|%s|%d|%d" % (fields.get("org"), fields.get("event", fields["event_name"]),
                                         ",".join(sorted(areas)) or states, issued, ends),
            detail="Heard once, with no repeat to check it against." if fields.get("conf") == "once" else "",
            heard=now)
    except (KeyError, TypeError, ValueError):
        return None


def from_beacon(event, now):
    """An Alert from a beacon event. Only a reading clean enough for epirb.notification() carries the "notify"
    text, so self-tests and failed error correction never get here."""
    note, fields = event.get("notify"), event.get("fields") or {}
    if not note:
        return None
    lat, lon = fields.get("lat"), fields.get("lon")
    where = "%.4f, %.4f" % (lat, lon) if lat is not None and lon is not None else ""
    return Alert(kind="beacon", source="406 MHz beacon, from a recording", headline=str(note.get("title") or "Beacon"),
                 area=where, severity="warning", key="beacon|%s" % fields.get("hex_id"),
                 detail=str(note.get("body") or ""), heard=now)


def from_navtex(event, now):
    """An Alert from a NAVTEX message on a warning subject, or None for a forecast and everything else."""
    fields = event.get("fields") or {}
    ident = str(fields.get("ident") or "")
    severity = NAVTEX_SEVERITY.get(ident[1:2])
    if len(ident) != 4 or severity is None:
        return None
    text = " ".join(str(event.get("text") or "").split())
    freq, name = fields.get("freq_khz"), str(fields.get("station_name") or "")
    # Station letters are reused round the world, so a name is the decoder's best guess and is marked as one.
    station = f"station {ident[0]}" + (f" (probably {name})" if name and not name.startswith("Station ") else "")
    key = "navtex|%s|%s" % (freq, ident)
    if ident.endswith("00"):                             # 00 is not a serial number: each message stands alone
        key += "|%08x" % zlib.crc32(text.encode("utf-8", "replace"))
    return Alert(kind="navtex", source="NAVTEX" + (" %g kHz" % freq if freq else "") + f", {station}",
                 headline=str(fields.get("subject") or "NAVTEX warning"), severity=severity, key=key,
                 detail=(("" if fields.get("complete", True) else PART) + text)[:MAX_DETAIL], heard=now)


def from_decoder(key, event, now=None):
    """The Alert a decoder event deserves, or None. `key` is the decoder ("same", "epirb" or "navtex") and
    `event` is what its card emits: {"kind", "fields", "text"}."""
    now = time.time() if now is None else now
    if not isinstance(event, dict):
        return None
    if key == "same" and event.get("kind") == "alert":
        return from_same(event.get("fields") or {}, now)
    if key == "epirb" and event.get("kind") == "beacon":
        return from_beacon(event, now)
    if key == "navtex" and event.get("kind") == "message":
        return from_navtex(event, now)
    return None


# ---- the store

def _quality(alert):
    """How good a copy is: whole before part, then fewest unread characters, then the longest."""
    return not alert.detail.startswith(PART), -alert.detail.count("*"), len(alert.detail)


class AlertStore:
    """The alerts in force and the last few heard. Off until something switches it on."""

    def __init__(self, clock=time.time, limit=HISTORY):
        self.clock, self.limit = clock, limit
        self.enabled = False
        self.alerts = {}                # key -> Alert, the best copy, until its time is up
        self.dismissed = set()          # keys in `alerts` the user has put away
        self.history = []               # every alert heard, newest first

    def raise_alert(self, alert):
        """Take an alert in. Returns "new", "repeat" (already known), "over" (its end has passed by this
        computer's clock) or "off"."""
        if not self.enabled:
            return "off"
        now = self.clock()
        self.expire(now)
        if alert.key in self.alerts:
            # A damaged repeat must not replace a clean copy, but hearing it again does keep it in force.
            old = self.alerts[alert.key]
            best = alert if _quality(alert) >= _quality(old) else replace(old, heard=alert.heard)
            self.alerts[alert.key] = best
            self._remember(best)
            return "repeat"
        if alert.until <= now:
            known = any(a.key == alert.key for a in self.history)
            self._remember(alert)
            return "repeat" if known else "over"
        self.alerts[alert.key] = alert
        self._remember(alert)
        return "new"

    def _remember(self, alert):
        self.history = ([alert] + [a for a in self.history if a.key != alert.key])[:self.limit]

    def expire(self, now=None):
        """Let go of alerts whose time is up. Returns the ones that ended."""
        now = self.clock() if now is None else now
        ended = [a for a in self.alerts.values() if a.until <= now]
        for a in ended:
            del self.alerts[a.key]
            self.dismissed.discard(a.key)
        return ended

    def dismiss(self, key):
        """Put one alert away until it ends. It stays in the list of alerts heard, and a repeat stays quiet."""
        if key in self.alerts:
            self.dismissed.add(key)

    def in_force(self, now=None):
        """The alerts in force and not put away, most serious first, then the newest. Changes nothing."""
        if not self.enabled:
            return []
        now = self.clock() if now is None else now
        return sorted((a for k, a in self.alerts.items() if a.until > now and k not in self.dismissed),
                      key=lambda a: (RANK.get(a.severity, 3), -a.heard))

    def heard_before(self, now=None):
        """The short list of earlier alerts, newest first, without the ones still showing."""
        showing = {a.key for a in self.in_force(now)}
        return [a for a in self.history if a.key not in showing]

    def save(self, path):
        """Keep the list across restarts, readable by you only (a beacon can carry a position)."""
        try:
            atomic_write_text(path, json.dumps({"version": 1, "dismissed": sorted(self.dismissed),
                                                "history": [asdict(a) for a in self.history]}), mode=0o600)
        except (OSError, ValueError):
            return False
        return True

    def load(self, path):
        """Read the list back. An alert whose end has not come is in force again. A bad file changes nothing."""
        try:
            with open(path, encoding="utf-8") as stream:
                saved = json.load(stream)
            history = [a for a in map(_restored, saved["history"]) if a is not None][:self.limit]
            dismissed = {str(k) for k in saved.get("dismissed") or ()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return False
        now = self.clock()
        self.history = history
        self.alerts = {a.key: a for a in history if a.until > now}
        self.dismissed = dismissed & set(self.alerts)
        return True


def _restored(row):
    """One saved Alert, or None when any part of it is not what an Alert holds."""
    if not isinstance(row, dict) or set(row) != set(Alert.__dataclass_fields__) or row["heard"] is None:
        return None
    if any(t is not None and (isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 <= t < 1e11)
           for t in (row["starts"], row["ends"], row["heard"])):
        return None
    if any(not isinstance(row[k], str) for k in ("kind", "source", "headline", "area", "severity", "key", "detail")):
        return None
    return Alert(**row) if row["severity"] in RANK else None


WATCH = AlertStore()                    # the app's one watch


def alert_in_force(now=None):
    """The most serious alert in force right now, or None. Read only: safe to call from any screen, any time."""
    alerts = WATCH.in_force(now)
    return alerts[0] if alerts else None


# ---- words for the screen

def listening(enabled, feeds, reason=""):
    """(is it listening, in words). `feeds` is [(decoder title, running, what it is tuned to)] and `reason` says
    why nothing is, when the caller knows. A running decoder is all this can claim: not that a signal is there."""
    if not enabled:
        return False, OFF_TEXT
    running = [title + (f" ({tuned})" if tuned else "") for title, on, tuned in feeds if on]
    if running:
        return True, "Listening for " + " and ".join(running) + "."
    return False, "Not listening. " + (f"{reason} " if reason else "") + IDLE_TEXT


def when(t, now):
    """A local clock time, with the day when it is not today."""
    local, today = time.localtime(t), time.localtime(now)
    return time.strftime("%H:%M" if local[:3] == today[:3] else "%a %d %b %H:%M", local)


def end_text(alert, now):
    if alert.ends is not None:
        return ("ended " if alert.ends <= now else "ends ") + when(alert.ends, now)
    if alert.until <= now:
        return "no end time given"
    return f"no end time given, shown until {when(alert.until, now)}"


def strip_text(alerts, now):
    """One line for the top of the screen: what it is, when it ends, where, who sent it, and how many more."""
    if not alerts:
        return ""
    a = alerts[0]
    more = [f"+{len(alerts) - 1} more"] if len(alerts) > 1 else []
    return " | ".join(p for p in [a.headline] + more + [end_text(a, now), a.area, a.source] if p)


def row_text(alert, now):
    """An alert in the watch window's lists: the facts first, the message itself under them."""
    head = f"{when(alert.heard, now)}  {strip_text([alert], now)}"
    return f"{head}\n{alert.detail}" if alert.detail else head


def notice(alert, now, over=False):
    """(title, body, level) for the notification. A beacon's instructions come first so they are never cut."""
    if over:
        end = f"Ended {when(alert.ends, now)} by this computer's clock. Check that the clock is right."
    else:
        end = end_text(alert, now)
        end = end[0].upper() + end[1:] + "."
    facts = " ".join([p + "." for p in (alert.area, alert.source) if p] + [end])
    parts = (alert.detail, facts) if alert.kind == "beacon" else (facts, alert.detail)
    return alert.headline, " ".join(p for p in parts if p), alert.level
