"""NAVTEX through the upconverter (#458): channel choice, tuning note and grouped messages."""
from ops_agent import navtex
from ops_gui import decoders_panel as dp


class FakeRunner:
    def __init__(self, ok=True, msg="Listening"):
        self.calls = []
        self.ok, self.msg = ok, msg
        self.on = False

    def start(self, freq_khz=518.0, upconverter_mhz=None):
        self.calls.append((freq_khz, upconverter_mhz))
        self.on = self.ok
        return self.ok, self.msg

    def stop(self):
        self.on = False

    def running(self):
        return self.on


def test_start_490_passes_490_to_the_runner():
    runner = FakeRunner()
    a = dp.NavtexAdapter(runner, upconverter_mhz=125.0)
    ok, status = a.start(490)
    assert ok and runner.calls == [(490.0, 125.0)]
    assert a.freq_khz == 490.0
    assert "+125 MHz upconverter" in status and "490 kHz" in status


def test_start_defaults_to_518_and_rejects_other_channels():
    runner = FakeRunner()
    a = dp.NavtexAdapter(runner, upconverter_mhz=125.0)
    a.start()
    a.start("4209.5")
    a.start("junk")
    assert [c[0] for c in runner.calls] == [518.0, 518.0, 518.0]


def test_no_upconverter_status_names_the_preset_once():
    note = navtex.tuning_for(518.0, 0.0)[1]
    a = dp.NavtexAdapter(FakeRunner(ok=False, msg=note), upconverter_mhz=0.0)
    ok, status = a.start(518)
    assert not ok and status == note
    assert "Ham It Up" in dp.navtex_tuning_note(490.0, 0.0)


def test_lines_are_grouped_by_station_then_subject():
    a = dp.NavtexAdapter(FakeRunner(), upconverter_mhz=125.0)
    add = a.log.add
    add(navtex.NavtexMessage("O", "A", "01", text="gale warning", complete=True, received=1))
    add(navtex.NavtexMessage("E", "E", "02", text="forecast", complete=True, received=2))
    add(navtex.NavtexMessage("O", "E", "03", text="fair", received=3))
    add(navtex.NavtexMessage("O", "A", "04", text="buoy adrift", complete=True, received=4))
    lines = a.lines()
    o, e = navtex.station_name("O"), navtex.station_name("E")
    nav, wx = navtex.subject_name("A"), navtex.subject_name("E")
    assert lines == [
        "%s:" % o,
        "  %s" % nav, "    OA04: buoy adrift", "    OA01: gale warning",
        "  %s" % wx, "    OE03 (part): fair",
        "%s:" % e,
        "  %s" % wx, "    EE02: forecast",
    ]
