"""Exercise the display setters with real temporary settings and no application services."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import data, style


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(style, "FONT_OVERRIDE", "Original")
    monkeypatch.setattr(style, "crisp_fonts", Mock())
    path = Path(__file__).resolve().parents[1] / "ops_gui" / "app.py"
    owner = next(n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.ClassDef) and n.name == "Window")
    methods = [n for n in owner.body if isinstance(n, ast.FunctionDef)
               and n.name in ("set_font_family", "set_background")]
    scope = {"data": data, "style": style}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), "exec"), scope)
    win = SimpleNamespace(settings={"font": "Original", "background": "plain"},
                          update=Mock(), set_theme=Mock(), say=Mock())
    for method in methods:
        setattr(win, method.name, scope[method.name].__get__(win))
    return win


@pytest.mark.parametrize("visible", [False, True], ids=["write-failed", "sync-unconfirmed"])
@pytest.mark.parametrize("key,choice,expected", [
    ("background", "black", "black"), ("background", "unknown", "gradient"),
    ("font", ' "Example"; ', "Example"), ("font", "", ""),
])
def test_failed_display_save_and_retry(window, monkeypatch, visible, key, choice, expected):
    old = window.settings.copy()
    disk = dict(old, theme="dark")
    assert data.save_settings(disk)
    choose = window.set_background if key == "background" else window.set_font_family
    write = data.atomic_write_text

    def fail(path, text):
        if visible:
            write(path, text)
        raise OSError("sync failed" if visible else "full")

    with monkeypatch.context() as patch:
        writer = Mock(side_effect=fail)
        patch.setattr(data, "atomic_write_text", writer)
        choose(choice)
    writer.assert_called_once()
    assert window.settings == old and style.FONT_OVERRIDE == "Original"
    window.say.assert_called_once()
    assert key in window.say.call_args.args[0]
    window.update.assert_not_called()
    window.set_theme.assert_not_called()
    style.crisp_fonts.assert_not_called()
    changed = {**disk, key: expected}
    assert data.load_settings() == (changed if visible else disk)

    choose(choice)
    assert data.load_settings() == changed
    assert window.settings == {**old, key: expected}
    window.say.assert_called_once()
    if key == "background":
        window.update.assert_called_once()
        assert style.FONT_OVERRIDE == "Original"
    else:
        window.set_theme.assert_called_once()
        style.crisp_fonts.assert_called_once_with(window)
        assert style.FONT_OVERRIDE == (expected or None)
