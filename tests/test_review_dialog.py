"""Run the channel preview, Ops command builder and CLI against disposable Git history."""
import json
import subprocess
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl
from ops_gui import features


@pytest.mark.parametrize("value", [None, "bad", "a" * 39, "a" * 40 + "\n", 5, []])
def test_legacy_or_invalid_target_requires_interactive_review(value):
    report = {"branch": "beta", "channels": [], "target": value, "root": "sudo"}
    ch = features.parse_channel(json.dumps(report))
    assert features.reviewed_job_argv("update", "", ch, None) == (features.UPDATE_ARGV, True)
    assert features.reviewed_job_argv("switch", "beta", ch, None) == (features.job_argv("switch", "beta"), False)


@pytest.mark.parametrize("changed", [False, True])
def test_review_survives_release_race(tmp_path, monkeypatch, capsys, changed):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True).stdout.strip()

    git("init", "-b", "beta")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("commit", "--allow-empty", "-m", "Installed")
    initial = git("rev-parse", "HEAD")
    git("remote", "add", "origin", str(tmp_path))
    git("switch", "-c", "published")
    git("commit", "--allow-empty", "-m", "Reviewed change")
    git("tag", "v1.0.0-beta.99")
    target = git("rev-parse", "HEAD")
    git("switch", "-c", "local", initial)
    git("branch", "-f", "beta", target)

    monkeypatch.setattr(ctl.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(ctl, "_update_source", lambda: (tmp_path, "beta"))
    original_run = ctl._run_text
    monkeypatch.setattr(ctl, "_run_text", lambda *a, **kw: (0, "", ""))
    assert ctl.channel_command(["--json"]) == 0
    ch = features.parse_channel(capsys.readouterr().out)
    assert ch["target"] == target
    question = features.job_confirm_text("update", ch)
    assert target[:12] in question and "Reviewed change" in question
    argv, terminal = features.reviewed_job_argv("update", "", ch, None)
    assert not terminal
    if changed:
        git("switch", "beta")
        git("commit", "--allow-empty", "-m", "Unreviewed change")
        git("tag", "v1.0.0-beta.100")
        git("switch", "local")

    finish = Mock(return_value=0)
    monkeypatch.setattr(ctl, "_run_text", original_run)
    monkeypatch.setattr(ctl, "apply_configured_resistance", lambda: None)
    monkeypatch.setattr(ctl, "unfinished_notice_for", lambda *a: None)
    monkeypatch.setattr(ctl, "load_config", lambda: {})
    monkeypatch.setattr(ctl, "report_and_disable_mesh_autostart_if_default", Mock())
    monkeypatch.setattr(ctl, "finish_update", finish)
    monkeypatch.setattr(ctl, "release_matches", lambda *a: True)
    monkeypatch.setattr(ctl, "release_starts", lambda *a: True)
    monkeypatch.setattr(ctl, "update_self", lambda **kw: ctl._update_self_locked(tmp_path, "beta", **kw))
    with pytest.raises(SystemExit) as result:
        ctl.main(argv[1:])
    if changed:
        assert result.value.code == 1
        assert "target changed" in capsys.readouterr().out
        finish.assert_not_called()
        assert git("rev-parse", "HEAD") == initial
    else:
        assert result.value.code == 0
        finish.assert_called_once_with(two_steps=True, commit=target)
        assert git("rev-parse", "HEAD") == target
