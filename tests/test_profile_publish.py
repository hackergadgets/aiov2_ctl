"""PyGPSClient profile repairs must preserve the user's files on failure."""
import os
import pytest

import aiov2_ctl
from aio_controller import install


@pytest.fixture(params=(install, aiov2_ctl))
def profile(request, tmp_path, monkeypatch):
    ctl = request.param
    monkeypatch.setattr(ctl, "target_home", lambda: str(tmp_path))
    path = tmp_path / ".zprofile"
    path.write_text("emulate sh\n# user\n")
    path.chmod(0o640)
    return ctl, path


def test_atomic_profile_repair(profile):
    ctl, path = profile
    before = path.stat()
    ctl.prepare_pygpsclient_profile()
    after = path.stat()
    assert after.st_ino != before.st_ino
    assert (before.st_uid, before.st_gid, before.st_mode) == (after.st_uid, after.st_gid, after.st_mode)
    assert path.read_text() == '[ -n "$ZSH_VERSION" ] && emulate sh\n# user\n'
    ctl.prepare_pygpsclient_profile()
    assert path.stat().st_ino == after.st_ino


@pytest.mark.parametrize("kind", ["hardlink", "symlink"])
def test_leave_shared_profile_alone(profile, kind):
    ctl, path = profile
    target = path.with_name("other")
    path.rename(target)
    if kind == "hardlink":
        path.hardlink_to(target)
    else:
        path.symlink_to(target)
    ctl.prepare_pygpsclient_profile()
    assert path.samefile(target)
    assert target.read_text() == "emulate sh\n# user\n"


@pytest.mark.parametrize("failure", ["sync", "replace", "edited"])
def test_failed_repair_leaves_original_or_concurrent_edit(profile, monkeypatch, failure):
    ctl, path = profile
    sync = os.fsync

    def fail(*args, **kwargs):
        if failure == "edited":
            path.write_text("# new user content\n")
            return sync(*args)
        raise OSError("disk unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace" if failure == "replace" else "fsync", fail)
        with pytest.raises(OSError):
            ctl.prepare_pygpsclient_profile()
    assert path.read_text() == ("# new user content\n" if failure == "edited" else "emulate sh\n# user\n")
    assert list(path.parent.iterdir()) == [path]
