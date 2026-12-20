"""Exercise permission errors through CLI dispatch with no privileged operations."""
import pytest

import aiov2_ctl as ctl


@pytest.fixture(autouse=True)
def unprivileged(monkeypatch, tmp_path):
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(ctl, "CONFIG_PATH", str(tmp_path / "system.json"))
    monkeypatch.setattr(ctl, "USER_CONFIG_PATH", str(tmp_path / "user.json"))
    monkeypatch.setattr(ctl, "apply_configured_resistance", lambda *a: None)
    monkeypatch.setattr(ctl, "unfinished_notice_for", lambda *a: None)
    for name in ("install_state", "acquire_privileged_lock", "plan_package_preview"):
        monkeypatch.setattr(ctl, name, lambda *a, **kw: pytest.fail("unexpected installer probe"))


@pytest.mark.parametrize("args", [
    ["--apply", "--keep", "core", "--yes"],
    ["--update-install"], ["--repair"], ["--setup-sudoers", "--remove"],
    ["--restore-previous", "controller"], ["--restore-previous", "config"],
    ["--features", "bootstrap-git"],
    *[["--features", kind + "-build", "--approve-plan=" + "a" * 64]
      for kind in ("ais", "acars", "vdl2", "rs41", "hfdl", "speech")],
])
def test_cli_refusal_precedes_install_inventory(args, capsys):
    with pytest.raises(SystemExit) as exc:
        ctl.main(args)
    assert exc.value.code == 1
    message = capsys.readouterr().out.lower()
    assert "sudo" in message or "root" in message


def test_invalid_selection_still_reports_usage():
    assert ctl.apply_command(["--keep", "unknown"]) == 2


def test_unprivileged_apply_preview_is_available(monkeypatch):
    calls = []
    monkeypatch.setattr(ctl, "install_command", lambda args: calls.append(args) or 0)
    assert ctl.apply_command(["--keep", "core", "--dry-run"], state={}, meta={"features": ["core"]}) == 0
    assert calls == [["--only", "core", "--dry-run"]]
