"""SDR decoder suggestions and navigation use the existing decoder card lifecycle."""
from types import SimpleNamespace

import pytest

from ops_gui import decoders_panel as dp, sdr_panel as sp


@pytest.mark.parametrize("mhz, mode, expected", [
    (161.975, "NFM", "ais"), (162.025, "NFM", "ais"),
    (162.550, "NFM", "same"), (144.800, "NFM", "aprs"),
    (433.92, "NFM", "sensors"), (868.3, "NFM", "sensors"),
    (1090, "AM", "adsb"), (225.648, "NFM", "dab"),
    (0.518, "USB", "navtex"), (8.942, "USB", "hfdl"),
    (98.0, "WFM", "rds"), (7.030, "CW", "morse"),
    (145.5, "NFM", None), (None, "WFM", None),
])
def test_decoder_suggestions(mhz, mode, expected):
    assert sp.decoder_for_frequency(mhz, mode) == expected


def test_menu_contains_each_decoder_once_and_prioritises_suggestion():
    choices = sp.decoder_choices("ais")
    keys = [key for key, _ in choices]
    assert keys[0] == "ais"
    assert len(keys) == len(set(keys))
    assert set(keys) == {"rds", "morse"} | {spec.key for spec in dp.DECODERS + dp.EXTRAS}


def test_handoff_reveals_tab_then_focuses_card():
    events = []

    class Window:
        names = ["SDR"]
        pages = {"Decoders": SimpleNamespace(
            focus_decoder=lambda key: events.append(("focus", key)) or True)}
        current = "SDR"

        def set_flag(self, key, value):
            events.append((key, value))
            self.names.append("Decoders")

        def goto(self, index):
            self.current = self.names[index]
            events.append(("goto", self.current))

        def current_name(self):
            return self.current

    win = Window()
    assert sp.open_decoder(win, "ais")
    assert events == [("decoders_tab", True), ("goto", "Decoders"), ("focus", "ais")]
