"""
Kit alerts (#487): share a few short alerts between your own kits over a private Meshtastic channel.

Off unless you switch it on in the LoRa tab. When on, a watch list hit or Bluetooth tracker alert
is sent as one short text tagged "KIT:" on the channel you chose, and the
same tag heard on that channel from another kit becomes a notification here. Only a channel with a private key
is ever used: the public default channel (and any public variant of its key) is refused, as is a channel the radio
passes to an internet (MQTT) server. Nothing is sent while radio silence is on.

Everything here is pure (no Qt, no radio) so it can be tested; mesh_hub.py does the sending.
"""
import time

TAG = "KIT:"
SETTINGS_KEY = "kit_alerts"
MAX_BYTES = 200                 # Meshtastic carries about 228 bytes of text; keep well inside it
RATE = (3, 60.0)                # at most this many kit alerts per this many seconds
DEDUPE_SECONDS = 300.0          # the same alert at most once per window

# notification source -> (short code on the air, label in the LoRa tab)
SOURCES = {"watch": ("watch", "Watch list hits"),
           "bttrackers": ("tracker", "Bluetooth trackers following"),
           "silence": ("planned", "Radio silence notice")}
# Older receivers use the generic Alert label for this new code, so they cannot announce silence as active.
PLANNED = {"source": "silence", "title": "I plan to switch on radio silence."}
CODES = {code: source for source, (code, _) in SOURCES.items()}
CODES["silence"] = "silence"  # older senders
DEFAULTS = {"enabled": False, "channel_index": 1, "sources": {k: True for k in SOURCES}}


def config(settings):
    """The kit alert settings from the saved settings, with defaults for anything missing or malformed."""
    saved = settings.get(SETTINGS_KEY) if isinstance(settings, dict) else None
    saved = saved if isinstance(saved, dict) else {}
    cfg = {"enabled": saved.get("enabled") is True}
    idx = saved.get("channel_index")
    if type(idx) is not int or not 0 <= idx <= 7:
        cfg["enabled"] = False
        idx = DEFAULTS["channel_index"]
    cfg["channel_index"] = idx
    srcs = saved.get("sources") if isinstance(saved.get("sources"), dict) else {}
    cfg["sources"] = {k: srcs.get(k, True) is True for k in SOURCES}
    return cfg


def load():
    from . import data
    try:
        return config(data.load_settings())
    except Exception:
        return config({})


def save(cfg):
    """Merge into the latest saved settings, as the other window preferences do. True once written."""
    from . import data
    return data.save_settings(dict(data.load_settings(), **{SETTINGS_KEY: config({SETTINGS_KEY: cfg})}))


def channel_refusal(snapshot, index):
    """Why `index` may not carry kit alerts, or "" when it may. Only a set-up channel with a private key that is
    not passed to an internet server is accepted; the default public channel is always refused."""
    from ops_agent import lora
    channels = [c for c in (snapshot or {}).get("configured_channels") or [] if isinstance(c, dict)]
    matches = [c for c in channels if type(c.get("index")) is int and c["index"] == index]
    if type(index) is not int or not 0 <= index <= 7 or len(matches) != 1:
        return "Choose one confirmed private channel."
    found = matches[0]
    if found is None:
        return f"Channel {index} is not set up on this radio."
    key = found.get("key")
    if key == lora.KEY_DEFAULT or (index == 0 and key != lora.KEY_PRIVATE):
        return "That is the public default channel. Choose a private channel."
    if key != lora.KEY_PRIVATE:
        return "That channel has no private key. Choose a private channel."
    if found.get("uplink") is not False or found.get("downlink") is not False:
        return "That channel is passed to an internet server. Choose another."
    return ""


class State:
    """What has been sent lately, for the rate limit and dedupe. Kept by the caller."""

    def __init__(self):
        self.told, self.sent = {}, []


def should_send(cfg, entry, state, now=None):
    """True when a notification entry should go to the other kits: kit alerts are on, its source is allowed, it
    is not something we heard from another kit, it is not a repeat inside the dedupe window, and the rate limit
    has room. Records it as sent when True."""
    from .mesh_hub import mesh_should_tell
    if not cfg.get("enabled") or not isinstance(entry, dict):
        return False
    source = entry.get("source")
    if source not in SOURCES or not cfg.get("sources", {}).get(source):
        return False
    title, body = str(entry.get("title") or ""), str(entry.get("body") or "")
    if title.startswith(TAG) or body.startswith(TAG):
        return False                                     # never pass on what another kit told us
    now = time.time() if now is None else now
    limit, window = RATE
    state.sent = [t for t in state.sent if now - t < window]
    if len(state.sent) >= limit:
        return False
    if not mesh_should_tell(state.told, (source, title, body), now, DEDUPE_SECONDS):
        return False
    state.sent.append(now)
    return True


def cut_utf8(text, limit=MAX_BYTES):
    """`text` cut to at most `limit` UTF-8 bytes, never inside a character."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit].decode("utf-8", errors="ignore")


def _clean(text):
    return " ".join(str(text or "").replace("|", "/").split())


def format_message(entry, limit=MAX_BYTES):
    """'KIT:<code> <title>|<body>' cut to `limit` bytes. The title never carries the separator."""
    code = SOURCES.get(entry.get("source"), ("alert",))[0]
    body = _clean(entry.get("body"))
    text = f"{TAG}{code} {_clean(entry.get('title'))}" + (f"|{body}" if body else "")
    return cut_utf8(text, limit)


def parse(text):
    """(source, title, body) from a kit alert's text, or None when it is not one."""
    text = str(text or "").strip()
    if not text.startswith(TAG):
        return None
    head, _, body = text[len(TAG):].partition("|")
    code, _, title = head.partition(" ")
    title = title.strip()
    if not title:
        return None
    return CODES.get(code, "alert"), title, body.strip()


def incoming(activities, seen, cfg):
    """Kit alerts heard on the chosen channel since `seen` (the hub's set of activity keys, None on the first
    look, when nothing is announced). Returns [(summary, (source, title, body, level))]."""
    from . import notify
    if not cfg.get("enabled") or seen is None:
        return []
    out = []
    for a in activities or []:
        if notify.activity_key(a) in seen or a.get("sent") or a.get("kind") != "text":
            continue
        if a.get("channel") != cfg.get("channel_index"):
            continue
        parsed = parse(a.get("summary"))
        if parsed is None:
            continue
        source, title, body = parsed
        who = a.get("from") or "another kit"
        label = SOURCES.get(source, (None, "Alert"))[1]
        level = "hot" if source == "silence" else "warn"
        out.append((a.get("summary"), ("kit", f"Kit {who}: {title}", f"{label}. {body}".strip(". ") if body
                                       else label, level)))
    return out
