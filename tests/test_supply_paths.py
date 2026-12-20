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


def test_untyped_board_ac_is_not_masked_by_idle_usb(reader, tmp_path):
    supplies = tmp_path / "sys/class/power_supply"
    ac = supplies / reader.AC_SUPPLY
    ac.mkdir(parents=True)
    (ac / "online").write_text("1")
    usb = supplies / "axp20x-usb"
    usb.mkdir()
    (usb / "type").write_text("USB")
    (usb / "online").write_text("0")
    assert reader.read_power_source(tmp_path) == "charging"
    assert reader.read_battery(tmp_path)["chargers"] == [reader.AC_SUPPLY]
    (ac / "online").unlink()
    assert reader.read_power_source(tmp_path) is None
    (ac / "online").write_text("0")
    assert reader.read_power_source(tmp_path) == "battery"
    (ac / "online").write_text("1")
    (ac / "scope").write_text("Device")
    assert reader.read_power_source(tmp_path) == "battery"


@pytest.mark.parametrize("status", ["Full", "Not charging", "Unknown"])
def test_ambiguous_gauge_alone_cannot_trigger_a_profile(reader, tmp_path, status):
    gauge = tmp_path / "sys/class/power_supply/board"
    gauge.mkdir(parents=True)
    (gauge / "type").write_text("Battery")
    (gauge / "status").write_text(status)
    source = reader.read_power_source(tmp_path)
    assert source is None
    assert reader.read_battery(tmp_path)["on_battery"] is None
    rule = dict(reader.POWER_AUTO_DEFAULT, enabled=True)
    assert reader.power_auto_decision(rule, source, None)[0] == "none"
    (gauge / "status").write_text("Charging")
    assert reader.read_power_source(tmp_path) == "charging"
    (gauge / "status").write_text("Discharging")
    assert reader.read_power_source(tmp_path) == "battery"


def test_missing_selected_charger_does_not_fall_back_to_stale_charge(reader, tmp_path, monkeypatch):
    gauge = tmp_path / "sys/class/power_supply/board"
    gauge.mkdir(parents=True)
    (gauge / "type").write_text("Battery")
    (gauge / "status").write_text("Charging")
    monkeypatch.setattr(reader, "load_system_config", lambda: {"ac_supply": "disconnected"})
    assert reader.read_power_source(tmp_path) is None


def test_input_limits_are_not_selected_by_alphabetical_order(reader, tmp_path, monkeypatch):
    from ops_gui.power_tools import reading_rows

    supplies = tmp_path / "sys/class/power_supply"
    for name, limit in (("ac", 500000), ("usb", 2500000)):
        folder = supplies / name
        folder.mkdir(parents=True)
        (folder / "type").write_text("Mains" if name == "ac" else "USB")
        (folder / "online").write_text("1")
        (folder / "input_current_limit").write_text(str(limit))
    bat = reader.read_battery(tmp_path)
    assert bat["charger_online"] is True and bat["input_limit_a"] is None
    assert bat["input_limits_a"] == {"ac": 0.5, "usb": 2.5}
    for text in (reader.input_limit_text(bat), dict(reading_rows({"battery": bat}))["Input limit"]):
        assert "ac 0.50 A" in text and "usb 2.50 A" in text
    monkeypatch.setattr(reader, "load_system_config", lambda: {"ac_supply": "usb"})
    selected = reader.read_battery(tmp_path)
    assert selected["input_limit_a"] == 2.5 and "input_limits_a" not in selected
    assert dict(reading_rows({"battery": selected}))["Input limit"] == "2.50 A"
