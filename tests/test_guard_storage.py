"""Exercise persistence failures without reading sensors, changing rails or requesting shutdown."""
import json
import os
from pathlib import Path

import pytest

import aiov2_ctl as ctl


@pytest.mark.parametrize("writer", [ctl.write_load_shed, ctl.write_safe_shutdown])
@pytest.mark.parametrize("broken", [b"[", b"[]", b"\xff", b"[" * 1500])
def test_damaged_settings_are_never_replaced_by_one_switch(tmp_path, writer, broken):
    path = tmp_path / "user.json"
    path.write_bytes(broken)
    assert not writer(True, path)
    assert path.read_bytes() == broken


@pytest.mark.parametrize("writer", [ctl.write_load_shed, ctl.write_safe_shutdown])
def test_switch_preserves_other_preferences_and_a_private_previous_copy(tmp_path, writer):
    path = tmp_path / "private" / "user.json"
    assert writer(False, path)
    path.write_text('{"other":{"keep":1}}')
    before = path.read_bytes()
    assert writer(True, path)
    assert json.loads(path.read_bytes())["other"] == {"keep": 1}
    backup = Path(ctl._backup_path(path))
    assert backup.read_bytes() == before and backup.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("operation", ["switch", "log", "marker"])
def test_prepublication_failure_keeps_existing_file(tmp_path, monkeypatch, operation):
    target = tmp_path / operation
    target.write_bytes(b'{"old":true}\n')
    replace = os.replace

    def fail(source, dest):
        if Path(dest) == target:
            raise OSError("full")
        replace(source, dest)

    monkeypatch.setattr(os, "replace", fail)
    if operation == "switch":
        assert not ctl.write_safe_shutdown(True, target)
    else:
        assert not ctl.blackbox_record({"t": 12}, tmp_path / "log", tmp_path / "marker")
    assert target.read_bytes() == b'{"old":true}\n'
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("saved", [False, True])
def test_calibration_requires_confirmation_from_the_config(monkeypatch, saved):
    monkeypatch.setattr(ctl, "load_config", lambda: {"cell_resistance": 0.19})
    monkeypatch.setattr(ctl, "save_config", lambda cfg: saved)
    monkeypatch.setattr(ctl, "_active_resistance", [0.19])
    messages = []
    code = ctl.battery_guard_command(["calibrate", "--yes"], sdr_in_use_fn=lambda: False,
                                     calibrate_fn=lambda: (0.13, {"usable": 3}), out=messages.append)
    assert code == 1 and "Stored" not in messages[-1]
    assert ctl.active_resistance() == 0.19
