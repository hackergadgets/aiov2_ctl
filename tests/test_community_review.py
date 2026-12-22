"""Exercise community installer and EEPROM changes with no privileged operations."""
import shlex
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

import aiov2_ctl as a


@pytest.fixture
def repo_files(tmp_path, monkeypatch):
    source = tmp_path / "sources.list.d/network_Meshtastic_beta.sources"
    key = tmp_path / "keyrings/network_Meshtastic_beta.gpg"
    source.parent.mkdir()
    monkeypatch.setattr(a, "meshtastic_repo_dir", lambda: "Debian_13")
    return source, key


def test_repo_repair_is_scoped_and_idempotent(repo_files, monkeypatch, tmp_path):
    source, key = repo_files
    run = Mock(side_effect=[Mock(stdout=b"armoured"), Mock(stdout=b"key")])
    monkeypatch.setattr(a.subprocess, "run", run)
    assert a.ensure_meshtastic_repo(tmp_path) is True
    assert key.read_bytes() == b"key"
    assert key.stat().st_mode & 0o777 == 0o644
    assert f"Signed-By: {key}" in source.read_text()
    assert "https://" in source.read_text()
    assert "/Debian_13/" in source.read_text()
    assert a.ensure_meshtastic_repo(tmp_path) is False
    assert run.call_count == 2
    argv = run.call_args_list[0].args[0]
    assert argv[argv.index("--proto-redir") + 1] == "=https"


@pytest.mark.parametrize("failure", [OSError("no curl"), subprocess.TimeoutExpired("curl", 65)])
def test_failed_key_download_preserves_source(repo_files, monkeypatch, failure, tmp_path):
    source, key = repo_files
    original = ("Types: deb\nURIs: https://download.opensuse.org/repositories/network:/Meshtastic:/beta/"
                f"Debian_12/\nSuites: /\nSigned-By: {key}\n")
    source.write_text(original)
    monkeypatch.setattr(a.subprocess, "run", Mock(side_effect=failure))
    with pytest.raises(type(failure)):
        a.ensure_meshtastic_repo(tmp_path)
    assert source.read_text() == original
    assert not key.exists()


@pytest.mark.parametrize("config", [
    "",
    "Error: failed to read EEPROM\n",
    "BOOT_UART=0\n",
    "BOOT_UART=0\x00junk\nBOOT_ORDER=0xf61\n",
    "# boot config\vBOOT_ORDER=0xf61\n",
    "BOOT_ORDER=garbage\n",
    "BOOT_ORDER=0xf61\nBOOT_ORDER=0xf16\n",
    "[cm5]\nBOOT_ORDER=0xf61\n",
    "BOOT_ORDER=0xf61\nUnexpected output\n",
])
def test_eeprom_refuses_unrecognised_config(monkeypatch, config):
    monkeypatch.setattr(a, "have_rpi_eeprom_config", lambda: True)
    monkeypatch.setattr(a, "checked_output", Mock(return_value=config))
    apply = Mock()
    monkeypatch.setattr(a, "checked_command", apply)
    assert a.get_boot_order() is None
    assert a.set_boot_order(a.NVME_FIRST_BOOT_ORDER) == 1
    apply.assert_not_called()


def test_eeprom_rejects_undecodable_output(monkeypatch):
    monkeypatch.setattr(a, "have_rpi_eeprom_config", lambda: True)
    error = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte")
    monkeypatch.setattr(a, "checked_output", Mock(side_effect=error))
    apply = Mock()
    monkeypatch.setattr(a, "checked_command", apply)
    assert a.get_boot_order() is None
    assert a.set_boot_order(a.NVME_FIRST_BOOT_ORDER) == 1
    apply.assert_not_called()


def test_eeprom_preserves_other_config(monkeypatch):
    config = "# boot config\n[all]\nBOOT_UART=0\n  BOOT_ORDER = 0xF61\nPOWER_OFF_ON_HALT=1\n"
    monkeypatch.setattr(a, "have_rpi_eeprom_config", lambda: True)
    monkeypatch.setattr(a, "checked_output", Mock(return_value=config))
    assert a.get_boot_order() == a.SD_FIRST_BOOT_ORDER

    def apply(cmd, **kwargs):
        assert cmd[:2] == ["rpi-eeprom-config", "--apply"]
        assert Path(cmd[2]).read_text() == config.replace("  BOOT_ORDER = 0xF61", "BOOT_ORDER=0xf16")

    monkeypatch.setattr(a, "checked_command", apply)
    assert a.set_boot_order(a.NVME_FIRST_BOOT_ORDER) == 0


def test_autostart_keeps_delay_and_allows_native_qt_platform():
    exec_line = next(line[5:] for line in a.AUTOSTART_DESKTOP.splitlines() if line.startswith("Exec="))
    assert shlex.split(exec_line) == ["sh", "-c", "sleep 5; exec /usr/bin/python3 /usr/local/bin/aiov2_ctl --gui"]
    assert a.autostart_is_stale(a.AUTOSTART_DESKTOP.replace("exec ", "exec env QT_QPA_PLATFORM=xcb "))


def test_service_reports_failure_and_uses_noninteractive_sudo(monkeypatch):
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    run = Mock(return_value=Mock(returncode=1))
    monkeypatch.setattr(a.subprocess, "run", run)
    assert a.GpioController._run_service("restart", "readsb.service") == 1
    assert run.call_args.args[0] == ["sudo", "-n", "systemctl", "restart", "readsb.service"]
    rules = a.build_sudoers("shane")
    assert "systemctl restart readsb.service" in rules
    assert "systemctl restart meshtasticd.service" in rules
    assert "systemctl restart *" not in rules


def test_cycle_restores_power_on_interrupt(monkeypatch):
    switch = Mock(return_value=True)
    monkeypatch.setattr(a, "set_sdr_rail", switch)
    monkeypatch.setattr(a.time, "sleep", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        a.cycle_sdr_rail()
    assert [call.args for call in switch.call_args_list] == [(False,), (True,)]


@pytest.mark.parametrize("source", ["unknown", "boot_default"])
def test_recovery_requires_measured_rail(monkeypatch, source):
    monkeypatch.setattr(a.GpioController, "get_pin_state", lambda pin: (True, source))
    cycle = Mock()
    monkeypatch.setattr(a, "cycle_sdr_rail", cycle)
    monkeypatch.setenv("SERVICE_RESULT", "exit-code")
    assert a.sdr_recovery("poststop") == 0
    cycle.assert_not_called()


def test_service_timeout_is_a_failure(monkeypatch):
    monkeypatch.setattr(a.subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("systemctl", 30)))
    assert a.GpioController._run_service("restart", "readsb.service") == 1


@pytest.mark.parametrize("kind", ["source", "key", "both"])
def test_legacy_mesh_notice_never_changes_apt(tmp_path, monkeypatch, kind):
    legacy, source, old_key, key = a._meshtastic_repo_paths(tmp_path)
    old_files = {"source": [legacy], "key": [old_key], "both": [legacy, old_key]}
    for path in [source, key] + old_files[kind]:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"private fixture")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    monkeypatch.setattr(a.subprocess, "Popen", Mock(side_effect=AssertionError("external command")))
    notice = a.meshtastic_repo_notice(tmp_path)
    assert ("global trust" in notice) == (kind != "source")
    assert (".list" in notice) == (kind != "key")
    assert "Signed-By" in notice and "--add-apps" in notice and "power the SDR" in notice
    assert "private fixture" not in notice
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}


def test_mesh_notice_ignores_absent_or_migrated_files_and_flags_links(tmp_path):
    legacy, source, _, key = a._meshtastic_repo_paths(tmp_path)
    assert not a.meshtastic_repo_notice(tmp_path)
    for path in (source, key):
        path.parent.mkdir(exist_ok=True)
        path.touch()
    assert not a.meshtastic_repo_notice(tmp_path)
    legacy.symlink_to(tmp_path / "absent")
    assert "Review it manually" in a.meshtastic_repo_notice(tmp_path)
    assert legacy.is_symlink()


def test_update_with_no_new_revision_still_reports_legacy_key(monkeypatch, capsys):
    monkeypatch.setattr(a, "fetch_update_target", lambda *args, **kw: "a" * 40)
    monkeypatch.setattr(a, "_run_text", lambda *args, **kw: (0, "", ""))
    monkeypatch.setattr(a, "pending_update", lambda: None)
    monkeypatch.setattr(a, "forget_old_refusal", lambda commit: None)
    monkeypatch.setattr(a, "meshtastic_repo_notice", lambda: "legacy key warning")
    monkeypatch.setattr(a, "ensure_meshtastic_repo", Mock(side_effect=AssertionError("changed APT")))
    assert a._update_self_locked(".", "beta", True) == 0
    assert "legacy key warning" in capsys.readouterr().out
