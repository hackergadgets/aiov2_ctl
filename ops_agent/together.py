"""A small client for Together (https://to.gether.earth), a free API that needs no key or account (#557).

It talks to that one site over HTTPS and nowhere else. Nothing here raises to the caller: an answer that is missing,
too large or damaged comes back as a note to show. Every word that arrives is cleaned and is only ever plain text.

A position is rounded to two decimals, about a kilometre, inside near(), the only request that carries one.
"""
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import stat
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict, namedtuple
from datetime import datetime, timedelta, timezone

from .maplayer import distance_m, valid_position
from .persistence import atomic_write_text

SITE = "https://to.gether.earth"
PUBLIC = "/api/v1/public"
AGENT = "aiov2_ctl"
TIMEOUT = 8                             # seconds, for each wait and for the whole answer
MAX_BYTES = 1024 * 1024
FILE_SECONDS = 600                      # for a data file, which may come over a slow link
LISTED = 80                             # stations or receivers shown
KEPT = 48                               # answers held in memory
QUIET = {PUBLIC + "/moments": 60, PUBLIC + "/live/summary": 60}      # never asked for again sooner than this
OLD_LISTS = 3600                        # how long to use the older address of a list before trying the new one again
SIGNAL_EVERY = 10 * 60
SIGNAL_MINUTES = 15
AWAKE = (8, 22)
KEY = re.compile(r"(?:city|settlement):[0-9]{1,12}|country:[A-Z]{2}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{20,128}")
SHARE = (("mesh", "Mesh nodes heard"), ("gps", "GPS fix and satellites"), ("aircraft", "Aircraft heard"),
         ("ships", "Ships heard"))
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")

UNREACHABLE = "Together could not be reached. Check the network and try again."
UNREADABLE = "Together sent an answer this app cannot read."
TOO_LARGE = "The answer from Together was too large, so it was not used."
PAUSE = "Together asked for a pause."
NOT_TAKING = "Together is not taking signals at the moment."

Answer = namedtuple("Answer", "data note")                 # data is a dict or None, note is '' when all is well
Card = namedtuple("Card", "key label place sky weather notes")


# ---- what arrives is not trusted ---------------------------------------------------------------------------------

def words(value, limit=300):
    """`value` as one line of plain text: no control characters or direction overrides, and not too long."""
    if not isinstance(value, str):
        return ""
    kept = "".join(" " if c.isspace() else c for c in value[:limit * 4]
                   if c.isspace() or c in "\u200c\u200d" or unicodedata.category(c)[0] != "C")
    kept = " ".join(kept.split())
    return kept if len(kept) <= limit else kept[:limit - 3].rstrip() + "..."


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e15 else None


def table(value, *path):
    for step in path:
        value = value.get(step) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def rows(value):
    return value if isinstance(value, list) else []


def place_of(value):
    """One place from an answer with only the parts used here, or None."""
    if not isinstance(value, dict) or not isinstance(value.get("key"), str) or not KEY.fullmatch(value["key"]):
        return None
    lat, lon = number(value.get("lat")), number(value.get("lon"))
    if lat is None or lon is None or not valid_position(lat, lon):
        lat = lon = None
    return {"key": value["key"], "label": words(value.get("label"), 120) or value["key"], "lat": lat, "lon": lon,
            "tz": words(value.get("tz"), 64), "country": words(value.get("country"), 80),
            "population": number(value.get("population"))}


def places_of(data):
    return [p for p in map(place_of, rows((data or {}).get("places"))) if p]


def credit_lines(data):
    """The credit that came with an answer: its own line, then one for each dataset in it."""
    source = table(data, "source")
    out = []
    for item in [source, *rows(source.get("datasets"))]:
        if isinstance(item, str):
            line = words(item)
        elif isinstance(item, dict):
            line = words(item.get("attribution"), 600)
            if not line:
                line = ", ".join(x for x in (words(item.get("name")), words(item.get("url")),
                                             words(item.get("licence")), words(item.get("note"))) if x)
        else:
            line = ""
        if line and line not in out:
            out.append(line)
    return out[:60]


# ---- the client ---------------------------------------------------------------------------------------------------

class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None                                         # the answer comes from this site or not at all


def fetch(method, url, headers, body=None, site=SITE):
    """(status, headers in lower case, bytes) of one request. Raises OSError when there is no answer. One byte past
    MAX_BYTES is read, which is how a caller knows an answer was too large."""
    if not url.startswith(site + "/"):
        raise OSError("not the site it is for")
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        answer = urllib.request.build_opener(_Stay).open(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as exc:
        answer = exc
    with answer:
        got, end = bytearray(), time.monotonic() + TIMEOUT
        while len(got) <= MAX_BYTES:
            piece = answer.read1(min(65536, MAX_BYTES + 1 - len(got)))
            if not piece:
                break
            got += piece
            if time.monotonic() > end:
                raise TimeoutError("too slow")
        return answer.status, {k.lower(): v for k, v in answer.headers.items()}, bytes(got)


def fetch_file(path, out, size):
    """Write one of Together's own data files to `out`. Raises OSError unless exactly `size` bytes arrive. What is in
    it is for the caller to check."""
    request = urllib.request.Request(SITE + path, headers={"User-Agent": AGENT})
    with urllib.request.build_opener(_Stay).open(request, timeout=TIMEOUT) as answer:
        got, end = 0, time.monotonic() + FILE_SECONDS
        while piece := answer.read1(65536):
            got += len(piece)
            if got > size or time.monotonic() > end:
                raise OSError("not the file expected, or too slow")
            out.write(piece)
    if got != size:
        raise OSError("not the file expected")


def lifetime(headers):
    """Seconds an answer may be kept, from Cache-Control. None means it may not be kept at all."""
    control = str(headers.get("cache-control") or "").lower()
    if "no-store" in control:
        return None
    found = re.search(r"max-age=([0-9]{1,9})", control)
    return min(int(found[1]), 7 * 86400) if found and "no-cache" not in control else 0


def retry_after(headers, default=60):
    """Seconds asked for by Retry-After, between 1 second and an hour."""
    text = str(headers.get("retry-after") or "").strip()
    return max(1, min(int(text), 3600)) if re.fullmatch(r"[0-9]{1,9}", text) else default


def _refuse(_constant):
    raise ValueError("not a number")


def parsed(raw):
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_refuse)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


class Client:
    """Reads from Together, one request at a time, and keeps answers in memory for as long as they allow.
    `fetcher` is for tests. Call it from a worker thread."""

    def __init__(self, fetcher=fetch, clock=time.monotonic):
        self.fetcher, self.clock = fetcher, clock
        self.lock = threading.Lock()
        self.held = OrderedDict()                           # address -> [use until, etag, data]
        self.wait = {}                                      # address, or "" for all of them -> do not ask until
        self.old = {}                                       # list -> use its older address until

    def request(self, method, url, headers=None, body=None):
        """(status, headers, bytes), with status None when nothing answered."""
        try:
            return self.fetcher(method, url, {"User-Agent": AGENT, "Accept": "application/json", **(headers or {})},
                                body)
        except Exception:                                   # urllib, ssl and http.client each have their own
            return None, {}, b""

    def get(self, path, **query):
        address = SITE + path + ("?" + urllib.parse.urlencode(query) if query else "")
        with self.lock:
            return self._get(path, address)[0]

    def _get(self, path, address):
        """(Answer, status). An answer already held is given again, with a note, when a new one cannot be had."""
        now, held = self.clock(), self.held.get(address)
        if held and now < held[0]:
            self.held.move_to_end(address)
            return Answer(held[2], ""), 200
        old = held[2] if held else None
        until = max(self.wait.get("", 0), self.wait.get(address, 0))
        if now < until:
            return Answer(old, f"{PAUSE} Try again in {math.ceil(until - now)} seconds."), 429
        status, headers, raw = self.request("GET", address, {"If-None-Match": held[1]} if held and held[1] else {})
        keep, quiet = lifetime(headers), QUIET.get(path, 0)
        if status == 304 and held:
            held[0] = now + max(keep or 0, quiet)
            return Answer(old, ""), 200
        if status == 200:
            data = parsed(raw) if len(raw) <= MAX_BYTES else None
            if data is None:
                self.wait[address] = now + quiet
                return Answer(old, TOO_LARGE if len(raw) > MAX_BYTES else UNREADABLE), status
            self.held.pop(address, None)
            if keep is not None or quiet:
                etag = str(headers.get("etag") or "")
                self.held[address] = [now + max(keep or 0, quiet), etag if re.fullmatch(r"[!-~]{1,200}", etag) else "",
                                      data]
                while len(self.held) > KEPT:
                    self.held.popitem(last=False)
            return Answer(data, ""), status
        if status in (429, 503):
            seconds = retry_after(headers)
            self.wait["" if status == 429 else address] = now + max(seconds, quiet)
            return Answer(old, f"{PAUSE} Try again in {seconds} seconds." if status == 429 else
                          "Together cannot give this just now. Try again later."), status
        if quiet:
            self.wait[address] = now + quiet
        if status is None:
            return Answer(old, UNREACHABLE), status
        return Answer(old, "Together does not have that." if status == 404 else
                      f"Together could not answer ({status})."), status

    # ---- what the page asks for
    def search(self, text):
        text = words(text, 60)
        if len(text) < 2:
            return Answer(None, "Type at least two letters.")
        return self.get(PUBLIC + "/places", q=text, limit=20)

    def near(self, lat, lon):
        """Places near a point. It is rounded here, so nothing finer than two decimals can leave."""
        return self.get(PUBLIC + "/places/near", lat=f"{round(lat, 2) + 0.0:.2f}", lon=f"{round(lon, 2) + 0.0:.2f}",
                        limit=1)

    def nearest(self, lat, lon):
        """(place, note): the nearest place, or None and why."""
        answer = self.near(lat, lon)
        found = places_of(answer.data)
        return (found[0], "") if found else (None, answer.note or "Together knows no place near here.")

    def card(self, key):
        """Everything shown about one place: a Card, or an Answer with only a note."""
        if not isinstance(key, str) or not KEY.fullmatch(key):
            return Answer(None, "That is not a place Together knows.")
        place = self.get(f"{PUBLIC}/places/{key}")
        about = place_of(table(place.data, "place"))
        if about is None:
            return Answer(None, place.note or UNREADABLE)
        sky, weather = self.get(f"{PUBLIC}/sky/{key}"), self.get(f"{PUBLIC}/weather/{key}")
        notes = list(dict.fromkeys(a.note for a in (place, sky, weather) if a.note))
        return Card(key, about["label"], place.data, sky.data, weather.data, notes)

    def moments(self):
        return self.get(PUBLIC + "/moments")

    def live(self):
        return self.get(PUBLIC + "/live/summary")

    def listing(self, name, lat=None, lon=None):
        """'radio' or 'receivers', nearest to a chosen place when its own coordinates are given. The public address is
        tried first, then the older one, which gives one list for everywhere."""
        if name not in ("radio", "receivers"):
            return Answer(None, UNREADABLE)
        with self.lock:
            if self.clock() >= self.old.get(name, 0):
                path = f"{PUBLIC}/{name}"
                near = "" if lat is None or lon is None else f"?lat={lat:.2f}&lon={lon:.2f}&limit={LISTED}"
                answer, status = self._get(path, SITE + path + near)
                if status != 404:
                    return answer
                self.old[name] = self.clock() + OLD_LISTS
            path = f"/api/v1/{name}"
            return self._get(path, SITE + path)[0]


# ---- the place card ------------------------------------------------------------------------------------------------

def label_list(items, limit=6):
    names = [n for n in (words(i, 80) for i in items) if n]
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def country_facts(card):
    facts = table(card.place, "facts")
    return table(facts, "country") or (table(facts, "place") if card.key.startswith("country:") else {})


def town_facts(card):
    return {} if card.key.startswith("country:") else table(card.place, "facts", "place")


def languages(card):
    """Names of the languages in the place's country, the official ones and the most spoken first."""
    country = country_facts(card)
    found = [(row.get("official") is True, number(row.get("share")) or 0, words(row.get("name"), 60))
             for row in table(country, "cldr", "languages").values() if isinstance(row, dict)]
    if found:
        return [name for _, _, name in sorted(found, key=lambda r: (-r[0], -r[1])) if name]
    return [n for n in (words(v, 60) for v in table(country, "geonames", "languages").values()) if n]


def duration(minutes):
    return f"{int(minutes) // 60} h {int(minutes) % 60:02d} min"


def daylight_text(card):
    sky = table(card.sky, "sky")
    polar = sky.get("polar")
    if polar in ("day", "night"):
        return "The sun does not set today" if polar == "day" else "The sun does not rise today"
    state, length = words(sky.get("solar_state"), 20), number(sky.get("day_length_minutes"))
    return ", ".join(x for x in (state.capitalize(), f"{duration(length)} of daylight" if length is not None and
                                 0 <= length <= 1440 else "") if x)


def weather_text(card):
    now = table(card.weather, "weather")
    temperature = number(now.get("temperature_c"))
    return ", ".join(x for x in (words(now.get("words"), 80), f"{temperature:g}°C" if temperature is not None
                                 else "") if x)


def climate_text(card):
    climate = table(town_facts(card), "climate")
    temps = [number(t) for t in rows(climate.get("t"))]
    out = []
    if len(temps) == 12 and None not in temps:
        warm, cold = max(range(12), key=temps.__getitem__), min(range(12), key=temps.__getitem__)
        out.append(f"{temps[warm]:g}°C on average in {MONTHS[warm]}, {temps[cold]:g}°C in {MONTHS[cold]}")
    if number(climate.get("rain")) is not None:
        out.append(f"{climate['rain']:g} mm of rain a year")
    if words(climate.get("kg"), 8):
        out.append(f"Köppen {words(climate['kg'], 8)}")
    return ", ".join(out)


def zone_of(card):
    """The place's time zone, or a fixed one from the sky answer when this computer does not have it."""
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo((place_of(table(card.place, "place")) or {}).get("tz") or "")
    except Exception:                                       # unknown, empty or damaged names each fail differently
        minutes = number(table(card.sky, "sky").get("utc_offset_minutes"))
        return timezone(timedelta(minutes=minutes)) if minutes is not None and abs(minutes) < 1440 else None


def card_facts(card, now=None):
    """[(name, words)] for the place card, in order, leaving out whatever Together does not hold."""
    now = now or datetime.now(timezone.utc)
    place, sky = place_of(table(card.place, "place")) or {}, table(card.sky, "sky")
    town, country, zone = town_facts(card), country_facts(card), zone_of(card)
    moon, geo = table(sky, "moon"), table(country, "geonames")
    lit, people = number(moon.get("illumination")), place.get("population")
    wiki_year = number(table(town, "wikidata", "founded").get("year"))
    height = number(table(town, "geonames").get("elev"))
    drains = table(town, "earth", "drains")
    coin = table(country, "cldr", "currency")
    today = f"{now.astimezone(zone) if zone else now:%Y-%m-%d}"
    holiday = next((day for day in rows(table(country, "holidays").get("days")) if isinstance(day, list) and
                    len(day) == 2 and isinstance(day[0], str) and day[0] >= today), None)
    clubs = [c.get("name") for c in rows(table(town, "links").get("clubs")) if isinstance(c, dict)]
    sights = [h.get("name") for h in rows(table(country, "wikidata").get("heritage")) if isinstance(h, dict)]
    bird_rows = rows(table(country, "birds").get("birds"))
    birds = [b[0] for b in bird_rows if isinstance(b, list) and b]
    facts = [
        ("Local time", f"{now.astimezone(zone):%H:%M on %A %d %B}" if zone else ""),
        ("Daylight", daylight_text(card)),
        ("Moon", ", ".join(x for x in (words(moon.get("phase"), 40).capitalize(), f"{lit:.0%} lit"
                                       if lit is not None and 0 <= lit <= 1 else "") if x)),
        ("Weather", weather_text(card)),
        ("Climate", climate_text(card)),
        ("People", f"{people:,.0f}" if people else ""),
        ("Height", f"{height:g} m above sea level" if height is not None else ""),
        ("Founded", (f"{wiki_year:.0f}" if wiki_year > 0 else f"{-wiki_year:.0f} BC") if wiki_year else ""),
        ("Rain runs to", label_list([drains.get("sea"), drains.get("ocean")])),
        ("Clubs", label_list(clubs, 4)),
        ("Languages", label_list(languages(card))),
        ("Currency", label_list([coin.get("name") or table(geo, "currency").get("name"), coin.get("code")])),
        ("Capital", words(geo.get("capital"), 80)),
        ("Continent", words(geo.get("continent"), 40)),
        ("Next holiday", f"{words(holiday[1], 80)}, {words(holiday[0], 10)}" if holiday else ""),
        ("Grows", label_list(rows(table(country, "food", "crops").get("items")), 5)),
        ("Birds", label_list(birds, 5)),
        ("World heritage", label_list(sights, 4)),
    ]
    return [(name, text) for name, text in facts if text]


def card_text(card, now=None):
    lines = [card.label, ""] + [f"{name}: {text}" for name, text in card_facts(card, now)]
    if card.notes:
        lines += ["", *card.notes]
    return "\n".join([*lines, "", "Credits", *all_credits(card)])


def all_credits(*cards):
    return list(dict.fromkeys(line for card in cards for data in (card.place, card.sky, card.weather)
                              for line in credit_lines(data)))


# ---- two places ----------------------------------------------------------------------------------------------------

def awake_together(zone_a, zone_b, now):
    """[(start in A, end in A, start in B, end in B)] for A's day today: when it is waking hours in both."""
    midnight = now.astimezone(zone_a).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    spans = []
    for quarter in range(24 * 4):
        at = midnight + timedelta(minutes=15 * quarter)
        if all(AWAKE[0] <= at.astimezone(zone).hour < AWAKE[1] for zone in (zone_a, zone_b)):
            end = at + timedelta(minutes=15)
            if spans and spans[-1][1] == at:
                spans[-1][1] = end
            else:
                spans.append([at, end])
    return [tuple(t.astimezone(zone) for zone in (zone_a, zone_b) for t in span) for span in spans]


def shared_facts(a, b):
    """[(name, words)] for what two places have in common, worked out from the two answers."""
    towns, lands = (town_facts(a), town_facts(b)), (country_facts(a), country_facts(b))
    first, second = (place_of(table(c.place, "place")) or {} for c in (a, b))

    def same(*path):
        one, other = (words(table(t, *path[:-1]).get(path[-1]), 80) for t in towns)
        return one if one and one == other else ""

    def common(read):
        one, other = (dict.fromkeys(n for n in read(land) if n) for land in lands)
        return [n for n in one if n in other]
    spoken = set(languages(b))
    money = [words(table(land, "cldr", "currency").get("name") or table(land, "geonames", "currency").get("name"), 60)
             for land in lands]
    continents = [words(table(land, "geonames").get("continent"), 40) for land in lands]
    birds = common(lambda land: [words(r[0], 60) for r in rows(table(land, "birds").get("birds"))
                                 if isinstance(r, list) and r])
    crops = common(lambda land: [words(c, 60) for c in rows(table(land, "food", "crops").get("items"))])
    days = common(lambda land: [f"{words(d[1], 60)} ({words(d[0], 10)})" for d in
                                rows(table(land, "holidays").get("days")) if isinstance(d, list) and len(d) == 2])
    twins = any(other.key.split(":")[-1] in table(town, "links", "twins")
                for town, other in ((towns[0], b), (towns[1], a)))
    land = first.get("country")
    facts = [
        ("Twinned", "They are twin towns" if twins else ""),
        ("Country", land if land and land == second.get("country") else ""),
        ("Continent", continents[0] if continents[0] and continents[0] == continents[1] else ""),
        ("Languages", label_list(n for n in languages(a) if n in spoken)),
        ("Currency", money[0] if money[0] and money[0] == money[1] else ""),
        ("Climate", f"Köppen {same('climate', 'kg')}" if same("climate", "kg") else ""),
        ("Rain runs to", same("earth", "drains", "sea") or same("earth", "drains", "ocean")),
        ("Plate", same("earth", "plate")),
        ("Holidays", label_list(days, 3)),
        ("Crops", label_list(crops, 5)),
        ("Birds", label_list(birds, 5)),
    ]
    return [(name, text) for name, text in facts if text]


def compare_text(a, b, now=None):
    now = now or datetime.now(timezone.utc)
    names = [card.label.split(",")[0] for card in (a, b)]
    if names[0] == names[1]:
        names = [a.label, b.label]
    spots = [place_of(table(card.place, "place")) or {} for card in (a, b)]
    zones = [zone_of(card) for card in (a, b)]
    lines = [f"{a.label}  and  {b.label}", ""]
    if all(spot.get("lat") is not None for spot in spots):
        away = distance_m(spots[0]["lat"], spots[0]["lon"], spots[1]["lat"], spots[1]["lon"]) / 1000
        lines.append(f"Distance: about {away:,.0f} km")
    if all(zones):
        times = [now.astimezone(zone) for zone in zones]
        ahead = (times[1].utcoffset() - times[0].utcoffset()).total_seconds() / 60
        gap = "the same time" if not ahead else \
            f"{names[1]} is {duration(abs(ahead))} {'ahead' if ahead > 0 else 'behind'}"
        lines.append(f"Local time: {times[0]:%H:%M %a} in {names[0]}, {times[1]:%H:%M %a} in {names[1]} ({gap})")
        spans = [f"{s:%H:%M} to {e:%H:%M} in {names[0]}, {s2:%H:%M} to {e2:%H:%M} in {names[1]}"
                 for s, e, s2, e2 in awake_together(*zones, now)]
        lines.append(f"Both awake ({AWAKE[0]:02d}:00 to {AWAKE[1]}:00): " + ("; ".join(spans) or "no hours today"))
    for title, read in (("Daylight", daylight_text), ("Weather", weather_text)):
        found = [f"{text} in {name}" for card, name in zip((a, b), names) if (text := read(card))]
        if found:
            lines.append(f"{title}: " + "; ".join(found))
    shared = shared_facts(a, b)
    lines += ["", "In common"] + ([f"{name}: {text}" for name, text in shared] or
                                  ["Nothing in what Together holds about them."])
    notes = list(dict.fromkeys([*a.notes, *b.notes]))
    return "\n".join([*lines, *([""] if notes else []), *notes, "", "Credits", *all_credits(a, b)])


# ---- moments, Live now and the lists -------------------------------------------------------------------------------

def moment_rows(data):
    """[{'time', 'text', 'source', 'key', 'label'}]: the world as it is now, then the last two hours, newest first."""
    out = []
    for item in rows((data or {}).get("now"))[:20] + rows((data or {}).get("moments"))[:100]:
        text = words(item.get("text"), 400) if isinstance(item, dict) else ""
        if not text:
            continue
        try:
            when = datetime.fromisoformat(str(item.get("at")).replace("Z", "+00:00")).astimezone()
        except (ValueError, OverflowError, OSError):
            when = None
        place = next((p for p in rows(item.get("places")) if isinstance(p, dict) and isinstance(p.get("key"), str)
                      and KEY.fullmatch(p["key"])), {})
        out.append({"time": f"{when:%H:%M}" if when else "", "text": text, "source": words(item.get("source"), 120),
                    "key": place.get("key"), "label": words(place.get("label"), 120)})
    return out


def latest_moment(data):
    """The newest thing that happened, for the Home tile, or the first standing fact when nothing has."""
    found = moment_rows({"moments": (data or {}).get("moments")}) or moment_rows(data)
    return (found[0]["time"], found[0]["text"]) if found else None


def live_marks(data):
    """(how many people, [(lat, lon, label)]) for the map."""
    marks = []
    for spot in rows((data or {}).get("places"))[:500]:
        place = place_of(spot)
        count = number(spot.get("count")) if isinstance(spot, dict) else None
        if place and place["lat"] is not None and count is not None and count > 0:
            marks.append((place["lat"], place["lon"], f"{place['label'].split(',')[0]} {count:.0f}"))
    people = (data or {}).get("people")
    return (f"{people:.0f}" if number(people) is not None else words(people, 20) or "0"), marks


def web_address(value):
    """`value` when it is a plain http or https address on a public name or number, otherwise None."""
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{8,500}", value) or "\\" in value:
        return None
    try:
        parts = urllib.parse.urlsplit(value)
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host or port == 0 or "@" in parts.netloc:
        return None
    try:
        return value if public_number(ipaddress.ip_address(host)) else None
    except ValueError:
        pass
    label = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
    if len(host) > 253 or not re.fullmatch(rf"(?:{label}\.)+(?:[a-z]{{2,63}}|xn--[a-z0-9-]{{1,59}})", host):
        return None
    ours = ("local", "localhost", "internal", "lan", "home", "arpa", "test", "invalid", "onion", "intranet", "corp")
    return None if host.rsplit(".", 1)[-1] in ours else value


def public_number(address):
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_global and not address.is_multicast


def reaches_public(url, resolve=socket.getaddrinfo):
    """'' when every address behind the name is a public one, or why it was refused. Asks the name server, so it is
    called only once the owner has said yes. Worker thread."""
    if not web_address(url):
        return "That address was refused: it is not a public web address."
    try:
        found = {row[4][0].split("%")[0] for row in resolve(urllib.parse.urlsplit(url).hostname, None)}
        good = bool(found) and all(public_number(ipaddress.ip_address(a)) for a in found)
    except (OSError, ValueError, UnicodeError):
        return "That address could not be found."
    return "" if good else "That address was refused: it leads to a private network."


def listed(name, data, lat=None, lon=None, limit=LISTED):
    """The stations or receivers in an answer, nearest first: [{'name', 'about', 'url', 'km'}]."""
    out = []
    for item in rows((data or {}).get("stations" if name == "radio" else "receivers"))[:5000]:
        if isinstance(item, list) and len(item) >= 8:
            item = dict(zip(("id", "name", "lat", "lon", "code", "where", "codec", "url"), item))
        if not isinstance(item, dict):
            continue
        title, url = words(item.get("name"), 160), web_address(
            item.get("url") or item.get("stream_url") or item.get("stream"))
        at = number(item.get("lat")), number(item.get("lon"))
        if not title or not url or None in at or not valid_position(*at):
            continue
        if name == "radio":
            about = [words(item.get("where") or item.get("place") or item.get("country"), 80), words(item.get("codec"), 20)]
        else:
            users, room = number(item.get("users")), number(item.get("max"))
            about = [words(item.get("antenna"), 120), f"{users:.0f} of {room:.0f} places in use"
                     if users is not None and room else ""]
        km = number(item.get("distance_km"))
        if km is None and lat is not None and lon is not None:
            km = distance_m(lat, lon, *at) / 1000
        out.append({"name": title, "about": ", ".join(x for x in about if x), "url": url, "km": km})
    out.sort(key=lambda r: (r["km"] is None, r["km"] or 0, r["name"].casefold()))
    return out[:limit]


def list_credits(data):
    """The credit for a list, with its licence and the note about where it came from."""
    source = table(data, "source")
    extra = [words(source.get("licence")), words(source.get("note")), words((data or {}).get("note"))]
    lines = credit_lines(data)
    return lines + [line for line in dict.fromkeys(extra) if line and not any(line in seen for seen in lines)]


# ---- the private file ----------------------------------------------------------------------------------------------

def private_path(home=None):
    return os.path.join(home or os.path.expanduser("~"), ".local", "share", "aiov2_ctl", "together", "private.json")


class Keep:
    """The last place, what may be sent, and the signal's token, in one file only the owner can read. Settings are
    not used, because they are easier to copy about by accident."""

    def __init__(self, path=None):
        self.path = path or private_path()
        self.lock = threading.Lock()

    def read(self):
        data = {}
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    data = parsed(f.read(65536)) or {}
        except OSError:
            pass
        share = rows(data.get("share"))
        token = data.get("token")
        return {"place": self.spot(data.get("place")), "signal_place": self.spot(data.get("signal_place")),
                "share": [key for key, _ in SHARE if key in share],
                "token": token if isinstance(token, str) and TOKEN.fullmatch(token) else ""}

    @staticmethod
    def spot(value):
        place = place_of(value)
        return {"key": place["key"], "label": place["label"]} if place else None

    def write(self, **changes):
        """Whether the change is safely in the file."""
        with self.lock:
            try:
                atomic_write_text(self.path, json.dumps({**self.read(), **changes}, indent=1) + "\n", mode=0o600)
                return True
            except OSError:
                return False


# ---- signals -------------------------------------------------------------------------------------------------------

def signal_body(token, place, readings):
    """What a signal holds and nothing else: counts and a yes or no, never a name, id, position or message."""
    def count(name, key, most):
        value = number(table(readings, name).get(key))
        return {} if value is None else {key: max(0, min(int(value), most))}

    body = {"v": 1, "token": token, "place": place}
    gps, fix = count("gps", "satellites", 100), table(readings, "gps").get("fix")
    gps = {"fix": fix, **gps} if gps and type(fix) is bool else {}          # Together takes both or neither
    for name, part in (("mesh", count("mesh", "nodes", 2000)), ("gps", gps),
                       ("aircraft", count("aircraft", "count", 2000)), ("ships", count("ships", "count", 5000))):
        if part:
            body[name] = part
    return body


class Signals:
    """Sends a signal, and takes it away again. It is off when made: nothing switches it on but switch_on().

    Each press of the switch starts a new turn, and a request left over from an earlier turn is dropped. Requests
    wait for each other, so the one that removes a signal can never overtake one that is still sending it."""

    def __init__(self, client, keep):
        self.client, self.keep = client, keep
        self.on, self.turn = False, 0
        self.out = False                                    # a signal may be there now
        self.wait = 0                                       # when Together asked not to be sent another before
        self.lock = threading.Lock()
        self._token = ""

    def token(self):
        self._token = self._token or self.keep.read()["token"] or secrets.token_urlsafe(24)
        return self._token

    def _ask(self, method, text):
        """(status, what Together said about it)."""
        status, headers, raw = self.client.request(method, SITE + PUBLIC + "/signals",
                                                   {"Content-Type": "application/json"}, text.encode("utf-8"))
        if status == 429 or (status == 503 and "retry-after" in headers):
            self.wait = self.client.clock() + retry_after(headers)
        said = parsed(raw) if status is not None and status >= 400 and len(raw) <= MAX_BYTES else None
        return status, words((said or {}).get("message"))

    def switch_on(self):
        self.on, self.turn = True, self.turn + 1
        return self.turn

    def switch_off(self):
        self.on, self.turn = False, self.turn + 1

    def send(self, text, turn):
        """What to say about it. Anything that means no switches sending off until the next press."""
        with self.lock:
            if not self.on or turn != self.turn:
                return ""
            if self.keep.read()["token"] != self.token() and not self.keep.write(token=self.token()):
                self.switch_off()
                return "The private file could not be saved, so nothing was sent."
            left = math.ceil(self.wait - self.client.clock())
            if left > 0:
                return f"Together asked for a pause, so nothing was sent this time. It ends in {left} seconds."
            status, said = self._ask("POST", text)
            if status is not None and 200 <= status < 300:
                self.out = True
                return f"Sent at {time.strftime('%H:%M')}. It lasts {SIGNAL_MINUTES} minutes and is sent every " \
                       f"{SIGNAL_EVERY // 60}."
            if status is None:
                self.out = True                             # it may have arrived even though the answer did not
                return f"{UNREACHABLE} The next try is in {SIGNAL_EVERY // 60} minutes."
            if status == 429:
                return " ".join(x for x in (said or "Together asked for a pause.",
                                            f"The next try is in {SIGNAL_EVERY // 60} minutes.") if x)
            self.out = False
            self.switch_off()
            return NOT_TAKING if status in (404, 503) else \
                " ".join(x for x in (f"Together did not take this signal ({status}), so sending is off.", said) if x)

    def remove(self):
        """Take away the signal, if one may be there. Switch off first."""
        with self.lock:
            if self.on:                                     # started again while this was waiting
                return ""
            if self.out:
                status, _said = self._ask("DELETE", json.dumps({"token": self.token()}))
                self.out = False
                if status is None or not (200 <= status < 300 or status in (404, 410)):
                    return f"Sending is off. The last signal could not be removed, so it goes by itself within " \
                           f"{SIGNAL_MINUTES} minutes."
                self._token = ""                            # the next signal cannot be tied to this one
                self.keep.write(token="")
                return "Sending is off and the signal has been removed."
            return "Sending is off."
