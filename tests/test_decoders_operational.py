"""The Decoders tab as the operational home for the receive-only decoders (#502)."""
import os

from ops_gui import decoders_panel as dp


def test_same_is_listed_and_every_runnable_key_has_a_spec():
    keys = {s.key for s in dp.DECODERS} | {s.key for s in dp.EXTRAS}
    assert "same" in keys and set(dp.RUNNABLE) <= keys and {"subghz", "remotes"} <= keys


def test_start_fails_closed_when_tool_missing():
    spec = next(s for s in dp.DECODERS if s.key == "navtex")

    class A:
        started = False

        def start(self, arg=None):
            A.started = True
            return True, "x"
    ok, msg = dp.start_decoder(A(), spec, which=lambda n: None)
    assert not ok and "rtl_fm" in msg and not A.started


def test_runner_adapter_collects_and_fails_closed():
    class Busy:
        def start(self):
            return False, "Busy: another screen has the dongle"

        def stop(self):
            pass

        def running(self):
            return False
    a = dp.RunnerAdapter(Busy())
    assert a.start() == (False, "Busy: another screen has the dongle")
    a.on_line("hello\n")
    assert a.lines() == ["hello"]


def test_sensor_line_words():
    line = '{"time":"x","model":"Acurite","id":7,"temperature_C":12.5}'
    assert dp.sensor_line(line).startswith("Acurite 7: temperature C 12.5")
    assert dp.sensor_line("not json") is None


def test_adsb_fails_closed_without_readsb_and_gives_positions():
    def missing(p):
        raise OSError
    a = dp.AdsbAdapter(path="/nope", read=missing)
    ok, msg = a.start()
    assert not ok and "readsb" in msg and not a.running()
    doc = '{"aircraft":[{"hex":"abc123","flight":"BAW1 ","lat":53.4,"lon":-1.5,"alt_baro":3000}]}'
    a = dp.AdsbAdapter(path="x", read=lambda p: doc)
    assert a.start()[0] and a.positions() == [("abc123", "BAW1", 53.4, -1.5)]


def test_remotes_reads_saved_captures():
    a = dp.RemotesAdapter(listing=lambda: [{"file": "a.json"}], read=lambda n: {"rows": []})
    ok, msg = a.start()
    assert ok and "0 of 1" in msg


def test_subghz_survey_refuses_when_lock_busy():
    from ops_agent import subghz_survey
    ok, msg, recs = subghz_survey.run_survey_locked(lock=lambda: False, runner=lambda c, t: 1 / 0)
    assert not ok and recs == [] and "Busy" in msg


def test_same_runner_fails_closed_on_missing_rtl_fm(tmp_path, monkeypatch):
    from ops_agent import same, sensors433
    monkeypatch.setattr(sensors433, "_lock_path", lambda: str(tmp_path / "lock"))

    def popen(*a, **k):
        raise FileNotFoundError

    class R:
        stdout = ""
    r = same.SameRunner(popen=popen, run=lambda *a, **k: R())
    ok, msg = r.start()
    assert not ok and "rtl_fm" in msg and r.lock_fd is None
    assert same.rtl_fm_command(162.55)[:5] == ["rtl_fm", "-M", "fm", "-f", "162550000"]


def test_panel_builds_in_both_skins():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])

    class W:
        theme = "dark"
    w = W()
    widget, on, off = dp.build_panel(w)
    on()
    w.theme = "light"
    widget.recolour()
    assert widget.positions() == {}
    off()
