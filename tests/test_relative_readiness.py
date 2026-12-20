"""Check preflight for an absent relative install directory without invoking apt."""
from pathlib import Path
from unittest.mock import Mock

import pytest

import aiov2_ctl
from aio_controller import install


@pytest.mark.parametrize("controller", [install, aiov2_ctl])
def test_relative_preflight_checks_working_directory(controller, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(controller, "charger_on_battery", lambda: False)
    monkeypatch.setattr(controller.os, "listdir", lambda directory: [])
    monkeypatch.setattr(controller.os, "statvfs", lambda path: Mock(f_flag=0))
    usage = Mock(return_value=Mock(free=42))
    monkeypatch.setattr(controller.shutil, "disk_usage", usage)
    # Bound checks even if the former empty-string parent loop returns.
    exists = controller.os.path.exists

    def checked_exists(path):
        assert path != ""
        return exists(path)

    monkeypatch.setattr(controller.os.path, "exists", checked_exists)
    errors, _ = controller.install_readiness(["missing/destination"], Mock(return_value=(0, "", "")))
    usage.assert_called_once_with(Path("."))
    assert len(errors) == 1 and "working space" in errors[0]
    assert not Path("missing").exists()
