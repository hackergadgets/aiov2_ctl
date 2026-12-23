"""Tests for the headless SDR CLI (#512): argument parsing, output formatting and the main dispatch,
all with the receiver engine faked, so no screen and no dongle are needed."""
import json

import pytest

from ops_agent import cli_sdr
from ops_agent.cli_sdr import CliError


# ---- argument parsing ----------------------------------------------------------------------------

def test_parse_record_defaults_to_iq():
    opts = cli_sdr.parse_record(["--mhz", "145.5"])
    assert opts == {"kind": "iq", "mhz": 145.5,
                    "seconds": cli_sdr.RECORD_DEFAULT_SECONDS, "json": False}


def test_parse_record_audio_seconds_and_json():
    opts = cli_sdr.parse_record(["--audio", "--mhz", "98.8", "--seconds", "5", "--json"])
    assert opts == {"kind": "audio", "mhz": 98.8, "seconds": 5.0, "json": True}


def test_parse_record_rejects_both_kinds():
    with pytest.raises(CliError):
        cli_sdr.parse_record(["--iq", "--audio", "--mhz", "100"])


def test_parse_record_needs_mhz():
    with pytest.raises(CliError):
        cli_sdr.parse_record(["--iq"])


def test_parse_record_rejects_junk():
    with pytest.raises(CliError):
        cli_sdr.parse_record(["--mhz", "100", "--wat"])


def test_parse_record_missing_mhz_value():
    with pytest.raises(CliError):
        cli_sdr.parse_record(["--mhz"])


def test_parse_calibrate_default_frequency():
    assert cli_sdr.parse_calibrate([]) == {"mhz": cli_sdr.FM_DEFAULT_MHZ, "json": False}


def test_parse_calibrate_with_station():
    assert cli_sdr.parse_calibrate(["--mhz", "100.6", "--json"]) == {"mhz": 100.6, "json": True}


def test_parse_fm_needs_mhz():
    with pytest.raises(CliError):
        cli_sdr.parse_fm([])


def test_parse_fm_seconds():
    assert cli_sdr.parse_fm(["--mhz", "88.1", "--seconds", "20"]) == \
        {"mhz": 88.1, "seconds": 20.0, "json": False}


@pytest.mark.parametrize("bad", ["0", "nope", "-5", "9000"])
def test_bad_frequency_rejected(bad):
    with pytest.raises(CliError):
        cli_sdr.parse_fm(["--mhz", bad])


@pytest.mark.parametrize("bad", ["0", "-1", "nope", "99999"])
def test_bad_seconds_rejected(bad):
    with pytest.raises(CliError):
        cli_sdr.parse_fm(["--mhz", "88.1", "--seconds", bad])


# ---- output formatting ---------------------------------------------------------------------------

def test_format_record():
    text = cli_sdr.format_record({"kind": "iq", "mhz": 145.5, "seconds": 10.0, "path": "/r/a.cu8"})
    assert "I/Q at 145.5 MHz" in text and "/r/a.cu8" in text


def test_format_calibrate_with_pilot():
    text = cli_sdr.format_calibrate({"mhz": 98.0, "old_ppm": 12, "new_ppm": 15,
                                     "measured": 3.0, "measured_hz": 19002.0, "snr_db": 22.0})
    assert "12 to 15" in text


def test_format_calibrate_no_pilot():
    text = cli_sdr.format_calibrate({"mhz": 98.0, "old_ppm": 12, "measured": None})
    assert "No clear FM pilot" in text and "12" in text


def test_format_fm():
    text = cli_sdr.format_fm({"mhz": 98.8, "station": "Radio 1", "radiotext": "Now playing",
                              "signal_db": 23.4, "seconds": 15.0})
    assert "98.8 MHz" in text and "Radio 1" in text and "signal 23 dB" in text


def test_no_em_or_en_dashes_in_output():
    # British English house style: colons and semicolons, never em or en dashes, in user-facing text.
    samples = [
        cli_sdr.format_record({"kind": "audio", "mhz": 98.8, "seconds": 5.0, "path": "/r/a.wav"}),
        cli_sdr.format_calibrate({"mhz": 98.0, "old_ppm": 1, "new_ppm": 2, "measured": 1.0,
                                  "measured_hz": 19001.0, "snr_db": 20.0}),
        cli_sdr.format_fm({"mhz": 88.1, "station": "R2", "radiotext": "Now playing",
                           "signal_db": 10.0, "seconds": 15.0}),
    ]
    for text in samples:
        assert "—" not in text and "–" not in text


# ---- a fake engine and the main dispatch ---------------------------------------------------------

class _FakeProc:
    def poll(self):
        return None  # still running


class FakeEngine:
    def __init__(self, active=True, audio_ok=True):
        self.active = active
        self.status_reason = "no RTL-SDR device available" if not active else "ready"
        self.last_error = None
        self.audio_error = None if audio_ok else "paplay not found (install pulseaudio-utils)"
        self._audio_ok = audio_ok
        self.audio_enabled = False
        self.panadapter_proc = None
        self.rtlsdr_device = None
        self.sample_rate = 2400000
        self.freq_correction_ppm = 12
        self.signal_db = 23.4
        self.freq_mhz = 0.0
        self.calls = []

    def start_scan(self, mhz, recenter=False, force=False):
        self.freq_mhz = mhz
        self.panadapter_proc = _FakeProc()
        self.calls.append(("start_scan", mhz))
        return True

    def set_modulation(self, mode, if_bw_khz=None):
        self.calls.append(("set_modulation", mode))

    def start_audio(self, mhz=None):
        self.audio_enabled = self._audio_ok

    def start_audio_recording(self, folder=None):
        return "/rec/audio.wav"

    def start_iq_recording(self, folder=None):
        return "/rec/iq.cu8"

    def stop_audio_recording(self):
        return "/rec/audio.wav"

    def stop_iq_recording(self):
        return "/rec/iq.cu8"

    def read_panadapter(self):
        self.calls.append(("read",))

    def rds_state(self):
        return {"ps": "BBC R2", "radiotext": "Now playing", "stereo": True}

    def shutdown(self):
        self.calls.append(("shutdown",))


def _fast_clock():
    """A monotonic clock driven forward by the matching sleep, so _pump always terminates."""
    t = {"now": 0.0}
    return (lambda: t["now"]), (lambda dt: t.__setitem__("now", t["now"] + dt))


def _run(argv, engine, capsys):
    clock, sleep = _fast_clock()
    code = cli_sdr.main(argv, make_engine=lambda: engine, sleep=sleep, clock=clock)
    return code, capsys.readouterr().out


def test_main_record_iq(capsys):
    engine = FakeEngine()
    code, out = _run(["--record", "--iq", "--mhz", "145.5", "--seconds", "1"], engine, capsys)
    assert code == 0 and "/rec/iq.cu8" in out
    assert ("shutdown",) in engine.calls and ("read",) in engine.calls


def test_main_record_json(capsys):
    engine = FakeEngine()
    code, out = _run(["--record", "--iq", "--mhz", "145.5", "--seconds", "1", "--json"], engine, capsys)
    assert code == 0
    data = json.loads(out)
    assert data["path"] == "/rec/iq.cu8" and data["kind"] == "iq" and data["mhz"] == 145.5


def test_main_record_audio_fails_closed_without_paplay(capsys):
    engine = FakeEngine(audio_ok=False)
    code, out = _run(["--record", "--audio", "--mhz", "98.8", "--seconds", "1"], engine, capsys)
    assert code == 1 and "paplay" in out
    assert ("shutdown",) in engine.calls  # the dongle is always released


def test_main_fails_closed_when_no_device(capsys):
    engine = FakeEngine(active=False)
    code, out = _run(["--record", "--iq", "--mhz", "145.5"], engine, capsys)
    assert code == 1 and "no RTL-SDR device" in out


def test_main_fails_closed_when_dongle_busy(capsys):
    engine = FakeEngine()

    def busy(mhz, recenter=False, force=False):
        engine.last_error = "Busy: another SDR screen has the dongle"
        engine.panadapter_proc = None  # the lock was not taken
        return True

    engine.start_scan = busy
    code, out = _run(["--record", "--iq", "--mhz", "145.5"], engine, capsys)
    assert code == 1 and "Busy" in out


def test_main_fm(capsys):
    engine = FakeEngine()
    code, out = _run(["--fm", "--mhz", "98.8", "--seconds", "1"], engine, capsys)
    assert code == 0 and "BBC R2" in out and "98.8 MHz" in out


def test_main_fm_json(capsys):
    engine = FakeEngine()
    code, out = _run(["--fm", "--mhz", "98.8", "--seconds", "1", "--json"], engine, capsys)
    data = json.loads(out)
    assert data["station"] == "BBC R2" and data["signal_db"] == 23.4


def test_main_calibrate(capsys, monkeypatch, tmp_path):
    from ops_agent import ppm, recorder
    engine = FakeEngine()

    class FakeStore:
        def __init__(self, *a, **k):
            self.saved = None

        def get(self, serial):
            return 12

        def set(self, serial, value, source="manual", now=None):
            self.saved = (serial, value, source)
            return True

    monkeypatch.setattr(ppm, "PpmStore", FakeStore)
    monkeypatch.setattr(recorder, "read_iq", lambda path, sample_rate=None: [0j] * 8)
    monkeypatch.setattr(ppm, "pilot_error_from_iq", lambda iq, rate: (3.0, 19002.0, 22.0))

    code, out = _run(["--calibrate", "--mhz", "98.0"], engine, capsys)
    assert code == 0 and "12 to 15" in out  # 12 + 3 = 15


def test_main_calibrate_no_pilot(capsys, monkeypatch):
    from ops_agent import ppm, recorder
    engine = FakeEngine()

    class FakeStore:
        def get(self, serial):
            return 7

        def set(self, *a, **k):  # must not be called when nothing was measured
            raise AssertionError("ppm must not be stored without a pilot")

    monkeypatch.setattr(ppm, "PpmStore", FakeStore)
    monkeypatch.setattr(recorder, "read_iq", lambda path, sample_rate=None: [0j] * 8)
    monkeypatch.setattr(ppm, "pilot_error_from_iq", lambda iq, rate: None)

    code, out = _run(["--calibrate"], engine, capsys)
    assert code == 0 and "No clear FM pilot" in out


def test_main_unknown_mode(capsys):
    code, out = _run(["--wat"], FakeEngine(), capsys)
    assert code == 2 and "usage" in out


def test_cli_and_engine_agree_on_device_key(monkeypatch):
    from ops_agent import cli_sdr, sdr
    monkeypatch.setenv("RTLSDR_DEVICE", "00000042")
    engine = sdr.SDR.__new__(sdr.SDR)
    engine.rtlsdr_device = "1"
    assert cli_sdr._ppm_serial(engine) == engine.ppm_device_key() == "00000042"
    monkeypatch.delenv("RTLSDR_DEVICE")
    assert cli_sdr._ppm_serial(engine) == engine.ppm_device_key() == "1"


def test_the_commands_fit_the_real_receiver():
    """Every other test here uses a stand-in, which hid that the real class was named differently."""
    from ops_agent import fmradio
    from ops_agent.sdr import SDR
    engine = cli_sdr._make_engine()
    assert type(engine) is SDR and engine.rds_enabled is False
    for name in ("start_scan", "set_modulation", "start_audio", "start_audio_recording", "stop_audio_recording",
                 "start_iq_recording", "stop_iq_recording", "read_panadapter", "shutdown"):
        assert callable(getattr(engine, name)), name
    for name in ("active", "audio_enabled", "audio_error", "recording_error", "panadapter_proc", "last_error",
                 "sample_rate", "freq_correction_ppm"):
        assert hasattr(engine, name), name
    radio = fmradio.FmRadio(engine)
    assert radio.signal_db() is None
    engine.spectrum, engine.s_meter_db = [0.0] * 10, 21.0
    assert radio.signal_db() == 21.0
