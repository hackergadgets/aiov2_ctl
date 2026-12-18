# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""iPhone USB charge control: pure logic, sysfs scanning over a temp tree, and the control transfer mocked."""
import os

from ops_agent import phone_charge as pc


def test_is_apple_phone():
    assert pc.is_apple_phone(0x05AC, 0x1200)
    assert pc.is_apple_phone(0x05AC, 0x12AB)
    assert pc.is_apple_phone(0x05AC, 0x12FF)
    assert not pc.is_apple_phone(0x05AC, 0x11FF)   # below the phone range (e.g. a keyboard)
    assert not pc.is_apple_phone(0x1234, 0x1200)   # not Apple


def test_charge_values():
    assert pc.charge_values("off") == (0, 0)
    assert pc.charge_values("on") == (500, 0)
    assert pc.charge_values("status") is None


def _make_usb_device(root, name, vid, pid, bus=1, dev=7):
    d = os.path.join(root, name)
    os.makedirs(d)
    with open(os.path.join(d, "idVendor"), "w") as f:
        f.write(vid + "\n")
    with open(os.path.join(d, "idProduct"), "w") as f:
        f.write(pid + "\n")
    with open(os.path.join(d, "busnum"), "w") as f:
        f.write(str(bus) + "\n")
    with open(os.path.join(d, "devnum"), "w") as f:
        f.write(str(dev) + "\n")


def test_scan_phones_finds_only_apple_phones(tmp_path):
    root = str(tmp_path / "usb")
    os.makedirs(root)
    _make_usb_device(root, "1-1", "05ac", "12a8", bus=1, dev=5)   # an iPhone
    _make_usb_device(root, "1-2", "05ac", "0250", bus=1, dev=6)   # an Apple keyboard, not a phone
    _make_usb_device(root, "2-1", "1d6b", "0002", bus=2, dev=1)   # a root hub
    found = pc.scan_phones(root)
    assert len(found) == 1
    assert found[0]["pid"] == 0x12A8
    assert found[0]["name"] == "1-1"
    assert found[0]["address"] == 5


def test_scan_phones_ignores_unreadable_entries(tmp_path):
    root = str(tmp_path / "usb")
    os.makedirs(root)
    os.makedirs(os.path.join(root, "junk"))        # no idVendor/idProduct files
    assert pc.scan_phones(root) == []


def test_on_mains(tmp_path):
    root = str(tmp_path / "power")
    os.makedirs(root)
    batt = os.path.join(root, "BAT0")
    os.makedirs(batt)
    with open(os.path.join(batt, "type"), "w") as f:
        f.write("Battery\n")
    assert pc.on_mains(root) is False
    mains = os.path.join(root, "ACAD")
    os.makedirs(mains)
    with open(os.path.join(mains, "type"), "w") as f:
        f.write("Mains\n")
    with open(os.path.join(mains, "online"), "w") as f:
        f.write("0\n")
    assert pc.on_mains(root) is False
    with open(os.path.join(mains, "online"), "w") as f:
        f.write("1\n")
    assert pc.on_mains(root) is True


class FakeRunner:
    """Records every control transfer and returns a scripted result."""

    def __init__(self, result="ok"):
        self.result = result
        self.calls = []

    def __call__(self, pid, request_type, request, value, index, timeout=pc.REQUEST_TIMEOUT_MS):
        self.calls.append((pid, request_type, request, value, index))
        return self.result


def _charger_with(tmp_path, runner, usb_devices=()):
    usb = str(tmp_path / "usb")
    os.makedirs(usb)
    for i, (vid, pid) in enumerate(usb_devices):
        _make_usb_device(usb, "1-%d" % (i + 1), vid, pid, dev=5 + i)
    power = str(tmp_path / "power")
    os.makedirs(power)
    logs = []
    return pc.Charger(runner=runner, usb_root=usb, power_root=power, logger=logs.append), logs


def test_set_charge_off_sends_the_vendor_request(tmp_path):
    runner = FakeRunner("ok")
    charger, logs = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    rc, results = charger.set_charge("off")
    assert rc == 0
    assert results == [("1-1", "ok")]
    # one vendor request: bmRequestType 0x40, bRequest 0x40, wValue 0 mA, wIndex 0
    assert runner.calls == [(0x12A8, pc.USB_REQUEST_TYPE, pc.USB_REQUEST, 0, 0)]
    assert logs and "off: port power 0 mA" in logs[0]


def test_set_charge_on_uses_500ma(tmp_path):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    rc, results = charger.set_charge("on")
    assert rc == 0
    assert runner.calls[0][3] == 500        # wValue


def test_set_charge_no_phone_returns_one(tmp_path):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[])
    rc, results = charger.set_charge("off")
    assert rc == 1
    assert results == []
    assert runner.calls == []               # no radio/USB touched when there is no phone


def test_set_charge_refusal_returns_one(tmp_path):
    runner = FakeRunner("the phone refused (libusb -1)")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    rc, results = charger.set_charge("off")
    assert rc == 1
    assert results[0][1].startswith("the phone refused")


def test_status_line(tmp_path):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[("05ac", "12a8")])
    line = charger.status_line()
    assert "product 12a8" in line
    assert "kit on its charger: no" in line


def test_main_status_and_bad_arg(tmp_path, capsys):
    runner = FakeRunner("ok")
    charger, _ = _charger_with(tmp_path, runner, usb_devices=[])
    assert pc.main(["status"], charger) == 0
    assert pc.main([], charger) == 2             # usage
    assert pc.main(["off"], charger) == 1        # no phone
    out = capsys.readouterr().out
    assert "no iPhone on USB" in out
