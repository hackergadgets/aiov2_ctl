"""apt's dry run takes half a minute with hundreds of updates waiting, so its answer is kept until it could differ."""
import json
import os

import pytest

import aiov2_ctl as ctl


@pytest.fixture
def places(tmp_path, monkeypatch):
    status, lists = tmp_path / "status", tmp_path / "lists"
    status.write_text("a")
    lists.mkdir()
    (lists / "one").write_text("x")
    here = (str(status), str(lists), str(tmp_path / "missing"))
    real = ctl._apt_answer_stamp
    monkeypatch.setattr(ctl, "_apt_answer_stamp", lambda: real(here))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 1000)
    return tmp_path


def asker(answers):
    calls = []

    def ask():
        calls.append(1)
        return answers[min(len(calls), len(answers)) - 1]
    return ask, calls


def test_the_answer_is_kept_until_something_it_depends_on_changes(places):
    ask, calls = asker(["first", "second", "third", "fourth"])
    assert [ctl.remembered_apt_answer("upgrade", ask) for _ in range(3)] == ["first"] * 3 and len(calls) == 1
    (places / "status").write_text("changed")
    assert ctl.remembered_apt_answer("upgrade", ask) == "second"
    (places / "lists" / "one").write_text("newer")
    assert ctl.remembered_apt_answer("upgrade", ask) == "third"
    (places / "missing").write_text("now here")
    assert ctl.remembered_apt_answer("upgrade", ask) == "fourth"
    assert ctl.remembered_apt_answer("full-upgrade", lambda: "its own") == "its own"


def test_an_old_or_damaged_answer_is_asked_again(places, monkeypatch):
    ask, calls = asker(["first", "second", "third"])
    ctl.remembered_apt_answer("upgrade", ask)
    kept = places / "cache" / "aiov2_ctl" / "apt-upgrade.json"
    doc = json.loads(kept.read_text())
    doc["t"] -= 13 * 3600
    kept.write_text(json.dumps(doc))
    assert ctl.remembered_apt_answer("upgrade", ask) == "second"
    kept.write_text("[1, 2")
    assert ctl.remembered_apt_answer("upgrade", ask) == "third"


def test_a_failure_or_a_change_while_asking_is_not_kept(places):
    assert ctl.remembered_apt_answer("upgrade", lambda: None) is None

    def during():
        (places / "status").write_text("installed meanwhile")
        return "stale"
    assert ctl.remembered_apt_answer("upgrade", during) == "stale"
    assert ctl.remembered_apt_answer("upgrade", lambda: "right") == "right"


def test_root_never_trusts_a_kept_answer(places, monkeypatch):
    ctl.remembered_apt_answer("upgrade", lambda: "kept")
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    assert ctl.remembered_apt_answer("upgrade", lambda: "fresh") == "fresh"


def test_installing_updates_asks_afresh(places, monkeypatch):
    seen = []
    monkeypatch.setattr(ctl, "_simulate", lambda full, run=None: seen.append(full) or "")
    monkeypatch.setattr(ctl, "remembered_apt_answer", lambda kind, ask: pytest.fail("used a kept answer"))
    ctl.system_updates_command(["apply", "--yes"], euid=0, battery=lambda: False, say=lambda text: None,
                               call=lambda *a, **k: 0, exists=lambda p: False)
    assert seen[0] is False


def test_meshcore_engine_status_is_the_status():
    from ops_agent import cli_link
    assert cli_link.parse_meshcore(["engine", "status", "--json"]) == {"action": "status", "name": None, "json": True}
