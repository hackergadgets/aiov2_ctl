"""Automatic profile settings share a file with unrelated user choices."""
import json

import pytest

import aiov2_ctl
from aio_controller import power


@pytest.fixture(params=[aiov2_ctl, power])
def ctl(request):
    return request.param


@pytest.mark.parametrize("raw", [b"{", b"[]", b"[" * 2000, b"\xff"])
def test_unreadable_settings_cannot_be_overwritten_by_toggle(ctl, tmp_path, capsys, raw):
    path = tmp_path / "user.json"
    path.write_bytes(raw)
    assert ctl.power_auto_command(["on"], rule_path=path) == 1
    assert path.read_bytes() == raw
    out = capsys.readouterr()
    assert "Could not confirm" in out.err and "turned on" not in out.out


def test_rule_backup_preserves_other_settings(ctl, tmp_path):
    path = tmp_path / "profile" / "user.json"
    path.parent.mkdir()
    original = {"theme": "day", "power_auto": {"future": 3, "enabled": False}}
    path.write_text(json.dumps(original))
    assert ctl.power_auto_command(["set", "battery=balanced"], rule_path=path) == 0
    assert json.loads(path.with_suffix(".json.prev").read_text()) == original
    saved = json.loads(path.read_text())
    assert saved["theme"] == "day" and saved["power_auto"]["future"] == 3
    assert saved["power_auto"]["battery"] == "balanced"


def test_invalid_profile_does_not_arm_default(ctl, tmp_path):
    path = tmp_path / "user.json"
    path.write_text('{"power_auto":{"enabled":true,"battery":"bad"}}')
    assert not ctl.read_power_auto(path)["enabled"]


def test_rule_sync_failure_is_unsuccessful(ctl, tmp_path, monkeypatch, capsys):
    path = tmp_path / "user.json"
    path.write_text('{"other":42}')

    def fail(fd):
        raise OSError("full")

    monkeypatch.setattr(ctl.os, "fsync", fail)
    assert ctl.power_auto_command(["off"], rule_path=path) == 1
    assert path.read_text() == '{"other":42}'
    assert "turned off" not in capsys.readouterr().out


def test_benchmark_salvage_and_private_copy(ctl, tmp_path, capsys):
    path = tmp_path / "history.jsonl"
    raw = b'{"time":1}\n\xff\n{"time":2,"tests":{"cpu":false}}\n{"time":3}\n'
    path.write_bytes(raw)
    assert ctl.load_bench_history(path) == [{"time": 1}, {"time": 3}]
    assert "Skipped 2" in capsys.readouterr().err
    assert path.read_bytes() == raw
    ctl.save_bench_entry(path, {"time": 4})
    backup = tmp_path / "history.jsonl.corrupt"
    assert backup.read_bytes() == raw and backup.stat().st_mode & 0o777 == 0o600
    assert [row["time"] for row in ctl.load_bench_history(path)] == [1, 3, 4]


def test_unsaved_benchmark_reports_failure_and_retains_result(ctl, tmp_path, capsys):
    def fake(*args, **kwargs):
        return {"time": 1, "tests": {"memory": {"copy_gb_s": 2}}}

    assert ctl.benchmark_command(["memory", "--json"], history_path=tmp_path, run=fake) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["history_saved"] is False and report["tests"]["memory"]["copy_gb_s"] == 2
    assert ctl.benchmark_command(["history"], history_path=tmp_path) == 1
    assert "Could not read" in capsys.readouterr().err


def test_persisted_failure_is_distinct_from_storage_error(ctl, tmp_path, capsys):
    path = tmp_path / "report.jsonl"

    def fake(*args, **kwargs):
        return {"time": 3, "tests": {"memory": {"error": "interrupted"}}}

    assert ctl.benchmark_command(["memory", "--json"], history_path=path, run=fake) == 1
    assert json.loads(capsys.readouterr().out)["history_saved"] is True
    assert ctl.load_bench_history(path) == [fake()]


def test_profile_applied_but_record_failed_is_reported(ctl, tmp_path, capsys, monkeypatch):
    path = tmp_path / "override.json"
    path.write_text('{"profile":"performance"}')

    def fail(*args):
        raise OSError("full")

    monkeypatch.setattr(ctl.os, "replace", fail)
    assert ctl.power_profile_command(["battery"], euid=0, last_path=path,
                                     apply_fn=lambda _: (0, ["governor"], []),
                                     source_fn=lambda: "battery") == 1
    result = capsys.readouterr()
    assert "Applied the battery profile" in result.out
    assert "saving the override state failed" in result.err
    assert ctl.read_power_last(path) == {"profile": "performance"}
