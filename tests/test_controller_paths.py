"""Real paths inside temporary directories, without a board or an installed controller."""
import os
import shutil
import stat
import subprocess
from unittest.mock import patch

import pytest

import aiov2_ctl as ctl


def test_git_fallback_accepts_paths_and_keeps_link_name(tmp_path):
    checkout = tmp_path / "source with spaces"
    git = checkout / ".git"
    git.mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/testing\n")
    link = tmp_path / "alias"
    link.symlink_to(checkout, target_is_directory=True)
    with patch.object(ctl, "checked_output", side_effect=FileNotFoundError):
        assert ctl.get_git_root(link) == link
        assert ctl.get_git_root(str(link)) == str(link)
        assert ctl.get_git_branch(link) == "testing"
        (git / "HEAD").write_text("deadbeef\n")
        assert ctl.get_git_branch(link) is None


def test_link_loop_does_not_write_or_trust(tmp_path):
    link = tmp_path / "loop"
    link.symlink_to(link.name)
    assert not ctl.is_trusted_file(link)
    assert not ctl.is_trusted_file("")
    assert not ctl.sync_firmware_gpio_config(path=link)
    assert list(tmp_path.iterdir()) == [link]


def test_firmware_backup_beside_link_target(tmp_path, monkeypatch):
    monkeypatch.setattr(ctl, "CONFIG_PATH", tmp_path / "missing.json")
    firmware = tmp_path / "firmware"
    firmware.mkdir()
    target = firmware / "config.txt"
    original = b"# owner\xff\r\n"
    target.write_bytes(original)
    target.chmod(0o640)
    link = tmp_path / "alias.txt"
    link.symlink_to("firmware/config.txt")
    assert ctl.sync_firmware_gpio_config(path=link)
    assert link.is_symlink() and target.read_bytes().startswith(original)
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    backup, = firmware.glob("config.txt.aio-gpio-backup-*")
    assert backup.read_bytes() == original
    assert ctl.sync_firmware_gpio_config(remove=True, path=str(link))
    assert link.is_symlink() and target.read_bytes() == original
    backup.unlink()
    backup.symlink_to(target)
    assert not ctl.sync_firmware_gpio_config(path=link)
    assert target.read_bytes() == original


@pytest.mark.skipif(os.geteuid() == 0 or not shutil.which("setfacl"), reason="needs unprivileged POSIX ACLs")
def test_denied_system_config_does_not_redirect_boot_writes(tmp_path, monkeypatch, capsys):
    system = tmp_path / "system"
    system.mkdir()
    config = system / "config.json"
    config.write_text("{}")
    user = tmp_path / "user" / "config.json"
    monkeypatch.setattr(ctl, "CONFIG_PATH", config)
    monkeypatch.setattr(ctl, "USER_CONFIG_PATH", user)
    # Deny writes to the actual owner. A named second user may not
    # exist in an isolated test namespace, but an ACL mask still works.
    result = subprocess.run(["setfacl", "-m", "u::r-x,m::---", str(system)],
                            timeout=5, check=False, capture_output=True, text=True)
    try:
        if result.returncode and "not supported" in result.stderr.lower():
            pytest.skip("filesystem does not support POSIX ACLs")
        assert result.returncode == 0, result.stderr
        assert not os.access(system, os.W_OK)
        assert not ctl.set_feature_on_boot("GPS", True)
        assert not user.exists()
        assert ctl.save_config({"theme": "dark"})
        assert ctl.read_config_object(user) == {"theme": "dark"}
        assert stat.S_IMODE(user.stat().st_mode) == 0o600
        assert "permission denied" in capsys.readouterr().err
        assert config.read_text() == "{}"
        assert list(system.iterdir()) == [config]
    finally:
        system.chmod(0o700)
