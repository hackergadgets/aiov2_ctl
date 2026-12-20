"""A phone's USB tether as a network link: is a phone plugged in, and is it sharing its connection?

An Android phone with "USB tethering" on appears as a USB network interface (RNDIS on most phones, CDC-NCM on
newer Pixels, CDC-ECM on a few); an iPhone with Personal Hotspot on appears through the kernel's ipheth driver.
The kernel and NetworkManager do the work: this module only reads what is there, so the Power and Network pages
can show the USB link beside the Bluetooth tether line.

Read only. sysfs class codes, driver names and the interface's own IPv4 address: no command is run, nothing is
written, the phone is never spoken to (no adb, no pairing), and no serial number, product string or MAC address
is read. Android phones need nothing installed for this: the drivers are part of the kernel.
"""
import os
import re
import socket
import struct
from pathlib import Path

from . import usb_kind

# Kernel drivers that carry a phone's USB tether, and what each is called.
DRIVERS = {"rndis_host": "RNDIS", "cdc_ncm": "NCM", "cdc_ether": "ECM", "ipheth": "iPhone USB"}
PHONES = ("android", "iphone")
LABELS = {"android": "Android phone", "iphone": "iPhone", "phone": "Phone"}
HOW = {"android": "Switch on USB tethering on the phone (Settings > Network and internet > Hotspot and tethering).",
       "iphone": "Switch on Personal Hotspot on the iPhone and tap Trust when it asks.",
       "phone": "Switch on USB tethering on the phone."}
_IFACE = re.compile(r"[A-Za-z0-9_.:-]{1,15}")
_SIOCGIFADDR = 0x8915


def _text(path):
    try:
        with open(path, "rb") as handle:
            return handle.read(64).decode("ascii", "ignore").strip()
    except OSError:
        return ""


def _names(path):
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def link_kind(driver, device_kind):
    """Whose tether an interface is: 'android', 'iphone', 'phone' (RNDIS from a maker we do not list), or None
    for a USB network adapter that is not a phone. ipheth only ever binds to an iPhone or iPad, and RNDIS is in
    practice only ever a phone's tether; NCM and ECM are also what a USB ethernet adapter uses, so those count
    only when the device itself is recognised as a phone."""
    if driver == "ipheth" or device_kind == "iphone":
        return "iphone"
    if device_kind == "android":
        return "android"
    return "phone" if driver == "rndis_host" else None


def links(root="/sys"):
    """Every phone tether interface: [{'name', 'kind', 'mode', 'carrier', 'route'}], in interface-name order."""
    root = Path(root)
    found = []
    for name in _names(root / "class/net"):
        if not _IFACE.fullmatch(name):
            continue
        net = root / "class/net" / name
        interface = Path(os.path.realpath(net / "device"))
        driver = os.path.basename(os.path.realpath(interface / "driver"))
        if driver not in DRIVERS or not interface.is_dir():
            continue
        device = interface.parent                                # the USB device the interface belongs to
        kind = link_kind(driver, usb_kind.classify_device(device))
        if kind is None:
            continue
        found.append({"name": name, "kind": kind, "mode": DRIVERS[driver],
                      "carrier": _text(net / "carrier") == "1", "route": device.name})
    return found


def phones(root="/sys"):
    """Every phone on USB, tethering or not: [{'route', 'kind'}]. Soldered devices are never named."""
    base = Path(root) / "bus/usb/devices"
    found = []
    for route in _names(base):
        kind = usb_kind.classify(route, root=Path(root))
        if kind in PHONES:
            found.append({"route": route, "kind": kind})
    return found


def ipv4(name):
    """The interface's IPv4 address, or '' when it has none (or the name is not an interface)."""
    if not isinstance(name, str) or not _IFACE.fullmatch(name):
        return ""
    import fcntl
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            packed = fcntl.ioctl(sock.fileno(), _SIOCGIFADDR, struct.pack("256s", name.encode("ascii")))
        return socket.inet_ntoa(packed[20:24])
    except (OSError, ValueError, UnicodeError):
        return ""


def status(root="/sys", address=ipv4):
    """What is on USB, as rows for the pages: [{'kind', 'state', 'name', 'address', 'mode'}].

    state is 'linked' (an interface with a carrier and an address), 'joining' (the interface is there but has
    no address yet) or 'idle' (the phone is plugged in and not tethering)."""
    rows, tethering = [], set()
    for link in links(root):
        tethering.add(link["route"])
        addr = address(link["name"]) if link["carrier"] else ""
        rows.append({"kind": link["kind"], "state": "linked" if addr else "joining", "name": link["name"],
                     "address": addr, "mode": link["mode"]})
    for phone in phones(root):
        if phone["route"] not in tethering:
            rows.append({"kind": phone["kind"], "state": "idle", "name": "", "address": "", "mode": ""})
    return rows


def row_text(row):
    """One row in plain words."""
    who = LABELS.get(row["kind"], "Phone")
    if row["state"] == "linked":
        return f"{who} USB tether: linked on {row['name']} ({row['mode']}), address {row['address']}."
    if row["state"] == "joining":
        return f"{who} USB tether: {row['name']} is there but has no address yet."
    return f"{who} on USB, not tethering. {HOW.get(row['kind'], HOW['phone'])}"


def status_text(rows):
    """The lines for the Power and Network pages; '' when no phone is on USB, so the line is not shown at all."""
    return "\n".join(row_text(row) for row in rows)


def read_text(root="/sys"):
    """status_text for what is plugged in now, and '' rather than an error if sysfs cannot be read."""
    try:
        return status_text(status(root))
    except Exception:
        return ""
