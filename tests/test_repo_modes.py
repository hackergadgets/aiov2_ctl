"""Check repeat setup with scoped APT files and simulated downloads."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import aiov2_ctl
from aio_controller import install


@pytest.fixture(params=(aiov2_ctl, install))
def repo(request, tmp_path, monkeypatch):
    ctl = request.param
    run = Mock(side_effect=[Mock(stdout=b"public"), Mock(stdout=b"scoped")])
    monkeypatch.setattr(ctl, "subprocess", SimpleNamespace(run=run, PIPE=-1, DEVNULL=-3))
    monkeypatch.setattr(ctl, "meshtastic_repo_dir", lambda: "Debian_13")
    assert ctl.ensure_meshtastic_repo(tmp_path)
    _, source, _, key = ctl._meshtastic_repo_paths(tmp_path)
    run.reset_mock()
    return ctl, run, source, key


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o664, 0o666])
def test_refresh_unsafe_key_only_after_success(repo, tmp_path, mode):
    ctl, run, source, key = repo
    key.write_bytes(b"do not expose")
    key.chmod(mode)
    run.side_effect = OSError("offline")
    with pytest.raises(OSError, match="offline"):
        ctl.ensure_meshtastic_repo(tmp_path)
    assert key.stat().st_mode & 0o777 == mode
    assert key.read_bytes() == b"do not expose"
    run.side_effect = [Mock(stdout=b"public"), Mock(stdout=b"replacement")]
    assert ctl.ensure_meshtastic_repo(tmp_path)
    assert key.read_bytes() == b"replacement"
    assert key.stat().st_mode & 0o777 == 0o644
    assert not ctl.ensure_meshtastic_repo(tmp_path)


def test_repair_source_offline_with_read_only_key(repo, tmp_path):
    ctl, run, source, key = repo
    key.chmod(0o444)
    source.chmod(0o600)
    original = source.read_bytes()
    assert ctl.ensure_meshtastic_repo(tmp_path)
    assert source.read_bytes() == original
    assert source.stat().st_mode & 0o777 == 0o644
    assert key.stat().st_mode & 0o777 == 0o444
    assert not ctl.ensure_meshtastic_repo(tmp_path)
    run.assert_not_called()
