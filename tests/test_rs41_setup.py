"""Exercise reviewed weather decoder builds without downloading or tuning."""
import io
from pathlib import Path

import pytest

from ops_agent import rs41_setup as rs


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "ROOT", tmp_path)
    monkeypatch.setattr(rs.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(rs, "review_packages", lambda kind, label: (["SoX"], []))
    monkeypatch.setattr(rs.shutil, "which", lambda name: None if name == "rs41mod" else "/usr/bin/" + name)
    return tmp_path


def test_no_unreviewed_download_when_existing_tool_disappears(setup, monkeypatch):
    tool = setup / "rs41mod"
    tool.touch(mode=0o700)
    details, plan = rs.preview()
    assert "SoX" in details and "No source downloads" in details
    verified = []
    monkeypatch.setattr(rs, "_verify", verified.append)
    assert rs.install(plan) == str(tool)
    assert verified == [str(tool)]
    tool.unlink()
    with pytest.raises(RuntimeError, match="changed"):
        rs.install(plan)


def test_download_failure_preserves_other_files(setup, monkeypatch):
    details, plan = rs.preview()
    assert rs.BASE in details and all(h in details for _, h in rs.FILES.values())
    data = io.BytesIO(bytes(next(iter(rs.FILES.values()))[0]))
    data.geturl = lambda: rs.BASE
    monkeypatch.setattr(rs.urllib.request, "urlopen", lambda *args, **kwargs: data)
    with pytest.raises(ValueError, match="checksum"):
        rs.install(plan)
    assert not list(setup.iterdir())


def test_only_publish_after_audio_check(setup, monkeypatch):
    _, plan = rs.preview()
    def build(folder):
        tool = folder / "rs41mod"
        tool.touch(mode=0o700)
        return tool
    def reject(tool):
        raise RuntimeError("bad WAV")
    monkeypatch.setattr(rs, "_build", build)
    monkeypatch.setattr(rs, "_verify", reject)
    with pytest.raises(RuntimeError, match="bad WAV"):
        rs.install(plan)
    assert not rs.local_binary()
    monkeypatch.setattr(rs, "_verify", lambda tool: None)
    assert Path(rs.install(plan)) == setup / "rs41mod"
    assert rs.local_binary() == str(setup / "rs41mod")


def test_root_rejected_before_packages(setup, monkeypatch):
    monkeypatch.setattr(rs.os, "geteuid", lambda: 0)
    with pytest.raises(PermissionError):
        rs.install((["ignored"], None))
