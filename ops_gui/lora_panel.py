"""
The LoRa tab: mesh status, nodes heard, a live activity feed and an opt in message box.

It reads the same Meshtastic engine as the ops console (ops_agent.lora.LoRa) through
meshtasticd on localhost, so there is one backend, shared with other tabs and with notifications
through mesh_hub.py: the connection stays open while the LoRa rail is on and either this tab is
showing or mesh notifications are wanted, not only while this tab is showing. Receiving is the
default; sending has to be switched on in the tab each time, because a message goes out over the air.
The helpers at the top are pure so they can be tested without a radio.
"""
import html
import math
import time

from ops_agent import delivery, geo, lora, nodeid

from . import kit_alerts

TICK_MS = 1000
KIT_SOURCE_SHORT = {"watch": "Watch", "bttrackers": "Trackers", "silence": "Silence"}


def kit_channel_choices(snapshot, selected=None):
    """[(channel number, label)] for the kit alerts picker: only private channels the radio has set up, plus the
    saved choice (said to be unusable) when it is not one of them, so the setting is never hidden."""
    out = []
    for c in (snapshot or {}).get("configured_channels") or []:
        if isinstance(c, dict) and not kit_alerts.channel_refusal(snapshot, c.get("index", 0)):
            out.append((c.get("index", 0), channel_label(c)))
    if selected is not None and selected not in [n for n, _ in out]:
        out.append((selected, f"{selected}: not private or not set up"))
    return out


def node_name(info, node_id=""):
    user = (info or {}).get("user") or {}
    return user.get("longName") or user.get("shortName") or str(node_id) or "unknown"


DATED_AFTER_DAYS = 14                # older than this, say the date: "309d ago" made people do sums


def age_text(last_heard, now=None, dated=True):
    """When a node was last heard. The mesh service remembers nodes between runs, with the time it last heard
    each one, so a node can be listed that has not been heard for months. Up to two weeks this is "5m ago",
    "3d ago"; beyond that it is the date ("20 Jan 2026"), which says plainly that it is remembered and not
    heard lately. `dated=False` keeps days however long, for sentences such as "Not heard for 309d"."""
    if not last_heard:
        return "never"
    secs = max(0, int((now or time.time()) - last_heard))
    if secs < 60:
        return "now"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    days = secs // 86400
    if dated and days > DATED_AFTER_DAYS:
        return time.strftime("%d %b %Y", time.localtime(last_heard)).lstrip("0")
    return f"{days}d ago"


def signal_text(snr, rssi=None):
    bits = []
    if snr is not None:
        bits.append(f"{snr:+.1f} dB")
    if rssi is not None:
        bits.append(f"{rssi} dBm")
    return "  ".join(bits) or "-"


CHAT_LIMIT = 300                     # as many as the engine keeps (LoRa.max_chat)


def chat_events(snapshot):
    """The events the Messages view is built from: the engine's own chat list, which telemetry cannot push out,
    or the activity list from an engine too old to keep one."""
    snap = snapshot or {}
    chat = snap.get("chat")
    return chat if isinstance(chat, list) else snap.get("activities") or []


def _number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def link_reading(info):
    """(SNR in dB, RSSI in dBm, when) for the last reading of a node's signal, each None where unknown. The
    engine's own reading of the last packet heard from the node (linkMetrics, which carries RSSI and its time)
    comes first; otherwise the mesh service's SNR, as of when the node was last heard."""
    info = info if isinstance(info, dict) else {}
    link = info.get("linkMetrics") if isinstance(info.get("linkMetrics"), dict) else {}
    snr, rssi = _number(link.get("rxSnr")), _number(link.get("rxRssi"))
    if snr is not None or rssi is not None:
        return snr, rssi, link.get("time")
    snr = _number(info.get("snr"))
    return snr, None, info.get("lastHeard") if snr is not None else None


SIGNAL_HEADER = "SNR / RSSI"


def signal_cell(snr, rssi, when=None, now=None):
    """The figures alone, compact enough for the table: "+6.2 dB  -91 dBm", with "-" in place of a figure that is
    not known and "-" for the whole cell when neither is. The header ("SNR / RSSI") says which is which, and the
    age of the reading is left to the Heard column; signal_tooltip() has the full wording. Never bars, and never a
    distance: signal strength does not say how far away a node is. `when` and `now` are accepted and unused, so
    the call can pass a whole link_reading()."""
    if snr is None and rssi is None:
        return "-"
    return f"{'-' if snr is None else f'{snr:+.1f} dB'}  {'-' if rssi is None else f'{rssi:.0f} dBm'}"


def signal_tooltip(snr, rssi, when=None, now=None):
    """The same reading in full, saying what each figure is and how old it is: "SNR +6.2 dB  RSSI -91 dBm  2m ago"."""
    bits = []
    if snr is not None:
        bits.append(f"SNR {snr:+.1f} dB")
    if rssi is not None:
        bits.append(f"RSSI {rssi:.0f} dBm")
    if not bits:
        return "No signal reading yet."
    if when:
        bits.append(age_text(when, now))
    return "  ".join(bits)


def message_rows(activities, channel=None, limit=CHAT_LIMIT):
    """Text messages and check-ins from the activity list, oldest first, optionally for one channel."""
    rows = []
    for a in activities or []:
        if not isinstance(a, dict) or a.get("kind") not in ("text", "checkin"):
            continue
        if channel is not None and a.get("channel") != channel:
            continue
        rows.append({"time": a.get("time", ""), "who": "Me" if a.get("sent") else a.get("from") or "Unknown",
                     "text": a.get("summary", ""), "channel": a.get("channel", 0), "sent": bool(a.get("sent")),
                     "checkin": a.get("kind") == "checkin",
                     "snr": a.get("rx_snr"), "from_id": a.get("from_id"), "to_id": a.get("to_id"),
                     "packet_id": a.get("packet_id"), "stamp": a.get("stamp"),
                     "state": delivery.delivery_text(a.get("delivery") or {"state": delivery.HANDED})
                     if a.get("sent") else ""})
    return rows[-limit:]


BROADCAST_NUMBER = 0xFFFFFFFF          # the library's broadcast address, written "^all" in its packets


def destination(to_id, self_id=None):
    """Where a packet went: "everyone" (the broadcast address, "^all" or 0xFFFFFFFF), "me" (this radio), "other"
    (another node: this radio only overheard it), or None when the packet did not say."""
    if to_id is None or to_id == "":
        return None
    if str(to_id).strip() == "^all" or nodeid.canonical(to_id) == nodeid.canonical(BROADCAST_NUMBER):
        return "everyone"
    if nodeid.same(to_id, self_id):
        return "me"
    return "other"


def destination_text(to_id, self_id=None, node_info=None, sent=False):
    """The destination in words: "to everyone on the channel", "direct to this radio", "direct to Ann" (sent by
    this radio) or "direct to Ann, overheard". "" when not known."""
    kind = destination(to_id, self_id)
    if kind == "everyone":
        return "to everyone on the channel"
    if kind == "me":
        return "direct to this radio"
    if kind == "other":
        info = None
        for key, value in (node_info or {}).items():
            if nodeid.same(key, to_id):
                info = value
        name = node_name(info, nodeid.canonical(to_id)) if info else nodeid.canonical(to_id)
        return f"direct to {name}" + ("" if sent else ", overheard")
    return ""


def unreadable_text(kind):
    """What to say in place of an encrypted packet's content, which is never shown."""
    if kind == "other":
        return "a direct message to another node; its text is encrypted to them and cannot be read here"
    return "encrypted with a key this radio does not have; its content cannot be read here"


def view_signature(rows):
    """What the Messages view shows, so it is redrawn when a sent message's state changes as well as when a
    message arrives. row_signature() alone stays the identity used for marking what has been read."""
    return tuple((row_signature(r), r.get("state")) for r in rows or [])


def sent_note(ok, want_ack):
    """What the Mesh tab says once Send is pressed. Never just "Sent": that would claim more than is known."""
    if not ok:
        return "Send failed. See the activity feed."
    if want_ack:
        return "Handed to the radio. Waiting for an acknowledgement (see Messages)."
    return "Handed to the radio. Whether anyone received it is not known."


def row_signature(row):
    """A row's identity, stable across refreshes, for marking how far the user has read: the sender (node id when
    known), the radio's packet id when it gave one, the channel and the time (exact when known, else the clock
    text). Without a packet id the text is part of it too. The channel matters: the same words on two channels in
    the same second are two messages."""
    if not row:
        return None
    sender = row.get("from_id") or row.get("who")
    when = row.get("stamp") or row.get("time")
    if row.get("packet_id") is not None:
        return (sender, row["packet_id"], row.get("channel", 0), when)
    return (sender, None, row.get("channel", 0), when, row.get("text"))


def stick_to_bottom(position, maximum, slack=4):
    """Whether a refresh should scroll to the newest message: only when the reader was already at the bottom
    (within `slack` pixels). Someone reading older messages keeps their place."""
    try:
        return position >= maximum - slack
    except TypeError:
        return True


def scroll_after_fill(first_fill, position, maximum, slack=4):
    """Where the Messages view goes after it is filled: "bottom" (the newest message) or "keep" (where the reader
    was). The first time it is filled, and the first time after the channel filter changes, it always goes to the
    newest message: the scroll position then belongs to an empty view or to other messages, and used to leave the
    view at the oldest. After that stick_to_bottom() decides, so someone reading older messages keeps their place."""
    if first_fill:
        return "bottom"
    return "bottom" if stick_to_bottom(position, maximum, slack) else "keep"


def first_fill_done(has_rows, visible):
    """Whether the first fill has really happened. Not while the view is empty, and not while it is hidden behind
    another tab: the view is filled in the background, where it has no size and so no true end to scroll to, and
    the newest message must still be shown when the reader first opens it."""
    return bool(has_rows and visible)


def unread_count(rows, read_mark):
    """Incoming messages after the row last marked as read. Our own messages never count.

    `read_mark` is a row_signature(), not a count: `activities` is capped (message_rows keeps only the newest
    `limit`), so once that cap is reached the *count* of incoming messages stops changing even as new ones arrive
    and old ones fall off the front, and a count-based unread total gets stuck at 0 forever. Tracking identity
    instead keeps counting correctly past the cap; if the marked row has itself scrolled out of the window, every
    incoming row still in it is treated as unread, which is a safer default than staying stuck at 0."""
    if read_mark is None:
        return sum(1 for r in rows if not r["sent"])
    for i, r in enumerate(rows):
        if row_signature(r) == read_mark:
            return sum(1 for r in rows[i + 1:] if not r["sent"])
    return sum(1 for r in rows if not r["sent"])


def message_channels(activities):
    channels = {a.get("channel", 0) for a in activities or []
                if isinstance(a, dict) and a.get("kind") in ("text", "checkin") and a.get("channel", 0) is not None}
    return sorted(channels, key=lambda channel: (isinstance(channel, str), channel))


BUBBLE_PADDING = 8


def bubble_layout(sent, tokens):
    """Alignment, width, surface and edge for a message bubble."""
    return ("right" if sent else "left", 76,
            tokens["tab_hover"] if sent else tokens["row"],
            tokens["toast_info"] if sent else tokens["accent2"])


def message_bubble_html(row, snapshot, tokens):
    """A selectable, wrapping message with its existing delivery and destination details."""
    align, width, surface, edge = bubble_layout(row["sent"], tokens)
    muted = tokens["muted"]
    who = html.escape(str(row["who"]))
    details = ["checked in"] if row["checkin"] else []
    destination = destination_text(row.get("to_id"), snapshot.get("self_id"),
                                   snapshot.get("node_info"), row["sent"])
    if destination:
        details.append(destination)
    if row["state"]:
        details.append(f'({row["state"]})')
    metadata = " ".join([str(row["time"]), f'ch{row["channel"]}', *details])
    body = html.escape(str(row["text"])).replace("\n", "<br>")
    return (f'<table align="{align}" width="{width}%" cellspacing="0" cellpadding="{BUBBLE_PADDING}" '
            f'bgcolor="{surface}"><tr><td>'
            f'<b style="color:{edge}">{who}</b> '
            f'<span style="color:{muted};font-size:11pt">{html.escape(metadata)}</span><br>'
            f'<span style="color:{tokens["text"]}">{body}</span></td></tr></table>'
            '<p style="font-size:4pt;margin:0">&nbsp;</p>')


def conversation_choices(snapshot, expanded=False, selected=None):
    """History filters, with configured channels and heard conversations in the open sidebar."""
    snap = snapshot or {}
    heard = message_channels(chat_events(snap))
    configured = {c.get("index", 0): channel_label(c)
                  for c in snap.get("configured_channels") or [] if isinstance(c, dict)}
    choices = {None: "All channels"}
    if expanded:
        choices.update(configured)
    for channel in heard:
        if channel is not None:
            choices.setdefault(channel, f"Channel {channel}")
    # A configured channel chosen in the sidebar remains selected when it is collapsed.
    if selected in configured and selected not in choices:
        choices[selected] = configured[selected]
    return list(choices.items())


def conversation_selection(choices, selected):
    """Keep the selected history filter by identity, falling back to All channels."""
    return next((i for i, (channel, _) in enumerate(choices) if channel == selected), 0)


def conversation_sidebar_state(expanded=False):
    """Visibility and label for the sidebar toggle, initially collapsed."""
    return bool(expanded), "Hide conversations" if expanded else "Show conversations"


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1 - a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    """Compass bearing from the first point to the second, 0 to 360."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def node_latlon(info):
    """(lat, lon) from a node's position, or None. The one checked converter, ops_agent.geo.latlon()."""
    return geo.latlon(info.get("position")) if isinstance(info, dict) else None


def own_position(node_info, self_id):
    """This mesh node's own position, if it has one (a GPS fix or a fixed position).

    Node ids are compared as strings: node_info may key its entries differently from how self_id
    is reported (one an int, the other a hex string), and a direct dict lookup would then always
    miss, same as it would for every other node here (see radar_points, which compares as strings)."""
    if self_id is None or not node_info:
        return None
    for node_id, info in node_info.items():
        if nodeid.same(node_id, self_id):
            return node_latlon(info)
    return None


def distance_text(km):
    if km is None:
        return "-"
    return f"{km * 1000:.0f} m" if km < 1 else f"{km:.1f} km"


def position_time(info):
    """When a node's position is from, in seconds since the epoch, or None when nobody knows: the position's own
    time when it carries one, otherwise when this app received it (the engine's "positionReceived"). Never when the
    node was last heard: a node heard a minute ago may be sending nothing but a position from hours ago."""
    info = info if isinstance(info, dict) else {}
    position = info.get("position") if isinstance(info.get("position"), dict) else {}
    for value in (position.get("time"), info.get("positionReceived")):
        value = _number(value)
        if value and value > 0:
            return value / 1000.0 if value > 1_000_000_000_000 else value
    return None


def position_age_text(when, now=None):
    """The age of a position for the radar: "position 2h ago", or "position of unknown age"."""
    return f"position {age_text(when, now)}" if when else "position of unknown age"


def radar_tooltip(points):
    """One line per node on the radar: name, distance and how old its position is."""
    return "\n".join(f"{p['name']}: {distance_text(p['km'])}, {p['position_age']}" for p in points or []) \
        or "No other node has a position."


def radar_points(node_info, self_id, own, radius_km, now=None, stale_after=900):
    """Nodes with a position as plot coordinates around `own`, plus the range plotted in km.

    x runs east and y runs north, both scaled so the edge of the plot is 1. The range is twice the
    proximity ring or the farthest node, whichever is larger, so the ring is always visible.
    A dot is stale when its POSITION is older than `stale_after`, or of unknown age, however recently the node
    was heard (position_time()).
    """
    now = now or time.time()
    found = []
    if own:
        for node_id, info in (node_info or {}).items():
            if nodeid.same(node_id, self_id):
                continue
            where = node_latlon(info)
            if not where:
                continue
            km = haversine_km(own[0], own[1], where[0], where[1])
            fixed = position_time(info)
            found.append({"id": str(node_id), "name": node_name(info, node_id), "km": km,
                          "bearing": bearing_deg(own[0], own[1], where[0], where[1]),
                          "inside": km <= radius_km,
                          "position_time": fixed,
                          "position_age": position_age_text(fixed, now),
                          "stale": fixed is None or now - fixed >= stale_after})
    span = max([radius_km * 2] + [p["km"] * 1.1 for p in found]) or 1.0
    for p in found:
        rad = math.radians(p["bearing"])
        p["x"], p["y"] = p["km"] / span * math.sin(rad), p["km"] / span * math.cos(rad)
    found.sort(key=lambda p: p["km"])
    return found, span


def channel_label(channel):
    """ "0: LongFast (primary)", or "0: default name (primary)" when the primary's name is empty."""
    name = channel.get("name") or ("default name" if channel.get("primary") else f"channel {channel.get('index', 0)}")
    return f"{channel.get('index', 0)}: {name}" + (" (primary)" if channel.get("primary") else "")


def channel_choices(snapshot):
    """[(channel number, label)] for the "Send on" list. The channels set up on the radio when the connection gives
    them (configured_channels in the snapshot: the primary first, disabled ones already left out); otherwise, as
    before, the channels with recent activity. The selected channel is always listed, and said not to be set up
    when the radio's list does not have it."""
    snap = snapshot or {}
    configured = [c for c in snap.get("configured_channels") or [] if isinstance(c, dict)]
    sel = snap.get("selected_channel")
    if configured:
        out = [(c.get("index", 0), channel_label(c)) for c in configured]
        if sel is not None and sel not in [n for n, _ in out]:
            out.append((sel, f"Channel {sel} (not set up on this radio)"))
        return out
    items = {}
    for c in snap.get("active_channels") or []:
        items[c["channel"]] = f"Channel {c['channel']}  ({c.get('count', 0)} packets)"
    sel = snap.get("selected_channel")
    if sel is not None and sel not in items:
        items[sel] = f"Channel {sel}"
    if not items:
        items[0] = "Channel 0"
    return sorted(items.items())


def alert_lines(recent_alerts, stale, node_info=None):
    """Newest first: proximity alerts, then nodes not heard for a while."""
    lines = [f"{a.get('time', '')}  {a.get('message', '')}" for a in reversed(recent_alerts or [])]
    for node_id, age in (stale or [])[:5]:
        name = node_name((node_info or {}).get(node_id), node_id)
        lines.append(f"Not heard for {age_text(time.time() - age, dated=False).replace(' ago', '')}: {name}")
    return lines


def _row_distance(info, node_id, self_id, own):
    where = node_latlon(info)
    if not own or not where or nodeid.same(node_id, self_id):
        return "-"
    return distance_text(haversine_km(own[0], own[1], where[0], where[1]))


NAME_MIN_PX = 160                    # the name column never gets less than this, so names stay readable


def column_widths(total, needs, stretch=0, minimum=NAME_MIN_PX):
    """Pixel widths for the node table's columns. Every column but `stretch` (the name) gets what its header and
    cells need, and the name gets all the rest, never less than `minimum`. When the table is too narrow for that,
    the other columns give up width in proportion to what they need, so the name is the last to be cut."""
    total = max(0, int(total))
    needs = [max(0, int(n)) for n in needs]
    if not needs:
        return []
    others = sum(n for i, n in enumerate(needs) if i != stretch)
    if total - others >= minimum:
        widths = list(needs)
    else:
        room = max(0, total - minimum)
        scale = room / others if others else 0.0
        widths = [int(n * scale) for n in needs]
    widths[stretch] = max(0, total - sum(w for i, w in enumerate(widths) if i != stretch))
    return widths


def node_rows(node_info, self_id=None, now=None, own=None):
    """Rows for the node table: this node first, then the rest by when they were last heard."""
    rows = []
    for node_id, info in (node_info or {}).items():
        if not isinstance(info, dict):
            continue
        metrics = info.get("deviceMetrics") or {}
        battery = metrics.get("batteryLevel")
        hops = info.get("hopsAway")
        reading = link_reading(info)
        rows.append({
            "id": str(node_id),
            "name": node_name(info, node_id),
            "signal": signal_cell(*reading, now=now),
            "signal_tip": signal_tooltip(*reading, now=now),
            "heard": age_text(info.get("lastHeard"), now),
            "battery": "-" if battery is None else ("plugged in" if battery > 100 else f"{battery}%"),
            "hops": "-" if hops is None else str(hops),
            "distance": _row_distance(info, node_id, self_id, own),
            "self": nodeid.same(node_id, self_id),
            "_heard": info.get("lastHeard") or 0,
        })
    rows.sort(key=lambda r: (not r["self"], -r["_heard"]))
    return rows


NODE_COLUMNS = ("name", "signal", "distance", "heard", "battery", "hops")

DETAILS_PROMPT = "Move to a node in the list with the arrow keys or the D-pad to see its details."


def right_card(picked, info):
    """What the right-hand card of the Mesh sub-tab shows, as (title, "details" or "activity"): the chosen node's
    details while a node is chosen and its record is there, otherwise Activity as before. The nodes table keeps its
    full height either way."""
    if picked and isinstance(info, dict):
        return "Node details", "details"
    return "Activity", "activity"


def pick_again(picked, chosen):
    """The node chosen after a row is chosen: choosing the row already chosen clears the choice (back to Activity),
    any other row chooses that node."""
    return None if chosen is not None and chosen == picked else chosen


def escape_clears(picked):
    """Whether Escape in the nodes table clears the choice. Only while a node is chosen: otherwise Escape is left
    to the window's own Escape/Back handling."""
    return bool(picked)


def _when(value):
    """A time in seconds since the epoch from a number the library or the engine gave, or None."""
    value = _number(value)
    if not value or value <= 0:
        return None
    return value / 1000.0 if value > 1_000_000_000_000 else value


def precision_text(bits):
    """What the precision a node sent its position with means, or None when it did not say. Meshtastic rounds a
    shared position to `bits` bits; 32 is the exact position. The distances follow Meshtastic's own table (10 bits is
    about 23.3 km, and each further bit halves it): an assumption from its documentation, not checked on a radio."""
    bits = _number(bits)
    if bits is None or bits <= 0:
        return None
    bits = int(bits)
    if bits >= 32:
        return "sent at full precision"
    return f"sent rounded to {bits} bits, so only to within about {distance_text(23.3 / 2 ** (bits - 10))}"


def _pct(value):
    return f"{value:.0f}%" if value >= 10 else f"{value:.1f}%"


def node_details(info, node_id, now=None, self_id=None):
    """The lines of the details block for one node, from its record as the engine keeps it. Only what the node
    reported is shown: anything missing is left out, never shown as zero. A position is shown only when the node sent
    one, with its own age and the precision it was sent with; nothing here is worked out from signal strength."""
    info = info if isinstance(info, dict) else {}
    now = now or time.time()
    user = info.get("user") if isinstance(info.get("user"), dict) else {}
    lines = []
    if user.get("longName"):
        lines.append(f"Name: {user['longName']}")
    if user.get("shortName"):
        lines.append(f"Short name: {user['shortName']}")
    ident = nodeid.canonical(user.get("id") or node_id)
    if ident:
        lines.append(f"Identity: {ident}" + (" (this radio)" if nodeid.same(node_id, self_id) else ""))
    if user.get("hwModel") and str(user["hwModel"]) != "UNSET":
        lines.append(f"Hardware: {user['hwModel']}")
    if user.get("role"):
        lines.append(f"Role: {user['role']}")
    heard = _when(info.get("lastHeard"))
    if heard:
        lines.append(f"Last heard: {age_text(heard, now)}")
    snr, rssi, when = link_reading(info)
    if snr is not None or rssi is not None:
        bits = ([f"SNR {snr:+.1f} dB"] if snr is not None else []) + ([f"RSSI {rssi:.0f} dBm"] if rssi is not None else [])
        when = _when(when)
        lines.append("Signal heard here: " + "  ".join(bits) + f" ({age_text(when, now) if when else 'age not known'})")
    hops = _number(info.get("hopsAway"))
    if hops is not None:
        lines.append(f"Hops away: {hops:.0f}" + (" (heard directly)" if hops == 0 else ""))
    metrics = info.get("deviceMetrics") if isinstance(info.get("deviceMetrics"), dict) else {}
    battery, voltage = _number(metrics.get("batteryLevel")), _number(metrics.get("voltage"))
    if battery is not None:
        lines.append("Power: on external power" if battery > 100 else f"Battery: {battery:.0f}%")
    if voltage is not None and voltage > 0:
        lines.append(f"Voltage: {voltage:.2f} V")
    use, air = _number(metrics.get("channelUtilization")), _number(metrics.get("airUtilTx"))
    if use is not None or air is not None:
        got = _when(info.get("telemetryReceived"))
        bits = ([f"channel {_pct(use)} busy"] if use is not None else []) + \
               ([f"transmitting {_pct(air)} of the time"] if air is not None else [])
        lines.append("Its own report: " + ", ".join(bits) +
                     f" ({age_text(got, now) if got else 'time of the report not known'})")
    where = node_latlon(info)
    if where:
        position = info.get("position") if isinstance(info.get("position"), dict) else {}
        alt = _number(position.get("altitude"))
        text = f"Position it sent: {where[0]:.5f}, {where[1]:.5f}" + (f", {alt:.0f} m up" if alt is not None else "")
        lines.append(f"{text} ({position_age_text(position_time(info), now)})")
        precision = precision_text(position.get("precisionBits"))
        if precision:
            lines.append(f"Position precision: {precision}")
    return lines


def channel_busy_text(node_info, self_id, now=None):
    """How busy the channel is, as this radio's own report of itself (its device telemetry: channelUtilization and
    airUtilTx), with the report's age: "This radio reports the channel 12% busy and has been transmitting 0.4% of the
    time, as of 2m ago". "-" when it has not reported them."""
    info = None
    if self_id is not None:
        for key, value in (node_info or {}).items():
            if nodeid.same(key, self_id) and isinstance(value, dict):
                info = value
    metrics = (info or {}).get("deviceMetrics")
    metrics = metrics if isinstance(metrics, dict) else {}
    use, air = _number(metrics.get("channelUtilization")), _number(metrics.get("airUtilTx"))
    if use is None and air is None:
        return "-"
    bits = []
    if use is not None:
        bits.append(f"the channel {_pct(use)} busy")
    if air is not None:
        bits.append(f"{'has been' if use is not None else 'it has been'} transmitting {_pct(air)} of the time")
    text = "This radio reports " + " and ".join(bits) if use is not None else \
        "This radio reports that " + bits[0]
    got = _when(info.get("telemetryReceived"))
    if got:
        age = age_text(got, now)
        return text + (", as of just now" if age == "now" else f", as of {age}")
    return text + " (when it reported this is not known)"


SPARK_RANGES = {"battery": (0.0, 100.0), "snr": (-20.0, 12.0)}   # what each small chart spans, top to bottom


def series_values(points):
    """The values of a node's history, oldest first, for pixel.spark_columns()."""
    return [p[1] for p in points or [] if isinstance(p, (list, tuple)) and len(p) == 2]


def series_caption(name, points, now=None):
    """The words beside a small chart: "Battery heard here, 12 readings: 80% to 76%, latest 2m ago"."""
    label, fmt = {"battery": ("Battery", lambda v: f"{v:.0f}%"),
                  "snr": ("SNR", lambda v: f"{v:+.1f} dB")}[name]
    values = series_values(points)
    if not values:
        return f"{label}: no readings heard here yet"
    latest = age_text(points[-1][0], now)
    if len(values) == 1:
        return f"{label} heard here, 1 reading: {fmt(values[0])}, {latest}"
    return f"{label} heard here, {len(values)} readings: {fmt(values[0])} to {fmt(values[-1])}, latest {latest}"


def picked_node(row_ids, current_row):
    """The node chosen in the table: the id on the current row, or None when no row is current."""
    if isinstance(current_row, int) and 0 <= current_row < len(row_ids or []):
        return row_ids[current_row]
    return None


def row_of(row_ids, node_id):
    """The row a chosen node is on after the table is rebuilt, or -1 when it is no longer listed."""
    try:
        return list(row_ids or []).index(node_id)
    except ValueError:
        return -1


def point_at(points, x, y, cx, cy, r, reach=10):
    """The id of the radar dot nearest a click at (x, y), if one is within `reach` pixels, using the same
    placement the paint uses (cx + n["x"]*r, cy - n["y"]*r). None when nothing is near. Pure, so the radar's
    right-click hit-test is unit-tested without a screen."""
    best_d, best_id = reach * reach, None
    for n in points or ():
        try:
            px = cx + n["x"] * r
            py = cy - n["y"] * r
        except (TypeError, KeyError):
            continue
        d = (px - x) ** 2 + (py - y) ** 2
        if d <= best_d:
            best_d, best_id = d, n.get("id")
    return best_id


def rows_signature(rows):
    """What the nodes table shows, as a tuple, so a refresh can tell whether anything changed at all."""
    return tuple(tuple(r.get(k) for k in NODE_COLUMNS) + (r.get("signal_tip"), bool(r.get("self")))
                 for r in rows or [])


def activity_feed_text(activities, self_id=None, node_info=None, limit=40):
    """The Activity feed as one block, newest at the top. Built once so the feed is compared and only replaced
    when the text has actually changed, rather than rewritten every tick."""
    lines = [activity_line(a, self_id, node_info) for a in (activities or [])[-limit:]]
    return "\n".join(reversed(lines))


SUBTABS = ("mesh", "messages", "radar")


def present_subtab(name, current):
    """Whether a subtab should rebuild what it shows this tick. Only the subtab on screen is presented; a hidden
    one keeps the latest snapshot and is presented when it is next shown. That way each mesh tick refreshes one
    subtab, not all three, whatever is on screen."""
    return name == current


def radar_signature(points, span, radius, waiting):
    """What the radar actually draws, so it is repainted only when that changes and not every tick. The points'
    places and states, the plot edge, the ring, and whether we are still waiting for our own position."""
    return (bool(waiting), round(float(span or 0.0), 3), round(float(radius or 0.0), 3),
            tuple((p.get("name"), round(p.get("x", 0.0), 4), round(p.get("y", 0.0), 4),
                   bool(p.get("stale")), bool(p.get("inside")), p.get("position_age"),
                   p.get("position_time")) for p in points or []))


def activity_line(a, self_id=None, node_info=None):
    """One line of the Activity feed. When the packet said where it went, the line says so; an encrypted packet's
    content is never shown, only what it was."""
    sig = ""
    where = destination_text(a.get("to_id"), self_id, node_info, sent=bool(a.get("sent")))
    summary = a.get("summary", "")
    if a.get("kind") == "encrypted":
        summary = unreadable_text(destination(a.get("to_id"), self_id))
    if a.get("rx_snr") is not None:
        sig = f"  ({a['rx_snr']:+.1f} dB)"
    arrow = ">" if a.get("sent") else "<"
    if a.get("sent") and isinstance(a.get("delivery"), dict):
        sig = f"  [{delivery.delivery_text(a['delivery'])}]"
    who = f"{a.get('from', '?')} ({where})" if where else a.get("from", "?")
    return f"{a.get('time', '')}  ch{a.get('channel', 0)}  {arrow} {who}: {summary}{sig}"


KEY_WARNINGS = {
    "none": "This channel is not encrypted: anyone with a Meshtastic radio nearby can read what is sent on it.",
    "default": "This channel uses Meshtastic's public default key: anyone with a Meshtastic radio nearby can read "
               "what is sent on it.",
    "public_variant": "This channel uses a simple variant of Meshtastic's public default key, which is just as easy "
                      "to read as the default.",
}


def key_line(snapshot):
    """The standing warning by the message box when anyone nearby can read the channel being sent on (not
    encrypted, the public default key, or a simple variant of it), else "". Nothing is said for a private key, nor
    when the radio's channel list is not available or the key cannot be told: no guessing."""
    snap = snapshot or {}
    sel = snap.get("selected_channel") or 0
    for c in snap.get("configured_channels") or []:
        if isinstance(c, dict) and c.get("index", 0) == sel:
            return KEY_WARNINGS.get(c.get("key"), "")
    return ""


def mqtt_line(snapshot):
    """A standing line when the radio itself is set to pass the channel being sent on to an internet server (its
    MQTT module is on and the channel's uplink is enabled), else "". That is the radio's own configuration, made
    outside this app; the app does not change it and sends nothing itself. Said because "on the mesh" would
    otherwise be taken to mean "by radio only". Nothing is said when the radio does not report it."""
    snap = snapshot or {}
    if snap.get("mqtt_enabled") is not True:
        return ""
    sel = snap.get("selected_channel") or 0
    for c in snap.get("configured_channels") or []:
        if isinstance(c, dict) and c.get("index", 0) == sel and c.get("uplink"):
            also = " It also takes in messages from that server." if c.get("downlink") else ""
            return ("This radio is set to pass this channel's messages on to an internet server (MQTT), so they do "
                    "not stay on the radio mesh." + also)
    return ""


def standing_lines(snapshot):
    """The warnings shown by the message box, one per line: who can read the channel, and whether it leaves the
    radio mesh. "" when there is nothing to say."""
    return "\n".join(line for line in (key_line(snapshot), mqtt_line(snapshot)) if line)


def composer_line(snapshot):
    """Where the message being typed will go. This app only sends to everyone on the chosen channel: "To everyone
    on channel 0 (LongFast)". The channel's own name, or for a primary with an empty name the radio's preset; the
    name is left out when neither is known."""
    snap = snapshot or {}
    sel = snap.get("selected_channel") or 0
    name = ""
    for c in snap.get("configured_channels") or []:
        if isinstance(c, dict) and c.get("index", 0) == sel:
            name = c.get("name") or (snap.get("modem_preset") or "" if c.get("primary") else "")
    return f"To everyone on channel {sel}" + (f" ({name})" if name else "")


def hint(library_ok, service_active, rail):
    """The next step when the mesh is not reachable, in plain words."""
    if not library_ok:
        return "The meshtastic Python library is not installed: pip3 install --user meshtastic (or into a venv)"
    if rail != "on":
        return "The LoRa rail is off."
    if not service_active:
        return "meshtasticd is stopped. Turning the LoRa rail off and on again starts it, or run: sudo systemctl start meshtasticd"
    return ""


def send_block_reason(enabled, connected, text, pending=False):
    if pending:
        return "Sending…"
    if not enabled:
        return "Sending is off."
    if not connected:
        return "Waiting for mesh."
    if not (text or "").strip():
        return "Enter a message."
    return ""


def can_send(enabled, connected, text):
    return not send_block_reason(enabled, connected, text)


def build_panel(win, Switch):
    """Return (widget, activate, deactivate)."""
    import subprocess
    import threading

    from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, QObject, pyqtSignal
    from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen, QPixmap, QTextOption
    from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel,
                                 QDialog, QInputDialog, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea,
                                 QTableWidget, QTableWidgetItem,
                                 QTabWidget, QTextBrowser, QVBoxLayout, QWidget)
    from .foldertabs import FolderTabWidget
    from . import ace_controls, dialogs, lorawan_page, mesh_hub, meshcore_link, pixel, quick_replies, radar, style

    class Signals(QObject):
        ready = pyqtSignal(object)
        notice_done = pyqtSignal(int, bool)
        invalidated = pyqtSignal()
        delivered = pyqtSignal(object)           # a LoRaWorker result, marshalled back onto the Qt thread

    class Radar(QWidget):
        """Nodes around this one by bearing and distance, with the proximity ring."""

        def __init__(self):
            super().__init__()
            self.setMinimumSize(240, 200)
            self.points, self.span, self.radius, self.waiting = [], 1.0, 1.0, True
            self.names = []                              # where each name was last drawn

        def paintEvent(self, _):
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            text = self.palette().color(QPalette.ColorRole.WindowText)
            side = min(self.width(), self.height()) - 36
            cx, cy, r = self.width() / 2, self.height() / 2, side / 2
            ring = QColor(text)
            ring.setAlpha(70)
            p.setPen(QPen(ring, 1))
            p.drawEllipse(QPointF(cx, cy), r, r)
            p.drawLine(QPointF(cx - r, cy), QPointF(cx + r, cy))
            p.drawLine(QPointF(cx, cy - r), QPointF(cx, cy + r))
            if self.span > 0:
                rr = r * self.radius / self.span
                p.setPen(QPen(QColor("#37b24d"), 2))
                p.drawEllipse(QPointF(cx, cy), rr, rr)
            p.setPen(text)
            for label, dx, dy in (("N", 0, -1), ("E", 1, 0), ("S", 0, 1), ("W", -1, 0)):
                p.drawText(QRectF(cx + dx * (r + 16) - 10, cy + dy * (r + 16) - 10, 20, 20),
                           Qt.AlignmentFlag.AlignCenter, label)
            if self.waiting:
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                           "Waiting for this node's position")
                p.end()
                return
            p.setPen(QPen(QColor("#111111"), 1))
            p.setBrush(QColor("#2e9bff"))
            p.drawEllipse(QPointF(cx, cy), 6, 6)
            anchors = []
            metrics = p.fontMetrics()
            for n in self.points:
                p.setBrush(QColor("#868e96") if n["stale"] else QColor("#37b24d") if n["inside"]
                           else QColor("#f59f00"))
                x, y = cx + n["x"] * r, cy - n["y"] * r
                p.drawEllipse(QPointF(x, y), 5, 5)
                name = f"{n['name'][:14]}  {age_text(n['position_time'])}" if n.get("position_time") else n["name"][:14]
                wide = metrics.horizontalAdvance(name) + 2
                anchors.append({"cx": int(x) + 8 + wide // 2, "top": int(y) + 4 - metrics.ascent(), "w": wide,
                                "name": name, "text": name, "sure": True, "rank": int(bool(n["stale"]))})
            p.setPen(text)
            foot = self.height() - 8
            laid = radar.place_labels(anchors, self.width(), foot - metrics.ascent(), chip_h=metrics.height(), gap=1)
            self.names, left_out = laid["chips"], len(laid["tags"])
            for chip in self.names:
                cx_, cy_, wide, high = chip["rect"]
                p.drawText(QRectF(cx_, cy_, wide, high), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, chip["text"])
            more = f"   {left_out} name{'s' if left_out != 1 else ''} not shown: no room" if left_out else ""
            p.drawText(QPointF(10, foot), f"Edge of the plot: {distance_text(self.span)}{more}")
            p.end()

    class Spark(QWidget):
        """A small pixel line chart of one figure over its last readings, drawn as the Home screen draws its own
        (pixel.spark_columns)."""

        def __init__(self, name):
            super().__init__()
            self.name, self.values = name, []
            self.setFixedHeight(26)

        def paintEvent(self, _):
            lo, hi = SPARK_RANGES[self.name]
            p = QPainter(self)
            colour = QColor("#3fe0d0" if self.name == "snr" else "#37b24d")
            prev = None
            for x, y in pixel.spark_columns(self.values, lo, hi, self.width(), self.height()):
                p.fillRect(x, y, 4, 2, colour)
                if prev is not None and prev != y:
                    p.fillRect(x, min(prev, y), 2, abs(prev - y) + 2, colour)
                prev = y
            p.end()

    class NodeTable(QTableWidget):
        """The nodes table. The name column takes the spare width and the others only what they need
        (see column_widths); Qt's own stretch mode let content-sized columns squeeze names to a few letters.
        Escape clears a chosen node, and Enter on the chosen row does too; with nothing chosen Escape is not taken,
        so the window's own Escape/Back still works."""
        on_escape = on_enter = None
        is_picked = staticmethod(lambda: False)

        def event(self, event):
            from PyQt6.QtCore import QEvent
            if event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape \
                    and escape_clears(self.is_picked()):
                event.accept()                   # take Escape before the window's shortcut does
                return True
            return super().event(event)

        def keyPressEvent(self, event):
            if event.key() == Qt.Key.Key_Escape and escape_clears(self.is_picked()) and self.on_escape:
                self.on_escape()
                return
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.on_enter:
                self.on_enter()
                return
            super().keyPressEvent(event)

        def resizeEvent(self, event):
            super().resizeEvent(event)
            self.fit_columns()

        def fit_columns(self):
            head = self.horizontalHeader()
            needs = [0] + [max(self.sizeHintForColumn(c), head.sectionSizeHint(c)) + 12
                           for c in range(1, self.columnCount())]
            for c, w in enumerate(column_widths(self.viewport().width(), needs)):
                head.resizeSection(c, w)

    class MeshPage(QWidget):
        def __init__(self):
            super().__init__()
            self.on_snap = None
            self.on_send_state = None            # the Panel sets this to keep the quick replies in step
            self.lora = None
            self.rows_sig = None
            self.feed_text = None
            self.starting = False
            self.worker = None                   # the LoRaWorker that runs radio I/O off this (Qt) thread
            self._worker_generation = 0
            self.checkin_pending = False
            self.channel_pending = False
            self.send_pending = False            # a send is in flight; the composer stays disabled until it lands
            self.signals = Signals()
            self.signals.ready.connect(self.started)
            self.signals.notice_done.connect(self.notice_finished)
            self.signals.delivered.connect(self.on_delivered)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            root = QVBoxLayout(self)

            head = QFrame()
            head.setObjectName("card")
            hl = QVBoxLayout(head)
            hl.setContentsMargins(6, 2, 6, 2)
            hl.setSpacing(1)
            root.setSpacing(3)
            self.status = QLabel("")
            self.status.setStyleSheet("font-size: 16pt; font-weight: bold;")
            self.status.setWordWrap(True)
            self.note = QLabel("")
            self.note.setStyleSheet("font-size: 12pt; color: #9e9e9e;")
            self.note.setWordWrap(True)
            self.busy = QLabel("Channel use: -")
            self.busy.setStyleSheet("font-size: 12pt;")
            self.busy.setWordWrap(True)
            summary = QHBoxLayout()
            summary.addWidget(self.status, 2)
            summary.addWidget(self.busy, 1)
            hl.addLayout(summary)
            hl.addWidget(self.note)
            root.addWidget(head)

            chans = QHBoxLayout()
            chans.addWidget(QLabel("Send on"))
            self.channel = QComboBox()
            self.channel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.channel.activated.connect(self.pick_channel)
            chans.addWidget(self.channel, 2)
            self.best_b = QPushButton("Best")
            self.best_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.best_b.clicked.connect(self.best_channel)
            chans.addWidget(self.best_b)
            self.follow = Switch()
            self.follow.setAccessibleName("Follow active mesh channel")
            self.follow.clicked.connect(self.toggle_follow)
            self.lock = Switch()
            self.lock.setAccessibleName("Lock mesh channel")
            self.lock.clicked.connect(self.toggle_lock)
            chans.addWidget(QLabel("Follow"))
            chans.addWidget(self.follow)
            chans.addWidget(QLabel("Lock"))
            chans.addWidget(self.lock)
            chans.addStretch(1)
            self.export_b = QPushButton("Export history")
            self.export_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.export_b.clicked.connect(self.export)
            chans.addWidget(self.export_b)
            root.addLayout(chans)
            sharing = QHBoxLayout()
            self.channel_qr_b = QPushButton("Export channel QR")
            self.channel_qr_b.setToolTip("Share all enabled Meshtastic channels and their radio settings.")
            self.channel_qr_b.clicked.connect(self.export_channels)
            self.channel_import_b = QPushButton("Import channel link")
            self.channel_import_b.clicked.connect(self.import_channels)
            sharing.addWidget(self.channel_qr_b)
            sharing.addWidget(self.channel_import_b)
            self.notice_b = QPushButton("Pre-silence notice")
            self.notice_b.setToolTip("Preview one notice to your private kit channel. Radio silence stays unchanged.")
            self.notice_b.clicked.connect(self.send_notice)
            sharing.addWidget(self.notice_b)
            sharing.addStretch(1)
            root.addLayout(sharing)
            sharing = QHBoxLayout()
            # Keep alerts on their own row on the uConsole display.
            self.kit_cfg = kit_alerts.load()
            sharing.addWidget(QLabel("Kit alerts"))
            self.kit_switch = Switch()
            self.kit_switch.setAccessibleName("Share alerts with my kits")
            self.kit_switch.setToolTip("Send short alerts to your other kits on a private channel, and show theirs.")
            self.kit_switch.clicked.connect(self.toggle_kit)
            sharing.addWidget(self.kit_switch)
            self.kit_channel = QComboBox()
            self.kit_channel.setAccessibleName("Private channel for kit alerts")
            self.kit_channel.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self.kit_channel.setMaximumWidth(210)
            self.kit_channel.activated.connect(self.pick_kit_channel)
            sharing.addWidget(self.kit_channel)
            self.kit_sources = {}
            for source, (_, label) in kit_alerts.SOURCES.items():
                if source == "silence":
                    continue  # no automatic transmission when someone requests radio silence
                sw = Switch()
                sw.setAccessibleName("Kit alerts: " + label)
                sw.clicked.connect(lambda _=False, s=source: self.toggle_kit_source(s))
                sharing.addWidget(QLabel(KIT_SOURCE_SHORT[source]))
                sharing.addWidget(sw)
                self.kit_sources[source] = sw
            root.addLayout(sharing)
            self.sync_kit({})

            mid = QHBoxLayout()
            nodes = QFrame()
            nodes.setObjectName("card")
            nl = QVBoxLayout(nodes)
            nl.setContentsMargins(5, 3, 5, 3)
            nl.setSpacing(2)
            cap = QLabel("Nodes heard")
            cap.setStyleSheet("font-size: 13pt; color: #9e9e9e;")
            self.table = NodeTable(0, 6)
            self.table.setHorizontalHeaderLabels(["Name", SIGNAL_HEADER, "Distance", "Heard", "Battery", "Hops"])
            self.table.verticalHeader().setVisible(False)
            self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            # a row can be chosen, as in the other tables of the app: the arrow keys and the D-pad move the current row
            self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            self.table.itemSelectionChanged.connect(self.pick_node)
            self.table.cellClicked.connect(lambda *_: self.clicked_row())
            self.table.on_escape = self.clear_pick
            self.table.on_enter = self.chosen_again
            self.table.is_picked = lambda: self.picked
            self.just_picked = False
            self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
            self.table.horizontalHeader().setStretchLastSection(False)
            self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
            self.picked, self.row_ids, self.last_snap = None, [], {}
            self.last_want_ack = False
            self.show_radar = None                   # the Panel sets this to switch to the radar tab
            # Right-click a node row for its menu. widgetAt returns the table's viewport, so the hooks live there
            # and the row is read with rowAt; the node id is remembered and found again with row_of in menu_do.
            self.table.viewport().menu_target_at = self.node_menu_target_at
            self.table.viewport().menu_do = self.node_menu_do
            self.details = QLabel(DETAILS_PROMPT)
            self.details.setWordWrap(True)
            self.details.setStyleSheet("font-size: 11pt;")
            self.details.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            nl.addWidget(cap)
            nl.addWidget(self.table, 1)
            detail_box = QWidget()
            dl = QVBoxLayout(detail_box)
            dl.setContentsMargins(0, 0, 0, 0)
            dl.addWidget(self.details)
            self.sparks = {}
            for name in ("battery", "snr"):
                caption = QLabel("")
                caption.setStyleSheet("font-size: 10pt; color: #9e9e9e;")
                chart = Spark(name)
                self.sparks[name] = (caption, chart)
                dl.addWidget(caption)
                dl.addWidget(chart)
                caption.hide()
                chart.hide()
            mid.addWidget(nodes, 3)          # the nodes table gets the larger share: names need the room
            feed = QFrame()
            feed.setObjectName("card")
            fl = QVBoxLayout(feed)
            fl.setContentsMargins(5, 3, 5, 3)
            fl.setSpacing(2)
            self.feed_cap = QLabel("Activity")
            self.feed_cap.setStyleSheet("font-size: 13pt; color: #9e9e9e;")
            self.feed = QPlainTextEdit()
            self.feed.setReadOnly(True)
            self.feed.setStyleSheet("font-size: 11pt;")
            dl.addStretch(1)
            self.detail_scroll = QScrollArea()          # the chosen node's details, in the place of Activity
            self.detail_scroll.setWidgetResizable(True)
            self.detail_scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.detail_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.detail_scroll.setWidget(detail_box)
            self.detail_scroll.hide()
            fl.addWidget(self.feed_cap)
            fl.addWidget(self.feed, 1)
            fl.addWidget(self.detail_scroll, 1)
            mid.addWidget(feed, 2)
            root.addLayout(mid, 1)

            self.where = QLabel("")
            self.where.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            self.where.setWordWrap(True)
            root.addWidget(self.where)
            self.keywarn = QLabel("")                    # a quiet standing line, never a pop-up
            self.keywarn.setStyleSheet("font-size: 11pt; color: #f59f00;")
            self.keywarn.setWordWrap(True)
            self.keywarn.hide()
            root.addWidget(self.keywarn)
            row = QHBoxLayout()
            self.allow = Switch()
            self.allow.setAccessibleName("Allow sending mesh messages")
            self.allow.clicked.connect(self.toggle_allow)
            self.allow_on = False
            row.addWidget(QLabel("Allow sending"))
            row.addWidget(self.allow)
            self.entry = QLineEdit()
            self.entry.setPlaceholderText("Message to the mesh")
            self.entry.setStyleSheet("font-size: 13pt; padding: 6px;")
            self.entry.textChanged.connect(self.update_send)
            self.entry.returnPressed.connect(self.send)
            self.send_b = QPushButton("Send")
            self.send_b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.send_b.clicked.connect(self.send)
            row.addWidget(self.entry, 1)
            self.send_reason = QLabel()
            row.addWidget(self.send_reason)
            row.addWidget(self.send_b)
            self.checkin_b = QPushButton("GPS check-in")
            self.checkin_b.setToolTip("Preview and confirm sharing a fresh GPS fix on the selected mesh channel.")
            self.checkin_b.clicked.connect(self.send_checkin)
            row.addWidget(self.checkin_b)
            root.addLayout(row)
            self.mesh_row_holder = QWidget()             # which mesh has the radio (#468), gated by meshcore_engine
            mesh_row = QHBoxLayout(self.mesh_row_holder)
            mesh_row.setContentsMargins(0, 0, 0, 0)
            mesh_row.addWidget(QLabel("Mesh on the LoRa radio"))
            self.mesh_choice = QComboBox()
            self.mesh_choice.setAccessibleName("Mesh on the LoRa radio")
            self.mesh_choice.addItem("Meshtastic", False)
            self.mesh_choice.addItem("MeshCore", True)
            self.mesh_choice.setCurrentIndex(1 if meshcore_link.use_meshcore(win) else 0)
            self.mesh_choice.currentIndexChanged.connect(self.choose_mesh)
            mesh_row.addWidget(self.mesh_choice)
            self.owner = QLabel(meshcore_link.owner_text("off"))
            self.owner.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            mesh_row.addWidget(self.owner)
            mesh_row.addStretch(1)
            root.addWidget(self.mesh_row_holder)
            self.sync_mesh_choice()
            self.update_send()

        def sync_mesh_choice(self):
            """Show the MeshCore selector only when the meshcore_engine Settings gate is on (#468). Off hides
            it and keeps the LoRa tab on Meshtastic, so nothing changes until the feature is switched on."""
            offered = meshcore_link.meshcore_offered(win)
            self.mesh_row_holder.setVisible(offered)
            idx = 1 if meshcore_link.use_meshcore(win) else 0
            if self.mesh_choice.currentIndex() != idx:
                blocked = self.mesh_choice.blockSignals(True)
                self.mesh_choice.setCurrentIndex(idx)
                self.mesh_choice.blockSignals(blocked)

        def choose_mesh(self, _=0):
            """Switching runs in the hub's worker: stop what has the radio, then start the other one."""
            want = bool(self.mesh_choice.currentData())
            if want == meshcore_link.use_meshcore(win) or not hasattr(win, "set_flag"):
                return
            win.set_flag(meshcore_link.MESHCORE_FLAG, want)
            showing = self.lora is not None or self.starting
            if showing:
                self.deactivate()
            hub = win.mesh_hub
            if hasattr(hub, "restart"):
                hub.restart()
            self.show_note("Switching the radio to " + ("MeshCore" if want else "Meshtastic") + "...")
            if showing:
                self.activate()

        # ---- lifecycle
        def activate(self):
            """Ask the shared mesh connection (see mesh_hub.py) for the engine; it may already be open."""
            self.sync_mesh_choice()              # the meshcore_engine gate may have changed in Settings
            if self.lora or self.starting:
                return
            self.starting = True
            self.note_until = 0.0
            self.status.setText("Checking the mesh...")
            win.mesh_hub.acquire("tab", self.signals.ready.emit)

        def started(self, result):
            self.starting = False
            self.note.setText(result["hint"])
            engine = result["lora"]
            self.last_snap = {}
            self._stop_worker()
            if engine is None:
                # no connection, or one that has just been dropped: nothing here may go on using the old one
                self.timer.stop()
                self.lora = None
                self.send_pending = False
                self.allow_on = False
                self.allow.show_state(False)
                self.update_send()
                self.show_note(result["hint"])
                self.status.setText("Mesh not reachable")
                return
            self.lora = engine
            self.send_pending = False
            if getattr(self.lora, "mesh", "") == "meshcore":
                engine.set_allow_sending(False)    # the tab's switch starts off, and so does the engine
            generation = self._worker_generation
            def deliver(result):
                self.signals.delivered.emit(dict(result, worker_generation=generation))
            self.worker = lora.LoRaWorker(engine, deliver).start()
            self.timer.start(TICK_MS)
            self.worker.submit_refresh()         # first paint comes from the worker, not this thread

        def _stop_worker(self):
            self._worker_generation += 1
            self.signals.invalidated.emit()
            self.channel_pending = False
            worker, self.worker = self.worker, None
            if worker is not None:
                worker.stop(join_timeout=0)

        def deactivate(self):
            self.timer.stop()
            self._stop_worker()
            if getattr(self.lora, "mesh", "") == "meshcore":
                self.lora.set_allow_sending(False)
            self.lora = None
            self.starting = False
            self.send_pending = False
            self.allow_on = False
            self.allow.show_state(False)
            self.update_send()
            win.mesh_hub.release("tab")          # the hub closes the connection unless notifications still want it

        def show_note(self, text, hold_s=4.0):
            """A status message (Sent, Exported to ..., a hint) that tick() leaves alone for a few seconds."""
            self.note.setText(text)
            self.note_until = time.time() + hold_s

        # ---- running
        def tick(self):
            """Every timer tick asks the worker for a fresh snapshot. No radio I/O happens here, on the Qt
            thread; the result comes back to on_delivered. Requests coalesce in the worker, so a slow radio
            cannot make ticks pile up."""
            if self.worker is not None:
                self.worker.submit_refresh()

        def on_delivered(self, result):
            """A snapshot the worker has finished producing, delivered on the Qt thread through a signal. The GUI
            only ever reads snapshots that arrive here, never engine state an operation might still be holding."""
            e = self.lora
            if (not e or not isinstance(result, dict)
                    or result.get("worker_generation") != self._worker_generation):
                return
            if result.get("kind") == lora.LoRaWorker.SEND:
                self.send_pending = False
                if result.get("expired"):
                    self.show_note("GPS fix expired before sending. No check-in was sent.")
                elif result.get("connection_changed"):
                    self.show_note("Connection changed. Check the activity feed before sending again.")
                elif result.get("outcome_unknown"):
                    self.show_note("Send outcome unknown. Check whether the message arrived before sending again.")
                else:
                    self.show_note(sent_note(bool(result.get("ok")), self.last_want_ack))
                if result.get("ok") and not self.checkin_pending:
                    self.entry.clear()           # sent: drop the draft. A failed send keeps it for another try.
                self.checkin_pending = False
            snap = result.get("snapshot")
            if not snap or snap.get("active") is False:
                if result.get("kind") != lora.LoRaWorker.SEND or snap:
                    self.signals.invalidated.emit()
                    if time.time() >= self.note_until:
                        self.note.clear()
                self.update_send()
                return
            self.last_snap = snap
            self.sync_kit(snap)
            own = own_position(snap["node_info"], snap.get("self_id"))
            if own:
                e.update_proximity({"lat": own[0], "lon": own[1]}, haversine_km)
            # only the subtab on screen is presented; the others keep the snapshot and are presented when shown
            if self.isVisible():
                self.present(snap, own)
            if self.on_snap:
                self.on_snap(e, snap, own)
            self.update_send()

        def present(self, snap, own):
            """Put the latest snapshot on the Mesh subtab. Called while this subtab is the one on screen, and again
            when the reader switches back to it, so a tick spent on another subtab does not redraw this one."""
            e = self.lora
            if not e:
                return
            self.status.setText(e.get_status())
            hub = win.mesh_hub
            self.owner.setText(meshcore_link.owner_text(hub.owner() if hasattr(hub, "owner") else "meshtastic"))
            tx = snap.get("last_tx_status")
            if time.time() >= self.note_until:          # hold a just-set status (Sent, Exported to...) a moment,
                self.note.setText(f"Sending goes to channel {snap.get('selected_channel', 0)}." +  # rather than
                                  (f"  Last send: {tx}" if tx else ""))                             # overwrite it at once
            self.busy.setText("Channel use: " + channel_busy_text(snap["node_info"], snap.get("self_id")))
            rows = node_rows(snap["node_info"], snap.get("self_id"), own=own)
            sig = rows_signature(rows)
            if sig != self.rows_sig:                     # rebuild only when what is shown has changed
                self.rows_sig = sig
                self.fill_table(rows)
            self.show_details()
            text = activity_feed_text(snap["activities"], snap.get("self_id"), snap.get("node_info"))
            if text != self.feed_text:                   # replace the feed only when its text has changed
                self.feed_text = text
                self.feed.setPlainText(text)
            self.sync_channels(snap)
            self.where.setText(composer_line(snap) if getattr(self.lora, "mesh", "") != "meshcore" else
                               f"To everyone on MeshCore {snap.get('selected_channel')} "
                               f"(up to {meshcore_link.meshcore_engine.MAX_TEXT} bytes)")
            warning = standing_lines(snap)
            self.keywarn.setText(warning)
            self.keywarn.setVisible(bool(warning))

        def fill_table(self, rows):
            """Write the node rows into the table cell by cell, reusing the items and changing only the cells whose
            text has moved on, rather than building every cell fresh for one change."""
            if self.table.rowCount() != len(rows):
                self.table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, key in enumerate(NODE_COLUMNS):
                    text = row[key] + (" (this node)" if key == "name" and row["self"] else "")
                    item = self.table.item(r, c)
                    if item is None:
                        item = QTableWidgetItem(text)
                        self.table.setItem(r, c, item)
                    elif item.text() != text:
                        item.setText(text)
                    if key == "signal":
                        item.setToolTip(row["signal_tip"])
            self.row_ids = [row["id"] for row in rows]
            keep = row_of(self.row_ids, self.picked)
            if keep >= 0:                                # the chosen node stays chosen when the table is rebuilt
                self.table.blockSignals(True)
                self.table.selectRow(keep)
                self.table.blockSignals(False)
            self.table.fit_columns()

        def node_menu_target_at(self, pos):
            """The menu for a node row: show its details or go back to activity, show it on the radar (only when
            it and this node both have a position), copy its node id and its position."""
            r = self.table.rowAt(pos.y())
            if not (0 <= r < len(self.row_ids)):
                return None
            node_id = self.row_ids[r]
            snap = self.last_snap or {}
            info = (snap.get("node_info") or {}).get(node_id)
            where = node_latlon(info)
            own = own_position(snap.get("node_info"), snap.get("self_id"))
            pos_text = ""
            if where:
                from . import gps_track
                pos_text = gps_track.format_position(where[0], where[1], getattr(win, "gps_format", "decimal"))
            self._menu_node = {"id": node_id, "pos": pos_text}
            return ("lora_node", {"picked": node_id == self.picked, "can_radar": bool(where and own),
                                  "id": node_id is not None, "pos": bool(pos_text)})

        def node_menu_do(self, item_id):
            node = getattr(self, "_menu_node", None)
            if not node:
                return
            node_id = node["id"]
            if item_id == "details":
                if node_id == self.picked:
                    self.clear_pick()                        # back to activity
                else:
                    r = row_of(self.row_ids, node_id)
                    if r >= 0:
                        self.table.selectRow(r)              # fires pick_node -> shows the details
            elif item_id == "radar":
                if self.show_radar:
                    self.show_radar()
            elif item_id == "copy_id":
                win.copy_text(node_id, "Node ID copied.")
            elif item_id == "copy_pos":
                win.copy_text(node["pos"], "Position copied.")

        # ---- the chosen node
        def pick_node(self):
            chosen = picked_node(self.row_ids, self.table.currentRow())
            if chosen is not None and chosen != self.picked:
                self.picked, self.just_picked = chosen, True
            self.show_details()

        def clicked_row(self):
            """A click on a row: the press that chose it is not a second choice; a click on the chosen row is."""
            if self.just_picked:
                self.just_picked = False
                return
            self.chosen_again()

        def chosen_again(self):
            self.just_picked = False
            self.picked = pick_again(self.picked, picked_node(self.row_ids, self.table.currentRow()))
            if self.picked is None:
                self.clear_pick()
            else:
                self.show_details()

        def clear_pick(self):
            """Back to Activity, the way the other tables clear a choice: the selection is cleared quietly."""
            self.picked, self.just_picked = None, False
            self.table.blockSignals(True)
            self.table.clearSelection()
            self.table.blockSignals(False)
            self.show_details()

        def show_details(self):
            snap = self.last_snap or {}
            info = (snap.get("node_info") or {}).get(self.picked) if self.picked else None
            text = "\n".join(node_details(info, self.picked, self_id=snap.get("self_id"))) if info else DETAILS_PROMPT
            title, shows = right_card(self.picked, info)
            self.feed_cap.setText(title)
            self.feed.setVisible(shows == "activity")
            self.detail_scroll.setVisible(shows == "details")
            if text != self.details.text():
                self.details.setText(text)
            series = ((snap.get("node_series") or {}).get(self.picked) or {}) if info else None
            for name, (caption, chart) in self.sparks.items():
                points = (series or {}).get(name) or []
                caption.setVisible(series is not None)
                caption.setText(series_caption(name, points) if series is not None else "")
                chart.setVisible(len(points) >= 2)
                values = series_values(points)
                if values != chart.values:
                    chart.values = values
                    chart.update()

        # ---- channels and export
        def sync_channels(self, snap):
            choices = channel_choices(snap)
            current = [(self.channel.itemData(i), self.channel.itemText(i)) for i in range(self.channel.count())]
            if current != choices:
                self.channel.blockSignals(True)
                self.channel.clear()
                for number, label in choices:
                    self.channel.addItem(label, number)
                self.channel.blockSignals(False)
            idx = self.channel.findData(snap.get("selected_channel"))
            if idx >= 0 and idx != self.channel.currentIndex():
                self.channel.setCurrentIndex(idx)
            self.follow.show_state(bool(snap.get("auto_follow_channel")))
            self.lock.show_state(bool(snap.get("channel_locked")))

        def pick_channel(self, _=0):
            if self.lora and self.channel.currentData() is not None:
                self.lora.set_selected_channel(self.channel.currentData())
                self.tick()

        def best_channel(self):
            if self.lora:
                self.lora.jump_to_best_channel()
                self.tick()

        def toggle_follow(self):
            if self.lora:
                self.lora.toggle_auto_follow_channel()
                self.tick()

        def toggle_lock(self):
            if self.lora:
                self.lora.toggle_channel_lock()
                self.tick()

        def export(self):
            if not self.lora:
                return
            from ops_agent.preferences import export_telemetry_snapshot
            snap = self.lora.snapshot()
            own = own_position(snap["node_info"], snap.get("self_id"))
            path = export_telemetry_snapshot(snap, {"lat": own[0], "lon": own[1]} if own else None)
            self.show_note(f"Exported to {path}" if path else "Export failed.")

        def export_channels(self):
            if dialogs.confirm(self, "The QR code contains the keys for all enabled channels. Anyone who scans it "
                               "can use those channels. Only share it with people you trust.",
                               "Export channel QR", yes="Show QR", no="Cancel"):
                self.share_channels()

        def import_channels(self):
            engine = self.lora
            connection = engine.connection_token() if engine else None
            url, ok = QInputDialog.getText(self, "Import channel link", "Paste a Meshtastic channel link:",
                                           QLineEdit.EchoMode.Password)
            if not ok:
                return
            try:
                settings = mesh_hub.channel_set(url)
            except (ValueError, ImportError):
                self.show_note("Invalid or unsupported Meshtastic channel link.")
                return
            if dialogs.confirm(self, f"Import {len(settings.settings)} channel(s)? This overwrites channels starting "
                               "at channel 0 and changes the radio's LoRa settings, which may affect connectivity "
                               "and the configured region.", "Import channel link", yes="Import", no="Cancel"):
                if self.lora is engine and engine and engine.connection_token() == connection:
                    self.share_channels(url, connection)
                else:
                    self.show_note("Mesh connection changed. Reopen the import.")

        def share_channels(self, url=None, connection=None):
            engine = self.lora
            if not engine or self.channel_pending or self.send_pending or getattr(engine, "mesh", "") == "meshcore":
                return
            connection = connection or engine.connection_token()
            generation = self._worker_generation

            def completed(ok, shared_url):
                if self.lora is not engine or generation != self._worker_generation:
                    return
                self.channel_pending = False
                self.update_send()
                if not ok:
                    self.show_note("Channel operation failed. Check the radio settings before retrying.")
                elif shared_url is None:
                    self.show_note("Channel settings sent to the radio.")
                    self.tick()
                else:
                    self.show_channel_qr(shared_url)

            if win.mesh_hub.share_channels(engine, connection, completed, url):
                self.channel_pending = True
                self.update_send()
            else:
                self.show_note("Mesh is busy. Try again in a moment.")

        def show_channel_qr(self, url):
            # Feed the secret through stdin, never command arguments or a temporary file.
            try:
                png = subprocess.run(["qrencode", "-t", "PNG", "-o", "-", "-s", "3"],
                                     input=url.encode("ascii"), capture_output=True, check=True, timeout=5).stdout
                image = QPixmap()
                if not image.loadFromData(png):
                    raise ValueError
            except FileNotFoundError:
                self.show_note("Install qrencode to display channel QR codes.")
                return
            except (ValueError, subprocess.SubprocessError, OSError):
                self.show_note("Could not generate the channel QR code.")
                return
            dlg = QDialog(self)
            dlg.setWindowTitle("Meshtastic channel QR")
            layout = QVBoxLayout(dlg)
            message = QLabel("Contains channel keys. Share privately.")
            layout.addWidget(message)
            qr = QLabel()
            qr.setPixmap(image)
            qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(qr)
            close = QPushButton("Close")
            close.clicked.connect(dlg.accept)
            layout.addWidget(close)
            dlg.exec()
            dlg.deleteLater()

        # ---- sending
        # ---- kit alerts (#487)
        def sync_kit(self, snap):
            choices = kit_channel_choices(snap, self.kit_cfg["channel_index"])
            current = [(self.kit_channel.itemData(i), self.kit_channel.itemText(i))
                       for i in range(self.kit_channel.count())]
            if current != choices:
                blocked = self.kit_channel.blockSignals(True)
                self.kit_channel.clear()
                for number, label in choices:
                    self.kit_channel.addItem(label, number)
                self.kit_channel.blockSignals(blocked)
            idx = self.kit_channel.findData(self.kit_cfg["channel_index"])
            if idx >= 0 and idx != self.kit_channel.currentIndex():
                self.kit_channel.setCurrentIndex(idx)
            self.kit_switch.show_state(bool(self.kit_cfg["enabled"]))
            self.notice_b.setVisible(self.kit_cfg["enabled"] and self.kit_cfg["sources"]["silence"])
            for source, sw in self.kit_sources.items():
                sw.show_state(bool(self.kit_cfg["sources"].get(source)))

        def _save_kit(self, cfg):
            candidate = kit_alerts.config({kit_alerts.SETTINGS_KEY: cfg})
            if not kit_alerts.save(candidate):
                self.show_note("Kit alert settings could not be saved. Alerts paused for this session.")
                candidate["enabled"] = False
            self.kit_cfg = candidate
            hub = getattr(win, "mesh_hub", None)
            if hub is not None and hasattr(hub, "kit_cfg"):
                hub.kit_queue = []
                hub.kit_cfg = self.kit_cfg
            self.sync_kit(self.last_snap)

        def toggle_kit(self):
            cfg = dict(self.kit_cfg)
            if not cfg["enabled"]:
                reason = kit_alerts.channel_refusal(self.last_snap, cfg["channel_index"])
                if reason:
                    self.show_note("Kit alerts stay off. " + reason)
                    self.kit_switch.show_state(False)
                    return
            cfg["enabled"] = not cfg["enabled"]
            self._save_kit(cfg)
            self.show_note("Kit alerts on: channel {}.".format(cfg["channel_index"]) if cfg["enabled"]
                           else "Kit alerts off.")

        def pick_kit_channel(self, _=0):
            number = self.kit_channel.currentData()
            if number is None:
                return
            cfg = dict(self.kit_cfg, channel_index=int(number))
            reason = kit_alerts.channel_refusal(self.last_snap, cfg["channel_index"])
            if reason and cfg["enabled"]:
                cfg["enabled"] = False
                self.show_note("Kit alerts switched off. " + reason)
            self._save_kit(cfg)

        def toggle_kit_source(self, source):
            sources = dict(self.kit_cfg["sources"])
            sources[source] = not sources.get(source)
            self._save_kit(dict(self.kit_cfg, sources=sources))

        def toggle_allow(self):
            if (getattr(self.lora, "mesh", "") == "meshcore" and not self.allow_on
                    and not meshcore_link.meshcore_send_allowed(win)):
                return                           # MeshCore sending is gated off in Settings (meshcore_send)
            self.allow_on = not self.allow_on
            self.allow.show_state(self.allow_on)
            if getattr(self.lora, "mesh", "") == "meshcore":
                self.lora.set_allow_sending(self.allow_on)
            self.update_send()

        def update_send(self, *_):
            # while a send is in flight the composer is held, so a second send cannot be started until the first
            # one has landed (issue #254)
            ready = not self.send_pending and not self.channel_pending and bool(self.worker)
            on_meshcore = getattr(self.lora, "mesh", "") == "meshcore"
            send_locked = on_meshcore and not meshcore_link.meshcore_send_allowed(win)
            if send_locked and self.allow_on:       # the gate was turned off: fall back to listen only
                self.allow_on = False
                self.allow.show_state(False)
                if self.lora is not None:
                    self.lora.set_allow_sending(False)
            reason = send_block_reason(self.allow_on, bool(self.lora and self.worker), self.entry.text(), self.send_pending)
            if not reason and on_meshcore:
                reason = meshcore_link.length_reason(self.entry.text())
            if self.channel_pending:
                reason = "Updating mesh channels…"
            share_ready = ready and bool(self.lora) and not on_meshcore
            self.channel_qr_b.setEnabled(share_ready)
            self.channel_import_b.setEnabled(share_ready)
            self.notice_b.setEnabled(share_ready and self.allow_on)
            self.send_reason.setText(reason)
            self.send_reason.setVisible(bool(reason))
            self.send_b.setEnabled(not reason)
            self.checkin_b.setEnabled(ready and self.allow_on and bool(self.lora) and not on_meshcore)
            self.allow.setEnabled(not self.send_pending and not self.channel_pending and not send_locked)
            self.entry.setEnabled(ready and self.allow_on and bool(self.lora))
            if self.on_send_state:
                self.on_send_state()

        def quick_state(self, viewed):
            """(can press, line of text) for the quick replies, from the same gates as the message box."""
            snap = self.last_snap or {}
            channel = snap.get("selected_channel")
            blocked = send_block_reason(self.allow_on, bool(self.lora and self.worker), "reply", self.send_pending)
            if self.channel_pending:
                blocked = "Updating mesh channels…"
            elif not self.allow_on and not self.send_pending:
                blocked = "Sending is off. Switch on Allow sending in the Mesh tab to use quick replies."
                if getattr(self.lora, "mesh", "") == "meshcore" and not meshcore_link.meshcore_send_allowed(win):
                    blocked = "MeshCore is listen only. Allow sending on MeshCore in Settings > Mesh and GPS first."
            note = self.note.text() if not self.send_pending and time.time() < getattr(self, "note_until", 0) else ""
            where = (f"To everyone on MeshCore {channel}" if getattr(self.lora, "mesh", "") == "meshcore"
                     else composer_line(snap))
            return quick_replies.bar_state(blocked, note, viewed, channel, "Press to send. " + where)

        def send_quick_reply(self, text, viewed):
            """Send the quick reply a person just pressed, the way a typed message goes. The channel is the one
            the bar named, so following a busy channel cannot redirect it; the message draft is left alone."""
            if not self.quick_state(viewed)[0]:
                return False
            return self.send_text(text, channel_index=self.last_snap["selected_channel"])

        def send_notice(self):
            if self.send_pending or self.channel_pending or not self.allow_on or not self.worker:
                return
            worker, cfg, generation = self.worker, self.kit_cfg, self._worker_generation
            if self.kit_channel.currentData() != cfg["channel_index"]:
                self.show_note("Select your private kit channel first.")
                return

            def allowed():
                return (self.worker is worker and self.kit_cfg is cfg and self.allow_on
                        and not self.channel_pending and not getattr(win, "_closing", False))

            def confirm(index, text):
                return dialogs.confirm(self, f"Send once now to private kit channel {index}?\n\n{text}\n\n"
                                       "Confirm only your kits hold the key. This does not switch on radio silence.",
                                       "Pre-silence notice", yes="Send once", no="Cancel", default="no")

            self.send_pending = True
            self.update_send()
            reason = mesh_hub.silence_notice(win.mesh_hub, self.lora, cfg, allowed, confirm,
                                             lambda ok: self.signals.notice_done.emit(generation, ok))
            if reason and self.worker is worker:
                self.send_pending = False
                self.update_send()
                self.show_note(reason)

        def notice_finished(self, generation, ok):
            if generation != self._worker_generation:
                return
            self.send_pending = False
            self.update_send()
            self.show_note("Notice handed to the radio. Delivery unconfirmed. Silence unchanged." if ok else
                           "Notice handoff unconfirmed. No retry. Silence unchanged.")

        def send_checkin(self):
            from . import dialogs, position
            engine, worker = self.lora, self.worker
            if self.send_pending or self.channel_pending or not self.allow_on or engine is None or worker is None or getattr(self.lora, "mesh", "") == "meshcore":
                return
            token = engine.connection_token()
            channel = (self.last_snap or {}).get("selected_channel")
            if token is None or type(channel) is not int:
                self.show_note("Wait for the current mesh channel before sending a check-in.")
                return
            fix = position.checkin_fix(win)
            if fix is None:
                self.show_note("A fresh GPS fix is needed. Check GPS and try again.")
                return
            coordinates, deadline = fix
            message = engine.format_checkin_message(coordinates)
            if not message:
                return
            if not dialogs.confirm(self, f"Channel {channel}\n\n{message}", "Share GPS check-in",
                                   yes="Send check-in", no="Cancel", default="no"):
                return
            if (not self.allow_on or self.send_pending or self.channel_pending or self.lora is not engine or self.worker is not worker
                    or (self.last_snap or {}).get("selected_channel") != channel):
                self.show_note("Mesh sending state changed. Open a new preview.")
                return
            latest = position.checkin_fix(win)
            if (latest is None or time.monotonic() >= deadline
                    or engine.format_checkin_message(latest[0]) != message):
                self.show_note("GPS fix changed or expired. Open a new preview.")
                return
            want_ack = delivery.want_ack_setting(win.flag("mesh_want_ack") if hasattr(win, "flag") else None)
            if not self.queue_send(message, want_ack, deadline=min(deadline, latest[1]), channel_index=channel,
                                   expected_connection=token):
                self.show_note("The mesh cannot queue the check-in. Try again.")

        def send(self):
            self.send_text(self.entry.text())

        def send_text(self, text, **constraints):
            """The checks and the send for a message a person wrote or chose. Returns whether it was queued."""
            if self.send_pending or self.channel_pending or self.worker is None:
                return False
            text = text.strip()
            if not can_send(self.allow_on, bool(self.lora), text):
                return False
            if getattr(self.lora, "mesh", "") == "meshcore" and meshcore_link.length_reason(text):
                return False
            want_ack = delivery.want_ack_setting(win.flag("mesh_want_ack") if hasattr(win, "flag") else None)
            return self.queue_send(text, want_ack, **constraints)

        def queue_send(self, text, want_ack, **constraints):
            """The shared, gated send path. Check-ins and quick replies never clear the message draft."""
            worker = self.worker
            if not can_send(self.allow_on, bool(worker and self.lora), text) or self.send_pending or self.channel_pending:
                return False
            queued = worker.submit_send(text, want_ack=want_ack, **constraints)
            if queued:
                self.last_want_ack = want_ack
                self.checkin_pending = bool(constraints)
                self.send_pending = True
            self.update_send()
            return queued

    class ChatBrowser(QTextBrowser):
        """Keep the native text selection and scrolling, with pixel-cut bubble edges."""

        def __init__(self):
            super().__init__()
            self.bubble_directions = []
            self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)

        def paintEvent(self, event):
            super().paintEvent(event)
            painter = QPainter(self.viewport())
            layout = self.document().documentLayout()
            tokens = style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]
            for frame, sent in zip(self.document().rootFrame().childFrames(), self.bubble_directions):
                # Qt reports the table origin at its padded content edge.
                rect = layout.frameBoundingRect(frame).translated(
                    -self.horizontalScrollBar().value() - BUBBLE_PADDING,
                    -self.verticalScrollBar().value() - BUBBLE_PADDING)
                if not rect.intersects(QRectF(self.viewport().rect())):
                    continue
                rect = QRectF(rect.toAlignedRect()).adjusted(0, 0, -1, -1)
                shape = ace_controls.shape(rect, 2)
                square = QPainterPath()
                square.addRect(rect.adjusted(0, 0, 1, 1))
                painter.fillPath(square.subtracted(shape), QColor(tokens["field"]))
                painter.setPen(QPen(QColor(bubble_layout(sent, tokens)[3]), 1))
                painter.drawPath(shape)
            painter.end()

    class MessagesPage(QWidget):
        """Every text message and check-in heard or sent, newest at the bottom, with a channel filter."""

        def __init__(self):
            super().__init__()
            self.read_mark, self.last_sig, self.rows = None, None, []
            self.first_fill = True               # the next fill shows the newest message (scroll_after_fill)
            self.snapshot = {}
            self.choices = [(None, "All channels")]
            self.sidebar_open, toggle_text = conversation_sidebar_state()
            root = QVBoxLayout(self)
            bar = QHBoxLayout()
            self.count = QLabel("No messages yet.")
            self.count.setStyleSheet("font-size: 12pt; font-weight: bold;")
            self.channel = QComboBox()
            self.channel.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.channel.addItem("All channels", None)
            self.channel.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.channel.setMinimumContentsLength(12)
            self.channel.activated.connect(self.filter_changed)
            reply = ace_controls.DepthButton("Reply on Mesh")
            reply.setToolTip("Reply on the Mesh tab")
            reply.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            reply.clicked.connect(self.reply)
            self.sidebar_toggle = ace_controls.DepthButton(toggle_text)
            self.sidebar_toggle.setToolTip("Open or close the conversation list")
            for button in (self.sidebar_toggle, reply):
                button.setProperty("aceCompact", True)
                button.setFixedHeight(ace_controls.COMPACT_HEIGHT)
            self.sidebar_toggle.setCheckable(True)
            self.sidebar_toggle.toggled.connect(self.toggle_sidebar)
            bar.addWidget(self.sidebar_toggle)
            bar.addWidget(self.channel, 1)
            bar.addWidget(self.count, 1)
            bar.addWidget(reply)
            root.addLayout(bar)
            box = QFrame()
            box.setObjectName("card")
            bl = QVBoxLayout(box)
            self.view = ChatBrowser()
            self.view.setStyleSheet("font-size: 13pt;")
            self.view.menu_target = self.messages_menu_target
            self.view.menu_do = self.messages_menu_do
            bl.addWidget(self.view)
            history = QHBoxLayout()
            self.sidebar = QListWidget()
            self.sidebar.setAccessibleName("Conversations")
            self.sidebar.setMinimumWidth(165)
            self.sidebar.setMaximumWidth(240)
            self.sidebar.setTextElideMode(Qt.TextElideMode.ElideRight)
            self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.sidebar.currentRowChanged.connect(self.select_conversation)
            self.sidebar.hide()
            history.addWidget(self.sidebar, 1)
            history.addWidget(box, 3)
            root.addLayout(history, 1)
            self.on_reply = None
            self.on_quick = self.quick_state = None      # the Panel sets these to the Mesh page's own functions
            self.quick = quick_replies.build_bar(self.quick_chosen)
            self.quick.hide()
            root.addWidget(self.quick)

        def messages_menu_target(self):
            """The right-click menu for the messages view: reply on the Mesh tab (navigates only; sending stays
            behind Allow sending) and copy the selection when there is one."""
            return ("lora_messages", {"has_selection": self.view.textCursor().hasSelection()})

        def messages_menu_do(self, item_id):
            if item_id == "reply":
                self.reply()
            elif item_id == "copy_sel":
                self.view.copy()

        def reply(self):
            if self.on_reply:
                self.on_reply()

        # ---- quick replies (#533)
        def load_quick(self):
            """Read the switch and the list again: both may have changed in Settings."""
            on = hasattr(win, "flag") and win.flag(quick_replies.SHOW_FLAG) is True
            self.quick.setVisible(on)
            if on:
                self.quick.set_replies(quick_replies.load())
                self.sync_quick()

        def sync_quick(self):
            if self.quick_state:
                self.quick.show_state(*self.quick_state(self.channel.currentData()))

        def quick_chosen(self, text):
            if self.on_quick:
                self.on_quick(text, self.channel.currentData())
                self.sync_quick()

        def toggle_sidebar(self, expanded):
            bar = self.view.verticalScrollBar()
            at_bottom = stick_to_bottom(bar.value(), bar.maximum())
            self.sidebar_open, label = conversation_sidebar_state(expanded)
            self.sidebar_toggle.setText(label)
            self.sidebar.setVisible(self.sidebar_open)
            self.channel.setVisible(not self.sidebar_open)
            self.update_from(self.snapshot)
            if at_bottom:
                QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))

        def select_conversation(self, index):
            if index >= 0:
                self.channel.setCurrentIndex(index)
                self.filter_changed()

        def filter_changed(self, _=0):
            self.last_sig, self.first_fill = None, True
            self.update_from(self.snapshot)
            self.sync_quick()

        def shown(self):
            """The reader has opened this view: if it has not yet been seen filled, show the newest message."""
            self.load_quick()
            if self.first_fill and self.rows:
                bar = self.view.verticalScrollBar()
                QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))
                self.first_fill = False

        def update_from(self, snap):
            self.snapshot = snap
            selected = self.channel.currentData()
            choices = conversation_choices(snap, self.sidebar_open, selected)
            index = conversation_selection(choices, selected)
            if choices != self.choices:
                self.choices = choices
                self.channel.blockSignals(True)
                self.channel.clear()
                for channel, label in choices:
                    self.channel.addItem(label, channel)
                self.channel.setCurrentIndex(index)
                self.channel.blockSignals(False)
            if self.sidebar_open:
                self.sidebar.blockSignals(True)
                if [self.sidebar.item(i).text() for i in range(self.sidebar.count())] != [
                        label for _, label in choices]:
                    self.sidebar.clear()
                    for _, label in choices:
                        item = QListWidgetItem(label)
                        item.setToolTip(label)
                        self.sidebar.addItem(item)
                self.sidebar.setCurrentRow(index)
                self.sidebar.blockSignals(False)
            if self.channel.currentData() != selected:
                self.first_fill = True
            self.rows = message_rows(chat_events(snap), self.channel.currentData())
            tokens = style.TOKENS["dark" if getattr(win, "theme", "dark") == "dark" else "light"]
            html_rows = [message_bubble_html(row, snap, tokens) for row in self.rows]
            sig = (view_signature(self.rows), tuple(html_rows), tokens["field"], tokens["border"])
            if sig == self.last_sig:
                return
            self.last_sig = sig
            self.view.bubble_directions = [row["sent"] for row in self.rows]
            bar = self.view.verticalScrollBar()
            where, keep = scroll_after_fill(self.first_fill, bar.value(), bar.maximum()), bar.value()
            sheet = (f"font-size: 13pt; background-color: {tokens['field']}; "
                     f"border-image: none; border: 1px solid {tokens['border']};")
            if self.view.styleSheet() != sheet:
                self.view.setStyleSheet(sheet)
            self.view.setHtml("".join(html_rows) or f"<p style='color:{tokens['muted']}'>Nothing heard on the mesh yet.</p>")
            self.view.document().setDocumentMargin(12)
            bar.setValue(bar.maximum() if where == "bottom" else keep)
            if where == "bottom":
                # the page may not be laid out yet, so its true end is only known once Qt has done that
                QTimer.singleShot(0, lambda: bar.setValue(bar.maximum()))
            if first_fill_done(bool(self.rows), self.view.isVisible()):
                self.first_fill = False
            incoming = sum(1 for r in self.rows if not r["sent"])
            self.count.setText(f"{len(self.rows)} messages, {incoming} heard" if self.rows else "No messages yet.")

    class RadarPage(QWidget):
        def __init__(self):
            super().__init__()
            self.engine = None
            self.last_sig = None
            self.last_alerts = None
            root = QHBoxLayout(self)
            left = QFrame()
            left.setObjectName("card")
            ll = QVBoxLayout(left)
            bar = QHBoxLayout()
            self.ring = QLabel("")
            self.ring.setStyleSheet("font-size: 13pt;")
            less = QPushButton("Ring -")
            more = QPushButton("Ring +")
            for b, step in ((less, -1), (more, 1)):
                b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                b.clicked.connect(lambda _=False, s=step: self.adjust(s))
            bar.addWidget(self.ring, 1)
            bar.addWidget(less)
            bar.addWidget(more)
            ll.addLayout(bar)
            self.radar = Radar()
            ll.addWidget(self.radar, 1)
            root.addWidget(left, 3)
            right = QFrame()
            right.setObjectName("card")
            rl = QVBoxLayout(right)
            cap = QLabel("Alerts")
            cap.setStyleSheet("font-size: 13pt; color: #9e9e9e;")
            self.alerts = QPlainTextEdit()
            self.alerts.setReadOnly(True)
            self.alerts.setStyleSheet("font-size: 11pt;")
            self.legend = QLabel("Green: inside the ring.  Amber: outside.  Grey: the position is more than "
                                 "15 minutes old, or of unknown age, even if the node was heard since. Each dot "
                                 "says how old its position is; rest the pointer on the radar for the list.")
            self.legend.setWordWrap(True)
            self.legend.setStyleSheet("font-size: 11pt; color: #9e9e9e;")
            rl.addWidget(cap)
            rl.addWidget(self.alerts, 1)
            rl.addWidget(self.legend)
            root.addWidget(right, 2)

        def adjust(self, step):
            if self.engine:
                self.engine.adjust_proximity_radius(step)

        def update_from(self, engine, snap, own):
            self.engine = engine
            radius = snap.get("proximity_radius_km") or 1.0
            self.ring.setText(f"Proximity ring {radius:g} km")
            points, span = radar_points(snap["node_info"], snap.get("self_id"), own, radius)
            waiting = own is None
            sig = radar_signature(points, span, radius, waiting)
            if sig != self.last_sig:                     # recompute the dots, but repaint only when they move
                self.last_sig = sig
                self.radar.points, self.radar.span, self.radar.radius = points, span, radius
                self.radar.waiting = waiting
                self.radar.setToolTip(radar_tooltip(points))
                self.radar.update()
            lines = alert_lines(snap.get("recent_alerts"), engine.stale_nodes(), snap["node_info"])
            text = "\n".join(lines) if lines else "No alerts."
            if text != self.last_alerts:
                self.last_alerts = text
                self.alerts.setPlainText(text)

    class Panel(FolderTabWidget):
        def __init__(self):
            super().__init__()
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setObjectName("subtabs")
            self.mesh = MeshPage()
            self.radar_page = RadarPage()
            self.messages = MessagesPage()
            self.messages.on_reply = self.go_reply
            self.messages.on_quick = self.mesh.send_quick_reply
            self.messages.quick_state = self.mesh.quick_state
            self.mesh.on_send_state = self.messages.sync_quick
            self.messages.load_quick()
            self.mesh.on_snap = self.fan_out
            self.mesh.signals.invalidated.connect(self.clear_readings)
            self.mesh.show_radar = lambda: self.setCurrentWidget(self.radar_page)
            self.last_fan = None
            self.addTab(self.mesh, "Mesh")
            self.addTab(self.messages, "Messages")
            self.addTab(self.radar_page, "Radar")
            self.lorawan = lorawan_page.build_page(win)
            self.addTab(self.lorawan, "LoRaWAN")
            self.radar_page.radar.menu_target_at = self.radar_menu_target_at
            self.radar_page.radar.menu_do = self.radar_menu_do
            self.currentChanged.connect(self.tab_changed)

        def radar_menu_target_at(self, pos):
            """The right-click menu for a radar dot: show its details on the Mesh tab and copy its position
            (only when its position is known). A tap off the dots offers nothing, so right-click there goes
            back. The dot's identity is captured here and found again by id in radar_menu_do."""
            rad = self.radar_page.radar
            side = min(rad.width(), rad.height()) - 36
            node_id = point_at(rad.points, pos.x(), pos.y(), rad.width() / 2, rad.height() / 2, side / 2)
            if node_id is None:
                return None
            snap = getattr(self.mesh, "last_snap", None) or {}
            info = next((v for k, v in (snap.get("node_info") or {}).items() if str(k) == node_id), None)
            where = node_latlon(info)
            pos_text = ""
            if where:
                from . import gps_track
                pos_text = gps_track.format_position(where[0], where[1], getattr(win, "gps_format", "decimal"))
            self._radar_menu = {"id": node_id, "pos": pos_text}
            return ("lora_radar", {"id": True, "pos": bool(pos_text)})

        def radar_menu_do(self, item_id):
            m = getattr(self, "_radar_menu", None)
            if not m:
                return
            if item_id == "details":
                self.setCurrentWidget(self.mesh)
                r = row_of(self.mesh.row_ids, m["id"])
                if r >= 0:
                    self.mesh.table.selectRow(r)
            elif item_id == "copy_pos":
                win.copy_text(m["pos"], "Position copied.")

        def clear_readings(self):
            """Drop the previous worker's views, including those hidden behind another subtab."""
            mesh = self.mesh
            if self.last_fan is None and not mesh.last_snap and mesh.rows_sig is None:
                return
            self.last_fan = self._radar_menu = None
            mesh.last_snap = {}
            mesh.rows_sig = mesh.feed_text = mesh._menu_node = None
            mesh.clear_pick()
            mesh.fill_table([])
            mesh.feed.clear()
            mesh.busy.setText("Channel use: unavailable")
            mesh.status.setText("Waiting for mesh data")
            mesh.where.clear()
            mesh.owner.clear()
            mesh.keywarn.hide()
            mesh.channel.clear()
            mesh.follow.show_state(False)
            mesh.lock.show_state(False)
            mesh.sync_kit({})
            self.messages.update_from({})
            self.messages.count.setText("Mesh messages unavailable.")
            self.messages.view.setPlainText("Waiting for mesh data.")
            self.messages.last_sig = None
            self.messages.first_fill = True
            self.setTabText(1, "Messages")
            page = self.radar_page
            page.engine = page.last_sig = page.last_alerts = None
            page.ring.setText("Proximity ring unavailable")
            page.alerts.setPlainText("Mesh alerts unavailable.")
            page.radar.points = []
            page.radar.waiting = True
            page.radar.setToolTip("")
            page.radar.update()

        def fan_out(self, engine, snap, own):
            self.last_fan = (engine, snap, own)
            # the unread badge tracks every tick: it is cheap and must be right whichever subtab is on screen
            rows = message_rows(chat_events(snap))
            if self.currentWidget() is self.messages:
                self.messages.read_mark = row_signature(rows[-1]) if rows else self.messages.read_mark
            unread = unread_count(rows, self.messages.read_mark)
            self.setTabText(1, f"Messages ({unread})" if unread else "Messages")
            # present only the subtab on screen; Mesh presents itself in its own tick()
            if present_subtab("radar", self.current_name()):
                self.radar_page.update_from(engine, snap, own)
            elif present_subtab("messages", self.current_name()):
                self.messages.update_from(snap)

        def current_name(self):
            w = self.currentWidget()
            return {self.radar_page: "radar", self.messages: "messages", self.lorawan: "lorawan"}.get(w, "mesh")

        def tab_changed(self, _=0):
            # the newly shown subtab has sat idle while hidden, so present the latest snapshot to it now
            if self.last_fan:
                engine, snap, own = self.last_fan
                if self.currentWidget() is self.radar_page:
                    self.radar_page.update_from(engine, snap, own)
                elif self.currentWidget() is self.messages:
                    self.messages.update_from(snap)
                elif self.currentWidget() is self.mesh:
                    self.mesh.present(snap, own)
            if self.currentWidget() is self.messages:
                self.messages.shown()
            if self.currentWidget() is self.messages and self.messages.rows:
                self.messages.read_mark = row_signature(self.messages.rows[-1])
                self.setTabText(1, "Messages")

        def go_reply(self):
            self.setCurrentWidget(self.mesh)
            self.mesh.entry.setFocus()

        def activate(self):
            self.messages.load_quick()
            self.mesh.activate()

        def deactivate(self):
            self.lorawan.stop()
            self.mesh.deactivate()

    panel = Panel()
    return panel, panel.activate, panel.deactivate
