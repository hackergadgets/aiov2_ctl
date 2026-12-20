"""Passive output indicators from Linux connector state and playback PCM status."""

from pathlib import Path
import re


def _read(path):
    try:
        return path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return ""


def _children(path):
    try:
        return list(path.iterdir())
    except OSError:
        return []


def _headphones(root):
    """Return None without a reliable plug sensor. Playback alone cannot prove insertion."""
    states = set()
    switch = _read(root / "class/switch/h2w/state")
    if switch in ("0", "1", "2"):
        states.add(switch != "0")
    for ext in _children(root / "class/extcon"):
        for line in _read(ext / "state").splitlines():
            name, _, value = line.partition("=")
            if name.upper() == "HEADPHONE" and value in ("0", "1"):
                states.add(value == "1")
    return states.pop() if len(states) == 1 else None


def _playing(root):
    """Only the board's analogue output, never USB, HDMI or a capture stream."""
    sound = root.parent / "proc/asound"
    for card in _children(sound):
        if not re.fullmatch(r"card[0-9]+", card.name):
            continue
        card_id = _read(card / "id") or _read(root / "class/sound" / card.name / "id")
        if card_id not in ("RP1AudioOut", "Headphones"):
            continue
        for pcm in _children(card):
            if not re.fullmatch(r"pcm[0-9]+p", pcm.name):
                continue
            for sub in _children(pcm):
                if re.fullmatch(r"sub[0-9]+", sub.name):
                    status = _read(sub / "status")
                    if re.search(r"^state:[ \t]*RUNNING$", status, re.MULTILINE):
                        return True
    return False


def sample(root=Path("/sys")):
    """A connected output has an empty mapping. Active output is a state, not a byte count."""
    root = Path(root)
    ports = {}
    hdmi = [p for p in _children(root / "class/drm") if "-HDMI-A-" in p.name]
    statuses = [_read(p / "status") for p in hdmi]
    if statuses.count("connected") == 1 and all(s in ("connected", "disconnected") for s in statuses):
        connector = hdmi[statuses.index("connected")]
        active = _read(connector / "enabled") == "enabled"
        ports["hdmi"] = {("output", "pcm"): (0, -1)} if active else {}
    jack = _headphones(root)
    if jack:
        ports["audio"] = {}
    if jack is not False and _playing(root):
        key = ("output", "pcm") if jack else ("output", "pcm", "analogue")
        ports["audio"] = {key: (0, -1)}
    return ports
