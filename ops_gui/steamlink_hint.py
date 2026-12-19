"""Nudge to power the stronger Wi-Fi while Steam Link is streaming. Off by default; never switches a rail."""

from ops_agent import steamlink

KEY = "steamlink-wifi"
SETTING = "steamlink_hint"


def enabled(settings):
    return bool((settings or {}).get(SETTING, False))


def check(win, strong_card_present, rail_on, process_names=None, udp_ports=None, open_rails=None):
    """Offer or withdraw the nudge. Returns True when the offer is (or would be) showing."""
    notifier = getattr(win, "notifier", None)
    if notifier is None:
        return False
    if not enabled(getattr(win, "settings", None)):
        notifier.withdraw(KEY)
        return False
    names = steamlink.read_process_names() if process_names is None else process_names
    ports = steamlink.read_udp_ports() if udp_ports is None else udp_ports
    streaming = steamlink.streaming_active(names, ports)
    if not steamlink.should_suggest_wifi(streaming, strong_card_present, rail_on):
        notifier.withdraw(KEY)
        return False
    actions = []
    if open_rails is not None:
        actions.append(("Open rails", open_rails))
    actions.append(("Dismiss", lambda: None))
    notifier.offer("rails", "Streaming detected",
                   "Steam Link is streaming. Power the stronger Wi-Fi card for smoother play.",
                   tuple(actions), key=KEY)
    return True
