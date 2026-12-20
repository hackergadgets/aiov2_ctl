"""A rejected update source must never reach a package refresh."""
import pytest

import aiov2_ctl
from aio_controller import install


@pytest.mark.parametrize("ctl", [aiov2_ctl, install])
@pytest.mark.parametrize("change", ["before", "review", "lock"])
def test_recheck_source_before_package_work(ctl, change, tmp_path, monkeypatch):
    controller = tmp_path / "aiov2_ctl.py"
    controller.touch()
    calls = []

    def invalidate(phase):
        calls.append(phase)
        if change == phase:
            controller.unlink()
            controller.symlink_to(ctl.CONTROLLER_PATH)

    def preview(*args):
        invalidate("review")
        return {"transactions": ["example"], "unavailable": []}

    invalidate("before")
    monkeypatch.setattr(ctl, "is_trusted_dir", lambda _: True)
    monkeypatch.setattr(ctl, "plan_package_preview", preview)
    monkeypatch.setattr(ctl, "approve_preview", lambda *args: True)
    monkeypatch.setattr(ctl, "acquire_privileged_lock", lambda: invalidate("lock") or 123)
    monkeypatch.setattr(ctl, "release_lock", lambda lock: calls.append(lock))
    monkeypatch.setattr(ctl, "_apt_call", lambda *args: pytest.fail("unexpected package refresh"))
    messages = []
    assert ctl.install_command(
        ["--yes", "--only", "core", "--source", str(tmp_path)],
        facts={}, state={}, known=[], execute=ctl.run_install, euid=0, isatty=False, say=messages.append,
    ) == 1
    assert "staged copy" in messages[-1]
    assert calls == {"before": ["before"], "review": ["before", "review"],
                     "lock": ["before", "review", "lock", 123]}[change]
