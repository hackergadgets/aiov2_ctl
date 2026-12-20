"""A failed interval or colour save must be visible and retryable."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import data

ROOT = Path(__file__).resolve().parents[1] / "ops_gui"


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    settings = {"refresh_s": 10, "accent": "#ff0000"}
    assert data.save_settings(settings)
    path = ROOT / "app.py"
    nodes = [n for n in ast.walk(ast.parse(path.read_text())) if isinstance(n, ast.FunctionDef)
             and n.name in {"set_refresh_seconds", "set_feature_colour"}]
    scope = {"data": data}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), scope)
    win = SimpleNamespace(settings=settings, say=Mock(), refresh_seconds=10,
                          timer=Mock(), feature_timer=Mock())
    win.apply_feature = lambda chosen: setattr(win, "feature", chosen)
    for node in nodes:
        setattr(win, node.name, scope[node.name].__get__(win))
    return win


def test_refresh_selector_restores_without_triggering_a_second_write(window, monkeypatch):
    qt = pytest.importorskip("PyQt6.QtWidgets")
    app = qt.QApplication.instance() or qt.QApplication([])
    box = qt.QComboBox()
    for seconds in (10, 30):
        box.addItem(str(seconds), seconds)
    # Exercise the Settings connection with its real slot.
    path = ROOT / "settings_ui.py"
    code = ast.parse(path.read_text())
    nodes = [n for n in ast.walk(code) if (
        isinstance(n, ast.FunctionDef) and n.name == "choose_refresh"
        or isinstance(n, ast.Expr) and ast.unparse(n).startswith("combo.currentIndexChanged.connect("))]
    scope = {"win": window, "combo": box}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), scope)
    try:
        save = Mock(return_value=False)
        with monkeypatch.context() as patch:
            patch.setattr(data, "save_settings", save)
            box.setCurrentIndex(1)
        save.assert_called_once()
        assert box.currentData() == window.refresh_seconds == window.settings["refresh_s"] == 10
        window.timer.start.assert_not_called()
        window.say.assert_called_once()
        box.setCurrentIndex(1)
        window.timer.start.assert_called_once_with(30000)
        assert data.load_settings()["refresh_s"] == window.refresh_seconds == 30
    finally:
        box.close()
        box.deleteLater()
        app.processEvents()


def test_colour_preview_never_writes_and_failed_commit_warns(window, monkeypatch):
    with monkeypatch.context() as patch:
        save = Mock(return_value=False)
        patch.setattr(data, "save_settings", save)
        window.set_feature_colour("#ffeedd")
        save.assert_not_called()
        window.say.assert_not_called()
        window.set_feature_colour("#ffeedd", save=True)
        save.assert_called_once()
        window.say.assert_called_once()
        assert window.feature == "#ffeedd"
        assert window.settings["accent"] == "#ff0000"
    window.set_feature_colour("#ffeedd", save=True)
    assert data.load_settings()["accent"] == window.settings["accent"] == "#ffeedd"
