"""The readings card on the real page, with every row a report can have."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from ops_gui import power_tools as pt


def test_the_rp1_row_shows_only_on_a_board_that_has_one(offline_layout):
    page = pt.build_panel(SimpleNamespace(settings={}, activity=Mock()))
    for celsius in (56.6, None, 57.0):
        page.report = {"temperature_c": 44.0, "rp1_temperature_c": celsius, "findings": []}
        page.draw_report()
        shown = {label for label in page.values if not page.values[label].isHidden()}
        assert shown == set(dict(pt.reading_rows(page.report)))
        assert ("RP1 chip temperature" in shown) == (celsius is not None)
        assert page.values["Memory free"].text() == pt.NA and page.values["Temperature"].text() == "44.0 C"
    assert page.values["RP1 chip temperature"].text() == "57.0 C"
