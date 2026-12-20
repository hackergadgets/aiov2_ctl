"""Offline setup review with the real Qt event loop and a synthetic installer."""
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6 import sip
from PyQt6.QtTest import QTest

import ops_agent
from ops_gui import decoders_panel as dp, dialogs, media
from tests._settle import close_widget


@pytest.fixture
def ui(monkeypatch):
    backend = SimpleNamespace(local_binary=Mock(return_value=None),
                              preview=Mock(return_value=("Sources and packages", [])), install=Mock())
    monkeypatch.setattr(ops_agent, "hfdl_setup", backend, raising=False)
    monkeypatch.setattr(dp, "cached_which", lambda _: None)
    monkeypatch.setattr(dialogs, "confirm", Mock(return_value=True))
    dp.clear_tool_cache()
    panel, _, deactivate = dp.build_panel(SimpleNamespace())
    monkeypatch.setattr(dp, "make_adapter", Mock(side_effect=AssertionError("unexpected receiver")))
    card = next(c for c in panel.cards if c.spec.key == "hfdl")
    try:
        yield panel, card, backend, deactivate
    finally:
        if not sip.isdeleted(panel):
            close_widget(panel)
        dp.clear_tool_cache()


@pytest.mark.parametrize("command", [[], ["reviewed", "packages"]])
def test_setup_reviews_even_without_packages_and_never_starts(ui, command):
    panel, card, backend, _ = ui
    gui = get_ident()
    calls = []

    def preview():
        calls.append(("preview", get_ident() == gui))
        return "Pinned sources and hashes\nPackage preview", command

    def approve(parent, text, title, **kwargs):
        calls.append(("review", get_ident() == gui))
        return True

    def install(reviewed):
        calls.append(("install", get_ident() == gui))
        backend.local_binary.return_value = "/fixture/dumphfdl"
        return backend.local_binary.return_value

    backend.preview.side_effect = preview
    backend.install.side_effect = install
    dialogs.confirm.side_effect = approve
    assert card.btn.isEnabled() and card.btn.text() == "Set up"
    card.btn.click()
    panel.rescan()
    card.toggle()
    assert not card.btn.isEnabled()
    for _ in range(250):
        QTest.qWait(10)
        if not card.setup_busy:
            break
    assert calls == [("preview", False), ("review", True), ("install", False)]
    assert "Pinned sources and hashes\nPackage preview" in dialogs.confirm.call_args.args[1]
    assert dialogs.confirm.call_args.kwargs["default"] == "no"
    backend.install.assert_called_once_with(command)
    assert card.ready and card.btn.isEnabled() and card.btn.text() == "Start"
    assert "ready" in card.state.text()
    assert dp.decoder_status(card.spec, lambda _: None) == (True, [])
    dp.make_adapter.assert_not_called()


@pytest.mark.parametrize("failure", ["cancel", "preview", "install", "disappeared", "leave"])
def test_setup_failure_allows_retry(ui, monkeypatch, failure):
    _, card, backend, deactivate = ui
    pending = []
    monkeypatch.setattr(media, "in_background", lambda work, done: pending.append(done))
    card.btn.click()
    if failure == "leave":
        deactivate()
    if failure == "cancel":
        dialogs.confirm.return_value = False
    pending.pop()(OSError("preview error") if failure == "preview" else ("Review", []))
    if failure in ("install", "disappeared"):
        pending.pop()(OSError("install error") if failure == "install" else "/fixture/dumphfdl")
    if failure in ("leave", "preview"):
        dialogs.confirm.assert_not_called()
    assert not pending and card.btn.isEnabled() and card.btn.text() == "Set up"
    assert ("cancelled" if failure in ("cancel", "leave") else "not found" if failure == "disappeared"
            else failure + " error") in card.state.text()


@pytest.mark.parametrize("approved", [True, False])
def test_closed_page_ignores_worker_completion(ui, monkeypatch, approved):
    page, card, backend, _ = ui
    pending = []
    monkeypatch.setattr(media, "in_background", lambda work, done: pending.append(done))
    card.btn.click()
    if approved:
        pending.pop()(("Review", []))
    close_widget(page)
    assert sip.isdeleted(card)
    pending.pop()(OSError("late completion"))
    assert dialogs.confirm.call_count == int(approved)
