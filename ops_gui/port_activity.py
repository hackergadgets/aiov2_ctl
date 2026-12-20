"""Read local counters only. Never treat an idle link or an internal USB device as traffic."""

import re
from pathlib import Path

USB = ("usb-a", "usb-c", "internal-usb-c")
_SOCKET = re.compile(r"[0-9]+-[0-9]+(?:\.[0-9]+)*")


def usb_sockets(root=Path("/sys")):
    """Physical bus routes, excluding root hubs, interfaces and device identifiers."""
    try:
        return {p.name for p in (root / "bus/usb/devices").iterdir() if _SOCKET.fullmatch(p.name)}
    except OSError:
        return None


def map_socket(routes, port, before, after):
    if before is None or after is None or not before <= after or len(after - before) != 1:
        return None
    route, = after - before
    if not _SOCKET.fullmatch(route) or port not in USB:
        return None
    updated = {key: value for key, value in routes.items() if key in USB and value != route}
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


def sample(routes, expansion, root=Path("/sys")):
    """Map connected sockets to local counters. An empty dict means link only."""
    ports = {}
    hdmi = [_read(p / "status") for p in _children(root / "class/drm") if "-HDMI-A-" in p.name]
    if hdmi.count("connected") == 1 and all(s in ("connected", "disconnected") for s in hdmi):
        ports["hdmi"] = {}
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
                 if not any(re.fullmatch(r"usb[0-9]+", part) or _SOCKET.fullmatch(part) for part in device.parts)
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
            continue
        ports[port] = {}
        generation = _read(parent / "devnum")
        if not generation:
            continue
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


def activity(previous, current):
    """Only two consecutive valid readings from the same device establish direction."""
    result = {}
    for name, devices in current.items():
        flags = set()
        for key, pair in devices.items():
            old = previous.get(name, {}).get(key)
            if old is None or any(a < b or b < 0 for a, b in zip(pair, old)):
                continue
            labels = ("request",) if len(pair) == 1 else ("in", "out")
            for direction, a, b in zip(labels, pair, old):
                if a > b:
                    flags.add(direction)
        result[name] = flags
    return result
