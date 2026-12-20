"""Installer recovery checks confined to temporary files."""
from pathlib import Path
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


@pytest.mark.parametrize("unchanged", [False, True])
def test_metadata_path_object_requires_directory_sync(tmp_path, monkeypatch, unchanged):
    target = tmp_path / "metadata.json"
    monkeypatch.setattr(ctl, "INSTALL_META_PATH", str(target))
    if unchanged:
        target.write_text("{}")
    sync = Mock(side_effect=OSError("sync failed"))
    monkeypatch.setattr(ctl, "_fsync_dir", sync)
    with pytest.raises(OSError, match="sync failed"):
        ctl._write_system_file(target, "{}")
    sync.assert_called_once_with(str(tmp_path), strict=True)
    assert target.read_text() == "{}"


def test_matching_link_never_changes_referent_permissions(tmp_path):
    private = tmp_path / "private"
    private.write_text("same")
    private.chmod(0o600)
    target = tmp_path / "published"
    target.symlink_to(private)
    assert ctl._write_system_file(target, "same")
    assert private.stat().st_mode & 0o777 == 0o600
    assert not target.is_symlink()
    assert target.read_text() == "same"


def test_link_cannot_replace_working_rollback_copy(tmp_path):
    target = tmp_path / "controller.py"
    backup = Path(ctl._backup_path(target))
    backup.write_bytes(b"previous")
    other = tmp_path / "other"
    other.write_bytes(b"unrelated")
    target.symlink_to(other)
    with pytest.raises(OSError):
        ctl._keep_previous(target)
    assert backup.read_bytes() == b"previous"
    backup.unlink()
    backup.symlink_to(other)
    assert not ctl.restore_previous(target)
    assert target.is_symlink()


def test_restore_refuses_changed_backup_between_check_and_open(tmp_path, monkeypatch):
    target = tmp_path / "config"
    target.write_bytes(b"current")
    backup = Path(ctl._backup_path(target))
    backup.write_bytes(b"previous")
    swapped = tmp_path / "other"
    swapped.write_bytes(b"unrelated")
    original = ctl.os.open

    def swap(path, *args, **kwargs):
        if Path(path) == backup:
            swapped.replace(backup)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(ctl.os, "open", swap)
    with pytest.raises(OSError, match="changed"):
        ctl.restore_previous(target)
    assert target.read_bytes() == b"current"
