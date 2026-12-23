"""Read local counters only. Never treat an idle link or an internal USB device as traffic."""

import math
import re
from pathlib import Path

from . import output_ports, usb_kind, usb_pcm

USB = ("usb-a", "usb-c", "internal-usb-c")
_SOCKET = re.compile(r"[0-9]+-[0-9]+(?:\.[0-9]+)*")


def usb_sockets(root=Path("/sys")):
    """Physical bus routes, excluding root hubs, interfaces and device identifiers."""
    try:
        return {p.name for p in (root / "bus/usb/devices").iterdir() if _SOCKET.fullmatch(p.name)}
    except OSError:
        return None


def _peer(route, root):
    """Follow a reciprocal Linux USB 2 / SuperSpeed root port pairing only."""
    match = re.fullmatch(r"([0-9]+)-([0-9]+)", route)
    if not match:
        return None
    bus, number = match.groups()
    devices = root / "bus/usb/devices"
    source = devices / f"{bus}-0:1.0/usb{bus}-port{number}"
    peer = _target(source / "peer")
    if peer is None:
        return None
    match = re.fullmatch(r"usb([0-9]+)-port([0-9]+)", peer.name)
    if not match:
        return None
    other, index = match.groups()
    if other == bus or _target(devices / f"{other}-0:1.0" / peer.name) != peer:
        return None
    if _target(peer / "peer") != _target(source):
        return None
    return f"{other}-{index}"


def map_socket(routes, port, before, after, root=Path("/sys")):
    if before is None or after is None or not before <= after or len(after - before) != 1:
        return None
    route, = after - before
    if not _SOCKET.fullmatch(route) or port not in USB:
        return None
    paired = _peer(route, root)
    updated = {key: value for key, value in routes.items() if key in USB and value not in (route, paired)}
    updated[port] = route
    return updated


def _read(path):
    try:
        return path.read_text().strip()
    except (OSError, UnicodeError):
        return ""


def _children(path):
    try:
        return list(path.iterdir())
    except OSError:
        return []


def _target(path):
    try:
        return path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _net_counters(counters, net, generation):
    try:
        pair = tuple(int(_read(net / "statistics" / field)) for field in ("rx_bytes", "tx_bytes"))
        counters[generation, net.name, _read(net / "ifindex")] = pair
    except ValueError:
        pass


def _m2(ports, root):
    """Only a unique native PCIe NVMe controller, never a USB enclosure or network volume."""
    controllers = [p for p in _children(root / "class/nvme")
                   if re.fullmatch(r"nvme[0-9]+", p.name) and _read(p / "transport") == "pcie"]
    if len(controllers) != 1:
        return
    controller = controllers[0]
    if _read(controller / "state") != "live":
        return
    ports["m2"] = {}
    for disk in _children(root / "class/block"):
        if not re.fullmatch(controller.name + r"n[0-9]+", disk.name) or (disk / "partition").exists():
            continue
        target = _target(disk)
        if target is None or _target(controller) not in target.parents:
            continue
        generation = _read(disk / "diskseq")
        try:
            fields = _read(disk / "stat").split()
            ports["m2"][disk.name, generation or target.stat().st_ino] = (int(fields[2]), int(fields[6]))
        except (ValueError, IndexError, OSError):
            pass


def _routes(routes, root):
    """On the stock four-way hub the right socket is next to the built-in keyboard."""
    if "usb-a" in routes:
        return routes
    devices = root / "bus/usb/devices"
    matches = []
    for hub in _children(devices):
        if not _SOCKET.fullmatch(hub.name) or _read(hub / "maxchild") != "4":
            continue
        keyboard = devices / (hub.name + ".1")
        if (_read(hub / "idVendor"), _read(hub / "idProduct"),
                _read(keyboard / "idVendor"), _read(keyboard / "idProduct"),
                _read(keyboard / "product")) == ("05e3", "0608", "1eaf", "0024", "uConsole"):
            matches.append(hub.name + ".2")
    if len(matches) == 1 and matches[0] not in routes.values():
        return {**routes, "usb-a": matches[0]}
    return routes


class _PortSample(dict):
    """Carry detected routes alongside counters without implying an active connection."""

    def __init__(self, ports, routes):
        super().__init__(ports)
        self.routes = routes
        self.kinds = {}                 # socket id to a usb_kind word, for removable devices only


def usb_device(device):
    return any(re.fullmatch(r"usb[0-9]+", part) or _SOCKET.fullmatch(part) for part in device.parts)


def sample(routes, expansion, root=Path("/sys")):
    """Map connected sockets to local counters. An empty dict means link only."""
    routes = _routes(routes, root)
    ports = _PortSample(output_ports.sample(root), routes)
    interfaces = []
    if expansion or routes.get("usb-a"):
        for path in _children(root / "class/net"):
            device = _target(path / "device")
            if device is not None:
                interfaces.append((path, device))
    if expansion:
        _m2(ports, root)
        # Only a unique physical, non-USB Ethernet device. Never count Wi-Fi, tunnels or docks.
        wired = [path for path, device in interfaces
                 if not usb_device(device)
                 and not (path / "wireless").exists() and not (path / "phy80211").exists()
                 and _read(path / "type") == "1"]
        if len(wired) == 1 and _read(wired[0] / "carrier") == "1":
            ports["ethernet"] = {}
            _net_counters(ports["ethernet"], wired[0], "wired")
    for port in USB if expansion else USB[:1]:
        route = routes.get(port)
        if not isinstance(route, str) or not _SOCKET.fullmatch(route):
            continue
        parent = _target(root / "bus/usb/devices" / route)
        if parent is None:
            paired = _peer(route, root)
            if not paired or paired in routes.values():
                continue
            route = paired
            parent = _target(root / "bus/usb/devices" / route)
            if parent is None:
                continue
        ports[port] = {}
        kind = usb_kind.classify_device(parent)
        if kind:
            ports.kinds[port] = kind
        generation = _read(parent / "devnum")
        if not generation:
            continue
        generation = f"{route}:{generation}"
        usb_pcm.sample(parent, root, ports[port], generation)
        # urbnum counts submitted requests, including polling. It neither
        # measures bytes nor distinguishes input from output.
        try:
            ports[port][generation, "urbnum"] = (int(_read(parent / "urbnum")),)
        except ValueError:
            pass
        for net, device in interfaces:
            if device == parent or parent in device.parents:
                _net_counters(ports[port], net, generation)
        for disk in _children(root / "class/block"):
            target = _target(disk)
            if not target or parent not in target.parents or (disk / "partition").exists():
                continue
            fields = _read(disk / "stat").split()
            try:
                ports[port][generation, disk.name] = (int(fields[2]), int(fields[6]))
            except (ValueError, IndexError):
                pass
    return ports


def strength(previous, current):
    """{port: 0 to 1} for how much data went through since the last sample. A busy link is near 1, a trickle near a quarter."""
    result = {}
    for name, devices in current.items():
        moved = 0
        for key, pair in devices.items():
            old = previous.get(name, {}).get(key)
            if isinstance(key, tuple) and len(key) >= 2 and key[1] == "pcm":
                moved = max(moved, 1e5 if -1 in pair else 0)
            elif old is not None and len(pair) == 2:        # one number counts requests, not data
                moved += sum(max(0, a - b) for a, b in zip(pair, old))
        if moved:
            result[name] = min(1.0, max(0.25, math.log10(1 + moved) / 7))
    return result


def activity(previous, current):
    """Use live stream flags directly and compare byte counters across consecutive samples."""
    result = {}
    for name, devices in current.items():
        flags = set()
        for key, pair in devices.items():
            if isinstance(key, tuple) and len(key) >= 2 and key[1] == "pcm" and len(pair) == 2:
                flags.update(label for label, value in zip(("in", "out"), pair) if value == -1)
                if key == ("output", "pcm", "analogue"):
                    flags.add("analogue")
                continue
            old = previous.get(name, {}).get(key)
            if old is None or any(a < b or b < 0 for a, b in zip(pair, old)):
                continue
            labels = ("request",) if len(pair) == 1 else ("in", "out")
            for direction, a, b in zip(labels, pair, old):
                if a > b:
                    flags.add(direction)
        result[name] = flags
    return result
