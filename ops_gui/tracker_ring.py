"""A single confirmed mild alert to an already connected personal tracker.

Inspired by Stephen Paul's Spectral tracker sound feature (MIT). This implementation
uses only BlueZ's existing objects and the standard Immediate Alert Service.
"""
import json
import math
import re
import subprocess

from ops_agent import txguard
from . import bt_memory, bt_trackers


def candidate(picked, snap, memory, now, adapter):
    """Use only a named, stable tracker heard recently and previously marked as mine."""
    if not picked or not snap or snap.get("adapter") != adapter:
        return None
    addr, kind, _ = picked
    mac = bt_memory.normalise(addr)
    entry = memory.known(mac)
    if (not mac or not bt_memory.rememberable(kind) or not entry or entry.get("kind") != kind
            or entry.get("mine") is not True):
        return None
    for row in snap.get("devices", []):
        if bt_memory.normalise(row.get("addr")) != mac or row.get("kind") != kind:
            continue
        first, last = entry.get("first"), row.get("last")
        if not all(type(v) in (int, float) and 0 < v <= now and math.isfinite(v) for v in (first, last)):
            return None
        tracker = bt_trackers.identify(row)
        if tracker and now - last <= 60 and last - first >= bt_memory.TRACKER_MINUTES * 60:
            return mac, kind, tracker["label"], adapter
    return None


def _call(path, interface, method, *args):
    return subprocess.run(["/usr/bin/busctl", "--system", "--auto-start=no", "--allow-interactive-authorization=no",
                           "--timeout=1s", "--json=short", "call", "org.bluez", path, interface, method, *args],
                          capture_output=True, text=True, check=True, timeout=2).stdout


def _alert_path(target):
    """Match device, service and characteristic by both object path and owning object."""
    mac, kind, _, adapter = target
    reply = json.loads(_call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"))
    if reply["type"] != "a{oa{sa{sv}}}":
        return None
    objects, = reply["data"]
    parent = "/org/bluez/" + adapter
    device = parent + "/dev_" + mac.upper().replace(":", "_")

    def prop(props, key, signature):
        item = props.get(key, {})
        return item.get("data") if item.get("type") == signature else None

    dev = objects.get(device, {}).get("org.bluez.Device1", {})
    if (bt_memory.normalise(prop(dev, "Address", "s")) != mac or prop(dev, "Adapter", "o") != parent
            or prop(dev, "AddressType", "s") != ("public" if kind == "public" else "random")
            or prop(dev, "Blocked", "b") is not False
            or not all(prop(dev, key, "b") is True for key in ("Connected", "Paired", "Trusted", "ServicesResolved"))):
        return None
    matches = []
    for path, interfaces in objects.items():
        if not re.fullmatch(re.escape(device) + r"/service[0-9a-fA-F]{4}/char[0-9a-fA-F]{4}", path):
            continue
        service = path.rsplit("/", 1)[0]
        svc = objects.get(service, {}).get("org.bluez.GattService1", {})
        char = interfaces.get("org.bluez.GattCharacteristic1", {})
        flags = prop(char, "Flags", "as")
        if (prop(svc, "Device", "o") == device and prop(svc, "Primary", "b") is True
                and prop(svc, "UUID", "s") == "00001802" + bt_trackers.BASE_SUFFIX
                and prop(char, "Service", "o") == service
                and prop(char, "UUID", "s") == "00002a06" + bt_trackers.BASE_SUFFIX
                and isinstance(flags, list) and "write-without-response" in flags):
            matches.append(path)
    return matches[0] if len(matches) == 1 else None


def ring(current, confirm, log):
    """The page calls this only on a button press. Never discover, connect, pair or retry."""
    def finish(message):
        log("Bluetooth tracker: " + message)
        return message

    target = current()
    if not target or txguard.radio_silenced():
        return finish("Ring unavailable. Check ownership, recent sightings and radio silence.")
    try:
        path = _alert_path(target)
        if not path:
            return finish("Needs a paired, trusted, connected tracker with Immediate Alert support.")
        if not confirm("Send one mild Immediate Alert to your %s (%s)? It may sound nearby. "
                       "The tracker controls how long it sounds." % (target[2], target[0])):
            return finish("Ring cancelled.")
        if current() != target or txguard.radio_silenced() or _alert_path(target) != path:
            return finish("Ring cancelled because the device or radio state changed.")
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return finish("Could not verify this tracker with BlueZ. No alert sent.")
    if current() != target or txguard.radio_silenced():
        return finish("Ring cancelled because the device or radio state changed.")
    log("Bluetooth tracker: confirmed one mild alert.")
    try:
        _call(path, "org.bluez.GattCharacteristic1", "WriteValue", "aya{sv}", "1", "1", "1", "type", "s", "command")
    except (OSError, subprocess.SubprocessError, ValueError):
        return finish("BlueZ did not confirm the alert request. No retry.")
    return finish("BlueZ accepted the alert request. Sound is unconfirmed.")
