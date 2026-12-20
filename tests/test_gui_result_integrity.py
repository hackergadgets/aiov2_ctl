"""Only synthetic local installer result records. No privileged commands."""
import json

import pytest

from ops_gui import features


def record(**changes):
    return dict({"version": 1, "phase": "install", "outcome": "ok", "restart": True,
                 "changed": ["app"], "failed": [], "left": [], "features": ["app"],
                 "started": 100, "finished": 101}, **changes)


@pytest.mark.parametrize("text", [
    json.dumps(record(failed=["app"])), json.dumps(record(left=["app"])),
    json.dumps(record(finished=10**20)), json.dumps(record(version=True)), json.dumps(record(features="app")),
    json.dumps(record(restart="yes")), json.dumps(record(finished=99)),
    json.dumps(record()).replace('"failed": []', '"failed": ["app"], "failed": []'),
    '{"version": 1, "started": 100, "outcome": "ok"',
])
def test_malformed_result_never_means_success(tmp_path, text):
    path = tmp_path / "result.json"
    path.write_text(text)
    result = features.read_result_record(path, started=99)
    assert not features.restart_required(0, result)
    assert "not certain" in features.result_text("add", "App", 0, record=result)
    assert "not certain" in features.job_result_text("update", "", 0, result, "Already up to date.")


@pytest.mark.parametrize("code", [None, 126, 127])
def test_interrupted_feature_change_does_not_deny_recorded_changes(code):
    assert "not certain" in features.result_text("add", "App", code, record=record())


def test_valid_results_and_legacy_fallback(tmp_path):
    path = tmp_path / "result.json"
    assert features.read_result_record(path, started=99) is None
    for data in (record(), record(outcome="partial", left=["core"]), record(outcome="failed", failed=["core"])):
        path.write_text(json.dumps(data))
        assert features.read_result_record(path, started=99) == data
        assert features.read_result_record(path, started=102) is None
