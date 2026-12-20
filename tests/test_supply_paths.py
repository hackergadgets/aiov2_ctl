"""Synthetic power supply links and missing sysfs fields, in both controller forms."""

import pytest

import aiov2_ctl as standalone
from aio_controller import power


@pytest.fixture(params=[standalone, power])
def reader(request, monkeypatch):
    monkeypatch.setattr(request.param, "load_system_config", lambda: {})
    return request.param


def test_class_links_and_incomplete_readings(reader, tmp_path):
    supplies = tmp_path / "sys/class/power_supply"
    supplies.mkdir(parents=True)
    gauge = tmp_path / "sys/devices/gauge"
    gauge.mkdir(parents=True)
    (supplies / "board").symlink_to("../../devices/gauge", target_is_directory=True)
    (gauge / "type").write_text("Battery\n")
    (gauge / "capacity").write_bytes(b"\xff")
    (gauge / "current_now").write_text("-500000")
    (gauge / "voltage_now").write_text("3900000")
    for name, value in [("usb", "bad"), ("ac", "0")]:
        (supplies / name).mkdir()
        (supplies / name / "type").write_text("Mains")
        (supplies / name / "online").write_text(value)
    assert reader.charger_state(tmp_path) == (None, [], ["ac", "usb"])
    reading = reader.read_battery(tmp_path)
    assert reading == reader.read_battery(str(tmp_path))
    assert reading["percent"] is reading["charger_online"] is reading["on_battery"] is None
    assert (reading["watts"], reading["direction"]) == (1.95, "out")
    (supplies / "usb/online").write_text("1")
    assert reader.charger_state(tmp_path) == (True, ["usb"], ["ac", "usb"])


def test_disappearing_battery_preserves_charger_reading(reader, tmp_path, monkeypatch):
    charger = tmp_path / "sys/class/power_supply/usb"
    charger.mkdir(parents=True)
    (charger / "type").write_text("USB")
    (charger / "online").write_text("1")
    monkeypatch.setattr(reader, "battery_supply", lambda root: "vanished")
    assert reader.read_battery(tmp_path) == {
        "present": False, "name": "vanished", "charger_online": True,
        "chargers": ["usb"], "input_limit_a": None, "charging": None, "on_battery": False,
    }
