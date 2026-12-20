"""Exercise the theme controls with real settings I/O in a private temporary directory."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import data


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert data.save_settings({"theme": "dark", "font": "Example"})
    path = Path(__file__).resolve().parents[1] / "ops_gui" / "app.py"
    owner = next(n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.ClassDef) and n.name == "Window")
    methods = [n for n in owner.body if isinstance(n, ast.FunctionDef)
               and n.name in ("toggle_theme", "set_theme_choice")]
    scope = {"data": data}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), scope)
    win = SimpleNamespace(theme="dark", saved_theme="dark", set_theme=Mock(), say=Mock())
    for method in methods:
        setattr(win, method.name, scope[method.name].__get__(win))
    return win


@pytest.mark.parametrize("action", ["toggle", "light", None])
def test_failed_write_keeps_previous_theme_and_allows_retry(window, monkeypatch, action):
    def choose():
        if action == "toggle":
            window.toggle_theme()
        else:
            window.set_theme_choice(action)

    with monkeypatch.context() as patch:
        patch.setattr(data, "atomic_write_text", Mock(side_effect=OSError("full")))
        choose()
    assert window.saved_theme == "dark"
    window.set_theme.assert_not_called()
    window.say.assert_called_once()
    assert data.load_settings() == {"theme": "dark", "font": "Example"}
    choose()
    window.set_theme.assert_called_once()
    assert window.saved_theme == (None if action is None else "light")
    expected = {"font": "Example"}
    if action is not None:
        expected["theme"] = "light"
    assert data.load_settings() == expected


def test_unconfirmed_directory_sync_does_not_roll_back_a_visible_file(window, monkeypatch):
    write = data.atomic_write_text

    def unconfirmed(path, text):
        write(path, text)
        raise OSError("directory sync failed")

    writer = Mock(side_effect=unconfirmed)
    monkeypatch.setattr(data, "atomic_write_text", writer)
    window.toggle_theme()
    writer.assert_called_once()
    window.say.assert_called_once()
    window.set_theme.assert_not_called()
    assert window.saved_theme == "dark"
    assert data.load_settings() == {"theme": "light", "font": "Example"}
