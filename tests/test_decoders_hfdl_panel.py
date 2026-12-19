"""HfdlAdapter tuning: upconverter offset, direct-sampling fallback and band presets."""
from ops_agent import hfdl, sdr
from ops_gui import decoders_panel as dp


class FakeRunner:
    def __init__(self, result=(True, "Listening on 8942 kHz")):
        self.calls = []
        self.result = result
        self.on = False

    def start(self, freqs, offset_khz=0, direct_sampling=False):
        self.calls.append((tuple(freqs), offset_khz, direct_sampling))
        self.on = self.result[0]
        return self.result

    def stop(self):
        self.on = False

    def running(self):
        return self.on


def test_upconverter_offset_reaches_runner(monkeypatch):
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 125.0)
    runner = FakeRunner()
    ok, msg = dp.HfdlAdapter(runner=runner).start()
    assert ok
    assert runner.calls == [(hfdl.PRESETS[0][1], 125000, False)]
    assert "upconverter +125 MHz" in msg


def test_no_upconverter_falls_back_to_direct_sampling(monkeypatch):
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 0.0)
    runner = FakeRunner()
    adapter = dp.HfdlAdapter(runner=runner)
    ok, msg = adapter.start()
    assert ok and runner.calls == [(hfdl.PRESETS[0][1], 0, True)]
    assert "direct sampling" in msg and "upconverter" in msg
    assert adapter.status == msg


def test_failure_message_passes_through_unchanged(monkeypatch):
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 0.0)
    runner = FakeRunner((False, "Busy: another SDR screen has the dongle"))
    assert dp.HfdlAdapter(runner=runner).start() == (False, "Busy: another SDR screen has the dongle")


def test_runner_exception_is_reported(monkeypatch):
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 0.0)

    class Boom(FakeRunner):
        def start(self, *a, **kw):
            raise RuntimeError("bad")

    ok, msg = dp.HfdlAdapter(runner=Boom()).start()
    assert not ok and "bad" in msg


def test_preset_picked_by_index_or_label_and_bad_args_ignored(monkeypatch):
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 125.0)
    runner = FakeRunner()
    adapter = dp.HfdlAdapter(runner=runner)
    adapter.start(2)
    assert runner.calls[-1][0] == hfdl.PRESETS[2][1]
    adapter.start(hfdl.PRESETS[1][0])
    assert runner.calls[-1][0] == hfdl.PRESETS[1][1]
    for bad in (99, -1, True, "nope", None):
        adapter.start(bad)
        assert runner.calls[-1][0] == hfdl.PRESETS[1][1]


def test_hfdl_card_synthetic_messages_and_fix_time(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from types import SimpleNamespace
    monkeypatch.setattr(dp, "decoder_status", lambda *args: (True, []))
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 125)
    app = QApplication.instance() or QApplication([])
    panel, _, deactivate = dp.build_panel(SimpleNamespace(theme="dark"))
    try:
        card = next(c for c in panel.cards if c.spec.key == "hfdl")
        runner = FakeRunner()
        card.adapter = dp.HfdlAdapter(runner)
        card.band.setCurrentIndex(2)
        card.toggle()
        assert not card.band.isEnabled()
        assert runner.calls == [(hfdl.PRESETS[2][1], 125000, False)]
        tracker = card.adapter.tracker
        tracker.clock = lambda: 120
        tracker.add_line('{"hfdl":{"lpdu":{"flight_id":"TEST1","pos":{"lat":51,"lon":-2}}}}', now=100)
        tracker.add_line('{"hfdl":{"lpdu":{"flight_id":"TEST1","acars":{"msg_text":"TEST MESSAGE"}}}}', now=115)
        card.tick()
        assert "TEST1: TEST MESSAGE" in card.box.toPlainText()
        assert "51.00, -2.00" in card.box.toPlainText()
        assert dp.hfdl_track_reports(tracker.flight_rows(), 120)[0][2] == 100
        card.toggle()
        assert card.band.isEnabled()
    finally:
        deactivate()
        panel.close()
