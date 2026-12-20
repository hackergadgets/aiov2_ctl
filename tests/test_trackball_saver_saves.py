"""Exercise the real window setters and atomic save in an isolated settings directory."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from ops_agent import persistence
from ops_gui import data


@pytest.fixture(scope="module")
def setters():
    source = Path(data.__file__).with_name("app.py")
    tree = ast.parse(source.read_text())
    methods = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
               and node.name in {"set_trackball_ms", "set_saver"}]
    scope = {"data": data, "time": SimpleNamespace(monotonic=lambda: 99)}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), scope)
    return scope


@pytest.mark.parametrize("key,old,new", [
    ("trackball_longpress_ms", 500, 800),
    ("saver_on", True, False),
    ("saver_kind", "clock", "stars"),
    ("saver_minutes", 5, 10),
    ("saver_lock_minutes", 15, 0),
])
@pytest.mark.parametrize("failure", ["replace", "sync_directory"])
def test_only_apply_after_confirmed_save(setters, tmp_path, monkeypatch, key, old, new, failure):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    original = {key: old, "theme": "dark"}
    assert data.save_settings(original)
    primary = Path(data.settings_path())
    win = SimpleNamespace(settings={key: old}, say=Mock(), last_input=17, desktop_idle_sync=Mock())

    def apply():
        if key == "trackball_longpress_ms":
            return setters["set_trackball_ms"](win, str(new))
        return setters["set_saver"](win, key, new)

    with patch.object(persistence.os if failure == "replace" else persistence, failure,
                      side_effect=OSError("disk fault")):
        result = apply()
    assert win.settings == {key: old}
    assert win.last_input == 17
    win.desktop_idle_sync.assert_not_called()
    assert result is False
    win.say.assert_called_once()
    warning = win.say.call_args.args[0].lower()
    assert "confirm" in warning and "try again" in warning
    expected = {key: new, "theme": "dark"}
    assert json.loads(primary.read_text()) == (original if failure == "replace" else expected)
    assert json.loads(Path(str(primary) + ".last-good").read_text()) == original

    assert apply() is True
    assert json.loads(primary.read_text()) == expected
    assert win.settings == {key: new}
    win.say.assert_called_once()
    if key == "trackball_longpress_ms":
        win.desktop_idle_sync.assert_not_called()
        assert win.last_input == 17
    else:
        win.desktop_idle_sync.assert_called_once_with()
        assert win.last_input == 99
