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
    a.stop()
    a.start("4209.5")
    a.stop()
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


def test_lines_keep_the_newest_messages_when_history_is_long():
    a = dp.NavtexAdapter(FakeRunner(), upconverter_mhz=125.0)
    a.log.limit = 10000
    for i in range(dp.MAX_LINES * 2):
        a.log.add(navtex.NavtexMessage("O", "ABCD"[i // 100], "%02d" % (i % 100), text="msg %d" % i,
                                       complete=True, received=i))
    a.log.add(navtex.NavtexMessage("E", "E", "99", text="newest elsewhere", complete=True,
                                   received=dp.MAX_LINES * 2 - 1.5))    # second newest overall
    lines = a.lines()
    assert len(lines) <= dp.MAX_LINES
    assert any("newest elsewhere" in line for line in lines)


def test_success_status_shows_the_tuning_note_once():
    note = dp.navtex_tuning_note(518.0, 125.0)
    a = dp.NavtexAdapter(FakeRunner(ok=True, msg=note), upconverter_mhz=125.0)
    ok, status = a.start(518)
    assert ok and status.count(note) == 1


def _navtex_card():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])

    class W:
        theme = "dark"
    widget, on, off = dp.build_panel(W())
    return widget, next(c for c in widget.cards if c.spec.key == "navtex")


def test_channel_button_stays_truthful_while_running():
    widget, card = _navtex_card()
    card.adapter = dp.NavtexAdapter(FakeRunner(msg="Listening"), upconverter_mhz=125.0)
    card.adapter.start(518)
    card.navtex_freq = 518.0
    card.next_freq()
    card.tick()
    assert card.freq_btn.text() == "518 kHz"
    assert not card.freq_btn.isEnabled()
    card.adapter.stop()
    card.tick()
    assert card.freq_btn.isEnabled()
    card.next_freq()
    assert card.freq_btn.text() == "490 kHz"


def test_switching_after_failed_start_keeps_the_new_channel_note():
    widget, card = _navtex_card()
    note518 = dp.navtex_tuning_note(518.0, 0.0)
    card.adapter = dp.NavtexAdapter(FakeRunner(ok=False, msg=note518), upconverter_mhz=0.0)
    card.adapter.start(518)
    card.navtex_freq = 518.0
    card.next_freq()
    card.tick()
    assert card.freq_btn.text() == "490 kHz"
    assert card.state.text() == dp.navtex_tuning_note(490.0, 0.0) != note518


def test_490_weather_from_odd_sized_usb_audio_reads():
    import io
    from unittest.mock import Mock
    from tests.test_navtex import MESSAGE, bits_of, encode, fec_slots, fsk

    class Audio(io.BytesIO):
        def read(self, size):
            return super().read(777)

    signal = fsk(bits_of(fec_slots(encode(MESSAGE.replace("GE12", "UE12")))))
    proc = Mock()
    proc.stdout = Audio((signal * 20000).astype("<i2").tobytes())
    proc.poll.return_value = 0
    a = dp.NavtexAdapter(upconverter_mhz=125)
    a.runner._read(proc, navtex.NavtexDecoder(freq_khz=490))
    assert a.lines()[:2] == ["Cullercoats:", "  Weather forecast"]
    assert "UE12" in a.lines()[2] and "WIGHT: SW 5 TO 7." in a.lines()[2]


def test_no_preset_does_not_take_radio_from_another_user():
    runner = FakeRunner()
    a = dp.NavtexAdapter(runner, upconverter_mhz=0)
    spec = next(s for s in dp.DECODERS if s.key == "navtex")
    requests = []
    ok, msg = dp.start_decoder(a, spec, 490, which=lambda _: True, request=lambda: requests.append(True))
    assert not ok and "Ham It Up" in msg and "490 kHz" in msg
    assert not requests and not runner.calls


def test_previous_channel_keeps_its_label_and_full_text():
    a = dp.NavtexAdapter(FakeRunner(), upconverter_mhz=125)
    forecast = "WIND VARIABLE. " * 30 + "END OF FORECAST"
    a.log.add(navtex.NavtexMessage("U", "E", "01", 490, forecast, True, 1))
    a.log.add(navtex.NavtexMessage("G", "E", "02", 518, "FAIR", True, 2))
    assert a.lines()[2].startswith("    GE02 [518 kHz]")
    assert "UE01 [490 kHz]" in a.lines()[3] and a.lines()[3].endswith("END OF FORECAST")


def test_newest_forecast_stays_at_top_on_refresh():
    from PyQt6.QtWidgets import QApplication
    widget, card = _navtex_card()
    try:
        card.adapter = dp.NavtexAdapter(FakeRunner(), upconverter_mhz=125)
        card.box.show()
        widget.resize(640, 480)
        widget.show()
        for i in range(90):
            card.adapter.log.add(navtex.NavtexMessage("G", "E", "00", text="Forecast %d" % i,
                                                       complete=True, received=i))
        card.tick()
        QApplication.processEvents()
        bar = card.box.verticalScrollBar()
        assert bar.maximum() > 0
        bar.setValue(bar.maximum())
        card.adapter.log.add(navtex.NavtexMessage("U", "E", "00", 490, "Latest forecast", True, 100))
        card.tick()
        assert bar.value() == bar.minimum()
        assert "Latest forecast" in card.box.toPlainText().splitlines()[2]
    finally:
        widget.close()


def test_navtex_custom_offset_checks_channel_before_request():
    runner = FakeRunner()
    adapter = dp.NavtexAdapter(runner, upconverter_mhz=23.5)
    spec = next(s for s in dp.DECODERS if s.key == "navtex")
    requests = []

    def request():
        requests.append(True)
        adapter.upconverter_mhz = 1  # a preference change during handover must not change the checked offset

    ok, note = dp.start_decoder(adapter, spec, 490, which=lambda _: True, request=request)
    assert not ok and "490 kHz" in note and "Ham It Up" in note
    assert not requests and not runner.calls
    ok, note = dp.start_decoder(adapter, spec, 518, which=lambda _: True, request=request)
    assert ok and requests == [True] and runner.calls == [(518, 23.5)]
    assert "24.017 MHz" in note


def test_navtex_runner_checks_converted_frequency_before_conflicts(monkeypatch):
    from ops_agent import sensors433

    def unexpected(*args, **kwargs):
        raise AssertionError("unreachable channel must not query or start a receiver")

    monkeypatch.setattr(sensors433, "Rtl433Runner", unexpected)
    runner = navtex.NavtexRunner(navtex.NavtexLog(), popen=unexpected, run=unexpected)
    for offset in (23.51, 1800, float("inf"), float("nan")):
        ok, note = runner.start(490, offset)
        assert not ok and "Ham It Up" in note
    assert navtex.tuning_for(490, 23.511)[0] == 24000000
