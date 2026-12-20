"""Synthetic Meteor pass and fake package review, no network or receiver."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import dialogs, files_panel, satpass_panel as panel


@pytest.fixture
def satellite(tmp_path, monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    monkeypatch.setattr(files_panel, "store_roots", lambda: {"satpass": (str(tmp_path), "sat", False)})
    schedule = panel.capture_schedule.Schedule(str(tmp_path / "jobs"))
    monkeypatch.setattr(panel.capture_schedule, "Schedule", lambda: schedule)
    win = SimpleNamespace(show_decoder_feature=Mock(), sdr=Mock(), names=["Satellites", "Settings"])
    widget, _, off = panel.build_panel(win)
    now = panel.time.time()
    row = dict(norad=59051, sat="Meteor-M2 4", aos=now + 300, los=now + 700, id="weather",
               max_el=50, az_aos=120, az_los=30)
    widget._passes = [row]
    widget.list.set_rows([panel.pass_row(row, now)], "")
    try:
        yield widget, win
        assert not win.sdr.mock_calls
    finally:
        off()
        widget.close()
        widget.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("missing", ["nice", "satdump", "timeout"])
def test_missing_tool_offers_review_without_scheduling(satellite, monkeypatch, missing):
    widget, win = satellite
    monkeypatch.setattr(panel.shutil, "which", lambda name: None if name == missing else name)
    menu = Mock(return_value="setup")
    monkeypatch.setattr(dialogs, "menu", menu)
    widget._schedule()
    assert [value for _, value in menu.call_args.args[1]] == ["iq", "setup"]
    assert missing in menu.call_args.kwargs["text"]
    win.show_decoder_feature.assert_called_once_with("wxsat")
    assert not widget.schedule.list()


@pytest.mark.parametrize("choice", ["iq", "meteor", None])
def test_cancel_and_available_options(satellite, monkeypatch, choice):
    widget, win = satellite
    monkeypatch.setattr(panel.shutil, "which", lambda name: name if choice == "meteor" else None)
    menu = Mock(return_value=choice)
    monkeypatch.setattr(dialogs, "menu", menu)
    widget._schedule()
    assert [j.kind for j in widget.schedule.list()] == ([choice] if choice else [])
    win.show_decoder_feature.assert_not_called()


def test_review_cannot_interrupt_follow(satellite, monkeypatch):
    widget, win = satellite
    monkeypatch.setattr(panel.shutil, "which", lambda _: None)
    monkeypatch.setattr(dialogs, "menu", lambda *a, **kw: "setup")
    widget._follow = object()
    widget._schedule()
    win.show_decoder_feature.assert_not_called()
    assert "follow" in widget.status.text().lower() and not widget.schedule.list()


def test_no_settings_hook_keeps_iq_available(satellite, monkeypatch):
    widget, win = satellite
    del win.show_decoder_feature
    monkeypatch.setattr(panel.shutil, "which", lambda _: None)
    menu = Mock(return_value="iq")
    monkeypatch.setattr(dialogs, "menu", menu)
    widget._schedule()
    assert menu.call_args.args[1] == [("Record I/Q", "iq")]
    assert "Settings" in menu.call_args.kwargs["text"]
    assert [j.kind for j in widget.schedule.list()] == ["iq"]
