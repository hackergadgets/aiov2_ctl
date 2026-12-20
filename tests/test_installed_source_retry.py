"""A retry using the installed program itself must still check it before reporting success."""
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


@pytest.fixture
def local_install(tmp_path, monkeypatch):
    installed = tmp_path / "controller"
    monkeypatch.setattr(ctl, "INSTALLED_PATH", str(installed))
    monkeypatch.setattr(ctl, "CONFIG_PATH", str(tmp_path / "config"))
    monkeypatch.setattr(ctl, "ensure_sudo_path_link", Mock())
    return installed


@pytest.mark.parametrize("contents", [None, b"", b"def unfinished("])
def test_missing_or_invalid_installed_source_cannot_be_reported_as_already_installed(local_install, contents):
    if contents is not None:
        local_install.write_bytes(contents)
    status, reason = ctl._act_core_copy({}, {"source": (str(local_install), None, {})})
    assert status == "failed" and reason
    ctl.ensure_sudo_path_link.assert_not_called()
    assert not local_install.exists() if contents is None else local_install.read_bytes() == contents


def test_retry_through_alias_confirms_directory_before_linking(local_install, monkeypatch):
    local_install.write_bytes(b"revision = 1\n")
    alias = local_install.with_name("alias")
    alias.symlink_to(local_install)
    ctx = {"source": (str(alias), None, {})}
    inode = local_install.stat().st_ino
    sync = Mock(side_effect=OSError("directory unavailable"))
    monkeypatch.setattr(ctl, "_fsync_dir", sync)
    with pytest.raises(OSError, match="directory unavailable"):
        ctl._act_core_copy({}, ctx)
    ctl.ensure_sudo_path_link.assert_not_called()
    sync.side_effect = None
    assert ctl._act_core_copy({}, ctx) == ("already", "")
    sync.assert_called_with(str(local_install.parent), strict=True)
    ctl.ensure_sudo_path_link.assert_called_once_with(str(local_install))
    assert local_install.stat().st_ino == inode
    assert not local_install.with_name(local_install.name + ctl.BACKUP_SUFFIX).exists()


def test_changed_installed_source_is_not_overwritten_during_a_retry(local_install, monkeypatch):
    local_install.write_bytes(b"revision = 1\n")
    validate = ctl._valid_controller

    def replace_after_read(contents):
        local_install.write_bytes(b"revision = 2\n")
        return validate(contents)

    monkeypatch.setattr(ctl, "_valid_controller", replace_after_read)
    status, reason = ctl._act_core_copy({}, {"source": (str(local_install), None, {})})
    assert status == "failed" and "changed" in reason
    ctl.ensure_sudo_path_link.assert_not_called()
    assert local_install.read_bytes() == b"revision = 2\n"
