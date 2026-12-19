"""Exercise community installer and EEPROM changes with no privileged operations."""
import shlex
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

import aiov2_ctl as a


@pytest.fixture
def repo_files(tmp_path, monkeypatch):
    source = tmp_path / "sources" / "meshtastic.list"
    key = tmp_path / "keyrings" / "meshtastic.gpg"
    source.parent.mkdir()
    source.write_text("old source\n")
    monkeypatch.setattr(a, "MESHTASTIC_LIST_PATH", str(source))
    monkeypatch.setattr(a, "MESHTASTIC_KEY_PATH", str(key))
    monkeypatch.setattr(a, "meshtastic_repo_dir", lambda: "Debian_13")
    return source, key


def test_repo_repair_is_scoped_and_idempotent(repo_files, monkeypatch):
    source, key = repo_files
    download = Mock(return_value=b"armoured")
    monkeypatch.setattr(a.subprocess, "check_output", download)
    monkeypatch.setattr(a.subprocess, "run", Mock(return_value=Mock(stdout=b"key")))
    assert a.ensure_meshtastic_repo() is True
    assert key.read_bytes() == b"key"
    assert key.stat().st_mode & 0o777 == 0o644
    assert f"[signed-by={key}]" in source.read_text()
    assert "https://" in source.read_text()
    assert "/Debian_13/" in source.read_text()
    assert a.ensure_meshtastic_repo() is False
    download.assert_called_once()


@pytest.mark.parametrize("failure", [OSError("no curl"), subprocess.TimeoutExpired("curl", 65)])
def test_failed_key_download_preserves_source(repo_files, monkeypatch, failure):
    source, key = repo_files
    monkeypatch.setattr(a.subprocess, "check_output", Mock(side_effect=failure))
    assert a.ensure_meshtastic_repo() is None
    assert source.read_text() == "old source\n"
    assert not key.exists()


@pytest.mark.parametrize("config", [
    "",
    "Error: failed to read EEPROM\n",
    "BOOT_UART=0\n",
    "BOOT_ORDER=garbage\n",
    "BOOT_ORDER=0xf61\nBOOT_ORDER=0xf16\n",
    "[cm5]\nBOOT_ORDER=0xf61\n",
    "BOOT_ORDER=0xf61\nUnexpected output\n",
])
def test_eeprom_refuses_unrecognised_config(monkeypatch, config):
    monkeypatch.setattr(a, "have_rpi_eeprom_config", lambda: True)
    monkeypatch.setattr(a.subprocess, "check_output", Mock(return_value=config))
    apply = Mock()
    monkeypatch.setattr(a.subprocess, "check_call", apply)
    assert a.get_boot_order() is None
    assert a.set_boot_order(a.NVME_FIRST_BOOT_ORDER) == 1
    apply.assert_not_called()


def test_eeprom_preserves_other_config(monkeypatch):
    config = "# boot config\n[all]\nBOOT_UART=0\n  BOOT_ORDER = 0xF61\nPOWER_OFF_ON_HALT=1\n"
    monkeypatch.setattr(a, "have_rpi_eeprom_config", lambda: True)
    monkeypatch.setattr(a.subprocess, "check_output", Mock(return_value=config))
    assert a.get_boot_order() == a.SD_FIRST_BOOT_ORDER

    def apply(cmd, **kwargs):
        assert cmd[:2] == ["rpi-eeprom-config", "--apply"]
        assert Path(cmd[2]).read_text() == config.replace("  BOOT_ORDER = 0xF61", "BOOT_ORDER=0xf16")

    monkeypatch.setattr(a.subprocess, "check_call", apply)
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
