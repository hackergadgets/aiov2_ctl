"""Synthetic replies only. Never show the page or start polling."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import phone_charge
from ops_gui import power_tools as pt


@pytest.fixture(autouse=True)
def no_usb(monkeypatch):
    monkeypatch.setattr(phone_charge.Charger, "read_state", lambda self: {})
    monkeypatch.setattr(phone_charge.Charger, "phones", lambda self: [])


@pytest.fixture
def page(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    monkeypatch.setattr(pt, "read_tether", lambda: ("", "", False))
    panel = pt.build_panel(SimpleNamespace(settings={}))
    panel.run = Mock()
    yield panel
    panel.run.assert_not_called()
    panel.deleteLater()


REPORT = '{"battery":{"present":true,"percent":71,"charger_online":true},"findings":["old"]}'
AUTO = '{"source":"battery","profile":{"name":"balanced"},"rule":{"enabled":true}}'


@pytest.mark.parametrize("code,words", [(1, "Error: timed out"), (1, REPORT), (0, "{bad")])
def test_report_failure_clears_grid_and_findings_then_recovers(page, code, words):
    page.on_done("report", 0, REPORT)
    assert "71%" in page.values["Battery"].text()
    page.on_done("report", code, words)
    assert page.values["Battery"].text() == page.values["Charger"].text() == "Reading unavailable"
    assert page.findings.count() == 0
    assert not page.too_old
    page.on_done("report", 0, REPORT)
    assert "71%" in page.values["Battery"].text()


def test_failed_source_breaks_pair_and_clears_profile(page):
    page.on_done("auto", 0, AUTO)
    assert page.profile_buttons["balanced"].isChecked()
    page.on_done("auto", 1, "Error: timed out")
    assert "unavailable" in page.source_label.text()
    assert "unavailable" in page.now_label.text()
    assert not page.profile_buttons["balanced"].isChecked()
    assert not page.auto_switch.isEnabled()
    page.on_done("report", 0, REPORT)
    assert not page.auto_switch.isEnabled()
    page.on_done("auto", 0, AUTO)
    assert page.auto_switch.isEnabled()
    assert "On battery" in page.source_label.text()


def test_charge_threshold_unconfirmed_until_explicit_retry(page, monkeypatch):
    from ops_gui import data
    monkeypatch.setattr(data, "load_settings", lambda: {"other": 42})
    save = Mock(side_effect=[False, True])
    monkeypatch.setattr(data, "save_settings", save)
    old = page.below
    page.set_below(47)
    page.draw_phone()
    assert page.below == old
    assert "unconfirmed" in page.below_label.text()
    page.set_below(47)
    assert page.below == 47
    assert "unconfirmed" not in page.below_label.text()
    assert "47%" in page.below_label.text()
    assert "failed" not in page.status.text()
    save.assert_called_with({"other": 42, "iphone_charge_below": 47})


def test_charge_switch_failed_save_then_retry_is_visible(monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import data
    monkeypatch.setattr(pt, "read_tether", lambda: ("", "", False))
    monkeypatch.setattr(pt, "charge_status", lambda: "")
    monkeypatch.setattr(data, "load_settings", lambda: {"other": 1})
    save = Mock(side_effect=[False, True, OSError("private"), True])
    monkeypatch.setattr(data, "save_settings", save)
    key = "iphone_charge_control"
    win = SimpleNamespace(settings={key: False})

    def optimistic_setter(name, value):
        win.settings[name] = value
        data.save_settings(dict(data.load_settings(), **{name: value}))

    win.set_flag = optimistic_setter
    panel = pt.build_panel(win)
    try:
        switch = panel.phone_switches[key]
        switch.click()
        assert not switch.isChecked() and not win.settings[key]
        assert "unconfirmed" in panel.charge_label.text()
        switch.click()
        assert switch.isChecked() and win.settings[key]
        assert "selected" in panel.charge_label.text()
        save.assert_called_with({"other": 1, key: True})
        switch.click()
        assert switch.isChecked() and win.settings[key]
        assert "off unconfirmed" in panel.charge_label.text()
        assert "private" not in panel.charge_label.text()
        switch.click()
        assert not switch.isChecked() and not win.settings[key]
        win.settings[key] = True
        panel.draw_phone()
        assert switch.isChecked()
        win.settings[key] = False
        panel.draw_phone()
        assert not switch.isChecked()
    finally:
        panel.deleteLater()


def test_disabled_policy_shows_restore_failure_only_for_connected_phone(page, monkeypatch):
    phone = dict(name="1-1", bus=1, address=3, pid=0x12a8)
    key = phone_charge.Charger.device_key(phone)
    state = {key: "restore failed"}
    connected = [phone]
    monkeypatch.setattr(phone_charge.Charger, "read_state", lambda self: state)
    monkeypatch.setattr(phone_charge.Charger, "phones", lambda self: connected)
    page.draw_phone()
    assert "restore failed" in page.charge_label.text()
    assert key not in page.charge_label.text()
    connected.clear()
    page.draw_phone()
    assert page.charge_label.text() == "Charge policy off."
    connected.append(phone)
    state[key] = "on"
    page.draw_phone()
    assert page.charge_label.text() == "Charge policy off."
