"""Read legacy switches safely without weakening the boot service's hardware checks."""

import json
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl
from aio_controller import config


@pytest.mark.parametrize("reader", [config.read_boot_flag, ctl.read_boot_flag])
def test_legacy_boolean_preferences_are_explicit(reader):
    assert reader({}, "key") is False
    for expected, values in (
        (True, [True, 1, "1", " yes ", "ON", "True"]),
        (False, [False, 0, "0", " No ", "OFF", "false"]),
        (None, [None, -1, 2, "maybe", [], {"on": True}, [1]]),
    ):
        for value in values:
            assert reader({"key": value}, "key") is expected


def test_display_handles_legacy_values_but_boot_still_requires_booleans(tmp_path):
    path = tmp_path / "system.json"
    settings = {"rails_on_boot": {"GPS": "false", "SDR": "yes", "USB": [1]}, "future": {"key": 1}}
    path.write_text(json.dumps(settings))
    with patch.object(ctl, "CONFIG_PATH", path):
        displayed = ctl.get_rails_on_boot_config(system_only=True)
        assert displayed["GPS"] is displayed["USB"] is False
        assert displayed["SDR"] is True
        with pytest.raises(ValueError, match="JSON booleans"):
            ctl.read_boot_rail_config()
        assert ctl.load_system_config() == settings


def test_invalid_user_override_is_visible_without_changing_existing_service(tmp_path):
    system, user = tmp_path / "system.json", tmp_path / "user.json"
    system.write_text(json.dumps({"mesh_on_boot": True, "other": 123}))
    user.write_text(json.dumps({"mesh_on_boot": ["false"]}))
    with (patch.object(ctl, "CONFIG_PATH", system), patch.object(ctl, "USER_CONFIG_PATH", user),
          patch.object(ctl.GpioController, "_service_enabled", return_value=True),
          patch.object(ctl, "call_command") as call):
        status = ctl.get_mesh_on_boot_status()
        assert "mesh_on_boot: invalid" in ctl.format_mesh_on_boot_status(status)
        assert ctl.disable_mesh_autostart_if_default() is False
        call.assert_not_called()
        assert ctl.load_config()["other"] == 123


@pytest.mark.parametrize("value,code,result", [("false", 0, "note"), ({}, 0, "note"), ("off", 1, "failed")])
def test_new_mesh_service_needs_explicit_opt_in(value, code, result):
    step = {"package": "mesh", "feature": "mesh", "disables": ["mesh.service"], "start": "example"}
    with (patch.object(ctl, "load_config", return_value={"mesh_on_boot": value}),
          patch.object(ctl, "call_command", return_value=code) as call):
        state, message = ctl._act_service_off(step, {"added": {"mesh"}})
    assert state == result
    assert call.call_args.args[0] == ["systemctl", "disable", "--now", "mesh.service"]
    if value == {}:
        assert "invalid mesh_on_boot" in message
