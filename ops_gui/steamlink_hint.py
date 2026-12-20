"""Nudge to power the stronger Wi-Fi while Steam Link is streaming. Off by default; never switches a rail."""

import time

from ops_agent import steamlink
from ops_gui import notify

KEY = "steamlink-wifi"
SETTING = "steamlink_hint"


def enabled(settings):
    return (settings or {}).get(SETTING) is True


def _power_current(win):
    """Use the same monotonic lifetime as the edge power indicator."""
    if not hasattr(win, "_edge_snapshot_time"):
        return not hasattr(win, "last_good_snapshot")
    age = time.monotonic() - win._edge_snapshot_time
    return 0 <= age <= 2 * win.refresh_seconds


def remember_card(win, result):
    """The card vanishes with USB power. Only learn from a powered radio inventory."""
    usb = ((win.snap or {}).get("rails") or {}).get("USB")
    radios = (result or {}).get("radios")
    if not enabled(win.settings) or usb != "on" or not isinstance(radios, list) or not _power_current(win):
        return
    fitted = any(r.get("kind") == "internal-usb" for r in radios if isinstance(r, dict))
    if fitted != win.settings.get("steamlink_card_seen", False):
        win.set_flag("steamlink_card_seen", fitted)


def check(win, strong_card_present, rail_on, process_names=None, udp_ports=None, open_rails=None):
    """Offer or withdraw the nudge. Returns True when the offer is (or would be) showing."""
    notifier = getattr(win, "notifier", None)
    if notifier is None:
        return False
    settings = getattr(win, "settings", None)
    eligible = (enabled(settings) and strong_card_present is True and rail_on is False
                and _power_current(win)
                and notify.offer_allowed(notify.config(settings), "steamlink"))
    if eligible:
        names = steamlink.read_process_names() if process_names is None else process_names
        ports = steamlink.read_udp_ports() if udp_ports is None else udp_ports
        eligible = steamlink.streaming_active(names, ports)
    if not eligible:
        win._steamlink_offered = False
        notifier.withdraw(KEY)
        return False
    can_open = open_rails is not None and "Home" in getattr(win, "names", ())
    if getattr(win, "_steamlink_offered", False):
        # Home may have been hidden while the offer was showing. Retire
        # the old action without repeating a dismissed offer this session.
        if win._steamlink_has_rails and not can_open:
            notifier.withdraw(KEY)
            win._steamlink_has_rails = False
        return True
    actions = []
    if can_open:
        actions.append(("Open rails", open_rails))
    actions.append(("Dismiss", lambda: None))
    shown = notifier.offer("steamlink", "Steam streaming client detected",
                           "Use Ethernet or power the stronger Wi-Fi card for smoother play. "
                           "Try 720p at 60 fps, or 30 fps if it stutters.",
                           tuple(actions), key=KEY)
    win._steamlink_has_rails = can_open
    win._steamlink_offered = shown is not False
    return win._steamlink_offered
