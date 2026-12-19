"""Firmware sync tests use temporary config files only."""
import json
import os
import stat
from unittest import mock

import pytest

import aiov2_ctl as a


@pytest.fixture
def config(tmp_path, monkeypatch):
    system = tmp_path / "system.json"
    system.write_text(json.dumps({"rails_on_boot": {"GPS": True}}))
    monkeypatch.setattr(a, "CONFIG_PATH", str(system))
    boot = tmp_path / "config.txt"
    boot.write_bytes(b"# hand-written\r\n[cm5]\r\ngpio=11=op,dh\r\n")
    return boot, system


def test_sync_is_atomic_idempotent_and_preserves_original(config, capsys):
    boot, system = config
    original = boot.read_bytes()
    boot.chmod(0o640)
    assert a.sync_firmware_gpio_config(path=boot)
    first = boot.read_bytes()
    assert first.startswith(original)
    assert b"[all]\r\ngpio=27=op,dh\r\n" in first
    assert b"gpio=7=op,dl\r\n" in first
    backups = list(boot.parent.glob("config.txt.aio-gpio-backup-*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    assert str(backups[0]) in capsys.readouterr().out
    assert stat.S_IMODE(boot.stat().st_mode) == 0o640
    with mock.patch.object(a, "_atomic_write") as write:
        assert a.sync_firmware_gpio_config(path=boot)
        write.assert_not_called()
    system.write_text(json.dumps({"rails_on_boot": {"SDR": True}}))
    assert a.sync_firmware_gpio_config(path=boot)
    assert b"gpio=27=op,dl" in boot.read_bytes()
    assert b"gpio=7=op,dh" in boot.read_bytes()
    assert boot.read_bytes().count(a.FIRMWARE_GPIO_BEGIN.encode()) == 1
    assert a.sync_firmware_gpio_config(remove=True, path=boot)
    assert boot.read_bytes() == original
    assert list(boot.parent.glob("config.txt.aio-gpio-backup-*")) == backups
    assert backups[0].read_bytes() == original


@pytest.mark.parametrize("directive", ["gpio=7=op,dh", " gpio = 2,15-17 = ip", "gpio=22-24=op,dl"])
def test_conflicting_manual_gpio_is_preserved(config, capsys, directive):
    boot, _ = config
    original = f"[pi4]\n{directive}\n".encode()
    boot.write_bytes(original)
    assert not a.sync_firmware_gpio_config(path=boot)
    assert "conflicting existing GPIO" in capsys.readouterr().err
    assert boot.read_bytes() == original
    assert not list(boot.parent.glob("*.aio-gpio-backup-*"))


@pytest.mark.parametrize("text", [
    a.FIRMWARE_GPIO_BEGIN + "\n",
    a.FIRMWARE_GPIO_END + "\n",
    a.FIRMWARE_GPIO_BEGIN + "\n[all]\ndtparam=audio=on\n" + a.FIRMWARE_GPIO_END,
])
def test_malformed_marker_refused(config, capsys, text):
    boot, _ = config
    boot.write_text(text)
    assert not a.sync_firmware_gpio_config(remove=True, path=boot)
    assert boot.read_text() == text
    assert "failed" in capsys.readouterr().err


def test_removal_preserves_scope_of_later_manual_settings():
    original = "[cm5]\ndtparam=audio=on\n"
    synced = a.firmware_gpio_text(original, {7: True})
    assert a.firmware_gpio_text(synced + "dtparam=i2c_arm=on\n") == (
        original + "[all]\ndtparam=i2c_arm=on\n"
    )


def test_failure_before_replace_preserves_original_and_backup(config, capsys):
    boot, _ = config
    original = boot.read_bytes()
    replace = os.replace

    def fail_boot_replace(src, dst):
        if str(dst) == str(boot):
            raise OSError("simulated full disk")
        replace(src, dst)

    with mock.patch.object(a.os, "replace", side_effect=fail_boot_replace):
        assert not a.sync_firmware_gpio_config(path=boot)
    assert "simulated full disk" in capsys.readouterr().err
    assert boot.read_bytes() == original
    assert not list(boot.parent.glob("*.tmp"))
    backups = list(boot.parent.glob("*.aio-gpio-backup-*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    assert a.sync_firmware_gpio_config(path=boot)
    assert list(boot.parent.glob("*.aio-gpio-backup-*")) == backups


def test_profile_selects_pins_and_unknown_profile_fails(config, monkeypatch):
    boot, system = config
    monkeypatch.setitem(a.BOARD_GPIO_PROFILES, "test", {"GPS": 2})
    system.write_text(json.dumps({"board_profile": "test", "rails_on_boot": {"GPS": True}}))
    assert a.sync_firmware_gpio_config(path=boot)
    assert b"gpio=2=op,dh" in boot.read_bytes()
    assert b"gpio=27=" not in boot.read_bytes()
    before = boot.read_bytes()
    system.write_text(json.dumps({"board_profile": "unknown"}))
    assert not a.sync_firmware_gpio_config(path=boot)
    assert boot.read_bytes() == before
    assert a.sync_firmware_gpio_config(remove=True, path=boot)


def test_invalid_system_config_fails_without_writing(config):
    boot, system = config
    original = boot.read_bytes()
    system.write_text('{"rails_on_boot": {"GPS": "on"}}')
    assert not a.sync_firmware_gpio_config(path=boot)
    assert boot.read_bytes() == original


def test_remove_missing_boot_file_is_noop(tmp_path):
    assert a.sync_firmware_gpio_config(remove=True, path=tmp_path / "missing" / "config.txt")


def test_command_and_uninstall_use_removal(monkeypatch):
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    with mock.patch.object(a, "sync_firmware_gpio_config", return_value=True) as sync:
        assert a.sync_firmware_gpio_command([]) == 0
        sync.assert_called_once_with(remove=False)
        sync.reset_mock()
        assert a.sync_firmware_gpio_command(["--remove"]) == 0
        sync.assert_called_once_with(remove=True)
        sync.reset_mock()
        step = next(s for s in a.uninstall_plan(["core"], {}) if s["kind"] == "firmware-gpio")
        assert a.uninstall_action(step)(step, {}) == ("done", "")
        sync.assert_called_once_with(remove=True)
        sync.return_value = False
        assert a.remove_apps() == 1  # stop before touching services or packages


def test_command_refuses_unknown_arguments_and_non_root(monkeypatch):
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    with mock.patch.object(a, "sync_firmware_gpio_config") as sync:
        assert a.sync_firmware_gpio_command(["--typo"]) == 1
        assert a.sync_firmware_gpio_command([]) == 1
        sync.assert_not_called()


def test_backup_directory_sync_failure_stops_before_boot_write(config, capsys):
    boot, _ = config
    original = boot.read_bytes()
    fsync = os.fsync

    def fail_directory(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError("backup directory sync failed")
        fsync(fd)

    with mock.patch.object(a.os, "fsync", side_effect=fail_directory):
        assert not a.sync_firmware_gpio_config(path=boot)
    assert boot.read_bytes() == original
    assert "backup directory sync failed" in capsys.readouterr().err
