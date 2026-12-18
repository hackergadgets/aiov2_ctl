import subprocess
import numpy as np
from ops_agent import ppm


def wfm_baseband(error_ppm, fs=240000.0, seconds=1.0):
    # the real sample clock runs at fs*(1+e); sampled pilot appears at 19000/(1+e) on the nominal axis
    n = int(fs * seconds)
    t = np.arange(n) / fs
    f = ppm.PILOT_HZ / (1 + error_ppm * 1e-6)
    rng = np.random.default_rng(1)
    return 0.1 * np.sin(2 * np.pi * f * t) + 0.3 * np.sin(2 * np.pi * 1000 * t) + 0.02 * rng.standard_normal(n)


def test_pilot_offset_recovered():
    for e in (-35.0, 0.0, 52.0):
        got, hz, snr = ppm.pilot_error_ppm(wfm_baseband(e), 240000.0)
        assert abs(got - e) < 3.0, (e, got)
        assert snr > 20


def test_pilot_via_iq():
    fs = 240000.0
    t = np.arange(int(fs)) / fs
    f = ppm.PILOT_HZ / (1 + 40e-6)
    msg = 0.1 * np.sin(2 * np.pi * f * t)
    phase = 2 * np.pi * 75000 * np.cumsum(msg) / fs
    got = ppm.pilot_error_from_iq(np.exp(1j * phase), fs)[0]
    assert abs(got - 40) < 3


def test_no_pilot():
    rng = np.random.default_rng(2)
    assert ppm.pilot_error_ppm(rng.standard_normal(240000), 240000.0) is None
    assert ppm.pilot_error_ppm(np.zeros(100), 240000.0) is None


def test_silence_and_nonfinite_rejected():
    # A full second of silence has no power: it must not read as a strong pilot (was +10638 ppm, 120 dB).
    assert ppm.pilot_error_ppm(np.zeros(48000), 240000.0) is None
    x = wfm_baseband(0.0)
    x[10] = np.inf
    assert ppm.pilot_error_ppm(x, 240000.0) is None
    x2 = wfm_baseband(0.0)
    x2[20] = np.nan
    assert ppm.pilot_error_ppm(x2, 240000.0) is None


KAL = """kal: Scanning for GSM-900 base stations.
GSM-900:
	chan: 37 (942.4MHz - 3.123kHz)	power: 52310.11
	chan: 62 (947.4MHz + 1.456kHz)	power: 71200.50
average		[min, max]	(range, stddev)
- 2.987kHz		[-3046, -2919]	(127, 28.1)
overruns: 0
average absolute error: -3.169 ppm
"""


def test_parse_kalibrate():
    p = ppm.parse_kalibrate(KAL)
    assert p["ppm"] == -3.169
    assert ppm.strongest_channel(p) == 62
    assert ppm.parse_kalibrate("")["ppm"] is None


def test_run_kalibrate_mocked():
    calls = []

    def runner(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, KAL, "")
    assert ppm.run_kalibrate(["-c", 37], runner=runner)["ppm"] == -3.169
    assert calls[0] == ["kal", "-c", "37"]

    def missing(argv, **kw):
        raise FileNotFoundError
    assert ppm.run_kalibrate(["-s", "GSM900"], runner=missing) is None


def test_store_and_start(tmp_path):
    path = str(tmp_path / "sub" / "ppm.json")
    s = ppm.PpmStore(path)
    assert s.set("00000001", 12.6, "pilot", now=5)
    assert ppm.PpmStore(path).get("00000001") == 13
    assert ppm.PpmStore(path).entries["00000001"]["source"] == "pilot"
    s.set("x", 9999)
    assert s.get("x") == ppm.MAX_PPM
    assert ppm.ppm_at_start("00000001", s, env={}) == 13
    assert ppm.ppm_at_start("other", s, fallback=4, env={}) == 4
    assert ppm.ppm_at_start("00000001", s, env={"RTLSDR_PPM": "-7"}) == -7
    (tmp_path / "bad.json").write_text("{not json")
    assert ppm.PpmStore(str(tmp_path / "bad.json")).entries == {}
