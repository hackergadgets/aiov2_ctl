"""PyGPSClient can put its own interpreter first on the user's PATH."""
from unittest.mock import patch

import pytest

import aiov2_ctl as controller


@pytest.fixture(autouse=True)
def pygps_path(monkeypatch, tmp_path):
    python = tmp_path / "python3"
    python.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path))


def test_controller_retry_uses_system_python():
    with patch.object(controller, "is_trusted_file", return_value=True), \
            patch.object(controller.os, "execvp") as launch:
        controller.rerun_with_sudo(["--boot-rail", "GPS", "on"])
    assert launch.call_args.args[1][1:3] == ["/usr/bin/python3", controller.INSTALLED_PATH]


@pytest.mark.parametrize("two_steps", [False, True])
def test_update_launch_uses_system_python(two_steps):
    commands = []
    assert controller.finish_update(two_steps, run=lambda cmd: commands.append(cmd) or 0,
                                    trusted=True, lead=["sudo", "-n"]) == 0
    assert commands[0][:4] == ["sudo", "-n", "/usr/bin/python3", controller.INSTALLED_PATH]


def test_both_install_steps_use_system_python():
    commands = []
    with patch.object(controller, "acquire_privileged_lock", return_value=None), \
            patch.object(controller, "release_lock"):
        assert controller.update_install_command(lambda cmd: commands.append(cmd) or 0,
                                                 euid=0, trusted=True) == 0
    assert [cmd[0] for cmd in commands] == ["/usr/bin/python3"] * 2
