"""Exercise console edits against disposable files, without loading the UI or a receiver."""

import ast
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import preferences as prefs

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "prefs.json"
    monkeypatch.setattr(prefs, "PREFERENCES_PATH", str(path))
    return path


def method(filename, name, **bindings):
    source = ROOT / "ops_agent" / filename
    tree = ast.parse(source.read_text())
    fn = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    bindings["__package__"] = "ops_agent"
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), "exec"), bindings)
    return bindings[name]


def test_old_console_cannot_erase_newer_settings(store):
    app = SimpleNamespace(preferences={"ui": {"theme": "old"}}, status_focus_mode=True,
                          lora=None, lora_widget=SimpleNamespace(view_mode="list", selected_node_id="one"))
    assert prefs.save_preferences({"ui": {"theme": "new"}, "lora": {"extension": 1}, "other": [3]})
    assert method("sdr.py", "save_ppm")(12)
    assert method("sdr.py", "save_rf_gain")("manual", 27)
    assert method("sdr.py", "save_upconverter_mhz")(125)
    log = Mock()
    for name in ("_save_ui_preferences", "_save_lora_preferences"):
        method("ui.py", name, update_preferences=prefs.update_preferences, log=log)(app)
    log.assert_not_called()
    expected = {"ui": {"theme": "new", "status_focus_mode": True}, "other": [3],
                "lora": {"extension": 1, "view_mode": "list", "selected_node_id": "one"},
                "sdr_ppm": 12, "sdr_rf_gain_mode": "manual", "sdr_rf_gain_db": 27, "sdr_upconverter_mhz": 125}
    assert json.loads(store.read_text()) == json.loads(Path(str(store) + ".last-good").read_text()) == expected


def test_simultaneous_updates_keep_both_fields(store):
    ready = Barrier(2)

    def update(key):
        ready.wait(timeout=3)
        return prefs.update_preferences({"ui": {key: True}})

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(update, ["one", "two"]))
    assert prefs.load_preferences() == {"ui": {"one": True, "two": True}}


def test_damaged_group_keeps_last_good_fields_without_restoring_removed_keys(store):
    assert prefs.save_preferences({"ui": {"theme": "dark"}, "removed": 1})
    damaged = b'{"ui":null,"other":"new"}'
    store.write_bytes(damaged)
    assert prefs.update_preferences({"ui": {"focus": True}})
    assert prefs.load_preferences() == {"ui": {"theme": "dark", "focus": True}, "other": "new"}
    assert Path(str(store) + ".corrupt").read_bytes() == damaged


def test_failed_read_cannot_overwrite_preferences_from_display_defaults(store, monkeypatch):
    assert prefs.save_preferences({"other": "valuable"})
    previous = store.read_bytes()
    monkeypatch.setattr(prefs, "open", Mock(side_effect=PermissionError("unreadable")), raising=False)
    log = Mock()
    method("ui.py", "_save_ui_preferences", update_preferences=prefs.update_preferences, log=log)(
        SimpleNamespace(preferences={}, status_focus_mode=True))
    log.assert_called_once()
    assert store.read_bytes() == previous


def test_cannot_archive_damaged_file_aborts_edit(store):
    store.write_bytes(b"{")
    Path(str(store) + ".corrupt").mkdir()
    assert not prefs.update_preferences({"ui": {"focus": True}})
    assert store.read_bytes() == b"{"
