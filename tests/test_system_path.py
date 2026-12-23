"""A normal Debian user's PATH has no sbin folders, which is where rfkill and iw live."""
import os

import pytest

import aiov2_ctl
from ops_agent import system_path

DEBIAN = "/usr/local/bin:/usr/bin:/bin:/usr/games"


@pytest.mark.parametrize("add", [aiov2_ctl.add_system_folders, system_path.add_system_folders])
def test_the_system_folders_go_last_and_only_once(monkeypatch, add):
    monkeypatch.setenv("PATH", DEBIAN)
    add()
    add()
    assert os.environ["PATH"] == DEBIAN + ":/usr/local/sbin:/usr/sbin:/sbin"
    monkeypatch.setenv("PATH", "/usr/sbin:/usr/bin")
    add()
    assert os.environ["PATH"] == "/usr/sbin:/usr/bin:/usr/local/sbin:/sbin"


def test_the_controller_does_it_before_any_command(monkeypatch, capsys):
    monkeypatch.setenv("PATH", DEBIAN)
    seen = []
    monkeypatch.setattr(aiov2_ctl, "radio_silence_command", lambda args: seen.append(os.environ["PATH"]) or 0)
    with pytest.raises(SystemExit):
        aiov2_ctl.main(["--radio-silence", "status"])
    assert seen and "/usr/sbin" in seen[0].split(":")
