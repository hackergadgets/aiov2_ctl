"""Notice duration follows the active setting, even after an uncertain save."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QCheckBox, QComboBox, QVBoxLayout, QWidget

from ops_gui import settings_sections


@pytest.fixture
def editor(monkeypatch):
    root = QWidget()
    layout = QVBoxLayout(root)
    active = {}
    win = SimpleNamespace(settings=active, flag=active.get, say=Mock())
    monkeypatch.setattr(settings_sections.data, "load_settings", lambda: {"other": "keep"})
    save = Mock(return_value=True)
    monkeypatch.setattr(settings_sections.data, "save_settings", save)
    _, _, refresh, _ = settings_sections.build_accessibility(
        win, root, [], lambda: (root, layout), lambda lay: (lay, lay), lambda title, col: col,
        lambda callback: QCheckBox(), lambda col, title, note, widget: col.addWidget(widget),
        lambda options, chosen: (QWidget(), {}))
    yield win, next(
        box for box in root.findChildren(QComboBox) if box.accessibleName() not in ("Assistant Squelch asks", "Radio under the conversation", "Voice", "Squelch's voice")), refresh, save
    root.close()
    root.deleteLater()


@pytest.mark.parametrize("prior", [None, 10, 12])
@pytest.mark.parametrize("failure", [False, OSError("disk full")])
def test_rejected_delay_restores_active_value_and_allows_retry(editor, prior, failure):
    win, duration, refresh, save = editor
    if prior is not None:
        win.settings["notice_seconds"] = prior
    refresh()
    save.assert_not_called()
    save.side_effect = [failure, True]
    duration.setCurrentIndex(duration.findData(20))
    assert win.settings.get("notice_seconds") == prior
    assert duration.currentData() == (prior or 7)
    win.say.assert_called_once()
    assert "confirm" in win.say.call_args.args[0].lower()
    save.assert_called_once_with({"notice_seconds": 20, "other": "keep"})
    duration.setCurrentIndex(duration.findData(20))
    assert win.settings["notice_seconds"] == duration.currentData() == 20
    assert save.call_count == 2


def test_nested_change_and_refresh_do_not_write_twice(editor):
    win, duration, refresh, save = editor
    win.settings["notice_seconds"] = 15
    with QSignalBlocker(duration):
        refresh()
        assert duration.signalsBlocked()
    assert duration.currentData() == 15

    def during_save(values):
        duration.setCurrentIndex(duration.findData(30))
        refresh()
        return True

    save.side_effect = during_save
    duration.setCurrentIndex(duration.findData(10))
    save.assert_called_once_with({"notice_seconds": 10, "other": "keep"})
    assert win.settings["notice_seconds"] == duration.currentData() == 10
    win.say.assert_not_called()
