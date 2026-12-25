"""Moving to another checkout takes the login entry and the screensavers with it."""
import os

import pytest

from ops_gui import desktop_saver, launchers, startup


@pytest.fixture
def places(tmp_path, monkeypatch):
    monkeypatch.setattr(startup, "temporary_repo", lambda repo: "trial" in str(repo))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    autostart, menu = tmp_path / "config/autostart", tmp_path / "data/applications"
    autostart.mkdir(parents=True)
    menu.mkdir(parents=True)
    old, new = tmp_path / "old copy", tmp_path / "new copy"
    old.mkdir()
    (new / ".git").mkdir(parents=True)
    return autostart, menu, str(old), str(new)


def test_the_entries_that_are_there_move_and_none_is_added(places, monkeypatch):
    autostart, menu, old, new = places
    assert launchers.follow(new) == [] and not list(autostart.iterdir()) + list(menu.iterdir())
    login = autostart / startup.FILE
    login.write_text(startup.entry(old))
    monkeypatch.setattr(desktop_saver, "ROOT", old)
    desktop_saver.install_session_launcher()
    desktop_saver.register()
    count = len(list(menu.iterdir()))
    assert count and len(launchers.follow(new)) == count + 2
    assert login.read_text() == startup.entry(new)
    for path in [autostart / "aiov2-desktop-idle.desktop", *menu.iterdir()]:
        assert f"\nPath={new}\n" in path.read_text() and "ops_gui.desktop_saver" in path.read_text()
    assert launchers.follow(new) == [] and len(list(menu.iterdir())) == count


def test_an_entry_switched_off_by_hand_stays_off(places):
    autostart, _, old, new = places
    login = autostart / startup.FILE
    login.write_text(startup.entry(old).replace("enabled=true", "enabled=false") + "Hidden=true\n")
    assert launchers.follow(new) == [str(login)]
    assert login.read_text() == startup.entry(new).replace("enabled=true", "enabled=false") + "Hidden=true\n"


def test_other_peoples_entries_links_and_trial_copies_are_left_alone(places):
    autostart, menu, old, new = places
    login, theirs = autostart / startup.FILE, menu / "aiov2-screensaver-mine.desktop"
    login.write_text("[Desktop Entry]\nExec=my-own-program\n")
    theirs.write_text("[Desktop Entry]\nPath=/somewhere\nExec=their-saver\n")
    (menu / "aiov2-screensaver-link.desktop").symlink_to(menu / "nowhere")
    assert launchers.follow(new) == []
    login.write_text(startup.entry(old))
    assert launchers.follow(os.path.join(old, "trial")) == [] and login.read_text() == startup.entry(old)


def test_the_installers_own_command_does_it_for_the_app_and_not_for_the_console(places):
    autostart, _, old, new = places
    os.mkdir(os.path.join(new, "ops_gui"))
    open(os.path.join(new, "ops.py"), "w").close()
    login = autostart / startup.FILE
    login.write_text(startup.entry(old))
    assert launchers.command(["--install-launchers", "--only", "console"], repo=new) == 0
    assert login.read_text() == startup.entry(old)
    assert launchers.command(["--install-launchers", "--only", "app"], repo=new) == 0
    assert login.read_text() == startup.entry(new)
