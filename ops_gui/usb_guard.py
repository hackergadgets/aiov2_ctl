"""
USB-rail brown-out guard (pure logic + a thin persisted marker).

On the earlier AIO hardware the internal USB rail is current-limited by a resistor
(Rset, capped at about 1 A). The internal MT7921 Wi-Fi+Bluetooth combo card
(USB id 0e8d:7961) sits on that rail, and when Bluetooth initialises its current
spike can brown the rail out: the USB controller resets, the card drops off the
bus, the unit disconnects, and sometimes it powers down completely. The newer AIO
hardware fixes this. The guard only ever surfaces on an affected unit; a fixed
unit samples once, sees nothing, and stays silent.

The functions that decide are pure (no I/O). The marker helpers touch one small
file and take a path override so they can be tested. Keep it that way.
"""
import math
import os

# The system data dir aiov2_ctl already owns. Root writes it under sudo (the CLI
# runs escalated), every user can read it, so the CLI and the user's app agree on
# the one marker. Override the path in tests.
MARKER_PATH = "/usr/local/share/aiov2_ctl/usb_rail_affected"
# A second marker: this unit's USB-rail enable was watched once and showed no symptom, so later
# enables skip the watch (and its ~5s delay). A fixed unit is "checked" but never "affected".
CHECKED_PATH = "/usr/local/share/aiov2_ctl/usb_rail_checked"

WIKI_URL = "https://github.com/hackergadgets/aiov2_ctl/wiki/Troubleshooting"

DEFAULT_SAG_V = 0.20


def _finite(x):
    """True only for a real, finite number (bools and None are not)."""
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def symptom_seen(card_before, card_after, reset_delta, volts_before, volts_after,
                 sag_v=DEFAULT_SAG_V):
    """True when enabling the USB rail showed the brown-out symptom.

    The observations are sampled shortly AFTER the rail is enabled:
      - card_before / card_after: was the MT7921 card (0e8d:7961) on the bus,
        first once it had enumerated and then a few seconds later. Present then
        gone (card_before True, card_after False) is a drop.
      - reset_delta: how many USB-controller resets were counted over the window.
      - volts_before / volts_after: the cell voltage across the window; a fall of
        at least `sag_v` volts (both readings finite) is a real sag.

    Conservative on purpose. A transient, a flapping reading or any missing value
    returns False: a false negative costs one more enable to catch, while a false
    positive would nag a FIXED unit, which must never happen.
    """
    # The card enumerated and then dropped off the bus.
    if card_before is True and card_after is False:
        return True
    # The USB controller reset at least once over the window.
    if _finite(reset_delta) and reset_delta > 0:
        return True
    # A real voltage sag, only when BOTH readings are real numbers.
    if _finite(volts_before) and _finite(volts_after) and _finite(sag_v):
        # tiny epsilon so a sag of exactly the threshold is not lost to float noise
        if (volts_before - volts_after) >= sag_v - 1e-9:
            return True
    return False


def run_detection(before, after, sag_v=DEFAULT_SAG_V):
    """Decide from a before/after pair of samples. Each sample is a dict with keys
    'card' (bool or None), 'volts' (float or None) and 'resets' (int or None).
    Pure: the reset count is turned into a delta here, then symptom_seen decides."""
    before = before or {}
    after = after or {}
    reset_delta = None
    rb, ra = before.get("resets"), after.get("resets")
    if _finite(rb) and _finite(ra):
        reset_delta = ra - rb
    return symptom_seen(before.get("card"), after.get("card"), reset_delta,
                        before.get("volts"), after.get("volts"), sag_v)


def warning_text(wiki_url=WIKI_URL, still_on=False):
    """The plain-words warning shown for an affected unit. `still_on`: switching the rail back off failed."""
    left = ("The USB rail could NOT be switched off again and may still be on. Switch it off now with "
            "'aiov2_ctl USB off'. If that fails too, save your work and shut the unit down. "
            if still_on else "The USB rail has been left OFF to keep this unit stable. ")
    return (
        "This unit's internal USB rail cannot safely power the internal Wi-Fi and "
        "Bluetooth card. On this earlier AIO hardware the rail is current-limited "
        "(Rset, about 1 A), and when the MT7921 Wi-Fi+Bluetooth card starts "
        "Bluetooth the current spike browns the rail out: the USB controller "
        "resets, the card drops off the bus, and the unit can even power down. "
        + left + "The newer AIO "
        "hardware fixes this; if you have swapped to a fixed board, clear this "
        "with 'aiov2_ctl --usb-rail-clear'.\n"
        "See the Troubleshooting wiki (the USB rail / Rset section): " + wiki_url
    )


def marker_path(path=None):
    return path or MARKER_PATH


def is_affected(path=None):
    """True when this unit has been marked as affected by the brown-out issue."""
    try:
        return os.path.exists(marker_path(path))
    except OSError:
        return False


def mark_affected(path=None, note=""):
    """Record that this unit is affected. Best effort: True on success, else False.
    The file's existence is the flag; its contents are only a human hint."""
    p = marker_path(path)
    try:
        directory = os.path.dirname(p)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(p, "w") as f:
            f.write((note or "usb-rail brown-out symptom seen") + "\n")
        return True
    except OSError:
        return False


def clear_affected(path=None):
    """Remove the marker (e.g. after swapping to fixed hardware). True once gone."""
    p = marker_path(path)
    try:
        os.remove(p)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def checked_path(path=None):
    return path or CHECKED_PATH


def is_checked(path=None):
    """True when this unit's USB rail has already been watched once with no symptom."""
    try:
        return os.path.exists(checked_path(path))
    except OSError:
        return False


def mark_checked(path=None):
    """Record that the USB rail was watched once and looked fine, so later enables are instant."""
    pth = checked_path(path)
    try:
        d = os.path.dirname(pth)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(pth, "w") as f:
            f.write("usb-rail enable watched once, no brown-out symptom seen\n")
        return True
    except OSError:
        return False


def clear_checked(path=None):
    """Forget the "checked" marker, so the next enable is watched again."""
    pth = checked_path(path)
    try:
        os.remove(pth)
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def guard_usb_on(sample, turn_off, sag_v=DEFAULT_SAG_V, path=None, mark=None):
    """Run right AFTER the USB rail is enabled on an UNMARKED unit.

    `sample()` returns the (before, after) sample dicts (it owns the wait between
    them). If the brown-out symptom is seen, mark the unit affected, call
    `turn_off()` to drop the rail again, and return the warning text, which says so
    when `turn_off()` returns a failure code. Otherwise
    leave the rail on and return "". The marking and the rail toggle are injected
    so this stays testable with fakes."""
    before, after = sample()
    if run_detection(before, after, sag_v):
        (mark or mark_affected)(path)
        return warning_text(WIKI_URL, still_on=bool(turn_off()))
    return ""

