"""Synthetic replies only. Never show the page or start polling."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import power_tools as pt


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
