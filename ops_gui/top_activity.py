"""Top edge indicators from existing app observations and local interface counters.

No RF feed can be identified from a socket position. Roles refer to the whole
receiver or adapter. An empty mapping means power or link only.
"""
import math
from pathlib import Path

from .port_activity import _children, _read, _target, usb_device


def _counter(value):
    return type(value) in (int, float) and 0 <= value < math.inf


def _mesh(engine, counters):
    # Never wait behind a radio operation on the UI thread. Do not request a
    # snapshot, which can advance delivery state or copy message contents.
    lock = getattr(engine, "lock", None)
    if lock is None or not lock.acquire(blocking=False):
        return
    try:
        if getattr(engine, "active", False) is not True:
            return
        received = getattr(engine, "last_rx_time", -1)
        sent = getattr(engine, "last_tx_time", -1)
        accepted = getattr(engine, "last_tx_ok", None)
    finally:
        lock.release()
    # Keep directions independent. A rejected send must not hide an incoming
    # packet, and acceptance by the radio is not a delivery acknowledgement.
    if received is None or _counter(received):
        counters[id(engine), "rx"] = (received or 0, 0)
    if sent is None or _counter(sent):
        counters[id(engine), "tx"] = (0, sent if accepted is True and sent is not None else 0)


def sample(win, rails, root=Path("/sys")):
    """Supply consecutive samples to port_activity.activity. Never start a reader."""
    rails = rails if isinstance(rails, dict) else {}
    ports = {role: {} for role in ("gps", "lora", "sdr") if rails.get(role.upper()) == "on"}
    if "gps" in ports:
        live = getattr(getattr(win, "gps_widget", None), "live", None)
        gps = getattr(live, "gps", None) if live is not None else getattr(win, "gps", None)
        count = getattr(gps, "message_count", None)
        if getattr(gps, "connected", False) is True and type(count) is int and count >= 0:
            ports["gps"][id(gps), id(getattr(gps, "sock", None))] = (count, 0)
    if "lora" in ports:
        _mesh(getattr(getattr(win, "mesh_hub", None), "engine", None), ports["lora"])
    if "sdr" in ports:
        panel = getattr(win, "pages", {}).get("SDR")
        engine = getattr(panel, "sdr", None) if panel is not None else getattr(win, "sdr", None)
        stamp = getattr(engine, "last_fft_success_time", None)
        if getattr(engine, "active", False) is True and _counter(stamp):
            ports["sdr"][id(engine), id(getattr(engine, "panadapter_fd", None))] = (stamp, 0)
    for net in _children(root / "class/net"):
        if not ((net / "wireless").is_dir() or (net / "phy80211").is_dir()):
            continue
        # A USB adapter belongs to its mapped socket, not the board antenna.
        device = _target(net / "device")
        if device is not None and usb_device(device):
            continue
        if _read(net / "carrier") != "1":
            continue
        wifi = ports.setdefault("wifi", {})
        try:
            index = int(_read(net / "ifindex"))
            rx = int(_read(net / "statistics/rx_bytes"))
            tx = int(_read(net / "statistics/tx_bytes"))
        except ValueError:
            continue
        if index > 0 and min(rx, tx) >= 0:
            wifi[net.name, index] = (rx, tx)
    # An unblocked rfkill switch alone does not establish Bluetooth power.
    return ports
