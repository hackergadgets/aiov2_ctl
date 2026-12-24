"""Enabling a rail from the place that needs it.

A link to a tab that is hidden because its rail is off (a shortcut, a Tool index row, a saved favourite), or an
action that needs a rail without being a tab move (an Occupancy recording, a decoder Start), asks the same
question a tab move asks: "X needs SDR - turn the SDR rail on?". Nothing is switched without that yes.

No Qt here: `win` is the main window (or a stand-in in the tests) and `later(ms, fn)` is QTimer.singleShot.
The window supplies names, snap, settings, rail_busy, ask, say, goto, current_name and arbitrate_rail.
"""
from . import data, resources

WAIT_MS = 45000                          # how long a confirmed rail-on may take before the link gives up
USB_DROPS = "Switching the USB rail can drop the keyboard, a Flipper or a tethered phone for a few seconds."


def usb_offer_state(rails, declined):
    """What a page that needs the USB rail shows: "offer" (the rail is off: a note and one button), "declined"
    (off, and this page has already asked: the note only, no second question) or "" (on or unknown: nothing)."""
    if (rails or {}).get("USB") != "off":
        return ""
    return "declined" if declined else "offer"


def section_here(win, name):
    """True when `name` was a tab, is now part of another one (data.MERGED_TABS), and can be opened there."""
    return (data.MERGED_TABS.get(name) in win.names
            and (name != "Tool index" or bool((getattr(win, "settings", None) or {}).get("tool_index_on"))))


def _rails(win):
    from ops_agent import dongles
    return dongles.rails_for_radio((getattr(win, "snap", None) or {}).get("rails"))


def _question(rail, text, note=""):
    """The usual question. For the USB rail it also says what switching it can drop."""
    if rail == "USB":
        text = f"{text} {USB_DROPS}"
    return f"{note} {text}" if note else text


def open_tab(win, name, then=None, later=None, note=None):
    """Go to a tab by name. A GPS, LoRa, SDR, Radio or Bluetooth tab hidden only because its rail is off is offered
    through the usual rail question; after a yes the tab opens as soon as the rail is up (resume_pending_tab). `then`
    runs once the tab is showing. `note(rail)` gives any extra caution (the brown-out one). True when the tab opened
    or is on its way."""
    offer = resources.tab_offer(name, win.names, _rails(win))
    if offer["kind"] == "open":
        win.goto(offer["index"])
        if win.current_name() != name:
            return False
        if then is not None:
            then()
        return True
    if (offer["kind"] != "rail_on" or win.rail_busy
            or (name == "Radio" and not win.settings.get("radio_tab"))):
        return False
    if not win.ask(_question(offer["rail"], offer["text"], note(offer["rail"]) if note else "")):
        return False
    # The question runs a nested event loop: the rail may have changed under it.
    if win.rail_busy or _rails(win).get(offer["rail"]) != "off":
        return False
    request = (name, then)
    win.pending_tab = request
    win.arbitrate_rail(offer["rail"], True)

    def expire():
        if getattr(win, "pending_tab", None) is request:
            win.pending_tab = None
            if _rails(win).get(offer["rail"]) == "on":
                win.say(f"The {offer['label']} rail is on, but the {name} tab did not appear.")
            else:
                win.say(f"{offer['label']} power did not become ready. Try again.")

    if later is not None:
        later(WAIT_MS, expire)
    return True


def resume_pending_tab(win, later=None):
    """Finish a confirmed open_tab once the rail is up and its tab has appeared. Called after each tab rebuild."""
    request = getattr(win, "pending_tab", None)
    if not isinstance(request, tuple) or request[0] not in win.names:
        return False
    win.pending_tab = None
    if later is not None:
        later(0, lambda: open_tab(win, *request, later=later))
    else:
        open_tab(win, *request)
    return True


def offer_rail(win, consumer, rail, required=True, note=""):
    """For an action that needs a rail but is not a tab move. '' when the rail is on, or its state is unknown and
    the action can report for itself. Otherwise the words to show in place of starting: the rail is asked for
    with the usual question and switched only on a yes, and the person starts again once it is up. With
    required=False a no lets the action carry on (a decoder may use a receiver not powered from this rail).
    The USB rail question also says what switching it can drop; `note` is any extra caution (the brown-out one)."""
    kind, text = resources.rail_offer(consumer, rail, _rails(win), win.rail_busy)
    if kind != "ask":
        return text
    text = _question(rail, text, note)
    label = resources.RAIL_LABEL.get(rail, rail)
    if not win.ask(text):
        return f"{consumer} needs the {label} rail on." if required else ""
    if win.rail_busy or _rails(win).get(rail) != "off":
        return f"The {label} rail changed. Try again."
    win.arbitrate_rail(rail, True)
    return f"Turning the {label} rail on. Start again once it is up."
