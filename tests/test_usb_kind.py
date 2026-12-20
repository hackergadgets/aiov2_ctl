"""Name a USB device's kind from a fake sysfs tree. No device, command or write is involved."""
import os

import pytest

from ops_gui import port_activity, port_tab, usb_kind


def device(root, route, vendor="1234", product="abcd", interfaces=(), device_class="00", **extra):
    path = root / "bus/usb/devices" / route
    path.mkdir(parents=True, exist_ok=True)
    for name, value in dict(idVendor=vendor, idProduct=product, bDeviceClass=device_class,
                            devnum="5", urbnum="1", **extra).items():
        (path / name).write_text(value + "\n")
    for index, triple in enumerate(interfaces):
        iface = path / f"{route}:1.{index}"
        iface.mkdir()
        for field, value in zip(("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol"), triple):
            (iface / field).write_text(value + "\n")
    return path


CASES = [
    ("flipper", dict(vendor="0483", product="5740", interfaces=[("02", "02", "01"), ("0a", "00", "00")])),
    ("iphone", dict(vendor="05ac", product="12a8", interfaces=[("06", "01", "01"), ("ff", "fe", "02")])),
    ("iphone", dict(vendor="05AC", product="12a8", interfaces=[("ff", "fe", "02")])),
    ("android", dict(vendor="18d1", product="4ee1", interfaces=[("06", "01", "01")])),
    ("android", dict(vendor="9999", interfaces=[("ff", "ff", "00"), ("ff", "42", "01")])),
    ("android", dict(vendor="04e8", interfaces=[("e0", "01", "03"), ("0a", "00", "00")])),
    ("camera", dict(interfaces=[("0e", "01", "00"), ("0e", "02", "00"), ("01", "01", "00")])),
    ("audio", dict(interfaces=[("01", "01", "00"), ("01", "02", "00")])),
    ("network", dict(interfaces=[("02", "06", "00"), ("0a", "00", "00")])),
    ("network", dict(interfaces=[("e0", "01", "03")])),
    ("storage", dict(interfaces=[("08", "06", "50")])),
    ("keyboard", dict(interfaces=[("03", "01", "01"), ("03", "01", "02")])),
    ("mouse", dict(interfaces=[("03", "01", "02")])),
    ("input", dict(interfaces=[("03", "00", "00")])),
    ("serial", dict(interfaces=[("02", "02", "01"), ("0a", "00", "00")])),
    ("hub", dict(device_class="09", interfaces=[("09", "00", "00")])),
    ("unknown", dict(interfaces=[("ff", "ff", "ff")])),
    ("unknown", dict(interfaces=[])),
]


@pytest.mark.parametrize("kind,spec", CASES, ids=[f"{i}-{kind}" for i, (kind, _) in enumerate(CASES)])
def test_each_kind(tmp_path, kind, spec):
    device(tmp_path, "1-1.2", **spec)
    assert usb_kind.classify("1-1.2", tmp_path) == kind
    assert usb_kind.label(kind)


def test_apple_and_phone_vendor_rules_stay_conservative(tmp_path):
    device(tmp_path, "1-1", vendor="05ac", interfaces=[("03", "01", "01")])
    assert usb_kind.classify("1-1", tmp_path) == "keyboard"
    device(tmp_path, "1-2", vendor="05ac", interfaces=[("08", "06", "50")])
    assert usb_kind.classify("1-2", tmp_path) == "storage"
    # A still camera from an unlisted vendor is not called a phone, and a Google HID key is not either.
    device(tmp_path, "1-3", vendor="04a9", interfaces=[("06", "01", "01")])
    assert usb_kind.classify("1-3", tmp_path) == "unknown"
    device(tmp_path, "1-4", vendor="18d1", interfaces=[("03", "00", "00")])
    assert usb_kind.classify("1-4", tmp_path) == "input"


def test_audio_direction_comes_from_the_streams_the_kernel_made(tmp_path):
    for route, streams, kind in (("1-1", "c", "microphone"), ("1-2", "p", "speaker"), ("1-3", "cp", "headset")):
        path = device(tmp_path, route, interfaces=[("01", "01", "00"), ("01", "02", "00"), ("03", "00", "00")])
        for letter in streams:
            (path / f"{route}:1.0/sound/card1/pcmC1D0{letter}").mkdir(parents=True)
        assert usb_kind.classify(route, tmp_path) == kind


def test_driver_nodes_refine_vendor_specific_devices(tmp_path):
    wifi = device(tmp_path, "1-1", interfaces=[("ff", "ff", "ff")])
    (wifi / "1-1:1.0/net/wlan1").mkdir(parents=True)
    assert usb_kind.classify("1-1", tmp_path) == "network"
    uart = device(tmp_path, "1-2", interfaces=[("ff", "00", "00")])
    (uart / "1-2:1.0/ttyUSB0").mkdir()
    assert usb_kind.classify("1-2", tmp_path) == "serial"
    pad = device(tmp_path, "1-3", interfaces=[("03", "00", "00")])
    (pad / "1-3:1.0/0003:1234:ABCD.0004/input/input9/js0").mkdir(parents=True)
    assert usb_kind.classify("1-3", tmp_path) == "gamepad"
    xpad = device(tmp_path, "1-4", interfaces=[("ff", "5d", "01")])
    (xpad / "1-4:1.0/input/input10/js1").mkdir(parents=True)
    assert usb_kind.classify("1-4", tmp_path) == "gamepad"
    # A keyboard that also registers a joystick node is still a keyboard.
    board = device(tmp_path, "1-5", interfaces=[("03", "01", "01"), ("03", "00", "00")])
    (board / "1-5:1.1/0003:1234:ABCD.0005/input/input11/js2").mkdir(parents=True)
    assert usb_kind.classify("1-5", tmp_path) == "keyboard"


def test_composite_precedence(tmp_path):
    every = [("09", "00", "00"), ("02", "02", "01"), ("03", "00", "00"), ("03", "01", "02"), ("03", "01", "01"),
             ("08", "06", "50"), ("02", "06", "00"), ("01", "01", "00"), ("0e", "01", "00")]
    order = ["camera", "audio", "network", "storage", "keyboard", "mouse", "input", "serial", "hub"]
    for step, expected in enumerate(order):
        route = f"2-{step + 1}"
        device(tmp_path, route, interfaces=every[:len(every) - step])
        assert usb_kind.classify(route, tmp_path) == expected
    # Identity rules come before any class: the Flipper id, then the phones.
    device(tmp_path, "3-1", vendor="0483", product="5740", interfaces=every)
    assert usb_kind.classify("3-1", tmp_path) == "flipper"
    device(tmp_path, "3-2", vendor="05ac", interfaces=every + [("ff", "fe", "02")])
    assert usb_kind.classify("3-2", tmp_path) == "iphone"
    device(tmp_path, "3-3", interfaces=every + [("ff", "42", "01")])
    assert usb_kind.classify("3-3", tmp_path) == "android"


def test_internal_missing_and_malformed(tmp_path):
    device(tmp_path, "1-1.1", vendor="1eaf", product="0024", interfaces=[("03", "01", "01")], removable="fixed")
    assert usb_kind.classify("1-1.1", tmp_path) is None
    device(tmp_path, "1-1.2", interfaces=[("03", "01", "01")], removable="removable")
    assert usb_kind.classify("1-1.2", tmp_path) == "keyboard"
    assert usb_kind.classify("1-9", tmp_path) is None
    for bad in ("usb1", "1-1:1.0", "../1-1.2", "", None, 7):
        assert usb_kind.classify(bad, tmp_path) is None
    assert usb_kind.classify("1-1", tmp_path / "absent") is None


def test_unreadable_and_garbled_files_are_tolerated(tmp_path):
    path = device(tmp_path, "1-1", interfaces=[("08", "06", "50"), ("03", "01", "01")])
    (path / "idVendor").unlink()
    (path / "idVendor").mkdir()                       # reading a directory raises OSError
    (path / "1-1:1.0/bInterfaceClass").write_bytes(b"\xff\xfe not hex at all")
    (path / "1-1:1.1/bInterfaceProtocol").unlink()
    (path / "1-1:1.2").write_text("not a directory")
    assert usb_kind.classify("1-1", tmp_path) == "input"
    if os.geteuid() != 0:
        locked = device(tmp_path, "1-2", interfaces=[("08", "06", "50")])
        os.chmod(locked / "1-2:1.0", 0)
        try:
            assert usb_kind.classify("1-2", tmp_path) == "unknown"
        finally:
            os.chmod(locked / "1-2:1.0", 0o755)


def test_identifying_strings_are_never_read(tmp_path, monkeypatch):
    path = device(tmp_path, "1-1", interfaces=[("01", "01", "00")],
                  serial="SECRET123", manufacturer="Maker")
    (path / "product").write_text("Someone's Mic\n")
    opened = []
    real = type(path).open

    def spy(self, *args, **kwargs):
        opened.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(path), "open", spy)
    assert usb_kind.classify("1-1", tmp_path) == "audio"
    assert opened and set(opened) <= {"removable", "idVendor", "idProduct", "bDeviceClass",
                                      "bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol"}


def test_icons_are_complete_distinct_bitmaps():
    assert set(usb_kind.ICONS) == set(usb_kind.KINDS) == set(usb_kind.LABELS)
    seen = {}
    for kind, rows in usb_kind.ICONS.items():
        assert len(rows) == usb_kind.SIZE, kind
        for row in rows:
            assert len(row) == usb_kind.SIZE and set(row) <= set(".#"), (kind, row)
        art = "".join(rows)
        assert art.count("#") >= 12, kind
        assert art not in seen, (kind, seen.get(art))
        seen[art] = kind


def test_sample_carries_kinds_for_mapped_sockets_only(tmp_path):
    device(tmp_path, "1-1.2", interfaces=[("08", "06", "50")])
    device(tmp_path, "1-1.3", vendor="0483", product="5740", interfaces=[("02", "02", "01")])
    device(tmp_path, "1-1.1", interfaces=[("03", "01", "01")], removable="fixed")
    device(tmp_path, "1-1.4", interfaces=[("0e", "01", "00")])              # present but not mapped
    routes = {"usb-a": "1-1.2", "usb-c": "1-1.3", "internal-usb-c": "1-1.1"}
    current = port_activity.sample(routes, True, tmp_path)
    assert current.kinds == {"usb-a": "storage", "usb-c": "flipper"}
    assert "internal-usb-c" in current                                      # still linked, only unnamed
    assert port_activity.sample(routes, False, tmp_path).kinds == {"usb-a": "storage"}
    assert port_activity.sample({}, True, tmp_path).kinds == {}


def test_tab_names_the_kind_in_words():
    port = {"id": "usb-a", "edge": "right"}
    settings = {"edge_glow_usb": {"usb-a": "1-1.2"}}
    assert port_tab.describe(port, {"usb-a": set()}, settings, {"usb-a": "microphone"}) == (
        "USB-A", "Microphone · Connected")
    assert port_tab.describe(port, {"usb-a": {"request"}}, settings, {"usb-a": "flipper"})[1] == (
        "Flipper · USB request")
    assert port_tab.describe(port, {"usb-a": set()}, settings) == ("USB-A", "Connected")
    assert port_tab.describe(port, {}, settings, {"usb-a": "microphone"})[1] == "No signal detected"
    assert port_tab.describe({"id": "hdmi", "edge": "right"}, {"hdmi": set()}, settings,
                             {"hdmi": "storage"})[1] == "Connected"
    assert port_tab.spoken({"usb-a": "microphone", "usb-c": "flipper", "m2": "storage"}) == (
        "USB-A: microphone. AIO USB-C: Flipper")
    assert port_tab.spoken({}) == ""
