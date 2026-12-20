"""Read only the running state of ALSA streams under a mapped USB socket."""

import re
from pathlib import Path


def _children(folder: Path, pattern: str) -> list[Path]:
    try:
        return [item for item in folder.iterdir() if re.fullmatch(pattern, item.name)]
    except OSError:
        return []


def _device(card: Path) -> Path | None:
    try:
        return (card / "device").resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _running(pcm: Path) -> bool:
    for sub in _children(pcm, r"sub[0-9]+"):
        try:
            # Only the first line describes stream state. Ignore ownership and timing.
            with (sub / "status").open("rb") as status:
                if status.readline(64).split() == [b"state:", b"RUNNING"]:
                    return True
        except OSError:
            continue
    return False


def sample(parent: Path, root: Path, counters: dict, generation: str) -> None:
    """Add per-card (capture, playback) flags. A running stream is -1, idle is 0."""
    asound = root.parent / "proc/asound"
    for card in _children(root / "class/sound", r"card[0-9]+"):
        device = _device(card)
        if device is None or (device != parent and parent not in device.parents):
            continue
        active = set()
        for pcm in _children(asound / card.name, r"pcm[0-9]+[cp]"):
            direction = pcm.name[-1]
            if direction not in active and _running(pcm):
                active.add(direction)
        # A card number can be reused by a different device after unplugging.
        if _device(card) == device:
            counters[generation, "pcm", card.name] = (-int("c" in active), -int("p" in active))
