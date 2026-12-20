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


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("failure", ["before-source", "after-source", "after-key"])
def test_repo_publication_rolls_back_both_files(apt_layout, monkeypatch, existing, failure):
    apt_dir, legacy, old_key = apt_layout
    key = apt_dir / "keyrings/network_Meshtastic_beta.gpg"
    source = apt_dir / "sources.list.d/network_Meshtastic_beta.sources"
    if existing:
        key.parent.mkdir()
        key.write_bytes(b"previous scoped key")
        key.chmod(0o640)
        source.write_text("Types: deb\nURIs: https://download.opensuse.org/repositories/"
                          f"network:/Meshtastic:/beta/Debian_12/\nSuites: /\nSigned-By: {key}\n")
        source.chmod(0o600)

    def files():
        return {p: (p.read_bytes(), p.stat().st_mode) for p in apt_dir.rglob("*") if p.is_file()}

    original = files()
    write = controller._atomic_write

    def inject(path, data, **kwargs):
        assert kwargs["strict_sync"]
        if path == source and failure == "before-source":
            assert key.read_bytes() == b"new key"
            raise OSError("source write failed")
        write(path, data, **kwargs)
        if ((path == source and failure == "after-source" and b"Debian_13" in data)
                or (path == key and failure == "after-key" and data == b"new key")):
            raise OSError("directory sync failed")

    monkeypatch.setattr(controller, "_atomic_write", inject)
    monkeypatch.setattr(controller, "meshtastic_repo_dir", lambda: "Debian_13")
    with mock.patch.object(controller.subprocess, "run", side_effect=[
        mock.Mock(stdout=b"armoured"), mock.Mock(stdout=b"new key"),
    ]), pytest.raises(OSError, match="source write failed|directory sync failed"):
        controller.ensure_meshtastic_repo(apt_dir)
    assert files() == original


def test_repo_rollback_does_not_replace_independent_change(apt_layout, monkeypatch):
    apt_dir, legacy, old_key = apt_layout
    key = apt_dir / "keyrings/network_Meshtastic_beta.gpg"
    write = controller._atomic_write

    def inject(path, data, **kwargs):
        if path == key:
            return write(path, data, **kwargs)
        key.write_bytes(b"independent change")
        raise OSError("source failure")

    monkeypatch.setattr(controller, "_atomic_write", inject)
    monkeypatch.setattr(controller, "meshtastic_repo_dir", lambda: "Debian_13")
    with mock.patch.object(controller.subprocess, "run", side_effect=[
        mock.Mock(stdout=b"armoured"), mock.Mock(stdout=b"new key"),
    ]), pytest.raises(OSError, match="rollback incomplete") as exc:
        controller.ensure_meshtastic_repo(apt_dir)
    assert str(exc.value.__cause__) == "source failure"
    assert key.read_bytes() == b"independent change"
    assert legacy.exists() and old_key.exists()


def test_legacy_package_install_uses_noninteractive_apt_get():
    with mock.patch.object(controller.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as run:
        assert controller.apt_install(["example"], recommends=True) == []
    args, kwargs = run.call_args
    assert args[0] == ["apt-get", "install", "--install-recommends", *controller.apt_install_argv(["example"])[2:]]
    assert kwargs["env"]["DEBIAN_FRONTEND"] == "noninteractive"
    assert kwargs["stdin"] == subprocess.DEVNULL


def test_first_install_refresh_is_noninteractive(monkeypatch):
    monkeypatch.setattr(controller, "package_installed", lambda _: False)
    call = mock.Mock(return_value=124)
    monkeypatch.setattr(controller, "install_call", call)
    ctx = {}
    status, _ = controller._act_apt({"packages": ["example"]}, ctx)
    assert status == "failed" and not ctx["apt_updated"]
    assert call.call_args.args[0] == ["apt-get", "-o", "APT::Update::Error-Mode=any", "update"]
    assert call.call_args.kwargs["env"]["DEBIAN_FRONTEND"] == "noninteractive"
    assert call.call_args.kwargs["stdin"] == subprocess.DEVNULL


@pytest.fixture
def optional_apps(monkeypatch):
    monkeypatch.setattr(controller.os, "geteuid", lambda: 0)
    monkeypatch.setattr(controller.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    for name in ("draw_header", "configure_meshtasticd_gpiochip", "prepare_pygpsclient_profile",
                 "finalize_pygpsclient", "ensure_adsb_decoder", "stop_temp_decoder",
                 "report_and_disable_mesh_autostart_if_default", "_remove_readsb_path"):
        monkeypatch.setattr(controller, name, mock.Mock())
    for name in ("sync_firmware_gpio_config", "hackergadgets_repo_available", "measured_sdr_state"):
        monkeypatch.setattr(controller, name, mock.Mock(return_value=True))
    monkeypatch.setattr(controller, "ensure_meshtastic_repo", lambda: False)
    monkeypatch.setattr(controller, "apt_install", lambda *a, **kw: [])
    monkeypatch.setattr(controller, "_optional_app_mode", lambda *a, **kw: 0)
    call = mock.Mock()
    monkeypatch.setattr(controller, "install_call", call)
    return call


@pytest.mark.parametrize("code", [0, 1, 124])
def test_add_apps_checks_readsb_disable(optional_apps, capsys, code):
    optional_apps.side_effect = [0, code]
    assert controller.add_apps() == int(bool(code))
    assert optional_apps.call_args.args[0] == ["systemctl", "disable", "readsb.service"]
    output = capsys.readouterr().out
    assert ("Installation complete." in output) == (code == 0)
    if code:
        assert "readsb.service" in output


@pytest.mark.parametrize("results", [[0, 100], [0, 0, 124]])
def test_mandatory_removal_failure_stops_cleanup(optional_apps, capsys, results):
    optional_apps.side_effect = results + [0, 0, 0]
    assert controller.remove_apps() == 1
    assert optional_apps.call_count == len(results)
    assert optional_apps.call_args.args[0][:2] == ["apt-get", "remove"]
    controller._remove_readsb_path.assert_not_called()
    assert "Applications removed." not in capsys.readouterr().out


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


@pytest.mark.parametrize("target", range(4))
def test_repo_preserves_edits_during_download(apt_layout, monkeypatch, target):
    apt_dir, _, _ = apt_layout
    paths = controller._meshtastic_repo_paths(apt_dir)
    edited = paths[target]
    edited.parent.mkdir(exist_ok=True)
    before = {p: p.read_bytes() if p.exists() else None for p in paths}
    before[edited] = b"independent edit"

    def download(*args, **kwargs):
        edited.write_bytes(before[edited])
        return mock.Mock(stdout=b"fixture")

    monkeypatch.setattr(controller, "meshtastic_repo_dir", lambda: "Debian_13")
    monkeypatch.setattr(controller.subprocess, "run", download)
    with pytest.raises(OSError, match="changed independently"):
        controller.ensure_meshtastic_repo(apt_dir)
    assert {p: p.read_bytes() if p.exists() else None for p in paths} == before


@pytest.mark.parametrize("target", ["source", "key"])
@pytest.mark.parametrize("after", [True, False])
def test_repo_cleanup_failure_rolls_back_every_file(apt_layout, monkeypatch, target, after):
    apt_dir, legacy, old_key = apt_layout
    legacy.chmod(0o640)
    failed = legacy if target == "source" else old_key
    unlink = type(legacy).unlink

    def inject(path, *args, **kwargs):
        if path != failed or after:
            unlink(path, *args, **kwargs)
        if path == failed:
            raise OSError("cleanup failed")

    def files():
        return {p: (p.read_bytes(), p.stat().st_mode) for p in apt_dir.rglob("*") if p.is_file()}

    before = files()
    monkeypatch.setattr(controller, "meshtastic_repo_dir", lambda: "Debian_13")
    monkeypatch.setattr(controller.subprocess, "run", mock.Mock(return_value=mock.Mock(stdout=b"fixture")))
    monkeypatch.setattr(type(legacy), "unlink", inject)
    with pytest.raises(OSError, match="cleanup failed"):
        controller.ensure_meshtastic_repo(apt_dir)
    assert files() == before


def test_repo_rejects_irregular_legacy_key_before_download(apt_layout, monkeypatch):
    apt_dir, legacy, old_key = apt_layout
    old_key.unlink()
    old_key.mkdir()
    monkeypatch.setattr(controller, "meshtastic_repo_dir", lambda: "Debian_13")
    run = mock.Mock(return_value=mock.Mock(stdout=b"fixture"))
    monkeypatch.setattr(controller.subprocess, "run", run)
    with pytest.raises(OSError, match="non-regular"):
        controller.ensure_meshtastic_repo(apt_dir)
    run.assert_not_called()
    assert legacy.is_file() and old_key.is_dir()


def test_repo_rechecks_files_after_staging(apt_layout, monkeypatch):
    apt_dir, legacy, old_key = apt_layout
    _, source, _, key = controller._meshtastic_repo_paths(apt_dir)
    write = controller._atomic_write

    def edit_before_publish(path, data, **kwargs):
        if path == source:
            legacy.write_bytes(b"edit during publication")
        write(path, data, **kwargs)

    monkeypatch.setattr(controller, "_atomic_write", edit_before_publish)
    monkeypatch.setattr(controller, "meshtastic_repo_dir", lambda: "Debian_13")
    monkeypatch.setattr(controller.subprocess, "run", mock.Mock(return_value=mock.Mock(stdout=b"fixture")))
    with pytest.raises(OSError, match="changed independently"):
        controller.ensure_meshtastic_repo(apt_dir)
    assert legacy.read_bytes() == b"edit during publication"
    assert old_key.read_bytes() == b"old key"
    assert not source.exists() and not key.exists()
