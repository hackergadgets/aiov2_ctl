"""Offline setup review with the real Qt event loop and a synthetic installer."""
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt6 import sip
from PyQt6.QtTest import QTest

import ops_agent
# Load the real setup modules before any test swaps one for a stand-in. The AIS, ACARS and VDL2 modules do
# `from . import hfdl_setup as common` when first imported; if that first import happened while the `ui`
# fixture had `ops_agent.hfdl_setup` replaced, the stand-in was bound as their `common` for the rest of the
# process, and every later card refresh failed in `common.find_decoder`. That only showed when a worker's
# first test here was an hfdl one (as under `-n 4`); a serial run starts with sonde, which imported them first.
from ops_agent import acars_setup, ais_setup, hfdl_setup, rs41_setup, vdl2_setup  # noqa: F401
from ops_gui import decoders_panel as dp, dialogs, media
from tests._settle import close_widget


@pytest.fixture(params=["sonde", "hfdl", "vdl2", "acars", "ais"])
def ui(monkeypatch, request):
    key = request.param
    backend = SimpleNamespace(local_binary=Mock(return_value=None),
                              preview=Mock(return_value=("Sources and packages", [])), install=Mock())
    monkeypatch.setattr(ops_agent, "rs41_setup" if key == "sonde" else f"{key}_setup", backend, raising=False)
    monkeypatch.setattr(dp, "cached_which", lambda name: name if name in ("sox", "rtl_fm") else None)
    monkeypatch.setattr(dp.shutil, "which", lambda name: dp.cached_which(name))
    monkeypatch.setattr(dialogs, "confirm", Mock(return_value=True))
    dp.clear_tool_cache()
    panel, _, deactivate = dp.build_panel(SimpleNamespace())
    monkeypatch.setattr(dp, "make_adapter", Mock(side_effect=AssertionError("unexpected receiver")))
    card = next(c for c in panel.cards if c.spec.key == key)
    try:
        yield panel, card, backend, deactivate
    finally:
        if not sip.isdeleted(panel):
            close_widget(panel)
        dp.clear_tool_cache()


def test_a_stand_in_setup_module_never_becomes_a_sibling_modules_helper(ui):
    """Whichever test runs first in a process, the real decoder modules keep the real shared helpers."""
    for module in (acars_setup, ais_setup, vdl2_setup):
        assert module.common is hfdl_setup and callable(module.common.find_decoder), module.__name__
    panel, card, backend, _ = ui
    assert card.spec.key in ("sonde", "hfdl", "vdl2", "acars", "ais")
    for other in panel.cards:                                     # every other card can still be refreshed
        other.refresh()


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
        backend.local_binary.return_value = "/fixture/" + card.spec.tools[-1]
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
    if card.spec.key == "sonde":
        assert "Set up Radiosondes?" in dialogs.confirm.call_args.args[1]
    if card.spec.key == "vdl2":
        assert dialogs.confirm.call_args.args[2] == "Review VDL Mode 2 setup"
        assert "Download and build dumpvdl2?" in dialogs.confirm.call_args.args[1]
    if card.spec.key == "acars":
        assert dialogs.confirm.call_args.args[2] == "Review ACARS setup"
        assert "Download and build acarsdec?" in dialogs.confirm.call_args.args[1]
    if card.spec.key == "ais":
        assert dialogs.confirm.call_args.args[2] == "Review AIS setup"
        assert "Download and build AIS-catcher?" in dialogs.confirm.call_args.args[1]
    backend.install.assert_called_once_with(command)
    assert backend.install.call_args.args[0] is command
    assert card.ready and card.btn.isEnabled() and card.btn.text() == "Start"
    assert "ready" in card.state.text()
    assert dp.decoder_status(card.spec, lambda t: t if t in ("sox", "rtl_fm") else None) == (True, [])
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
        pending.pop()(OSError("install error") if failure == "install" else "/fixture/" + card.spec.tools[-1])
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


@pytest.mark.parametrize("absent", [("rtl_fm",), ("sox",), ("rtl_fm", "sox")])
def test_local_rs41_still_requires_support_tools(monkeypatch, absent):
    backend = SimpleNamespace(local_binary=Mock(return_value="/fixture/rs41mod"))
    monkeypatch.setattr(ops_agent, "rs41_setup", backend, raising=False)
    monkeypatch.setattr(dp, "cached_which", lambda name: None if name in (*absent, "rs41mod") else name)
    monkeypatch.setattr(dp.shutil, "which", lambda name: dp.cached_which(name))
    monkeypatch.setattr(dialogs, "confirm", Mock(return_value=True))
    pending = []
    monkeypatch.setattr(media, "in_background", lambda work, done: pending.append((work, done)))
    backend.preview = Mock()
    dp.clear_tool_cache()
    page, _, _ = dp.build_panel(SimpleNamespace())
    try:
        card = next(c for c in page.cards if c.spec.key == "sonde")
        assert not card.ready and card.missing == list(absent)
        assert card.btn.isEnabled() and card.btn.text() == "Set up"
        card.btn.click()
        work, done = pending.pop()
        assert work is backend.preview
        done(("Only support packages needed", ["reviewed"]))
        assert "Set up Radiosondes?" in dialogs.confirm.call_args.args[1]
        pending.pop()[1]("/fixture/rs41mod")
        assert not card.ready and card.btn.text() == "Set up"
        assert all(name in card.state.text() for name in absent)
        monkeypatch.setattr(dp, "cached_which", lambda name: name if name != "rs41mod" else None)
        page.rescan()
        assert card.ready and card.btn.text() == "Start"
    finally:
        close_widget(page)
        dp.clear_tool_cache()


def test_repair_only_for_idle_local_decoder(ui, monkeypatch):
    panel, card, backend, _ = ui
    if card.spec.key == "sonde":
        assert card.repair is None
        return
    assert card.repair.isHidden()
    tool = dp.SOURCE_SETUPS[card.spec.key][1]
    system = {}
    monkeypatch.setattr(dp, "cached_which", system.get)
    monkeypatch.setattr(dp.shutil, "which", system.get)
    monkeypatch.setattr(media, "in_background", lambda work, done: done(work()))
    backend.local_binary.return_value = "/fixture/" + tool
    panel.rescan()
    assert card.btn.text() == "Start" and card.btn.isEnabled() and not card.repair.isHidden()
    running = Mock(return_value=True)
    monkeypatch.setattr(card, "running", running)
    card.refresh()
    assert card.repair.isHidden() and card.btn.text() == "Stop"
    running.return_value = False
    card.refresh()
    dialogs.confirm.return_value = False
    card.repair.click()
    assert dialogs.confirm.call_args.kwargs["default"] == "no"
    assert "Repair or update" in dialogs.confirm.call_args.args[1]
    assert card.btn.isEnabled() and not card.repair.isHidden()
    backend.install.assert_not_called()
    dialogs.confirm.return_value = True
    card.repair.click()
    backend.install.assert_called_once_with([])
    assert card.btn.isEnabled() and card.btn.text() == "Start"

    def changed(*args, **kwargs):
        system[tool] = "/usr/bin/" + tool
        return True

    dialogs.confirm.side_effect = changed
    card.repair.click()
    backend.install.assert_called_once()
    assert card.repair.isHidden() and card.btn.text() == "Start"
    dp.make_adapter.assert_not_called()


@pytest.mark.parametrize("when", ["before", "approval"])
def test_setup_cannot_replace_a_newly_available_decoder(ui, monkeypatch, when):
    _, card, backend, _ = ui
    tool = dp.SOURCE_SETUPS[card.spec.key][1]
    system = {"sox": "sox", "rtl_fm": "rtl_fm"}
    monkeypatch.setattr(dp, "cached_which", system.get)
    monkeypatch.setattr(dp.shutil, "which", system.get)
    monkeypatch.setattr(media, "in_background", lambda work, done: done(work()))

    def appeared(*args, **kwargs):
        if when == "before":
            system[tool] = "/usr/bin/" + tool
        else:
            backend.local_binary.return_value = "/fixture/" + tool
        return True

    if when == "before":
        appeared()
    dialogs.confirm.side_effect = appeared
    assert card.btn.text() == "Set up"
    card.btn.click()
    backend.install.assert_not_called()
    assert backend.preview.call_count == int(when == "approval")
    assert card.ready and card.btn.isEnabled() and card.btn.text() == "Start"
    assert not card.setup_busy
    dp.make_adapter.assert_not_called()
