"""Controller roadmap regressions, using temporary files and mocked hardware."""
import json
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


def test_boot_setting_does_not_import_user_preferences_or_fall_back(tmp_path, monkeypatch):
    system = tmp_path / "system.json"
    user = tmp_path / "user.json"
    system.write_text(json.dumps({"rails_on_boot": {"USB": True}, "theme": "dark"}))
    user.write_text(json.dumps({"rails_on_boot": {"LORA": True}, "theme": "light"}))
    monkeypatch.setattr(ctl, "CONFIG_PATH", system)
    monkeypatch.setattr(ctl, "USER_CONFIG_PATH", user)
    assert ctl.set_feature_on_boot("GPS", True)
    assert json.loads(system.read_text()) == {
        "rails_on_boot": {"GPS": True, "LORA": False, "SDR": False, "USB": True},
        "theme": "dark",
    }
    original = user.read_bytes()
    with patch.object(ctl, "_atomic_write_json", side_effect=PermissionError("denied")):
        assert not ctl.set_feature_on_boot("GPS", False)
    assert user.read_bytes() == original


def test_supply_discovery_and_override(tmp_path, monkeypatch):
    monkeypatch.setattr(ctl, "PT_SUPPLIES", str(tmp_path))
    monkeypatch.setattr(ctl, "load_system_config", lambda: {})
    for name, kind, readings in (
        ("new-battery", "Battery", {"capacity": "83", "status": "Charging"}),
        ("charger", "Mains", {"online": "1"}),
        ("other", "USB", {"online": "0"}),
    ):
        supply = tmp_path / name
        supply.mkdir()
        (supply / "type").write_text(kind)
        for key, value in readings.items():
            (supply / key).write_text(value)
    assert ctl.Telemetry.battery_capacity() == 83
    assert ctl.Telemetry.battery_status() == "Charging"
    assert ctl.Telemetry.ac_online() is True
    monkeypatch.setattr(ctl, "load_system_config", lambda: {"power_supplies": {"ac": "other"}})
    assert ctl.Telemetry.ac_online() is False
    monkeypatch.setattr(ctl, "load_system_config", lambda: {"power_supplies": {"ac": "../other"}})
    assert ctl.Telemetry.ac_online() is True


@pytest.mark.parametrize("text", [
    ctl.FIXES_BLOCK_BEGIN + "\n[all]\n",
    ctl.FIXES_BLOCK_END + "\n",
    ctl.FIXES_BLOCK_BEGIN + "\n" + ctl.FIXES_BLOCK_BEGIN + "\n",
])
def test_malformed_firmware_block_refuses_rewrite(text):
    with pytest.raises(ValueError):
        ctl.apply_managed_block(text, ["[all]"])
    assert not ctl.fix_config_txt(text, "CM5", False).appliable


def test_boot_file_backup_and_atomic_write_preserve_original(tmp_path):
    path = tmp_path / "config.txt"
    path.write_text("[pi5]\n# custom\n")
    path.chmod(0o640)
    backup = ctl._fixes_backup(str(path))
    assert (tmp_path / "config.txt.pre-fix").read_text() == "[pi5]\n# custom\n"
    ctl._fixes_write_root(path, "[all]\n")
    assert path.stat().st_mode & 0o777 == 0o640
    assert ctl._fixes_backup(str(path)) == backup
    assert (tmp_path / "config.txt.pre-fix").read_text() == "[pi5]\n# custom\n"
    with patch.object(ctl.os, "replace", side_effect=OSError("failed")):
        with pytest.raises(OSError):
            ctl._fixes_write_root(path, "damaged")
    assert path.read_text() == "[all]\n"


def test_unreadable_config_is_never_replaced():
    with patch.object(ctl, "DOCTOR_CONFIG_PATH", "/unused"):
        io = {"read": lambda path: None}
        assert ctl._apply_config_txt({"model": "CM5"}, io)[0] == "failed"
        assert ctl._apply_ant2({}, io)[0] == "failed"


def test_firmware_gpio_preview_apply_and_remove_preserve_manual_settings(tmp_path, monkeypatch):
    path = tmp_path / "config.txt"
    original = "[pi5]\n# own setting\ngpio=11=op,dh\n"
    path.write_text(original)
    system = tmp_path / "system.json"
    system.write_text(json.dumps({"rails_on_boot": {"GPS": True}}))
    monkeypatch.setattr(ctl, "CONFIG_PATH", str(system))
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    messages = []
    assert ctl.firmware_gpio_command(["show"], str(path), messages.append) == 0
    assert path.read_text() == original
    assert "[all]\ngpio=27=op,dh" in messages[-1]
    assert ctl.firmware_gpio_command(["apply"], str(path), messages.append) == 0
    applied = path.read_text()
    assert applied.startswith(original)
    assert ctl.firmware_gpio_command(["apply"], str(path), messages.append) == 0
    assert path.read_text() == applied
    assert ctl.firmware_gpio_command(["remove"], str(path), messages.append) == 0
    assert path.read_text() == original
    backups = list(tmp_path.glob("config.txt.aio-gpio-backup-*"))
    assert len(backups) == 1
    assert backups[0].read_text() == original


@pytest.mark.parametrize("directive", ["gpio=7=op,dh", "gpio=1-27=op,dl", "gpio=1,16=op,dh"])
def test_firmware_gpio_refuses_manual_pin_conflict(directive):
    with pytest.raises(ValueError, match="conflicting existing GPIO"):
        ctl.firmware_gpio_text("[pi5]\n" + directive + "\n", dict.fromkeys(ctl.GPIO_MAP.values(), False))


def test_firmware_gpio_refuses_to_change_section_of_following_settings():
    text = "[pi5]\n" + ctl.FIRMWARE_GPIO_BEGIN + "\n[all]\n" + ctl.FIRMWARE_GPIO_END + "\nfoo=bar\n"
    assert ctl.firmware_gpio_text(text) == "[pi5]\n[all]\nfoo=bar\n"


def test_measurement_reports_new_undervoltage_and_restores_rail(capsys):
    sample = {"power_mean": 2.0}
    with (patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "pinctrl")),
          patch.object(ctl.GpioController, "set_feature", return_value=0) as switch,
          patch.object(ctl.Telemetry, "ac_online", return_value=False),
          patch.object(ctl, "sample_battery_power", return_value=sample),
          patch.object(ctl, "read_throttled", side_effect=[0, 1 << 16]),
          patch.object(ctl.time, "sleep")):
        assert ctl.measure_feature("GPS") == 0
    assert switch.call_args_list[-1].args == ("GPS", False)
    assert "under-voltage occurred during measurement" in capsys.readouterr().out


def test_status_reports_undervoltage_even_without_a_battery_gauge(capsys):
    with (patch.object(ctl.GpioController, "get_pin_state", return_value=(False, "pinctrl")),
          patch.object(ctl, "detect_companions", return_value=[]),
          patch.object(ctl, "read_throttled", return_value=1),
          patch.object(ctl.Telemetry, "power_summary", return_value=None)):
        ctl.show_status()
    assert "under-voltage now" in capsys.readouterr().out


def test_failed_lora_write_does_not_start_a_service():
    with (patch.object(ctl.GpioController, "set_gpio", return_value=1),
          patch.object(ctl.GpioController, "sync_lora_service") as sync):
        assert ctl.GpioController.set_feature("LORA", True) == 1
    sync.assert_not_called()


@pytest.mark.parametrize("rails", [{"LORA": "false"}, {"SDR": 1}, {"UNKNOWN": False}, None])
def test_invalid_saved_rail_is_never_coerced_by_editing_another(tmp_path, monkeypatch, rails):
    system = tmp_path / "system.json"
    system.write_text(json.dumps({"rails_on_boot": rails}))
    original = system.read_bytes()
    monkeypatch.setattr(ctl, "CONFIG_PATH", system)
    assert not ctl.set_feature_on_boot("GPS", True)
    assert system.read_bytes() == original
