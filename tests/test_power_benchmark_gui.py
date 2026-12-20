"""Synthetic benchmark replies and pipes only. No controller processes or device queries."""
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import power_tools as pt


def entry(score, **extra):
    return {"tests": {"cpu": {"single_score": score}}, **extra}


@pytest.fixture
def panel(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    monkeypatch.setattr(pt, "read_tether", lambda: ("", "", False))
    page = pt.build_panel(SimpleNamespace(settings={}, activity=Mock()))
    page.run = Mock()
    yield page
    page.run.assert_not_called()
    page.deleteLater()


def test_failed_save_compares_to_saved_history_but_never_becomes_a_baseline(panel):
    panel.on_done("history", 0, json.dumps([entry(10)]))
    panel.on_done("bench", 1, json.dumps(entry(15, history_saved=False)))
    assert panel.history == [entry(10)]
    assert "unconfirmed" in panel.bench_note.text()
    assert panel.bench_table.item(0, 3).text() == "+50%"
    panel.on_done("history", 1, "[]")
    assert "Could not read" in panel.bench_note.text()
    assert "unconfirmed" in panel.bench_note.text()
    assert panel.bench_table.item(0, 3).text() == "+50%"
    panel.on_done("history", 0, json.dumps([entry(10)]))
    panel.on_done("bench", 0, json.dumps(entry(20)))
    assert panel.bench_table.item(0, 3).text() == "+100%"
    assert "unconfirmed" not in panel.bench_note.text()
    assert panel.history == [entry(10), entry(20)]


def test_saved_test_failure_is_still_history(panel):
    failed = {"tests": {"cpu": {"error": "failed"}}, "history_saved": True}
    panel.on_done("bench", 1, json.dumps(failed))
    assert panel.history == [failed]
    assert "failed" in panel.bench_note.text()


@pytest.mark.parametrize("bad", [None, {}, {"tests": {"cpu": []}}, entry(True), entry(float("nan")),
                                 entry("x"), entry(5, history_saved="false"),
                                 {"tests": {"cpu": {"single_score": 4, "before": [1]}}}])
def test_bad_replies_leave_previous_result_labelled(panel, bad):
    panel.on_done("history", 0, json.dumps([entry(10)]))
    panel.on_done("history", 0, json.dumps([bad]))
    assert "Could not read" in panel.bench_note.text()
    panel.on_done("bench", 0, json.dumps(bad))
    assert "No valid" in panel.bench_note.text()
    assert panel.history == [entry(10)]
    assert panel.bench_b.isEnabled()


@pytest.fixture
def pipes(monkeypatch):
    read_out, write_out = os.pipe()
    read_err, write_err = os.pipe()
    proc = Mock(stdout=os.fdopen(read_out, "rb"), stderr=os.fdopen(read_err, "rb"), returncode=None)
    proc.wait.return_value = 0
    launch = Mock(return_value=proc)
    monkeypatch.setattr(pt.subprocess, "Popen", launch)
    kill = Mock()
    monkeypatch.setattr(pt.os, "killpg", kill)
    with os.fdopen(write_out, "wb", buffering=0) as out, os.fdopen(write_err, "wb", buffering=0) as err:
        yield proc, kill, out, err
    assert proc.stdout.closed and proc.stderr.closed
    assert launch.call_args.kwargs["start_new_session"] is True


def test_worker_drains_both_streams_and_keeps_legacy_save_warning_private(pipes):
    proc, kill, out, err = pipes
    with out, err:
        out.write(b'{"tests":{}}')
        err.write(b"Running cpu...\nCould not keep this run in /private\n")
    progress = []
    assert pt.run_bench_process(progress.append, timeout=2) == (1, '{"tests":{}}')
    assert progress == ["Running cpu..."]
    kill.assert_not_called()
    assert proc.wait.call_args.kwargs["timeout"] <= 2


def test_worker_times_out_with_both_streams_open_and_reaps_process(pipes):
    proc, kill, out, err = pipes
    err.write(b"unfinished progress")
    with pytest.raises(subprocess.TimeoutExpired):
        pt.run_bench_process(Mock(), timeout=0.02)
    kill.assert_called_once_with(proc.pid, pt.signal.SIGKILL)
    proc.wait.assert_called_once_with(timeout=2)
