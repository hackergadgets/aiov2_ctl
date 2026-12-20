"""The commit reviewed in the channel report must survive the CLI boundary."""
import json
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl


def test_channel_reports_the_commit_used_to_read_changes(monkeypatch, capsys):
    target = "1" * 40
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(ctl, "_update_source", lambda: ("/example", "beta"))
    monkeypatch.setattr(ctl, "_run_text", lambda *a, **kw: (1, "", ""))
    monkeypatch.setattr(ctl, "fetch_update_target", lambda *a, **kw: target)
    monkeypatch.setattr(ctl, "repo_changes_link", lambda *a: None)

    def git(argv, **kw):
        if argv[1] == "ls-remote":
            return 0, "abc refs/heads/beta", ""
        assert argv[-1] == "HEAD.." + target
        return 0, "", ""

    review = ctl._channel_review
    monkeypatch.setattr(ctl, "_channel_review", lambda repo, branch: review(repo, branch, git))
    assert ctl.channel_command(["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["target"] == target
    assert report["incoming"] == []
    assert review("/example", "beta", lambda *a, **kw: (1, "", ""))[-1] is None


@pytest.mark.parametrize("args", [["bad"], ["a" * 39], ["a" * 40, "--expected-target", "b" * 40]])
def test_bad_review_id_stops_before_initialisation(monkeypatch, args):
    init = Mock()
    update = Mock()
    monkeypatch.setattr(ctl, "apply_configured_resistance", init)
    monkeypatch.setattr(ctl, "update_self", update)
    with pytest.raises(SystemExit) as result:
        ctl.main(["--update", "--yes", "--expected-target", *args])
    assert result.value.code != 0
    init.assert_not_called()
    update.assert_not_called()


def test_update_passes_full_reviewed_commit(monkeypatch):
    update = Mock(return_value=0)
    monkeypatch.setattr(ctl, "apply_configured_resistance", lambda: None)
    monkeypatch.setattr(ctl, "unfinished_notice_for", lambda *a: None)
    monkeypatch.setattr(ctl, "update_self", update)
    with pytest.raises(SystemExit) as result:
        ctl.main(["--update", "--yes", "--expected-target", "a" * 40])
    assert result.value.code == 0
    update.assert_called_once_with(confirmed=True, expected_target="a" * 40)
