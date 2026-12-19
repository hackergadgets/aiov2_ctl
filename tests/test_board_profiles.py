"""Board selection and power discovery, using synthetic sysfs and mocked GPIO."""

from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


def supply(root, name, **attributes):
    directory = root / "sys/class/power_supply" / name
    directory.mkdir(parents=True, exist_ok=True)
    for key, value in attributes.items():
        (directory / key).write_text(str(value))


def test_default_and_explicit_board():
    for config in ({}, {"board_profile": "v2"}):
        name, profile = ctl.select_board_profile(config)
        assert name == "v2"
        assert profile["gpio_map"] == {"GPS": 27, "LORA": 16, "SDR": 7, "USB": 23}
        assert profile["boot_defaults"] == {7: True, 16: False, 23: False, 27: False}
        assert set(profile["feature_meta"]) == set(profile["gpio_map"])

    with pytest.raises(ValueError, match="Unsupported AIO board profile"):
        ctl.select_board_profile({"board_profile": "revised"})


def test_discovery_and_telemetry(tmp_path, monkeypatch):
    supply(tmp_path, "new-battery", type="Battery", voltage_now=3900000,
           current_now=-500000, capacity=76, status="Discharging", energy_full_design=28000000)
    supply(tmp_path, "new-mains", type="Mains", online=0)
    supply(tmp_path, "new-usbc", type="USB_C", online=1)
    monkeypatch.setattr(ctl, "PT_SUPPLIES", str(tmp_path / "sys/class/power_supply"))
    monkeypatch.setattr(ctl, "load_system_config", lambda: {})
    monkeypatch.setattr(ctl.Telemetry, "GAUGE_SAMPLES", 1)
    summary = ctl.Telemetry.power_summary()
    assert summary["source"] == "AC"
    assert summary["voltage"] == 3.9
    assert summary["energy_full_wh"] == 28
    assert ctl.read_battery()["name"] == "new-battery"
    assert ctl.read_power_source() == "charging"


def test_overrides_and_missing_supply(tmp_path, monkeypatch):
    supply(tmp_path, ctl.BATTERY_SUPPLY, type="Battery", capacity=10)
    supply(tmp_path, "other", type="Battery", capacity=80)
    supply(tmp_path, "usb", type="USB", online=1)
    supply(tmp_path, "mains", type="Mains", online=0)
    monkeypatch.setattr(ctl, "load_system_config",
                        lambda: {"battery_supply": "other", "ac_supply": "mains"})
    assert ctl.read_battery(str(tmp_path))["percent"] == 80
    assert ctl.read_power_source(str(tmp_path)) == "battery"
    assert ctl.battery_supply(str(tmp_path), {}) == ctl.BATTERY_SUPPLY
    assert ctl.battery_supply(str(tmp_path), {"battery_supply": "../bad"}) == ctl.BATTERY_SUPPLY
    assert ctl.charger_state(str(tmp_path), {"ac_supply": "missing"})[0] is None


def test_firmware_flags_status_and_measurement(capsys):
    assert ctl.firmware_power_flags(None) == dict(undervoltage_now=None, undervoltage_since_boot=None)
    assert ctl.firmware_power_flags(0x10000) == dict(undervoltage_now=False, undervoltage_since_boot=True)
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "test")), \
            patch.object(ctl.Telemetry, "power_summary", return_value=None), \
            patch.object(ctl, "detect_companions", return_value=[]), \
            patch.object(ctl, "read_throttled", return_value=0x10001):
        assert ctl.status_data()["firmware_power"]["undervoltage_now"] is True
        ctl.show_status()
    assert "Pi under-voltage: YES (since boot: YES)" in capsys.readouterr().out

    with patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "pinctrl")), \
            patch.object(ctl.GpioController, "set_feature", return_value=0) as switch, \
            patch.object(ctl.Telemetry, "ac_online", return_value=False), \
            patch.object(ctl, "sample_battery_power", return_value={"power_mean": 1}), \
            patch.object(ctl, "read_throttled", side_effect=[0, 0x10000]):
        assert ctl.measure_feature("USB", settle=0) == 0
    assert switch.call_args.args == ("USB", False)
    assert "since boot: YES" in capsys.readouterr().out


@pytest.mark.parametrize("original", [False, True])
def test_measure_checks_live_voltage_before_restoring_rail(original, capsys):
    states = [original]
    readings = []

    def read_flags():
        readings.append(states[-1])
        return 0x10001 if states[-1] else 0

    with patch.object(ctl.GpioController, "get_pin_state", return_value=(original, "pinctrl")), \
            patch.object(ctl.GpioController, "set_feature", side_effect=lambda _, state: states.append(state)), \
            patch.object(ctl.Telemetry, "ac_online", return_value=False), \
            patch.object(ctl, "sample_battery_power", return_value={"power_mean": 1}), \
            patch.object(ctl, "read_throttled", side_effect=read_flags):
        assert ctl.measure_feature("USB", settle=0) == 0
    assert states == [original, not original, original]
    assert readings == [original, not original]
    assert "Pi under-voltage: YES" in capsys.readouterr().out


def test_measure_restores_rail_if_firmware_check_interrupted():
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "pinctrl")), \
            patch.object(ctl.GpioController, "set_feature", return_value=0) as switch, \
            patch.object(ctl.Telemetry, "ac_online", return_value=False), \
            patch.object(ctl, "sample_battery_power", return_value={"power_mean": 1}), \
            patch.object(ctl, "read_throttled", side_effect=[0, KeyboardInterrupt]):
        assert ctl.measure_feature("USB", settle=0) == 130
    assert switch.call_args.args == ("USB", False)


def test_input_limit_only_from_online_chargers(tmp_path, monkeypatch):
    monkeypatch.setattr(ctl, "load_system_config", lambda: {})
    supply(tmp_path, "a-mains", type="Mains", online=0, input_current_limit=500000)
    supply(tmp_path, "b-usb", type="USB", input_current_limit=900000)
    supply(tmp_path, "c-usbc", type="USB_C", online=1)
    assert ctl.read_battery(str(tmp_path))["input_limit_a"] is None
    supply(tmp_path, "d-pd", type="USB_PD", online=1, input_current_limit=2500000)
    assert ctl.read_battery(str(tmp_path))["input_limit_a"] == 2.5
    monkeypatch.setattr(ctl, "load_system_config", lambda: {"ac_supply": "a-mains"})
    assert ctl.read_battery(str(tmp_path))["input_limit_a"] is None


@pytest.mark.parametrize("text", ['{"board_profile": "revised"}', '[]', '{'])
def test_unconfirmed_board_blocks_writes_and_boot(tmp_path, monkeypatch, text):
    path = tmp_path / "system.json"
    path.write_text(text)
    monkeypatch.setattr(ctl, "CONFIG_PATH", str(path))
    with patch.object(ctl, "command_status") as command:
        assert ctl.GpioController.set_gpio(7, True) == 1
        assert ctl.apply_rails_on_boot() == 1
        command.assert_not_called()


@pytest.mark.parametrize("source", ["unknown", "boot_default"])
def test_measure_never_guesses_a_rail_state(source):
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(False, source)), \
            patch.object(ctl.GpioController, "set_feature") as switch:
        assert ctl.measure_feature("USB") == 1
        switch.assert_not_called()


@pytest.mark.parametrize("timing", [{"seconds": -1}, {"interval": 0}, {"settle": float("inf")}])
def test_invalid_timings_do_not_touch_hardware(timing):
    with patch.object(ctl.GpioController, "get_pin_state") as read:
        assert ctl.measure_feature("USB", **timing) == 2
        read.assert_not_called()


@pytest.mark.parametrize("statuses", [(1, 0), (0, 1)])
def test_switch_and_restore_failures_reach_shell(statuses):
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "gpiod")), \
            patch.object(ctl.GpioController, "set_feature", side_effect=statuses) as switch, \
            patch.object(ctl.Telemetry, "ac_online", return_value=False), \
            patch.object(ctl, "sample_battery_power", return_value={"power_mean": 1}), \
            patch.object(ctl, "read_throttled", return_value=0):
        assert ctl.measure_feature("USB", settle=0) == 1
        assert switch.call_args.args == ("USB", False)


def test_peripheral_supplies_cannot_mask_system_power(tmp_path, monkeypatch):
    supply(tmp_path, "a-pad", type="Battery", scope="Device", capacity=2)
    supply(tmp_path, "b-board", type="Battery", scope="System", capacity=84)
    supply(tmp_path, "a-usb", type="USB", scope="Device", online=1, input_current_limit=100000)
    supply(tmp_path, "b-mains", type="Mains", scope="System", online=0)
    monkeypatch.setattr(ctl, "PT_SUPPLIES", str(tmp_path / "sys/class/power_supply"))
    monkeypatch.setattr(ctl, "load_system_config", lambda: {})
    assert ctl.Telemetry.battery_capacity() == 84
    assert ctl.Telemetry.ac_online() is False
    assert ctl.read_battery()["input_limit_a"] is None
    assert ctl.read_power_source() == "battery"


@pytest.mark.parametrize("bad", [{"scope": "Device"}, {"present": 0}, {"type": "USB"}])
def test_rejected_legacy_battery_is_not_reopened_by_telemetry(tmp_path, monkeypatch, bad):
    supply(tmp_path, ctl.BATTERY_SUPPLY, **dict({"type": "Battery", "capacity": 2, "status": "Full",
                                               "voltage_now": 3900000, "current_now": 0}, **bad))
    supply(tmp_path, ctl.AC_SUPPLY, type="USB", scope="Device", online=1)
    monkeypatch.setattr(ctl, "PT_SUPPLIES", str(tmp_path / "sys/class/power_supply"))
    monkeypatch.setattr(ctl, "load_system_config", lambda: {})
    assert ctl.battery_path() is None
    assert not ctl.read_battery()["present"]
    assert ctl.Telemetry.battery_status() is None
    assert ctl.Telemetry.battery_capacity() is None
    assert ctl.Telemetry.power_summary() is None
    assert ctl.Telemetry.ac_online() is None
    supply(tmp_path, "new-board", type="Battery", capacity=66)
    assert ctl.Telemetry.battery_capacity() == 66


def test_override_does_not_select_peripheral_or_opposite_supply(tmp_path):
    supply(tmp_path, "pad", type="Battery", scope="Device", online=1)
    supply(tmp_path, "mains", type="Mains", online=1)
    supply(tmp_path, "board", type="Battery", capacity=77, online=1)
    supply(tmp_path, "usb", type="USB", scope="Device", online=1)
    for name in ("pad", "mains"):
        assert ctl.battery_supply(tmp_path, {"battery_supply": name}) is None
    for name in ("usb", "board"):
        assert ctl.charger_state(tmp_path, {"power_supplies": {"ac": name}})[0] is None


def test_untyped_legacy_supplies_remain_usable(tmp_path):
    supply(tmp_path, ctl.BATTERY_SUPPLY, capacity=84)
    supply(tmp_path, ctl.AC_SUPPLY, online=1)
    assert ctl.battery_supply(tmp_path, {}) == ctl.BATTERY_SUPPLY
    assert ctl.charger_state(tmp_path, {})[0] is True


def test_power_panel_separates_charger_from_battery_charge_limit(tmp_path, monkeypatch):
    from ops_gui.power_tools import NA, reading_rows

    monkeypatch.setattr(ctl, "load_system_config", lambda: {})
    supply(tmp_path, "board", type="Battery", status="Not charging", constant_charge_current=1200000)
    supply(tmp_path, "pd", type="USB_PD", online=1, input_current_limit=2500000)
    supply(tmp_path, "peripheral", type="USB", scope="Device", online=1, input_current_limit=100000)

    def rows():
        return dict(reading_rows({"battery": ctl.read_battery(tmp_path)}))

    panel = rows()
    assert panel["Charger"] == "connected" and "Not charging" in panel["Battery"]
    assert panel["Input limit"] == "2.50 A"
    assert panel["Charge limit"] == "1.20 A"
    supply(tmp_path, "pd", online=0)
    assert rows()["Charger"] == "disconnected" and rows()["Input limit"] == "unplugged"
    supply(tmp_path, "pd", online="unreadable")
    assert rows()["Charger"] == rows()["Input limit"] == NA
    assert dict(reading_rows({}))["Charger"] == NA


@pytest.mark.parametrize(("online", "label"), [(None, "unknown"), (True, "AC online"), (False, "Battery")])
def test_measure_distinguishes_missing_supply_readings(online, label, capsys):
    with patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "pinctrl")), \
            patch.object(ctl.GpioController, "set_feature") as switch, \
            patch.object(ctl.Telemetry, "ac_online", return_value=online), \
            patch.object(ctl, "sample_battery_power", return_value=None), \
            patch.object(ctl, "read_throttled", return_value=None):
        assert ctl.measure_feature("USB", settle=0) == 1
        switch.assert_not_called()
    assert f"Power source: {label}\n" in capsys.readouterr().out
