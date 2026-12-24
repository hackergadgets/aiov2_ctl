"""
Watch lists: tell me when a chosen word, callsign, aircraft, ship, pager address or mesh node turns up.

There is one list for every decoder. Each rule has a type, so an ICAO hex is only compared with aircraft
addresses and an MMSI only with ship numbers, while a word is looked for in any text a decoder produced.
The matcher reads a normalised decoder event and returns the rules it hit; a short window drops the same hit
heard again a moment later, and each hit becomes a payload for the notification centre (ops_gui/notify.py).
Nothing here touches a radio or sends anything: it only reads what was already received. An assistant can read the
list through ops_agent.data_sources only once the person turns that on or says yes on the screen.

The event shape it reads (any part may be missing):
    {"source": "adsb",                       which decoder heard it
     "kind": "position",                     what sort of message it was
     "fields": {"icao": "4CA2D1", ...},      decoded fields by name
     "text": "free text, if any"}

Everything above the store is pure, so it can be tested without a screen or a dongle.
"""
import json
import os
import re
import time

WATCHLIST_PATH = os.path.join(os.path.expanduser("~"), ".config", "ops_gui", "watchlist.json")

# type -> (label, field names in an event that hold this kind of identifier)
TYPES = {
    "word": ("Word or phrase", ()),
    "callsign": ("Callsign", ("callsign", "flight", "call", "from_call", "to_call", "station")),
    "icao": ("Aircraft ICAO hex", ("icao", "hex", "icao24", "address_icao")),
    "mmsi": ("Ship MMSI", ("mmsi",)),
    "pager": ("Pager address", ("address", "capcode", "ric")),
    "node": ("Mesh node id", ("node", "node_id", "from_id", "to_id", "from", "to")),
    "beacon": ("Distress beacon 15 Hex ID", ("hex_id", "beacon")),
}
NOTIFY_SOURCE = "watch"
NOTIFY_LABEL = "Watch list: a watched name turned up in a decoder"
DEDUPE_SECONDS = 300.0
MAX_RULES = 500


def normalise(kind, value):
    """A rule or field value in the form used for comparing, or "" when it cannot be one of that type."""
    v = " ".join(str(value if value is not None else "").split())
    if kind == "word":
        return v.casefold()
    if kind == "callsign":
        return v.upper().replace(" ", "")
    if kind == "icao":
        v = v.upper().lstrip("~")
        return v if re.fullmatch(r"[0-9A-F]{6}", v) else ""
    if kind == "mmsi":
        return v if re.fullmatch(r"\d{9}", v) else ""
    if kind == "pager":
        v = v.lstrip("0") or ("0" if v else "")
        return v if v.isdigit() else ""
    if kind == "node":
        v = v.lower()
        if re.fullmatch(r"\d+", v):                  # a node number as decimal, the same as its !hex form
            return "!%08x" % (int(v) & 0xFFFFFFFF)
        v = v.lstrip("!")
        return "!" + v.zfill(8) if re.fullmatch(r"[0-9a-f]{1,8}", v) else ""
    if kind == "beacon":
        v = v.upper().replace(" ", "")
        return v if re.fullmatch(r"[0-9A-F]{15}", v) else ""
    return ""


def make_rule(kind, value, note="", enabled=True):
    """A clean rule dict, or None when the type is unknown or the value is not valid for it."""
    if kind not in TYPES:
        return None
    norm = normalise(kind, value)
    if not norm:
        return None
    return {"type": kind, "value": norm, "note": " ".join(str(note or "").split())[:80], "enabled": bool(enabled)}


def clean_rules(rules):
    """Valid rules only, each type and value once, at most MAX_RULES."""
    out, seen = [], set()
    for r in rules or []:
        if not isinstance(r, dict):
            continue
        rule = make_rule(r.get("type"), r.get("value"), r.get("note", ""), r.get("enabled", True))
        if rule and (rule["type"], rule["value"]) not in seen:
            seen.add((rule["type"], rule["value"]))
            out.append(rule)
    return out[:MAX_RULES]


def _word_hit(needle, haystack):
    """True when the word or phrase appears in the text on word boundaries, case ignored."""
    return bool(re.search(r"(?<!\w)" + re.escape(needle) + r"(?!\w)", haystack))


def match(rules, event):
    """The hits for one event, as [{"rule", "field", "value"}], each rule at most once.

    A typed rule is compared with the fields that hold that type; a word rule is looked for in the text and
    in every string field. A callsign also matches the text as a whole word, as many decoders only give text."""
    event = event if isinstance(event, dict) else {}
    fields = event.get("fields") if isinstance(event.get("fields"), dict) else {}
    text = str(event.get("text") or "")
    folded = " ".join(text.split()).casefold()
    hits = []
    for rule in rules or []:
        if not rule.get("enabled", True):
            continue
        kind, value = rule.get("type"), rule.get("value")
        if kind not in TYPES or not value:
            continue
        found = None
        if kind == "word":
            if _word_hit(value, folded):
                found = ("text", text)
            else:
                for name, v in fields.items():
                    if isinstance(v, str) and _word_hit(value, " ".join(v.split()).casefold()):
                        found = (name, v)
                        break
        else:
            for name in TYPES[kind][1]:
                if name in fields and normalise(kind, fields[name]) == value:
                    found = (name, fields[name])
                    break
            if found is None and kind == "callsign" and _word_hit(value.casefold(), folded):
                found = ("text", text)
        if found:
            hits.append({"rule": rule, "field": found[0], "value": found[1]})
    return hits


def hit_key(event, hit):
    """What makes two hits the same for de-duplication: the decoder and the rule."""
    return ((event or {}).get("source"), hit["rule"]["type"], hit["rule"]["value"])


class Deduper:
    """Lets each (source, rule) through once per window. `clock` is injectable so tests need not wait."""

    def __init__(self, window=DEDUPE_SECONDS, clock=time.time):
        self.window, self.clock, self.last = float(window), clock, {}

    def fresh(self, event, hits):
        now = self.clock()
        self.last = {k: t for k, t in self.last.items() if now - t < self.window}
        out = []
        for h in hits:
            key = hit_key(event, h)
            if key in self.last:
                continue
            self.last[key] = now
            out.append(h)
        return out


def payload(event, hit):
    """A notification in the shape Center.add takes: {"source", "title", "body", "level"}."""
    rule = hit["rule"]
    src = str((event or {}).get("source") or "decoder")
    label = rule.get("note") or rule["value"]
    title = f"Watched {TYPES[rule['type']][0].lower()}: {label}"
    where = f"{src} {(event or {}).get('kind') or ''}".strip()
    body = f"Heard by {where}, in {hit['field']}: {' '.join(str(hit['value']).split())}"
    return {"source": NOTIFY_SOURCE, "title": title, "body": body, "level": "warn"}


class WatchList:
    """The saved list plus a de-duplicating matcher. `check(event)` returns notification payloads."""

    def __init__(self, rules=None, window=DEDUPE_SECONDS, clock=time.time):
        self.rules = clean_rules(rules)
        self.deduper = Deduper(window, clock)

    def add(self, kind, value, note=""):
        """Add a rule. Returns it, or None when invalid or already there."""
        rule = make_rule(kind, value, note)
        if not rule or any((r["type"], r["value"]) == (rule["type"], rule["value"]) for r in self.rules):
            return None
        if len(self.rules) >= MAX_RULES:
            return None
        self.rules.append(rule)
        return rule

    def remove(self, kind, value):
        norm = normalise(kind, value)
        before = len(self.rules)
        self.rules = [r for r in self.rules if (r["type"], r["value"]) != (kind, norm)]
        return len(self.rules) < before

    def check(self, event):
        hits = self.deduper.fresh(event, match(self.rules, event))
        return [payload(event, h) for h in hits]

    def load(self, path=None):
        """Read the list from disk. A missing or damaged file leaves it as it was. Never raises."""
        try:
            with open(path or WATCHLIST_PATH) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if isinstance(data, dict) and isinstance(data.get("rules"), list):
            self.rules = clean_rules(data["rules"])

    def save(self, path=None):
        """Write the list atomically (temporary file then rename), private to you. Never raises."""
        path = path or WATCHLIST_PATH
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            tmp = path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"version": 1, "rules": self.rules}, f)
            os.replace(tmp, path)
        except OSError:
            pass
