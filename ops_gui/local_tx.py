"""Passive timing context for local radio transmissions."""
from pathlib import Path

MAX_SAMPLE_GAP = 3.0
NEAR_FRAME = 1.0
SOURCES = ("mesh", "wifi")


def wifi_packets(root=Path("/sys/class/net")):
    """Read existing Wi-Fi interface counters without opening a socket."""
    totals = {}
    for interface in root.glob("*"):
        if (interface / "wireless").is_dir():
            try:
                packets = int((interface / "statistics" / "tx_packets").read_text())
            except (OSError, ValueError):
                continue
            if packets >= 0:
                totals[interface.name] = packets
    return totals


class WifiTransmissions:
    def __init__(self):
        self.previous = {}
        self.sample_at = None

    def observe(self, now, totals):
        before, previous = self.sample_at, self.previous
        self.sample_at, self.previous = now, totals
        if before is None or not 0 <= now - before <= MAX_SAMPLE_GAP:
            return None
        if any(counter > previous.get(name, counter) for name, counter in totals.items()):
            return before, now
        return None


def near_frame(frame_at, mesh_at, wifi_interval):
    """Report nearby observed activity without attributing the measured noise to it."""
    if frame_at is None:
        return ()
    sources = []
    if mesh_at is not None and abs(frame_at - mesh_at) <= NEAR_FRAME:
        sources.append("mesh")
    if wifi_interval is not None and wifi_interval[0] - NEAR_FRAME <= frame_at <= wifi_interval[1] + NEAR_FRAME:
        sources.append("wifi")
    return tuple(sources)
