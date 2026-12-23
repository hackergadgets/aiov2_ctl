"""Sharing the exclusive radios sensibly as the user moves between tabs and apps.

The radios on this board are exclusive resources, each on its own power rail: the RTL-SDR
dongle ("sdr"), the GPS receiver ("gps"), the LoRa mesh radio ("lora") and the Wi-Fi radio in
monitor mode ("wifi_monitor"). Only one consumer may drive each one at a time.

The old behaviour tore an engine down the moment its own tab stopped showing, so switching tabs
killed the radio you were listening to. This module works out, as a pure function of the current
state, what should keep running, what should start, what should be handed over, and which rails
must change - together with a friendly prompt for anything that takes a resource away from another
consumer or turns a rail on or off.

There are NO Qt imports here on purpose: the whole thing is plain data and plain functions, so it
imports and tests on the dev box with no screen. app.py is the thin shell that asks the prompts and
drives the real engines.
"""
from dataclasses import dataclass, field


# ---- which consumer needs which exclusive resource(s)
#
# A consumer is a tab name or an app launch. background=True means its resource may keep running
# after you leave it (the SDR audio keeps playing while you read the browser). Consumers that need
# nothing are listed with an empty set so the map is the single place that says "this needs no radio".
@dataclass(frozen=True)
class Need:
    resources: frozenset = frozenset()
    background: bool = False


CONSUMERS = {
    # needs nothing - passive tabs and apps
    "Home": Need(),
    "Everything": Need(),
    "Power": Need(),
    "Settings": Need(),
    "Tools": Need(),
    "Credits": Need(),
    "Help": Need(),
    "Wiki": Need(),
    "Library": Need(),
    "Together": Need(),
    "Apps": Need(),
    "Network": Need(),
    "Bluetooth": Need(),
    "IGA": Need(),            # the in-app browser
    "Decoders": Need(),       # the Decoders index: passive; a decoder claims "sdr" only when it is run
    # needs an exclusive radio
    "SDR": Need(frozenset({"sdr"}), background=True),   # audio keeps playing in the background
    "Radio": Need(frozenset({"sdr"}), background=True),  # the retro FM tuner shares the one SDR dongle
    "GPS": Need(frozenset({"gps"})),
    "LoRa": Need(frozenset({"lora"})),
    "Marauder": Need(frozenset({"wifi_monitor"})),
    "Wi-Fi": Need(frozenset({"wifi_monitor"})),         # monitor-mode capture
    # "Ghost" is special: its needs depend on which tools are on, so the app passes them in
    # (see ghost_tools.hardware_needs(active) -> subset of {"sdr", "gps"}).
    "Ghost": Need(),
    # opt-in tabs registered later. Satellites reads a GPS fix each tick and hands a frequency to
    # the shared SDR only on an explicit tune, so it needs both but keeps nothing running in the
    # background. The rest own no radio at all.
    "Satellites": Need(frozenset({"sdr", "gps"})),
    "Favourites": Need(),
    "Files": Need(),
    "Comms plan": Need(),
    "Windows": Need(),
    "Offline maps": Need(),
    "Web access": Need(),
    "Tool index": Need(),
    # Occupancy runs rtl_power itself under the shared SDR dongle lock, taken on Start, so opening the tab
    # claims nothing; a recording keeps going while you look elsewhere.
    "Occupancy": Need(),
}

# Only these resources may linger in the background once you leave the consumer that started them.
BACKGROUND_CAPABLE = frozenset({"sdr"})

# Each exclusive resource sits on a power rail - except the Wi-Fi radio, which shares the board's
# own Wi-Fi and has no separate rail here. The rail names match data.RAIL_LABEL.
_RAIL_FOR = {"sdr": "SDR", "gps": "GPS", "lora": "LoRa"}

# Friendly phrases for the prompt text.
_RESOURCE_PHRASE = {
    "sdr": "the RTL-SDR dongle",
    "gps": "GPS",
    "lora": "the LoRa mesh radio",
    "wifi_monitor": "the Wi-Fi radio",
}
# What the consumer currently holding a resource is busy doing, for the hand-over sentence.
_HOLDER_ACTIVITY = {
    "SDR": "the radio you are listening to",
    "GPS": "the GPS tracking",
    "LoRa": "the mesh radio",
    "Marauder": "the Marauder capture",
    "Wi-Fi": "the active Wi-Fi capture",
    "Ghost": "the Ghost hunt",
    "Ghost sweep": "the Ghost sweep",
    "SDR activity": "the current SDR listening, scan or test",
}
_RAIL_POWERS = {
    "SDR": "the RTL-SDR dongle",
    "GPS": "the GPS receiver",
    "LoRa": "the mesh radio",
}


def needs_for(consumer):
    """The exclusive resources a named consumer needs, as a set. Unknown names need nothing."""
    return set(CONSUMERS.get(consumer, Need()).resources)


def is_background_capable(consumer):
    """Whether this consumer's resources may keep running after you leave it."""
    return CONSUMERS.get(consumer, Need()).background


def rail_for(resource):
    """The power-rail name for an exclusive resource, or None when it has no rail of its own."""
    return _RAIL_FOR.get(resource)


def _resource_phrase(resource):
    return _RESOURCE_PHRASE.get(resource, resource)


def _background_capable_resource(resource):
    return resource in BACKGROUND_CAPABLE


def _handover_text(target, resource, holder):
    activity = _HOLDER_ACTIVITY.get(holder, "what is using it")
    return (f"{target} needs {_resource_phrase(resource)} - "
            f"stop {activity} to free it?")


def _rail_on_text(target, rail):
    return f"{target} needs {rail} - turn the {rail} rail on?"


def _rail_off_text(rail):
    powers = _RAIL_POWERS.get(rail)
    tail = f", which powers {powers}" if powers else ""
    return f"Nothing needs the {rail} rail now{tail} - turn it off to save power?"


@dataclass
class Plan:
    """The whole decision for one transition.

    keep      - resources already running that should stay running
    start     - resources the target consumer should start (fresh, or after a hand-over)
    stop      - resources to tear down or hand over (stop the engine holding them)
    rails_on  - rail names to switch on, in order
    rails_off - rail names to switch off, in order
    prompts   - one dict per thing that needs the user's yes/no, in the order to ask them:
                {"kind": "handover"|"rail_on"|"rail_off", "resource"/"rail": ..., "text": ...}
    """
    keep: set = field(default_factory=set)
    start: set = field(default_factory=set)
    stop: set = field(default_factory=set)
    rails_on: list = field(default_factory=list)
    rails_off: list = field(default_factory=list)
    prompts: list = field(default_factory=list)

    @property
    def changes(self):
        """True when this transition actually does something (and so may need asking)."""
        return bool(self.start or self.stop or self.rails_on or self.rails_off)


def release_for(target, owners, confirm, stop, *, resource="wifi_monitor", released=None):
    """Confirm a handover, recheck the owner and verify that it has released the resource."""
    monitor = resource == "wifi_monitor"
    before = owners()
    if len(before) > 1:
        return ("Both monitors are active. Stop one before starting another." if monitor else
                "More than one radio user is active. Try again once the radio is free.")
    if target in before:
        return "This monitor is already running." if monitor else "This decoder is already running."
    if not before:
        return ""
    holder, process = next(iter(before.items()))
    text = (_handover_text(target, resource, holder) if monitor else
            f"The radio is in use by {holder}. Take it over for {target}?")
    if not confirm(text):
        return "The current monitor is still running." if monitor else "Take-over cancelled."
    current = owners()
    if current:
        if len(current) != 1 or current.get(holder) is not process:
            return ("The monitor changed during confirmation. Try again." if monitor else
                    "The radio owner changed during confirmation. Try again.")
        stop(holder)
    if owners() or (released is not None and not released()):
        return "The other monitor has not released the radio. Try again once it has stopped." if monitor else (
            "The previous user has not released the radio. Try again once it has stopped.")
    return ""


def release_monitor_for(target, owners, confirm, stop):
    """Release the previous passive monitor only after explicit confirmation."""
    return release_for(target, owners, confirm, stop)


def after_plan(plan, previous, target):
    """Keep the original owner of shared engines and give newly started engines to their requester."""
    owners = {resource: previous[resource] for resource in plan.keep}
    owners.update(dict.fromkeys(plan.start, target))
    return owners


def plan(target_consumer, target_needs, held, background_users,
         rail_state, user_locked, *, exclusive=()):
    """Work out how to move to target_consumer without killing what should live.

    target_consumer  - the tab/app being moved to (a friendly name used in the prompts)
    target_needs     - the exclusive resources it needs right now, as an iterable. For Ghost the
                       app passes ghost_tools.hardware_needs(active); for a fixed consumer pass
                       needs_for(name).
    held             - {resource: holder_consumer} for every engine currently running
    background_users - resources currently kept alive in the background (informational; a resource
                       here is treated as keepable even if it is not statically background-capable)
    rail_state       - {rail_name: truthy-if-on}; rail names match rail_for(...)
    exclusive        - resources this action will drive instead of sharing read-only
    user_locked      - rail names the user switched on by hand; never auto-turned-off (but may be used)
    """
    target_needs = set(target_needs or ())
    held = dict(held or {})
    background_users = set(background_users or ())
    rail_state = dict(rail_state or {})
    user_locked = set(user_locked or ())

    p = Plan()

    def keepable(resource):
        return _background_capable_resource(resource) or resource in background_users

    # 1. Decide the fate of every resource that is currently running.
    for resource, holder in held.items():
        if resource in target_needs:
            if holder == target_consumer or (resource not in exclusive and keepable(resource)):
                # Already ours, or a shared running engine the target can read (SDR audio feeding a
                # Ghost tool, say) - keep it, no hand-over, no prompt.
                p.keep.add(resource)
            else:
                # Another consumer holds it and cannot share - hand it over.
                p.stop.add(resource)
                p.start.add(resource)
                p.prompts.append({"kind": "handover", "resource": resource,
                                  "text": _handover_text(target_consumer, resource, holder)})
        else:
            # Background activity may keep a powered rail in use, but cannot request power
            # for a resource the target does not need.
            rail = rail_for(resource)
            if keepable(resource) and (rail is None or rail_state.get(rail)):
                p.keep.add(resource)
            else:
                p.stop.add(resource)

    # 2. Anything the target needs that nobody is holding has to start fresh.
    for resource in target_needs:
        if resource not in held:
            p.start.add(resource)

    # 3. Rails that must come on for what is kept or started. Turning a rail on always prompts,
    #    unless it is already on.
    active = p.keep | p.start
    for resource in sorted(p.start) + sorted(p.keep):
        rail = rail_for(resource)
        if rail and not rail_state.get(rail) and rail not in p.rails_on:
            p.rails_on.append(rail)
            p.prompts.append({"kind": "rail_on", "rail": rail,
                              "text": _rail_on_text(target_consumer, rail)})

    # 4. Rails freed by a tear-down - off, unless something still needs them, they are already off,
    #    or the user locked them on by hand.
    for resource in sorted(p.stop):
        rail = rail_for(resource)
        if not rail or rail in p.rails_off:
            continue
        if any(rail_for(r) == rail for r in active):
            continue
        if rail in user_locked or not rail_state.get(rail):
            continue
        p.rails_off.append(rail)
        p.prompts.append({"kind": "rail_off", "rail": rail, "text": _rail_off_text(rail)})

    return p


# ---- offering a rail from the place that needs it
#
# The GPS, LoRa, SDR and Radio tabs only exist while their rail is on, and Bluetooth only while the internal card is
# there, which is on the USB rail. So a link to one of them (a shortcut, a Tool index row, a saved favourite) has nowhere
# to go while the rail is off. Rather than a dead control, the link asks the same question a tab move asks. Rail labels
# are the ones the prompts use; RAIL_KEY gives the board's own name for each (data.RAILS).
TAB_RAIL = {"GPS": "GPS", "LoRa": "LoRa", "SDR": "SDR", "Radio": "SDR", "Bluetooth": "USB"}
RAIL_KEY = {"SDR": "SDR", "GPS": "GPS", "LoRa": "LORA", "USB": "USB"}
RAIL_LABEL = {key: label for label, key in RAIL_KEY.items()}


def rail_on_text(consumer, rail):
    """The one rail question, worded as plan() words it. `rail` is a label (SDR, GPS, LoRa)."""
    return _rail_on_text(consumer, rail)


def tab_offer(tab, names, rails):
    """What a link to `tab` can do right now.

    {"kind": "open", "index": n}                     the tab is showing: go to it
    {"kind": "rail_on", "rail": key, "label": label, "text": question}
                                                     hidden only because its rail is known to be off: ask
    {"kind": "none"}                                 not here for another reason, or the rail state is unknown
    """
    names = list(names or ())
    if tab in names:
        return {"kind": "open", "index": names.index(tab)}
    label = TAB_RAIL.get(tab)
    if label and (rails or {}).get(RAIL_KEY[label]) == "off":
        return {"kind": "rail_on", "rail": RAIL_KEY[label], "label": label, "text": _rail_on_text(tab, label)}
    return {"kind": "none"}


def rail_offer(consumer, rail_key, rails, busy=False):
    """For an action that needs a rail without moving to its tab (a recording, a decoder Start).

    ("ok", "")          the rail is on, or its state is unknown and the action reports for itself
    ("wait", note)      a rail is changing: nothing to ask yet
    ("ask", question)   the rail is known to be off: ask, and switch only on a yes
    """
    if (rails or {}).get(rail_key) != "off":
        return "ok", ""
    label = RAIL_LABEL.get(rail_key, rail_key)
    if busy:
        return "wait", f"The {label} rail is changing. Try again in a moment."
    return "ask", _rail_on_text(consumer, label)
