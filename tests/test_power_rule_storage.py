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
