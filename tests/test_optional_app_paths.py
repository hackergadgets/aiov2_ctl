"""Offline installer file handling. No service or device calls."""
from pathlib import Path
from unittest.mock import Mock, patch

import aiov2_ctl as ctl


def test_remove_readsb_never_descends_through_links(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    keep = target / "keep"
    keep.touch()
    for destination in (target, tmp_path / "missing"):
        link = tmp_path / "readsb"
        link.symlink_to(destination)
        ctl._remove_readsb_path(link)
        assert not link.is_symlink()
        assert keep.exists()
    ctl._remove_readsb_path(target)
    assert not target.exists()


def test_inaccessible_entries_are_absent(tmp_path):
    path = tmp_path / "file"
    path.touch()
    with patch.object(Path, "stat", side_effect=PermissionError):
        assert not ctl._optional_app_mode(path)
        ctl._remove_readsb_path(path)
    assert path.exists()


def test_readsb_restore_keeps_string_handle(tmp_path, monkeypatch):
    path = tmp_path / "readsb"
    original = 'RECEIVER_OPTIONS="--gain 25"\n'
    path.write_text(original)
    monkeypatch.setattr(ctl, "Path", lambda name: path if name == "/etc/default/readsb" else Path(name))
    monkeypatch.setattr(ctl, "readsb_service_running", lambda: False)
    monkeypatch.setattr(ctl.shutil, "which", lambda name: name)
    monkeypatch.setattr(ctl, "ensure_rtlsdr_ready", lambda: False)
    monkeypatch.setattr(ctl, "readsb_reads_rtlsdr", lambda: True)
    monkeypatch.setattr(ctl.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ctl, "call_command", Mock())
    monkeypatch.setattr(ctl.subprocess, "run", Mock(return_value=Mock(returncode=1)))
    handle = ctl.ensure_adsb_decoder()
    assert handle == {"defaults": str(path), "original": original}
    assert "--net-only" in path.read_text()
    ctl.stop_temp_decoder(handle)
    assert path.read_text() == original


def test_gpiochip_edit_keeps_mode_and_is_idempotent(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("Lora:\n")
    path.chmod(0o640)
    monkeypatch.setattr(ctl, "Path", lambda name: path)
    ctl.configure_meshtasticd_gpiochip()
    ctl.configure_meshtasticd_gpiochip()
    assert path.read_text() == "Lora:\n  gpiochip: 15\n"
    assert path.stat().st_mode & 0o777 == 0o640
