"""Tests for the DAB backend: channel table, mux.json and log parsing, station list, and the runner with a
mocked welle-cli. No dongle needed."""
import json
import os

import pytest

from ops_agent import dab

MUX = {
    "ensemble": {"label": {"label": "BBC National DAB", "shortlabel": "BBC DAB"}, "id": "0xce15"},
    "services": [
        {"sid": "0xc224", "label": {"label": "BBC Radio 4    "},
         "components": [{"ascty": "DAB+", "subchannel": {"bitrate": 80}}],
         "dls": {"label": "Now: The Archers"}, "mot": {"time": 1700000000, "lastchange": 1700000001}},
        {"sid": "0xc221", "label": {"label": "BBC Radio 1"}, "components": [{"ascty": "DAB"}]},
        {"sid": "0xe1c00098", "label": {"label": "EPG"}, "components": [{"transportmode": "packet data"}]},
        {"sid": "bogus!", "label": {"label": "Broken"}},
    ],
}


def test_channel_table():
    assert dab.channel_mhz("11d") == pytest.approx(222.064)
    assert dab.channel_mhz("12B") == pytest.approx(225.648)
    assert dab.channel_mhz("99Z") is None
    assert dab.nearest_channel(222.06) == "11D"
    assert dab.nearest_channel(100.0) is None
    assert len(dab.BAND_III) == 41
    assert all(c in dab.BAND_III for c in dab.UK_CHANNELS)


def test_sid_helpers():
    assert dab.parse_sid("0xC221") == 0xC221
    assert dab.parse_sid(5) == 5
    assert dab.parse_sid("zz") is None
    assert dab.sid_text(0xC221) == "0xC221"
    assert dab.sid_text(0xE1C00098) == "0xE1C00098"
    assert dab.clean_label("  Heart\x00 UK  ") == "Heart UK"


def test_parse_mux_json():
    label, eid, stations = dab.parse_mux_json(json.dumps(MUX), "12B")
    assert (label, eid) == ("BBC National DAB", 0xCE15)
    assert [s.label for s in stations] == ["BBC Radio 1", "BBC Radio 4"]
    r4 = stations[1]
    assert r4.codec == "DAB+" and r4.bitrate == 80 and r4.dls == "Now: The Archers" and r4.has_slide
    assert stations[0].codec == "DAB" and not stations[0].has_slide
    assert dab.parse_mux_json("not json", "12B") == ("", None, [])
    assert dab.parse_mux_json({}, "12B") == ("", None, [])


@pytest.mark.parametrize("line,expected", [
    ("DLS: Greatest Hits on Heart", ("dls", "Greatest Hits on Heart")),
    ("Ensemble: 'Digital One' (0xC1CE)", ("ensemble", ("Digital One", 0xC1CE))),
    ("FICDecoder: SId 0xC0B1: 'Classic FM'", ("service", (0xC0B1, "Classic FM"))),
    ("Service 'Absolute' (0xC1D9)", ("service", (0xC1D9, "Absolute"))),
    ("SNR: 12.5", ("snr", 12.5)),
    ("Audio: HE-AACv2 48 kHz", ("codec", "DAB+")),
    ("", None),
    ("random noise", None),
])
def test_parse_log_line(line, expected):
    assert dab.parse_log_line(line) == expected


def test_commands():
    assert dab.welle_scan_command("11d", 8000, 30) == ["welle-cli", "-c", "11D", "-w", "8000", "-g", "30.0"]
    assert dab.welle_play_command("12B", "BBC Radio 4") == ["welle-cli", "-c", "12B", "-p", "BBC Radio 4"]
    assert dab.dablin_play_command("12B", 0xC224) == ["dablin", "-d", "dab2eti", "-c", "12B", "-s", "0xC224"]
    assert dab.slide_url(7979, 0xC224) == "http://127.0.0.1:7979/slide/0xc224"
    assert dab.pick_tool(lambda n: None) is None
    assert dab.pick_tool(lambda n: n if n != "welle-cli" else None) == "dablin"
    assert dab.pick_tool(lambda n: n) == "welle-cli"


def test_station_list_merge_and_round_trip():
    sl = dab.StationList()
    sl.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    key = "12B|0xC224"
    assert sl.get(key).dls_history[-1] == "Now: The Archers"
    again = dab.parse_mux_json(MUX, "12B")
    again[2][1].dls = ""
    sl.merge("12B", *again)
    assert sl.get(key).dls == "Now: The Archers"
    assert len(sl.rows()) == 2
    copy = dab.StationList()
    copy.load_json(sl.to_json())
    assert [r["key"] for r in copy.rows()] == [r["key"] for r in sl.rows()]
    assert copy.ensembles["12B"][0] == "BBC National DAB"
    copy.load_json("nope")
    sl.clear_channel("12B")
    assert sl.rows() == []


class FakeProc:
    def __init__(self, stdout=(), stderr=(), code=None):
        self.stdout, self.stderr = iter(stdout), iter(stderr)
        self.code = code
        self.stdin = None
        self.pid = 1

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15

    def kill(self):
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Ps:
    def __init__(self, out=""):
        self.stdout = out


@pytest.fixture(autouse=True)
def lock_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))


def make_runner(fetch, procs, ps=""):
    clock = Clock()
    calls = []

    def popen(argv, **kw):
        calls.append(argv)
        return procs.pop(0)

    r = dab.DabRunner(popen=popen, run=lambda *a, **k: Ps(ps), fetch=fetch, sleep=clock.sleep, clock=clock,
                      which=lambda n: n)
    r._gain = lambda: None
    return r, calls


def test_scan_finds_ensemble_and_skips_empty():
    procs = [FakeProc(), FakeProc()]
    seen = []

    def fetch_by_channel(url):
        return json.dumps(MUX) if calls[-1][2] == "12B" else b"{}"

    r, calls = make_runner(fetch_by_channel, procs)
    ok, msg = r.scan(["11D", "12B"], progress=lambda i, n, m: seen.append(m), dwell_s=3)
    assert ok, msg
    assert seen == ["11D: nothing heard", "12B: BBC National DAB, 2 stations"]
    assert "1 ensembles, 2 stations" in msg
    assert calls[0][:3] == ["welle-cli", "-c", "11D"]
    assert r.lock_fd is None


def test_scan_refuses_when_dongle_busy():
    r, calls = make_runner(lambda u: b"{}", [], ps="readsb\n")
    ok, msg = r.scan(["12B"])
    assert not ok and "readsb" in msg and calls == []


def test_scan_reports_tool_exit():
    r, calls = make_runner(lambda u: b"{}", [FakeProc(stderr=["usb_claim_interface error -6"], code=1)])
    spawn = r._spawn

    def spawn_then_read(argv, tool):
        ok = spawn(argv, tool)
        r._read_stderr(r.proc)       # drain stderr now so the test does not race the reader thread
        return ok
    r._spawn = spawn_then_read
    ok, msg = r.scan(["12B"])
    assert not ok and "busy" in msg.lower()


def test_play_and_dls_from_tool_output():
    r, calls = make_runner(lambda u: b"jpeg", [FakeProc(stdout=["DLS: Track one", "SNR: 9.0"])])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    ok, msg = r.play("12B|0xC224")
    assert ok and "BBC Radio 4" in msg
    assert calls[-1] == ["welle-cli", "-c", "12B", "-p", "BBC Radio 4"]
    import time
    for _ in range(50):
        if r.stations.get("12B|0xC224").dls == "Track one":
            break
        time.sleep(0.01)
    assert r.stations.get("12B|0xC224").dls == "Track one"
    assert r.fetch_slide("12B|0xC224") == b"jpeg"
    r.stop()
    assert r.playing is None and r.lock_fd is None and r.status == "Stopped"
    assert r.play("nope")[0] is False


def test_play_falls_back_to_dablin_and_missing_tool():
    r, calls = make_runner(lambda u: b"", [FakeProc()])
    r.which = lambda n: None if n == "welle-cli" else n
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    assert r.play("12B|0xC221")[0]
    assert calls[-1][0] == "dablin" and "0xC221" in calls[-1]
    r.stop()
    r.which = lambda n: None
    ok, msg = r.play("12B|0xC221")
    assert not ok and "welle.io" in msg


def test_headless_deadline_caps_lock_extension_and_releases_receiver():
    r, calls = make_runner(lambda url: json.dumps(MUX), [FakeProc()])
    ok, message = r.scan(["12B", "11D"], dwell_s=4, max_seconds=2)
    assert ok, message
    assert len(calls) == 1 and r.clock() == 2 and r.lock_fd is None
    assert len(r.stations.rows()) == 2
