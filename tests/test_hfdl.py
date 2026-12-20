import json
import os
import sys
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_agent import hfdl


def lpdu(freq=8942000, gs=7, icao="4CA123", flight="EIN105", lat=53.1, lon=-20.5, text="HELLO"):
    return json.dumps({"hfdl": {"t": {"sec": 1000, "usec": 0}, "freq": freq, "sig_level": -20.1,
        "noise_level": -40.0, "lpdu": {"src": {"type": "Aircraft", "id": 12},
        "dst": {"type": "Ground station", "id": gs}, "type": {"name": "Unnumbered data"},
        "ac_info": {"icao": icao}, "hfnpdu": {"type": {"name": "Performance data"}, "flight_id": flight,
        "pos": {"lat": lat, "lon": lon}, "acars": {"reg": ".EI-ABC", "label": "H1", "msg_text": text}}}}})


def squitter():
    return json.dumps({"hfdl": {"freq": 8942000, "spdu": {"src": {"type": "Ground station", "id": 7},
        "gs_status": [{"gs": {"id": 7, "name": "Shannon"}, "freqs": [{"freq": 8942.0}, {"freq": 11384.0}]}]}}})


def test_parse_lpdu():
    f = hfdl.parse_line(lpdu())
    assert f["freq_khz"] == 8942 and f["gs_id"] == 7 and f["icao"] == "4CA123"
    assert f["flight"] == "EIN105" and f["reg"] == "EI-ABC" and f["lat"] == 53.1 and f["text"] == "HELLO"


def test_parse_rejects_rubbish():
    assert hfdl.parse_line("not json") is None
    assert hfdl.parse_line('{"x": 1}') is None
    assert hfdl.parse_line("x" * (hfdl.MAX_LINE + 1)) is None


def test_upconverter_offset_shifts_back():
    assert hfdl.parse_line(lpdu(freq=133942000), offset_khz=125000)["freq_khz"] == 8942
    argv = hfdl.dumphfdl_command([8942, 8957], offset_khz=125000)
    assert "133942" in argv and "133957" in argv
    assert argv[argv.index("--centerfreq") + 1] == "133950"


def test_command_direct_sampling_and_gain():
    argv = hfdl.dumphfdl_command([8942], gain_db=30, direct_sampling=True)
    assert argv[0] == "dumphfdl" and "direct_samp=2" in argv and "30" in argv
    assert "decoded:json:file:path=-" in argv


def test_tracker_groups_counts_and_caps():
    t = hfdl.HfdlTracker(history_len=3, max_flights=2, max_messages=4)
    for i in range(5):
        t.add_line(lpdu(text=f"m{i}"), now=100 + i)
    rows = t.flight_rows(now=110)
    assert len(rows) == 1 and rows[0]["count"] == 5 and rows[0]["messages"] == 3
    assert len(t.messages) == 4
    t.add_line(lpdu(icao="AAA", flight="X1"), now=120)
    t.add_line(lpdu(icao="BBB", flight="X2"), now=121)
    assert len(t.flights) == 2 and "icao:4CA123" not in t.flights
    assert t.station_rows()[0][:3] == (7, "Shannon, Ireland", 7)
    assert t.positions()[0][2] == 53.1


def test_squitter_learns_frequencies():
    t = hfdl.HfdlTracker()
    t.add_line(squitter())
    assert t.station_frequencies(7) == (8942.0, 11384.0)
    assert hfdl.station_name(7, t.learned) == "Shannon"
    assert t.station_frequencies(3) == hfdl.GROUND_STATIONS[3][1]
    assert not t.flights


def test_age_out():
    t = hfdl.HfdlTracker(age_out_s=10)
    t.add_line(lpdu(), now=0)
    t.age_out(now=20)
    assert not t.flights


def test_presets_fit_span():
    for _label, freqs in hfdl.PRESETS:
        assert hfdl.fits_span(freqs)
    assert not hfdl.fits_span([3000, 9000])


def test_runner_missing_binary_and_busy(monkeypatch):
    monkeypatch.setattr(hfdl.shutil, "which", lambda name: "/fake/" + name)
    t = hfdl.HfdlTracker()
    run = mock.Mock(return_value=mock.Mock(stdout=""))
    popen = mock.Mock(side_effect=FileNotFoundError)
    r = hfdl.HfdlRunner(t, popen=popen, run=run)
    with mock.patch.object(r._helper, "_take_lock", return_value=True), \
         mock.patch("ops_agent.sdr.load_rf_gain", return_value=("auto", 0)), \
         mock.patch("ops_agent.sdr.load_ppm", return_value=0):
        ok, msg = r.start([8942])
    assert not ok and "dumphfdl not found" in msg
    run.return_value = mock.Mock(stdout="readsb\n")
    ok, msg = r.start([8942])
    assert not ok and "readsb" in msg
    ok, msg = r.start([3000, 9000])
    assert not ok and "kHz" in msg


def test_clean_exit_releases_lock():
    import io
    r = hfdl.HfdlRunner(hfdl.HfdlTracker())
    proc = mock.Mock()
    proc.stdout = io.StringIO("")        # immediate EOF then a clean exit code
    proc.poll.return_value = 0
    r.proc = proc
    r._helper.lock_fd = 99
    with mock.patch.object(r._helper, "_drop_lock") as drop:
        r._read()
    drop.assert_called_once()            # the dongle lock is freed even on a clean exit


def test_upconverter_preserves_advertised_ground_channels():
    frame = hfdl.parse_line(squitter(), offset_khz=125000)
    assert frame["gs_freqs"][7]["freqs"] == [8942, 11384]


def test_runner_prefers_path_then_local_binary(monkeypatch):
    from ops_agent import hfdl_setup
    local = mock.Mock(return_value="/private build/dumphfdl")
    monkeypatch.setattr(hfdl_setup, "local_binary", local)
    monkeypatch.setattr("ops_agent.sdr.load_rf_gain", lambda: ("auto", 0))
    monkeypatch.setattr("ops_agent.sdr.load_ppm", lambda: 0)
    popen = mock.Mock(side_effect=FileNotFoundError)
    runner = hfdl.HfdlRunner(hfdl.HfdlTracker(), popen=popen)
    runner._helper = mock.Mock()
    runner._helper._conflicts.return_value = []
    monkeypatch.setattr(hfdl.shutil, "which", lambda name: "/system/" + name)
    runner.start([8942])
    assert popen.call_args.args[0][0] == "/system/dumphfdl"
    local.assert_not_called()
    monkeypatch.setattr(hfdl.shutil, "which", lambda name: None)
    runner.start([8942])
    assert popen.call_args.args[0][0] == local.return_value
    assert runner._helper._drop_lock.call_count == 2
    local.return_value = None
    assert not runner.start([8942])[0]
    assert runner._helper._take_lock.call_count == popen.call_count == 2
