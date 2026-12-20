from pathlib import Path

import pytest

import aiov2_ctl
from aio_controller import install


@pytest.fixture(params=(install, aiov2_ctl))
def ctl(request):
    return request.param


def test_probe_links_and_package_selection(ctl, monkeypatch, tmp_path):
    entry: Path = tmp_path / "entry"
    binary = tmp_path / "binary"
    entry.symlink_to(binary)
    assert not ctl._installer_target_exists(entry)
    assert not ctl._installer_target_exists("")
    assert not ctl._installer_target_exists("invalid\0file")
    binary.touch()
    assert ctl._installer_target_exists(entry)
    calls = []
    monkeypatch.setattr(ctl, "SYSTEM_PACKAGES", {"installed": str(entry), "absent": str(tmp_path / "missing")})
    monkeypatch.setattr(ctl, "checked_command", lambda args, **kw: calls.append(args))
    assert ctl.ensure_system_packages()
    assert calls == [ctl.apt_install_argv(["absent"])]
