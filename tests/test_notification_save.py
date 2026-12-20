"""An unconfirmed notification change must not enable delivery or replace another choice."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import data, notify


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    settings = {"notifications": {"system": False, "gps": True}, "theme": "dark"}
    assert data.save_settings(settings)
    path = Path(__file__).resolve().parents[1] / "ops_gui" / "app.py"
    node = next(n for n in ast.walk(ast.parse(path.read_text()))
                if isinstance(n, ast.FunctionDef) and n.name == "set_notification")
    scope = {"data": data, "notify": notify}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), scope)
    win = SimpleNamespace(settings=settings, say=Mock(), mesh_hub=Mock(),
                          notifier=SimpleNamespace(cfg=notify.config(settings)))
    win.set_notification = scope["set_notification"].__get__(win)
    return win


@pytest.mark.parametrize("after_rename", [False, True])
def test_unconfirmed_desktop_notices_stay_off_until_retry(window, monkeypatch, after_rename):
    write = data.atomic_write_text

    def fail(path, text):
        if after_rename:
            write(path, text)
        raise OSError("write or directory sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(data, "atomic_write_text", fail)
        assert window.set_notification("system", True) is False
    assert window.settings["notifications"]["system"] is False
    assert window.notifier.cfg["system"] is False
    assert data.load_settings()["notifications"]["system"] is after_rename
    window.mesh_hub.sync.assert_not_called()
    window.say.assert_called_once()
    assert window.set_notification("gps", False)
    assert window.notifier.cfg["system"] is False
    assert window.set_notification("system", True)
    assert window.notifier.cfg["system"] is True
    assert data.load_settings()["notifications"] == {"system": True, "gps": False}


def test_single_switch_preserves_newer_saved_preferences(window):
    assert data.save_settings({"theme": "light", "notifications": {"system": False, "gps": False, "future": 8}})
    assert window.set_notification("system", True)
    assert data.load_settings() == {"theme": "light", "notifications": {"system": True, "gps": False, "future": 8}}
    window.mesh_hub.sync.assert_called_once()


def test_failed_switch_is_restored_without_another_save(window, monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui.settings_sections import build_notifications

    qt = widgets.QApplication.instance() or widgets.QApplication([])
    root = widgets.QWidget()
    layout = widgets.QVBoxLayout(root)
    boxes = {}

    def switch(callback):
        box = widgets.QCheckBox(root)
        box.clicked.connect(callback)
        return box

    def add(col, name, hint, control):
        boxes[name] = control
        col.addWidget(control)

    window.notifier.daemon_available = lambda: False
    save = Mock(return_value=False)
    monkeypatch.setattr(data, "save_settings", save)
    try:
        _, refresh = build_notifications(
            window, lambda: (root, layout), lambda lay: (lay, lay), lambda title, col: col,
            switch, add, lambda text, dim: widgets.QLabel(text), widgets.QPushButton)
        refresh()
        desktop = boxes["Desktop notifications too"]
        desktop.click()
        assert not desktop.isChecked()
        save.assert_called_once()
        save.return_value = True
        desktop.click()
        assert desktop.isChecked()
        assert window.notifier.cfg["system"]
    finally:
        root.close()
        root.deleteLater()
        qt.processEvents()
