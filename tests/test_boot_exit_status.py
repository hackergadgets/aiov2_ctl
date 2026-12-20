"""CLI permission failures must reach the shell without touching the device."""
from unittest.mock import patch

import pytest

import aiov2_ctl as controller


@pytest.fixture(autouse=True)
def no_device_startup(tmp_path, monkeypatch):
    monkeypatch.setattr(controller, "CONFIG_PATH", str(tmp_path / "system.json"))
    monkeypatch.setattr(controller, "USER_CONFIG_PATH", str(tmp_path / "user.json"))
    with patch.object(controller, "apply_configured_resistance"), \
         patch.object(controller, "unfinished_notice_for", return_value=None):
        yield


def invoke(*args):
    with patch.object(controller.sys, "argv", ["aiov2_ctl", *args]), \
         pytest.raises(SystemExit) as result:
        controller.main()
    return result.value.code


def test_failed_rail_save(capsys):
    with patch.object(controller.os, "geteuid", return_value=0), \
         patch.object(controller, "_read_system_boot_config", return_value={}), \
         patch.object(controller, "save_config", return_value=False):
        assert invoke("--boot-rail", "GPS", "on") == 1
    assert "Could not save" in capsys.readouterr().err


def test_changed_board_after_startup_prevents_boot_save(capsys):
    with patch.object(controller.os, "geteuid", return_value=0), \
         patch.object(controller, "_read_system_boot_config", return_value={"board_profile": "other"}), \
         patch.object(controller, "save_config") as save:
        assert invoke("--boot-rail", "GPS", "on") == 1
    save.assert_not_called()
    assert "boot state set" not in capsys.readouterr().out


@pytest.mark.parametrize("readback", [{}, {"rails_on_boot": {"GPS": True}}, PermissionError("denied")])
def test_boot_save_requires_verified_system_readback(readback, capsys):
    with patch.object(controller.os, "geteuid", return_value=0), \
         patch.object(controller, "_read_system_boot_config", side_effect=[{}, readback]), \
         patch.object(controller, "save_config", return_value=True) as save:
        assert invoke("--boot-rail", "GPS", "off") == 1
    save.assert_called_once()
    assert "boot state set" not in capsys.readouterr().out


def test_boot_rail_does_not_fall_back_to_user_config(capsys):
    with patch.object(controller.os, "geteuid", return_value=0), \
         patch.object(controller, "_read_system_boot_config", return_value={}), \
         patch.object(controller, "_atomic_write_json", side_effect=PermissionError) as write:
        assert invoke("--boot-rail", "GPS", "on") == 1
    write.assert_called_once_with(controller.CONFIG_PATH, {
        "rails_on_boot": {feature: feature == "GPS" for feature in controller.GPIO_MAP},
    })
    assert "Could not save" in capsys.readouterr().err


@pytest.mark.parametrize(("args", "enabled"), [
    (["--mesh-on-boot"], True),
    (["--mesh-on-boot", "off"], False),
    (["--mesh-off-boot"], False),
])
@pytest.mark.parametrize("success", [False, True])
def test_mesh_command_exit_status(args, enabled, success):
    with patch.object(controller, "apply_mesh_on_boot", return_value=success) as change:
        assert invoke(*args) == (0 if success else 1)
    change.assert_called_once_with(enabled)


@pytest.mark.parametrize("args", [
    ["--add-apps"], ["--remove-apps"], ["--fix-sdr"], ["--sync-rtc"],
    ["--setup-sudoers"], ["--install"], ["--uninstall"],
])
def test_root_only_commands_refuse_unprivileged_invocation(args):
    with patch.object(controller.os, "geteuid", return_value=1000):
        assert invoke(*args) == 1


@pytest.mark.parametrize("feature", ["GPS", "LORA", "USB"])
def test_gpio_write_failure_reaches_shell(feature):
    with patch.object(controller.GpioController, "set_gpio", return_value=1), \
         patch.object(controller.GpioController, "sync_lora_service") as sync, \
         patch.object(controller, "_usb_guard_module", return_value=None):
        assert invoke(feature, "on") == 1
    sync.assert_not_called()


def test_mesh_disable_refused_even_when_readback_says_disabled():
    with patch.object(controller, "load_config", return_value={}), \
         patch.object(controller, "save_config", return_value=True), \
         patch.object(controller, "command_status", return_value=1), \
         patch.object(controller.GpioController, "_service_enabled", return_value=False):
        assert invoke("--mesh-off-boot") == 1


def test_mesh_save_failure_does_not_change_service():
    with patch.object(controller, "load_config", return_value={}), \
         patch.object(controller, "save_config", return_value=False), \
         patch.object(controller, "command_status") as service:
        assert invoke("--mesh-on-boot") == 1
    service.assert_not_called()


def test_firmware_preview_and_sync_use_the_same_block(tmp_path, monkeypatch, capsys):
    boot = tmp_path / "config.txt"
    boot.write_text("[pi4]\n")
    monkeypatch.setattr(controller, "boot_file", lambda name: str(boot))
    monkeypatch.setattr(controller.os, "geteuid", lambda: 1000)
    assert invoke("--firmware-gpio") == 0
    preview = capsys.readouterr().out
    assert boot.read_text() == "[pi4]\n"
    assert invoke("--firmware-gpio", "apply") == 1
    monkeypatch.setattr(controller.os, "geteuid", lambda: 0)
    assert invoke("--sync-firmware-gpio") == 0
    assert boot.read_text().strip() == preview.strip()
    assert invoke("--firmware-gpio", "remove") == 0
    assert boot.read_text() == "[pi4]\n"


@pytest.mark.parametrize("args", [
    ["--repair"], ["--update-install"], ["--setup-sudoers", "--remove"],
    ["--features", "bootstrap-git"], ["--features", "refresh", "--yes"],
    ["--system-updates", "apply", "--yes"], ["--fixes", "apply", "--yes"],
    ["--sync-firmware-gpio"], ["--sync-firmware-gpio", "--remove"],
    ["--firmware-gpio", "remove"], ["--restore-previous", "controller"],
    ["--restore-previous", "config"], ["--power-profile", "battery"],
])
def test_admin_changes_refuse_before_any_process(args, monkeypatch):
    monkeypatch.setattr(controller.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(controller, "lists_info", lambda: {})
    with patch.object(controller.subprocess, "Popen", side_effect=AssertionError("unexpected command")), \
            patch.object(controller.os, "execvp", side_effect=AssertionError("unexpected elevation")):
        assert invoke(*args) == 1


@pytest.mark.parametrize("args", [
    ["--boot-rail", "GPS", "off"], ["--boot-device", "toggle"],
    ["--boot-device", "nvme"], ["--sdr-biastee", "off"],
    ["--radio-silence", "off"], ["--usb-rail-mark"], ["--usb-rail-clear"],
])
@pytest.mark.parametrize("failure", [FileNotFoundError("missing"), PermissionError("denied")])
def test_unavailable_sudo_sets_exit_status(args, failure, monkeypatch, capsys):
    monkeypatch.setattr(controller.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(controller, "is_trusted_file", lambda path: True)
    monkeypatch.setattr(controller, "get_boot_order", lambda: None)
    with patch.object(controller.os, "execvp", side_effect=failure), \
            patch.object(controller.subprocess, "Popen", side_effect=failure):
        assert invoke(*args) == 1
    assert "Cannot start sudo" in capsys.readouterr().err
