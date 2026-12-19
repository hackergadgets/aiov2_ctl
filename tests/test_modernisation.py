"""Python and Debian compatibility tests with temporary files and mocked commands."""
import json
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

import aiov2_ctl as controller


@pytest.fixture
def apt_layout(tmp_path, monkeypatch):
    # Qt workers may run unrelated commands while the migration checks its
    # exact curl and gpg calls. Keep these mocks local to the controller.
    monkeypatch.setattr(controller, "subprocess", SimpleNamespace(**vars(subprocess)))
    legacy = tmp_path / "sources.list.d/network:Meshtastic:beta.list"
    old_key = tmp_path / "trusted.gpg.d/network_Meshtastic_beta.gpg"
    for path, data in ((legacy, b"deb http://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_12/ /\n"), (old_key, b"old key")):
        path.parent.mkdir()
        path.write_bytes(data)
    return tmp_path, legacy, old_key


def test_migrate_meshtastic_source_and_key(apt_layout):
    apt_dir, legacy, old_key = apt_layout
    source = apt_dir / "sources.list.d/network_Meshtastic_beta.sources"
    key = apt_dir / "keyrings/network_Meshtastic_beta.gpg"
    with mock.patch.object(controller, "meshtastic_repo_dir", return_value="Debian_13"), \
         mock.patch.object(controller.subprocess, "run", side_effect=[
             subprocess.CompletedProcess([], 0, stdout=b"armoured"),
             subprocess.CompletedProcess([], 0, stdout=b"binary key"),
         ]) as run:
        assert controller.ensure_meshtastic_repo(apt_dir)
        assert source.read_text() == (
            "Types: deb\n"
            "URIs: https://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_13/\n"
            f"Suites: /\nSigned-By: {key}\n"
        )
        assert key.read_bytes() == b"binary key"
        assert key.stat().st_mode & 0o777 == 0o644
        assert not legacy.exists()
        assert not old_key.exists()
        assert not controller.ensure_meshtastic_repo(apt_dir)
        # A board package reinstall may recreate the legacy files.
        legacy.write_text("deb http://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_12/ /\n")
        old_key.write_bytes(b"old key")
        assert controller.ensure_meshtastic_repo(apt_dir)
        assert not legacy.exists()
        assert not old_key.exists()
        assert run.call_count == 2
        assert all(call.kwargs["check"] and call.kwargs["timeout"] for call in run.call_args_list)


def test_failed_key_download_preserves_legacy_files(apt_layout):
    apt_dir, legacy, old_key = apt_layout
    with mock.patch.object(controller, "meshtastic_repo_dir", return_value="Debian_12"), \
         mock.patch.object(controller.subprocess, "run", side_effect=subprocess.TimeoutExpired("curl", 60)):
        with pytest.raises(subprocess.TimeoutExpired):
            controller.ensure_meshtastic_repo(apt_dir)
    assert legacy.read_bytes() == b"deb http://download.opensuse.org/repositories/network:/Meshtastic:/beta/Debian_12/ /\n"
    assert old_key.read_bytes() == b"old key"
    assert not (apt_dir / "sources.list.d/network_Meshtastic_beta.sources").exists()


def test_legacy_package_install_uses_noninteractive_apt_get():
    with mock.patch.object(controller.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
        assert controller.apt_install(["example"], recommends=True) == []
    args, kwargs = run.call_args
    assert args[0] == ["apt-get", "install", "--install-recommends", *controller.apt_install_argv(["example"])[2:]]
    assert kwargs["env"]["DEBIAN_FRONTEND"] == "noninteractive"
    assert kwargs["stdin"] == subprocess.DEVNULL


def test_add_apps_can_repair_a_repo_after_failed_initial_update():
    with mock.patch.object(controller.os, "geteuid", return_value=0), \
         mock.patch.object(controller, "draw_header"), \
         mock.patch.object(controller, "command_status", side_effect=[100, 100]), \
         mock.patch.object(controller, "hackergadgets_repo_available", return_value=True), \
         mock.patch.object(controller, "measured_sdr_state", return_value=True), \
         mock.patch.object(controller.GpioController, "set_feature") as rails, \
         mock.patch.object(controller, "apt_install", return_value=[]), \
         mock.patch.object(controller, "ensure_meshtastic_repo", return_value=True) as migrate:
        assert controller.add_apps() == 1
    migrate.assert_called_once_with()
    rails.assert_not_called()


@pytest.mark.parametrize("bad", [None, ["GPS"], [["volume", 2]], 42])
def test_config_requires_json_object(tmp_path, monkeypatch, bad):
    system = tmp_path / "system.json"
    user = tmp_path / "user.json"
    system.write_text(json.dumps(bad))
    user.write_text('{"volume": 1}')
    monkeypatch.setattr(controller, "CONFIG_PATH", system)
    monkeypatch.setattr(controller, "USER_CONFIG_PATH", user)
    assert controller.load_system_config() == {}
    assert controller.load_config() == {"volume": 1}
    with pytest.raises(ValueError, match="JSON object"):
        controller.read_boot_rail_config()


def test_autostart_migrates_forced_x11_entry():
    current = controller.AUTOSTART_DESKTOP
    assert "QT_QPA_PLATFORM" not in current
    old = current.replace("exec /usr/bin/python3", "exec env QT_QPA_PLATFORM=xcb /usr/bin/python3")
    assert controller.autostart_is_stale(old)
    assert not controller.autostart_is_stale(current)


def test_typed_rail_definitions_preserve_existing_board_profile():
    assert list(controller.GPIO_MAP.items()) == [("GPS", 27), ("LORA", 16), ("SDR", 7), ("USB", 23)]
    assert controller.BOOT_DEFAULTS == {7: True, 16: False, 23: False, 27: False}
    assert controller.FEATURE_META == {
        "GPS": {"type": "serial", "device": "/dev/ttyAMA0"},
        "LORA": {"type": "spi"},
        "SDR": {"type": "usb"},
        "USB": {"type": "usb"},
    }


def test_unrelated_apt_entry_blocks_migration(apt_layout):
    apt_dir, legacy, old_key = apt_layout
    legacy.write_text(legacy.read_text() + "deb https://example.invalid/debian stable main\n")
    original = legacy.read_bytes()
    with mock.patch.object(controller, "meshtastic_repo_dir", return_value="Debian_13"), \
         mock.patch.object(controller.subprocess, "run") as run, pytest.raises(ValueError):
        controller.ensure_meshtastic_repo(apt_dir)
    run.assert_not_called()
    assert legacy.read_bytes() == original
    assert old_key.read_bytes() == b"old key"


def test_run_helpers_preserve_streams_and_exit_status():
    argv = ["example", "one argument"]
    with mock.patch.object(controller.subprocess, "run") as run:
        run.return_value = subprocess.CompletedProcess(argv, -9)
        assert controller.call_command(argv, stderr=subprocess.DEVNULL) == -9
        run.assert_called_once_with(argv, check=False, timeout=120, stderr=subprocess.DEVNULL)
        run.return_value = subprocess.CompletedProcess(argv, 0, stdout="  text\n")
        assert controller.checked_output(argv, timeout=5, cwd="/example") == "  text\n"
        run.assert_called_with(argv, check=True, timeout=5, cwd="/example",
                               stdout=subprocess.PIPE, text=True)
        assert controller.checked_command(argv, timeout=30, stdin=subprocess.DEVNULL) is None
        run.assert_called_with(argv, check=True, timeout=30, stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("exc", [subprocess.CalledProcessError(1, ["example"]),
                                 subprocess.TimeoutExpired(["example"], 3)])
def test_checked_helpers_propagate_subprocess_errors(exc):
    with mock.patch.object(controller.subprocess, "run", side_effect=exc):
        for helper in (controller.checked_output, controller.checked_command):
            with pytest.raises(type(exc)):
                helper(["example"], timeout=3)
        assert not controller.run_cmd(["example"])
