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


@pytest.mark.parametrize("damaged", [
    '{"ui":{"theme":"one","theme":"two"}}',
    '{"ui":{"scale":1e999}}',
    '{"ui":{"scale":NaN}}',
    '{"ui":{"scale":-Infinity}}',
])
def test_ambiguous_preferences_cannot_replace_recovery(store, damaged):
    good = {"ui": {"theme": "safe"}}
    assert prefs.save_preferences(good)
    store.write_text(damaged)
    assert prefs.load_preferences() == good
    assert json.loads(Path(str(store) + ".last-good").read_text()) == good
    assert prefs.update_preferences({"ui": {"focus": True}})
    assert prefs.load_preferences() == {"ui": {"theme": "safe", "focus": True}}
    assert Path(str(store) + ".corrupt").read_text() == damaged


def test_invalid_number_in_update_leaves_both_copies_unchanged(store):
    assert prefs.save_preferences({"ui": {"scale": 1}})
    before = store.read_bytes()
    assert not prefs.update_preferences({"ui": {"scale": float("nan")}})
    assert store.read_bytes() == Path(str(store) + ".last-good").read_bytes() == before


def test_reader_cannot_promote_unconfirmed_data_while_writer_holds_lock(store):
    import fcntl
    import os
    good = {"ui": {"theme": "stable"}}
    assert prefs.save_preferences(good)
    fd = os.open(store.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        # A concurrent replacement is visible before its directory sync has succeeded.
        store.write_text('{"ui":{"theme":"pending"}}')
        assert prefs.load_preferences()["ui"]["theme"] in ("stable", "pending")
        assert json.loads(Path(str(store) + ".last-good").read_text()) == good
    finally:
        os.close(fd)


def test_parallel_full_saves_leave_matching_recovery_copy(store, monkeypatch):
    ready = Barrier(2)
    publish = prefs.atomic_write_text

    def overlap(path, raw):
        if path == str(store):
            ready.wait(timeout=5)
        return publish(path, raw)

    monkeypatch.setattr(prefs, "atomic_write_text", overlap)
    values = [{"ui": {"theme": "one"}}, {"ui": {"theme": "two"}}]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(prefs.save_preferences, values))
    assert json.loads(store.read_text()) in values
    assert store.read_bytes() == Path(str(store) + ".last-good").read_bytes()


def test_full_save_preserves_damaged_bytes_even_without_a_preceding_read(store):
    damaged = b'{"ui":{"theme":"dark"},"other":"\xff'
    store.write_bytes(damaged)
    assert prefs.save_preferences({"ui": {"theme": "light"}})
    assert Path(str(store) + ".corrupt").read_bytes() == damaged
    assert prefs.load_preferences() == {"ui": {"theme": "light"}}


def test_full_save_cannot_discard_damage_when_archive_fails(store):
    assert prefs.save_preferences({"ui": {"theme": "dark"}})
    backup = Path(str(store) + ".last-good")
    good = backup.read_bytes()
    damaged = b'{"ui":null,"volume":7}'
    store.write_bytes(damaged)
    Path(str(store) + ".corrupt").mkdir()
    assert not prefs.save_preferences({"volume": 8})
    assert store.read_bytes() == damaged
    assert backup.read_bytes() == good


def test_full_save_cannot_replace_an_unreadable_primary(store, monkeypatch):
    assert prefs.save_preferences({"ui": {"theme": "dark"}})
    previous = store.read_bytes()
    monkeypatch.setattr(prefs, "open", Mock(side_effect=PermissionError("unreadable")), raising=False)
    assert not prefs.save_preferences({"volume": 8})
    assert store.read_bytes() == previous
    assert Path(str(store) + ".last-good").read_bytes() == previous
