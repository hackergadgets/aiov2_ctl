"""Exercise user-owned desktop entries without touching the host's account."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from aio_controller import install


def test_autostart_in_a_private_home(tmp_path, monkeypatch):
    home = tmp_path / "user home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    entry = home / ".config/autostart/aiov2_ctl.desktop"
    assert install.enable_autostart() == 0
    assert entry.read_text() == install.AUTOSTART_DESKTOP
    entry.chmod(0o600)
    assert install.enable_autostart() == 0
    assert entry.stat().st_mode & 0o777 == 0o600
    assert install.disable_autostart() == 0
    assert not entry.exists()
    assert install.disable_autostart() == 0


def test_autostart_link_and_root_refusal(tmp_path, monkeypatch):
    target = tmp_path / "target"
    entry = tmp_path / "entry"
    entry.symlink_to(target)
    monkeypatch.setattr(install, "autostart_path", lambda: str(entry))
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    assert install.disable_autostart() == 0
    assert entry.is_symlink()
    target.write_text("other")
    monkeypatch.setattr(install.os, "geteuid", lambda: 0)
    assert install.enable_autostart() == install.disable_autostart() == 1
    assert entry.is_symlink()
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)
    assert install.disable_autostart() == 0
    assert not entry.is_symlink()
    assert target.read_text() == "other"


def test_denied_metadata_and_failed_write(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "autostart_path", lambda: str(tmp_path / "entry"))
    monkeypatch.setattr(install.os, "geteuid", lambda: 1000)

    def denied(*args, **kwargs):
        raise PermissionError

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "stat", denied)
        assert not install._user_marker_present(tmp_path)
        assert not install._autostart_exists(tmp_path)
    monkeypatch.setattr(Path, "write_text", denied)
    with pytest.raises(PermissionError):
        install.enable_autostart()


def test_install_state_uses_invoking_users_files(tmp_path, monkeypatch):
    who = SimpleNamespace(pw_dir=str(tmp_path), pw_name="test")
    for name, value in {
        "invoking_user": who, "all_feature_packages": [], "package_lists_present": False,
        "_file_is": False, "source_repo": None, "app_source": None, "checkout_state": None,
        "load_install_meta": {},
    }.items():
        monkeypatch.setattr(install, name, lambda *a, result=value, **kw: result)
    for name in ("INSTALLED_PATH", "COMPLETION_PATH", "RAILS_BOOT_SERVICE_PATH",
                 "SYSTEM_DESKTOP_PATH", "SDR_RECOVERY_DROPIN_PATH"):
        monkeypatch.setattr(install, name, str(tmp_path / "absent"))
    apps = tmp_path / ".local/share/applications"
    apps.mkdir(parents=True)
    launcher = apps / install.IGA_LAUNCHER_FILE
    launcher.touch()
    (apps / install.OPS_SHORTCUTS[0][1]).symlink_to(launcher)
    (apps / install.OPS_SHORTCUTS[1][1]).symlink_to(tmp_path / "missing")
    wiki = Path(install.wiki_home(who.pw_dir)) / "enabled"
    wiki.parent.mkdir(parents=True)
    wiki.touch()
    (Path(install.media_home(who.pw_dir)) / "enabled").mkdir(parents=True)
    state = install.install_state(euid=1000, run=lambda *a, **kw: (1, "", ""))
    assert state["present"] == {"gui-shortcut", "browser-launcher", "wiki-on"}
