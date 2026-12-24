"""Do not start installation when the checkout running Ops differs from the review."""
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


@pytest.mark.parametrize("scenario", ["dirty", "unreadable", "changed", "moved", "unknown", "clean"])
def test_reviewed_update_checks_checkout_before_and_after_merge(monkeypatch, scenario):
    target = "a" * 40
    merge = Mock(return_value=True)
    finish = Mock(return_value=0)
    mesh = Mock()

    def git(argv, **kwargs):
        if argv[1] == "log":
            return 0, target + "\x1fabc\x1f2026-12-01\x1fReviewed change\x1f\x1e", ""
        if argv[1] == "status":
            if scenario == "unreadable":
                return 1, "", "cannot read status"
            if scenario == "dirty" or (scenario == "changed" and merge.called):
                return 0, " M ops_gui/home_panel.py", ""
            return 0, "", ""
        if argv[1] == "merge-base":
            return 0, "", ""
        assert argv[1:] == ["rev-parse", "--verify", "HEAD^{commit}"]
        return int(scenario == "unknown"), "b" * 40 if scenario == "moved" else target, ""

    monkeypatch.setattr(ctl, "_run_text", git)
    monkeypatch.setattr(ctl, "signed_updates_required", lambda: False)
    monkeypatch.setattr(ctl, "release_matches", lambda *args: True)
    monkeypatch.setattr(ctl, "release_starts", lambda *args: True)
    monkeypatch.setattr(ctl, "fetch_update_target", Mock(return_value=target))
    monkeypatch.setattr(ctl, "resolve_verified_commit", Mock(return_value=(target, "")))
    monkeypatch.setattr(ctl, "repo_changes_link", Mock(return_value=""))
    monkeypatch.setattr(ctl, "run_cmd", merge)
    monkeypatch.setattr(ctl, "report_and_disable_mesh_autostart_if_default", mesh)
    monkeypatch.setattr(ctl, "finish_update", finish)
    result = ctl._update_self_locked("/fixture", "beta", True, expected_target=target)
    if scenario in ("dirty", "unreadable"):
        merge.assert_not_called()
    else:
        merge.assert_called_once_with(["git", "merge", "--ff-only", target], cwd="/fixture")
    if scenario == "clean":
        assert result == 0
        finish.assert_called_once_with(two_steps=True, commit=target)
    else:
        assert result == 1
        mesh.assert_not_called()
        finish.assert_not_called()
