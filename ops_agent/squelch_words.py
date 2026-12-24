"""Works out simple spoken requests on this device, with fixed rules and no network.

`parse("tune to 98.8")` is ("tune", {"mhz": 98.8}). Each rule has to match everything that was said, so a doubtful
request gives None and never a guess. Nothing about transmitting ever gives an action. Nothing here needs Qt."""
import re

ONES = {"zero": 0, "oh": 0, "nought": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
        "eight": 8, "nine": 9, "niner": 9}
TEENS = {"ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
        "ninety": 90}
HEARD_AS = {"won": "one", "to": "two", "too": "two", "for": "four", "fore": "four", "ate": "eight"}   # only inside a number
POINT = ("point", "decimal", "dot")

# Any of these and the request is left alone, whatever else it says.
SENDING = re.compile(r"\b(?:transmi\w*|tx|broadcast\w*|send\w*|sent|beacon\w*|ptt|push to talk|key(?:ed|ing)? (?:up|down|the)|"
                     r"jam|jams|jammed|jamming|jammer|spoof\w*|replay\w*|call(?:ing)? cq|cq|mayday|say|speak|reply|"
                     r"talk (?:to|on|over|into|back)|deauth\w*|inject\w*)\b")
REFUSING = re.compile(r"\b(?:do not|don't|dont|never|not|without|unless|instead|stop me)\b")

SLIPS = ((r"\b(?:sea|see|c) ?(?:be|bee|b)\b(?= (?:radio|channel|\w+$))", "cb"), (r"\bsiby\b", "cb"),
         (r"\b(?:g ?p ?s|gee pee ess|g p ess)\b", "gps"), (r"\b(?:s ?d ?r|ess dee are)\b", "sdr"),
         (r"\bu ?s ?b\b", "usb"), (r"\b(?:laura|lorra|low ra|lo ra)\b", "lora"),
         (r"\b(?:f ?m|ef em)\b", "fm"), (r"\ba m$", "am"), (r"\b(?:b b c|bee bee see)\b", "bbc"),
         (r"^(?:june|tuna|chune|tuned|turn) (?=(?:to|too|two|2) \d)", "tune "), (r"^tune in to\b", "tune to"),
         (r"^(?:it'?s|is|s) top$", "stop"),                 # how a lone "stop" is often heard
         (r"^tune (?:too (?=\S)|(?:two|2) (?=\d))", "tune to "))
FILLER = (r"^(?:(?:hey|hi|hello|ok|okay|right|so|well|um+|uh+|er+|erm+|please|now|just|squelch|"
          r"(?:can|could|would|will) you|i(?:'d| would) like(?: you)? to|i want(?: you)? to|let's|lets|go ahead and)\s+)+")
TRAILER = r"(?:\s+(?:please|now|for me|thanks|thank you|squelch|if you can|um+|uh+|er+|erm+))+$"

TABS = {"home": "Home", "shortcuts": "Shortcuts", "everything": "Everything", "wi-fi": "Wi-Fi", "wifi": "Wi-Fi",
        "bluetooth": "Bluetooth", "network": "Network", "power": "Power", "battery": "Power", "gps": "GPS", "lora": "LoRa",
        "mesh": "LoRa", "sdr": "SDR", "spectrum": "SDR", "waterfall": "SDR", "radio": "Radio", "decoders": "Decoders",
        "map": "Map", "maps": "Map", "marauder": "Marauder", "flipper": "Flipper", "apps": "Apps", "tools": "Tools",
        "settings": "Settings", "credits": "Credits", "help": "Help", "wiki": "Wiki", "library": "Library",
        "ghost hunt": "Ghost hunt", "together": "Together", "iga": "IGA", "browser": "IGA", "media": "Media",
        "terminal": "Terminal", "satellites": "Satellites", "occupancy": "Occupancy", "favourites": "Favourites",
        "favorites": "Favourites", "files": "Files", "comms plan": "Comms plan", "windows": "Windows",
        "offline maps": "Offline maps", "offline map": "Offline maps", "web access": "Web access", "tool index": "Tool index",   # parts of Map and Tools
        "local ai": "Local AI", "local a i": "Local AI", "local chat": "Local AI"}   # the last is its old name
RAILS = {"gps": "GPS", "lora": "LORA", "sdr": "SDR", "usb": "USB"}
VAGUE = re.compile(r"\b(?:it|that|this|them|something|anything|some|music|game|games|recording|video|file|song|sound|"
                   r"message|a|an|again|back)\b")
STATION = re.compile(r"\b(?:radio|fm|bbc|station|heart|capital|kiss|lbc|classic)\b")
LOWEST, HIGHEST = 0.5, 1766.0                               # MHz a receiver here may cover; the control checks again


def _whole(words):
    """A spoken whole number as its digits, or None. "one forty five" and "one four five" are both 145."""
    if not words:
        return None
    if len(words) == 1 and words[0].isdecimal():
        return words[0]
    if all(w in ONES or w.isdecimal() and len(w) == 1 for w in words):
        return "".join(str(ONES[w]) if w in ONES else w for w in words)
    if "hundred" in words:
        at = words.index("hundred")
        head, rest = _whole(words[:at]) if at else "1", [w for w in words[at + 1:] if w != "and"]
        tail = _whole(rest) if rest else "0"
        return str(int(head) * 100 + int(tail)) if head and tail and int(head) < 10 and int(tail) < 100 else None
    if len(words) == 1 and words[0] in TEENS:
        return str(TEENS[words[0]])
    if words[0] in TENS and len(words) <= 2:
        if len(words) == 1:
            return str(TENS[words[0]])
        return str(TENS[words[0]] + ONES[words[1]]) if ONES.get(words[1]) else None
    if words[0] in ONES and len(words) in (2, 3):
        tail = _whole(words[1:])
        return str(ONES[words[0]]) + tail if tail and len(tail) == 2 else None
    return None


def number(text):
    """The number in these words as text, such as "145.5", or None when any word is not part of one."""
    words = [HEARD_AS.get(w, w) for w in text.split()]
    if len(words) == 1 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", words[0]):
        return words[0]
    at = next((i for i, w in enumerate(words) if w in POINT), None)
    if at is None:
        return _whole(words)
    whole, digits = _whole(words[:at]), _whole(words[at + 1:])
    return f"{whole}.{digits}" if whole and digits else None


def tidy(text):
    """Lower case, one space between words, without the polite and hesitant ones."""
    text = str(text).lower().replace("\u2019", "'")
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"(?<=\d) ?(mhz|khz|megahertz|kilohertz|fm|am)\b", r" \1", text)
    text = re.sub(r"[^\w\s.'-]|_", " ", text)
    text = re.sub(r"\.(?!\d)|(?<!\d)\.", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(FILLER, "", text)
    text = re.sub(TRAILER, "", text)
    for pattern, word in SLIPS:
        text = re.sub(pattern, word, text)
    return text


def forbidden(text):
    """True when this must never become an action: it may be about transmitting, or it says not to do something."""
    plain = re.sub(r"[^a-z']+", " ", str(text).lower().replace("\u2019", "'"))
    return bool(SENDING.search(plain) or REFUSING.search(plain))


def _tune(text):
    found = re.fullmatch(r"(?:tune to|tune the (?:radio|sdr|receiver) to|tune(?! (?:to|two)\b)|set the (?:radio|sdr|receiver) to|listen to|"
                         r"listen on|go to|play) (.+?)(?: (megahertz|mhz|megs|mega|kilohertz|khz))?"
                         r"(?: (?:on |in )?(fm|am|narrow fm|wide fm))?", text)
    value = number(found[1]) if found else None
    if value is None:
        return None
    unit, mode = found[2], found[3]
    mhz = float(value) / (1000 if unit in ("kilohertz", "khz") else 1)
    # A whole number with no unit could be kilohertz, a channel or a misheard word. Only broadcast FM is clear.
    if not unit and "." not in value and not 88 <= mhz <= 108:
        return None
    if not LOWEST <= mhz <= HIGHEST:
        return None
    args = {"mhz": round(mhz, 6)}
    if mode:
        wide = mode == "wide fm" or mode == "fm" and 87.5 <= mhz <= 108      # "98.8 FM" is a broadcast station
        args["mode"] = "WFM" if wide else {"narrow fm": "NFM"}.get(mode, mode.upper())
    return "tune", args


def _cb(text):
    bands = "uk|british|english|eu|european|cept"
    found = re.fullmatch(r"(?:(?:tune to|tune|go to|listen to|listen on|put on|open|play|set) )?(?:the )?"
                         rf"(?:({bands}) )?cb(?: radio)?(?: on)?(?: channel| number)? (.+?)"
                         rf"(?: (?:on )?(?:the )?({bands})(?: band)?)?", text)
    if not found:                                           # "tune to channel 19" can only be CB on this receiver
        found = re.fullmatch(r"(?:tune|go|listen) to()(?: the)? channel (.+?)()", text)
    value = number(found[2]) if found else None
    if value is None or "." in value or not 1 <= int(value) <= 40:
        return None
    args, band = {"channel": int(value)}, found[1] or found[3]
    if band:
        args["band"] = "uk" if band in ("uk", "british", "english") else "eu"
    return "cb", args


def _stop(text):
    if re.fullmatch(r"(?:stop|turn off|switch off|close) (?:the )?(?:cb|cb radio|receiver|scanner)|"
                    r"stop (?:the )?sdr|stop (?:listening|tuning|receiving)", text):
        return "stop_sdr", {}
    if re.fullmatch(r"stop|quiet|silence|shut up|"
                    r"(?:stop|turn off|switch off) (?:the |my )?(?:radio|music|station|audio|sound|playing|playback|videos?|film|movie)", text):
        return "stop_audio", {}
    if re.fullmatch(r"(?:turn|switch) (?:the )?(?:radio|music|station|audio|sound) off", text):
        return "stop_audio", {}
    return None


def _media(text):
    if re.fullmatch(r"(?:play|start|put on|show|watch)(?: me)?(?: some| my| the| a| another| one of my| one of the| any)? (?:videos?|films?|movies?)(?: of mine)?",
                    text):
        return "play_media", {"what": "video"}
    if re.fullmatch(r"(?:play|start|put on)(?: some| my| the| me some)? (?:music|media|songs?|tunes?|tracks?|something)|resume(?: the)?(?: music)?", text):
        return "play_media", {"what": "play"}
    if re.fullmatch(r"(?:play |skip (?:to )?)?(?:the )?next(?: track| song| one| tune)?|skip(?: this| the)?(?: track| song| one)?", text):
        return "play_media", {"what": "next"}
    if re.fullmatch(r"pause(?: the| my)?(?: music| media| track| song| player)?", text):
        return "play_media", {"what": "pause"}
    return None


def _rail(text):
    kind = "(?: (?:rail|power|module|radio))?"
    found = re.fullmatch(rf"(?:turn|switch|power) (?P<on>on|off) (?:the )?(?P<name>\w+){kind}", text) or \
        re.fullmatch(rf"(?:turn|switch|power) (?:the )?(?P<name>\w+){kind} (?P<on>on|off)", text) or \
        re.fullmatch(r"(?P<name>\w+)(?: rail)? (?P<on>on|off)", text)
    if not found or found["name"] not in RAILS:
        return None
    return "rail", {"name": RAILS[found["name"]], "on": found["on"] == "on"}


def _tab(text, tabs):
    known = dict(TABS)
    known.update({str(name).lower(): str(name) for name in tabs})
    found = re.fullmatch(r"(?:open up|open|show me|show|bring up|go to|switch to|take me to) (?:the |my )?(.+?)"
                         r"(?: (?:tab|page|screen))?", text)
    name = known.get(found[1]) if found else None
    return ("open_tab", {"tab": name}) if name else None


def _station(text):
    found = re.fullmatch(r"(?:find|search for|look for|look up|show me) (?:me )?(?:some |a |an |the )?(.+?) (?:radio )?stations?", text)
    if found:
        wrong = re.search(r"\b(?:police|weather|cb|train|petrol|power)\b", found[1])
        return None if wrong or len(found[1]) > 60 else ("find_stations", {"query": found[1]})
    found = re.fullmatch(r"(play|put on|stream|listen to|bring up) (?:the station |(?:the )?radio station )?(.+?)"
                         r"(?: on the radio| station)?", text)
    if not found:
        return None
    verb, query = found[1], found[2]
    if not 2 <= len(query) <= 60 or VAGUE.search(query) or query in ("radio", "the radio", "fm", "am") or \
            not re.search("[a-z]", query):
        return None
    if number(re.sub(r" (?:fm|am|mhz|khz|megahertz|kilohertz)\b", "", query)) is not None:
        return None                                         # a frequency that was not clear enough above
    if verb != "play" and not STATION.search(query):
        return None
    return "play_station", {"query": query}


def _status(text):
    if re.fullmatch(r"what(?:'s| is| are)? you(?: are)? (?:doing|up to|playing)|status|what(?:'s| is) (?:the |your )?status|"
                    r"what(?:'s| is) (?:on|playing|happening|going on|switched on|the battery|the battery level)|"
                    r"how(?:'s| is) the battery|battery(?: level| status)?|"
                    r"how much battery (?:is left|do i have|have i got)", text):
        return "status", {}
    if re.fullmatch(r"list (?:the |your )?tabs|what tabs (?:are there|do you have|have you got)|what can you open", text):
        return "list_tabs", {}
    if re.fullmatch(r"what (?:can|do) (?:you|the radios|my radios) hear(?: now)?|what are (?:the|my) radios hearing(?: now)?", text):
        return "radios", {}
    found = re.fullmatch(r"(?:what|which|list|show me) (?:the |nearby )?(bluetooth|wi-fi|wifi|wi fi) (?:devices|networks)"
                         r"(?: (?:are|is))?(?: (?:there|nearby|near me|around|around me|here|in range))*", text)
    if found:
        return "nearby", {"what": "bluetooth" if found[1] == "bluetooth" else "wi-fi"}
    return None


def parse(text, tabs=()):
    """(action, arguments) for a request that is quite clear, or None. `tabs` adds the names on the screen now."""
    if not isinstance(text, str) or not text.strip() or len(text) > 200 or forbidden(text):
        return None
    said = tidy(text)
    for rule in (_status, _stop, _media, _cb, _tune, _rail):
        found = rule(said)
        if found:
            return found
    return _tab(said, tabs) or _station(said)


def parse_all(text, tabs=()):
    """[(action, arguments), ...] for one request, or two joined by "and" or "then" when each half is quite clear. Else []."""
    one = parse(text, tabs)
    if one is not None:
        return [one]
    if not isinstance(text, str) or len(text) > 200 or forbidden(text):
        return []
    halves = re.split(r",? (?:and then|and also|and|then) ", re.sub(r"[.!?]+\s*$", "", text.strip()), flags=re.I)
    if len(halves) != 2:
        return []
    found = [parse(half, tabs) for half in halves]
    if None in found or found[0][0] == "open_tab":          # opening a tab ends his view, so it can only come last
        return []
    return found
