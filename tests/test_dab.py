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
    assert dab.audio_url(7979, 0xC224) == "http://127.0.0.1:7979/mp3/0xc224"
    assert dab.pick_audio_player(lambda n: None) is None
    assert dab.pick_audio_player(lambda n: n == "mpv")[0] == "mpv"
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
    import threading
    still_running = threading.Event()

    def out():                      # the tool keeps running (stdout open) until the test stops it
        yield "DLS: Track one"
        yield "SNR: 9.0"
        still_running.wait(5)

    # Only the new decoder's MOT announcement makes a slide available.
    mux = dict(MUX, services=[dict(MUX["services"][0], dls={})])
    r, calls = make_runner(lambda u: mux if u.endswith("mux.json") else b"jpeg",
                           [FakeProc(stdout=out()), FakeProc()])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    ok, msg = r.play("12B|0xC224")
    assert ok and "BBC Radio 4" in msg
    assert calls[0] == ["welle-cli", "-c", "12B", "-w", str(r.port)]   # web mode: slideshow can load
    import time
    for _ in range(50):
        station = r.stations.get("12B|0xC224")
        if station.dls == "Track one" and station.has_slide:
            break
        time.sleep(0.01)
    assert r.stations.get("12B|0xC224").dls == "Track one"
    assert r.fetch_slide("12B|0xC224") == b"jpeg"
    r.stop()
    still_running.set()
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


def test_play_during_scan_keeps_player_and_lock():
    """Pressing play mid-scan: the scan gives way, and its cleanup must not kill the player or drop its lock."""
    import threading
    import time
    in_scan, release, blocker = threading.Event(), threading.Event(), threading.Event()

    class Out:
        def __iter__(self):
            blocker.wait(5)
            return iter(())

    scan_proc, play_proc = FakeProc(), FakeProc()
    play_proc.stdout = Out()

    def fetch(url):
        in_scan.set()
        release.wait(2)
        return b"{}"

    procs = [scan_proc, play_proc, FakeProc()]          # last: the stream player

    def popen(argv, **kw):
        return procs.pop(0)

    r = dab.DabRunner(popen=popen, run=lambda *a, **k: Ps(""), fetch=fetch, sleep=lambda s: None,
                      clock=time.monotonic, which=lambda n: n)
    r._gain = lambda: None
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    scanner = threading.Thread(target=lambda: r.scan(["11D"], dwell_s=0.3), daemon=True)
    scanner.start()
    assert in_scan.wait(2)
    result = {}
    player = threading.Thread(target=lambda: result.setdefault("p", r.play("12B|0xC224")), daemon=True)
    player.start()
    time.sleep(0.05)
    release.set()
    player.join(3)
    scanner.join(3)
    try:
        assert result["p"][0], result
        assert r.proc is play_proc and play_proc.code is None      # player not killed by scan cleanup
        assert r.lock_fd is not None                                 # and the dongle lock is still held
        assert r.playing == "12B|0xC224"
    finally:
        blocker.set()
        r.stop()


def test_player_exit_clears_playing_status():
    r, calls = make_runner(lambda u: b"", [FakeProc(stdout=[], code=0)])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    assert r.play("12B|0xC224")[0]
    import time
    for _ in range(100):
        if r.playing is None:
            break
        time.sleep(0.01)
    assert r.playing is None and r.lock_fd is None
    assert not r.status.startswith("Playing")


def test_web_playback_streams_audio_and_refreshes_slide():
    """welle-cli ignores -p with -w, so playback runs web mode and a stream player takes /mp3/SID."""
    import time
    mux = json.loads(json.dumps(MUX))
    for svc in mux["services"]:
        svc["mot"] = {"time": 5, "lastchange": 42}
        svc["dls"] = {"label": "Now: News"}
    welle, audio = FakeProc(stdout=[]), FakeProc()
    blocker = __import__("threading").Event()

    class Out:
        def __iter__(self):
            blocker.wait(5)
            return iter(())
    welle.stdout = Out()
    r, calls = make_runner(lambda u: json.dumps(mux) if u.endswith("mux.json") else b"jpeg", [welle, audio])
    r.sleep = lambda s: time.sleep(0.01)
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    try:
        assert r.play("12B|0xC224")[0]
        assert "-p" not in calls[0] and calls[0][3:5] == ["-w", str(r.port)]
        for _ in range(200):
            if len(calls) > 1 and r.stations.get("12B|0xC224").slide_changed == 42:
                break
            time.sleep(0.01)
        assert calls[1][0] == "mpg123" and calls[1][-1] == dab.audio_url(r.port, 0xC224)
        st = r.stations.get("12B|0xC224")
        assert st.has_slide and st.slide_changed == 42 and st.dls == "Now: News"
        assert r.fetch_slide("12B|0xC224") == b"jpeg"
    finally:
        blocker.set()
        r.stop()
    assert audio.code is not None and r.audio_proc is None


def test_queued_play_does_not_start_after_stop():
    r, calls = make_runner(lambda u: b"", [FakeProc()])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    import threading
    out = {}
    with r._op_lock:                                   # as if a scan were still cleaning up
        t = threading.Thread(target=lambda: out.setdefault("p", r.play("12B|0xC224")), daemon=True)
        t.start()
        import time
        time.sleep(0.05)
        r.stop()                                       # user leaves the tab before the scan finishes
    t.join(2)
    assert out["p"][0] is False and calls == [] and r.lock_fd is None


def test_stop_during_claim_does_not_start_playback():
    r, calls = make_runner(lambda u: b"", [FakeProc()])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    claim = r._claim

    def claim_then_stop():
        ok = claim()
        r.stop()                                       # user leaves the tab mid-claim
        return ok
    r._claim = claim_then_stop
    ok, _ = r.play("12B|0xC224")
    assert not ok and calls == [] and r.lock_fd is None


def test_failing_audio_player_gives_up_and_frees_dongle():
    import time
    welle = FakeProc()
    blocker = __import__("threading").Event()

    class Out:
        def __iter__(self):
            blocker.wait(5)
            return iter(())
    welle.stdout = Out()
    procs = [welle] + [FakeProc(code=1) for _ in range(dab.AUDIO_RETRIES)]
    r, calls = make_runner(lambda u: b"{}", procs)
    r.sleep = lambda s: time.sleep(0.005)
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    try:
        assert r.play("12B|0xC224")[0]
        for _ in range(300):
            if r.playing is None:
                break
            time.sleep(0.01)
        assert r.playing is None and r.lock_fd is None and "could not play" in r.status
        assert welle.code is not None
    finally:
        blocker.set()
        r.stop()


def test_stop_before_worker_runs_voids_play_ticket():
    r, calls = make_runner(lambda u: b"", [FakeProc()])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    ticket = r.begin_play()        # GUI thread
    r.stop()                       # user leaves the tab before the worker thread starts
    ok, _ = r.play("12B|0xC224", ticket)
    assert not ok and calls == [] and r.lock_fd is None


def test_decoder_exit_takes_audio_player_down():
    r, calls = make_runner(lambda u: b"", [])
    audio = FakeProc()
    proc = FakeProc(stdout=[], code=1)
    r.proc, r.audio_proc, r.playing = proc, audio, "12B|0xC224"
    r._read_stdout(proc, "welle-cli")
    assert audio.code is not None and r.audio_proc is None and r.playing is None


def test_headless_deadline_caps_lock_extension_and_releases_receiver():
    r, calls = make_runner(lambda url: json.dumps(MUX), [FakeProc()])
    ok, message = r.scan(["12B", "11D"], dwell_s=4, max_seconds=2)
    assert ok, message
    assert len(calls) == 1 and r.clock() == 2 and r.lock_fd is None
    assert len(r.stations.rows()) == 2


def test_immediate_decoder_exit_does_not_revive_web_playback(monkeypatch):
    class InlineThread:
        def __init__(self, target, args, daemon):
            self.run = lambda: target(*args)

        def start(self):
            self.run()

    monkeypatch.setattr(dab.threading, "Thread", InlineThread)
    r, calls = make_runner(lambda u: None, [FakeProc(code=1)])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    r.play("12B|0xC224")
    assert len(calls) == 1
    assert not r.web and r.playing is None and r.lock_fd is None


def test_player_exit_keeps_station_until_receiver_released(monkeypatch):
    from threading import Event

    r, _ = make_runner(lambda u: b"", [FakeProc(stdout=[], code=0)])
    r.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    releasing, proceed, released = Event(), Event(), Event()
    drop = r._drop_lock

    def delayed_release():
        if r.lock_fd is not None:
            releasing.set()
            proceed.wait(5)
            drop()
            released.set()

    monkeypatch.setattr(r, "_drop_lock", delayed_release)
    try:
        assert r.play("12B|0xC224")[0]
        assert releasing.wait(3)
        assert r.playing == "12B|0xC224"
        assert r.lock_fd is not None
    finally:
        proceed.set()
        r.stop()
    assert released.is_set()
    assert r.lock_fd is None and r.playing is None


def test_slide_request_must_match_playback_session():
    runner, _ = make_runner(None, [])
    runner.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    runner.web = True
    runner.proc = FakeProc()
    runner.playing = "12B|0xC221"
    calls = []

    def fetch(url):
        calls.append(url)
        runner.proc = FakeProc()  # retuned to the same station on a new decoder
        return b"old picture"

    runner.fetch = fetch
    assert runner.fetch_slide("12B|0xC224") is None
    assert not calls
    runner.playing = "12B|0xC224"
    assert runner.fetch_slide(runner.playing) is None
    assert calls == [dab.slide_url(runner.port, 0xC224)]


def test_no_current_mot_removes_old_slide_but_lookup_failure_does_not():
    runner, _ = make_runner(None, [])
    runner.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    runner.web = True
    runner.proc = FakeProc()
    runner.playing = "12B|0xC224"
    station = runner.stations.get(runner.playing)
    runner._ensure_audio = lambda *_: False
    runner.fetch = lambda _: b"unavailable"
    runner._watch(runner.proc, station.key, "mpg123")
    assert station.has_slide
    runner.fetch = lambda _: dict(MUX, services=[dict(MUX["services"][0], mot={"time": 0})])
    runner._watch(runner.proc, station.key, "mpg123")
    assert not station.has_slide


def test_replaced_decoder_cannot_change_current_text_signal_or_errors():
    runner, _ = make_runner(None, [])
    runner.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    runner.playing = "12B|0xC224"
    station = runner.stations.get(runner.playing)
    station.set_dls("Current track")
    runner.snr = 12.5
    current = runner.proc = FakeProc()
    runner._audio_starts = 2
    previous = FakeProc(stdout=["DLS: Old track"], stderr=["SNR: 2.0", "old error"], code=1)
    runner._read_stderr(previous)
    runner._read_stdout(previous, "welle-cli")
    runner._watch(previous, runner.playing, ["mpg123"])
    assert runner.proc is current and station.dls == "Current track"
    assert runner.snr == 12.5 and not runner._stderr_tail
    assert runner._audio_starts == 2


def test_decoder_exit_during_metadata_fetch_cannot_restart_audio_or_publish_slide():
    runner, calls = make_runner(None, [FakeProc()])
    runner.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    runner.playing = "12B|0xC224"
    station = runner.stations.get(runner.playing)
    proc = runner.proc = FakeProc()
    runner.web = True

    def fetch(_):
        proc.code = 1
        return dict(MUX, services=[dict(MUX["services"][0], mot={"time": 0})])

    runner.fetch = fetch
    runner._watch(proc, runner.playing, ["mpg123"])
    assert not calls and station.has_slide
    proc.code = None
    assert runner.fetch_slide(runner.playing) is None


def test_new_playback_waits_for_its_own_programme_text_and_picture(monkeypatch):
    from ops_gui.decoders_panel import DabAdapter

    # Leave the synthetic decoder running but hold its workers until after the first paint.
    monkeypatch.setattr(dab.threading.Thread, "start", lambda self: None)
    runner, _ = make_runner(lambda _: pytest.fail("no fresh slide announced"), [FakeProc(), FakeProc()])
    runner.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    adapter = DabAdapter(runner)
    station = runner.stations.get("12B|0xC224")
    try:
        for label in ("Now: The Archers", "Earlier programme"):
            assert station.dls == label and station.has_slide
            assert runner.play(station.key)[0]
            assert not station.dls and not station.dls_history
            assert not station.has_slide and station.slide_changed == 0
            assert not adapter.poll_slide(fetch_now=True)
            assert "Now playing: BBC Radio 4" in adapter.lines()
            assert not any(label in line for line in adapter.lines())
            runner._take_log("DLS: Earlier programme")
            assert "  Earlier programme" in adapter.lines() and not station.has_slide
            station.has_slide, station.slide_changed = True, 23
            runner.stop()
    finally:
        runner.stop()


def test_rescan_changed_ensemble_never_inherits_other_stations_or_text():
    stations = dab.StationList()
    for channel in ("11D", "12B"):
        stations.merge(channel, *dab.parse_mux_json(MUX, channel))
    replacement = dab.Station(0xc224, "Local FM", "12B", "Local radio")
    stations.merge("12B", "Local radio", 0x1234, [replacement])
    assert stations.get(replacement.key) is replacement
    assert not replacement.dls and not replacement.has_slide
    assert stations.get("12B|0xC221") is None
    assert stations.get("11D|0xC221") is not None


def test_dab_poll_keeps_services_across_partial_updates():
    polls = iter(MUX["services"][:2])

    def fetch(url):
        svc = next(polls, None)
        return dict(MUX, services=[svc] if svc else [])

    r, _ = make_runner(fetch, [FakeProc()])
    ok, msg = r.scan(["12B"], dwell_s=3)
    assert ok and len(r.stations.rows()) == 2, msg


def test_dab_bad_component_list_does_not_hide_valid_neighbours():
    data = dict(MUX, services=[*MUX["services"], {"sid": "abcd", "label": "Bad", "components": 42}])
    assert len(dab.parse_mux_json(data, "12B")[2]) == 2
    assert dab.parse_mux_json(dict(MUX, services=42), "12B")[2] == []


def test_cancelled_scan_does_not_publish_partial_mux():
    def fetch(url):
        r.cancel_scan()
        return MUX

    r, _ = make_runner(fetch, [FakeProc()])
    ok, msg = r.scan(["12B"], dwell_s=3)
    assert not ok and "cancel" in msg.lower()
    assert not r.stations.rows() and r.lock_fd is None


def metadata_runner():
    runner, _ = make_runner(None, [])
    runner.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    runner.web = True
    runner.proc = FakeProc()
    runner.playing = "12B|0xC224"
    runner._ensure_audio = lambda *_: False
    return runner, runner.stations.get(runner.playing)


def test_reused_service_id_rejects_foreign_text_and_slides_until_identity_recovers():
    runner, st = metadata_runner()
    foreign = dict(MUX["services"][0], label="Local FM", dls={"label": "Different programme"})
    runner.fetch = lambda _: {"ensemble": {"id": "0x1234"}, "services": [foreign]}
    runner._watch(runner.proc, st.key, "mock")
    assert st.label == "BBC Radio 4"
    assert not st.dls and not st.dls_history and not st.has_slide and not st.slide_changed
    assert runner.fetch_slide(st.key) is None

    runner.fetch = lambda _: {"services": [foreign]}
    runner._watch(runner.proc, st.key, "mock")
    runner._take_log("DLS: Unidentified programme")
    assert not st.dls and not st.dls_history and not st.has_slide
    runner.fetch = lambda _: MUX
    runner._watch(runner.proc, st.key, "mock")
    assert list(st.dls_history) == ["Now: The Archers"] and st.has_slide


@pytest.mark.parametrize("identity", [None, 0xCE15, "0xce15"])
def test_playback_accepts_partial_or_matching_ensemble_before_any_conflict(identity):
    runner, st = metadata_runner()
    fresh = dict(MUX["services"][0], dls={"label": "Fresh text"}, mot={"time": 17})
    runner.fetch = lambda _: {"ensemble": {"id": identity}, "services": [fresh]}
    runner._watch(runner.proc, st.key, "mock")
    assert st.dls == "Fresh text" and st.slide_changed == 17


def test_inflight_slide_cannot_cross_an_ensemble_change_even_with_same_stamp():
    runner, st = metadata_runner()

    def fetch(_):
        for identity in (0x1234, 0xCE15):
            runner.fetch = lambda _, eid=identity: dict(MUX, ensemble={"id": eid})
            runner._watch(runner.proc, st.key, "mock")
        return b"foreign picture"

    runner.fetch = fetch
    assert runner.fetch_slide(st.key) is None
    assert st.has_slide
    runner.fetch = lambda _: b"current picture"
    assert runner.fetch_slide(st.key) == b"current picture"


@pytest.mark.parametrize("reply", [None, b"not JSON", b"[]", {"services": 42}, {"unexpected": True}])
def test_scan_does_not_report_silence_when_no_decoder_response_is_usable(reply):
    def fetch(url):
        if reply is None:
            raise TimeoutError()
        return reply

    receiver, calls = make_runner(fetch, [FakeProc()])
    ok, message = receiver.scan(["12B"], dwell_s=3)
    assert not ok and "welle-cli" in message and "12B" in message
    assert receiver.lock_fd is None and receiver.proc is None and len(calls) == 1


def test_scan_tolerates_startup_timeout_and_recognises_real_empty_ensemble():
    def fetch(url):
        if not attempts:
            attempts.append(url)
            raise TimeoutError()
        return {"ensemble": {"id": "0x0000", "label": {"label": ""}}, "services": []}

    attempts = []
    receiver, _ = make_runner(fetch, [FakeProc()])
    ok, message = receiver.scan(["12B"], dwell_s=3)
    assert ok and "0 ensembles" in message and receiver.lock_fd is None


@pytest.mark.parametrize("started", [False, True])
def test_foreign_ensemble_cannot_play_under_original_label(started):
    player = FakeProc()
    runner, calls = make_runner(None, [player])
    runner.stations.merge("12B", *dab.parse_mux_json(MUX, "12B"))
    runner.proc = FakeProc()
    runner.web = True
    runner.playing = "12B|0xC224"
    old = FakeProc() if started else None
    runner.audio_proc = old
    runner._audio_starts = int(started)
    runner.status = "Playing BBC Radio 4"
    replies = iter([dict(MUX, ensemble={"id": "0x1234"}), {"services": MUX["services"]}, MUX])
    runner.fetch = lambda _: next(replies)
    ticks = []

    def observe(_):
        ticks.append((runner.audio_proc, runner.status))
        if len(ticks) == 3:
            runner._cancel.set()

    runner.sleep = observe
    runner._watch(runner.proc, runner.playing, ["mock-player"])
    assert all(audio is None and "ensemble" in status for audio, status in ticks[:2])
    if started:
        assert old.poll() is not None
    assert len(calls) == 1 and ticks[2][0] is player
    assert ticks[2][1].startswith("Playing BBC Radio 4")
    assert runner._audio_starts == 1


def test_empty_startup_mux_cannot_pin_unknown_station_to_zero():
    player = FakeProc()
    runner, calls = make_runner(None, [player])
    label, _, stations = dab.parse_mux_json(MUX, "12B")
    runner.stations.merge("12B", label, None, stations)
    runner.proc = FakeProc()
    runner.web = True
    runner.playing = "12B|0xC224"
    runner._audio_starts = 0
    replies = iter([{"ensemble": {"id": "0x0000", "label": {"label": ""}}, "services": []}, MUX])
    runner.fetch = lambda _: next(replies)
    ticks = []

    def observe(_):
        ticks.append(runner.audio_proc)
        if len(ticks) == 2:
            runner._cancel.set()

    runner.sleep = observe
    runner._watch(runner.proc, runner.playing, ["mock-player"])
    assert ticks[-1] is player and len(calls) == 1
    st = runner.stations.get(runner.playing)
    assert st.dls == "Now: The Archers" and st.has_slide


def test_foreign_identity_without_service_list_invalidates_programme():
    runner, st = metadata_runner()
    runner.fetch = lambda _: json.dumps({"ensemble": {"id": "0x1234"}})
    runner._watch(runner.proc, st.key, "mock")
    assert not st.dls and not st.has_slide
    runner.fetch = lambda _: {"services": MUX["services"]}
    runner._watch(runner.proc, st.key, "mock")
    assert not st.dls and not st.has_slide
    runner.fetch = lambda _: MUX
    runner._watch(runner.proc, st.key, "mock")
    assert st.dls == "Now: The Archers" and st.has_slide
