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
    ok, msg = dp.RemotesAdapter(listing=lambda: []).start()
    assert ok and "Run the sub-GHz survey first" in msg


def test_remotes_names_what_the_survey_heard():
    from ops_agent import subghz_survey as sg
    from tests.test_remotes_rx import analyzer_text, _secplus_levels
    survey = dp.SubghzAdapter(survey=lambda: (True, "2 packages heard", recs))
    survey._background = lambda job: job()
    recs = sg.analyse_text(analyzer_text(_secplus_levels(42 * 27 + 9, 300)), mhz=315.0)
    survey.start(0)
    assert "remote" in survey.lines()[0] or "Security+" in survey.lines()[0]
    a = dp.RemotesAdapter(listing=lambda: [])
    a.survey_heard = lambda: survey.session.heard
    assert "1 of 1" in a.start()[1]
    line, = a.lines()
    assert "Security+ 1.0: remote 42, middle button, counter 300 (read only)" in line
    recs = sg.analyse_text("Guessing modulation: No clue...")
    survey.start(0)
    assert any("Security+ was not checked" in text for text in survey.lines())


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


def test_same_alerts_reach_app_toast_on_another_screen(tmp_path):
    import subprocess
    import sys

    # The real app uses finish() to avoid a Qt teardown crash after closing its window.
    subprocess.run([sys.executable, "-c",
                    "import runpy; runpy.run_path('tests/test_decoders_operational.py')['_same_window_probe']()"],
                   env=dict(os.environ, XDG_CONFIG_HOME=str(tmp_path), QT_QPA_PLATFORM="offscreen"),
                   check=True, timeout=300)                 # a whole window: slow on a busy machine


def _same_window_probe():
    from PyQt6.QtWidgets import QApplication, QLabel
    from ops_agent import same
    from ops_gui import app, data

    data.save_settings({"reduce_motion": True})
    qt = QApplication.instance() or QApplication([])
    decoder = same.Decoder(clock=lambda: 1000)

    def alert(event, issued):
        return {"raw": f"{event}-{issued}", "issued": issued, "expires": 2000,
                "event_name": same.EVENTS[event], "kind": same.kind_of(event),
                "org_name": "National Weather Service", "states": ["TX"]}

    decoder.alerts.append(alert("TOR", 900))
    adapter = dp.SameAdapter(same.SameRunner(decoder=decoder))
    win = app.build_window()
    try:
        win.goto(win.names.index("Home"))
        win.show()
        qt.processEvents()
        card = next(c for c in win.dec_widget.cards if c.spec.key == "same")
        card.adapter = adapter
        win.update_stats()
        assert not [e for e in win.notifier.history if e["source"] == "same"]
        decoder.alerts.extend([alert("TOA", 950), alert("SVR", 960), alert("SPS", 970)])
        win.update_stats()
        entries = [e for e in win.notifier.history if e["source"] == "same"]
        assert len(entries) == 1
        assert entries[0]["title"] == "Severe Thunderstorm Warning"
        assert entries[0]["level"] == "hot"
        assert entries[0]["body"].endswith("(+2 more)")
        toast = win.notifier.stack[-1]
        assert toast.parent() is win and toast.isVisible()
        assert toast.objectName() == "toast_hot"
        assert "+2 more" in toast.findChild(QLabel, "toastBody").text()
        win.update_stats()
        assert [e for e in win.notifier.history if e["source"] == "same"] == entries
        decoder.alerts.append(alert("SVA", 980))
        win.update_stats()
        entries = [e for e in win.notifier.history if e["source"] == "same"]
        assert len(entries) == 2 and entries[-1]["title"] == "Severe Thunderstorm Watch"
        assert entries[-1]["level"] == "warn" and "+" not in entries[-1]["body"]
    finally:
        win.close()
    app.finish(0)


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


def test_police_discovery_extends_existing_card():
    spec = next(s for s in dp.DECODERS if s.key == "p25dmr")
    assert spec.key in dp.RUNNABLE
    for name in ("op25", "rx.py", "multi_rx.py"):
        assert dp.decoder_status(spec, which=lambda n: "/bin/" + n if n == name else None) == (True, [])
    assert dp.decoder_status(spec, which=lambda n: None) == (False, ["OP25"])


def test_police_monitor_reuses_calls_sites_and_gate(tmp_path):
    import json
    import time
    from ops_agent import police

    class Nearby:
        scratch = str(tmp_path)

        def snapshot(self, kit):
            assert kit["gps"]["mode"] == 3
            return {"installed": True, "src": "gps", "place": "Example", "p25": [
                {"name": "Example Sheriff", "city": "Example", "mi": 2.5, "kind": "P25", "n": 2}]}

    calls = police.P25Calls()
    dv = police.Dv(str(tmp_path))
    requests = []
    encrypted = False

    def ask(cmds):
        requests.extend(cmds)
        return [{"json_type": "channel_update", "channels": [0], "0": {
            "msgqid": 5, "tgid": 42, "tag": "Dispatch", "encrypted": encrypted, "hold_tgid": 42}}]

    calls.ask = ask
    (tmp_path / "dv.json").write_text(json.dumps({"t": time.time(), "rx": [{"slots": [
        {"slot": 1, "state": "clear", "kind": "group", "tg": 1},
        {"slot": 2, "state": "encrypted", "kind": "group", "tg": 2}]}]}))
    adapter = dp.PoliceAdapter(Nearby(), calls, dv)
    events = []
    adapter.on_event = events.append
    # Exercise adapter jobs deterministically, without a radio, network or GUI timer.
    adapter._background = lambda job: job()
    kit = {"gps": {"mode": 3, "lat": 40, "lon": -105}}
    adapter.poll(kit)
    assert "Example Sheriff" in "\n".join(adapter.lines()) and not requests
    assert not events
    assert adapter.start()[0]
    adapter.poll(kit)
    assert adapter.can_command("hold") and adapter.can_command("release") and adapter.can_command("skip")
    assert [(e["kind"], e["text"]) for e in events] == [("P25 call", "TG 42 Dispatch"), ("DMR call", "TG 1")]
    adapter.command("hold")
    assert requests[-1] == {"command": "hold", "arg1": 42, "arg2": 5}
    adapter.command("release")
    assert requests[-1]["arg1"] == 0
    encrypted = True
    calls.last = 0
    adapter.poll(kit)
    assert requests[-1]["command"] == "skip"
    assert not adapter.can_command("hold")
    assert adapter.command("hold")[0] is False
    result = "\n".join(adapter.lines())
    assert "TG 42 Dispatch | Encrypted (skipped)" in result
    assert "0 clear | 1 encrypted (skipped)" in result
    assert "Timeslot 1: Clear | TG 1" in result
    assert "Timeslot 2: Encrypted (skipped) | TG 2" in result
    adapter.stop()
    assert not adapter.can_command("skip") and not adapter.running()
    assert "Monitoring stopped" in "\n".join(adapter.lines())


def test_police_panel_offscreen_controls_and_stale_gate(monkeypatch, tmp_path):
    import json
    from PyQt6.QtWidgets import QApplication
    from ops_agent import police

    app = QApplication.instance() or QApplication([])
    calls = police.P25Calls()
    dv = police.Dv(str(tmp_path))
    nearby = police.Police(lastfix=str(tmp_path / "missing.json"))
    adapter = dp.PoliceAdapter(nearby, calls, dv)
    adapter._background = lambda job: job()
    calls.ask = lambda cmds: [{"json_type": "channel_update", "channels": [0], "0": {
        "msgqid": 5, "tgid": 99, "encrypted": False}}]
    (tmp_path / "dv.json").write_text(json.dumps({"t": 1, "rx": [{"slots": [
        {"slot": 1, "state": "clear", "kind": "group", "tg": 1}]}]}))
    original = dp.make_adapter
    monkeypatch.setattr(dp, "make_adapter", lambda key, *a: adapter if key == "p25dmr" else original(key, *a))
    monkeypatch.setitem(dp._CHECKS, "_p25dmr_tool", lambda which: "/bin/op25")

    class W:
        theme = "dark"
    widget, activate, deactivate = dp.build_panel(W())
    widget.resize(850, 700)
    widget.show()
    activate()
    card = next(c for c in widget.cards if c.spec.key == "p25dmr")
    assert all(not button.isEnabled() for button in card.controls.values())
    card.btn.click()
    card.tick()
    app.processEvents()
    assert card.controls["hold"].isEnabled() and card.controls["skip"].isEnabled()
    assert "Timeslot 1: Waiting" in card.box.toPlainText()
    assert "Timeslot 2: Waiting" in card.box.toPlainText()
    assert "gate stopped answering" in card.box.toPlainText()
    deactivate()
    assert all(not button.isEnabled() for button in card.controls.values())
    widget.close()


def test_hfdl_track_reports_keep_source_identity_and_report_time():
    row = {"key": "ABC123", "flight": "BAW1", "reg": None, "icao": None,
           "lat": 53.4, "lon": -1.5, "age": 25}
    reports = dp.hfdl_track_reports([row, dict(row, lat=None), dict(row, lat=0, lon=0)], 100)
    assert reports == [("hfdl:ABC123", {"source": "hfdl", "kind": "aircraft", "label": "BAW1",
                                       "lat": 53.4, "lon": -1.5}, 75)]
    assert dp.hfdl_track_reports([dict(row, age=30, flight=None)], 105)[0][1]["label"] == "ABC123"
    assert dp.hfdl_track_reports([dict(row, age=30)], 105)[0][2] == 75


def test_radio_takeover_from_decoder_start(monkeypatch):
    from types import SimpleNamespace
    from PyQt6.QtWidgets import QApplication
    from ops_agent import ais
    from ops_gui import dialogs

    app = QApplication.instance() or QApplication([])
    events = []
    engine = object()
    panel = SimpleNamespace(sdr=engine, starting=False, bias_busy=False)

    class W:
        theme = "dark"
        pages = {"SDR": panel}
        res_held = {"sdr": "Radio"}

        def sdr_off(self):
            events.append("stop radio")
            panel.sdr = None

    class Receiver(dp._Adapter):
        def start(self, arg=None):
            events.append("start decoder")
            self.busy = True
            self.status = "Listening"
            return True, self.status

    win = W()
    receiver = Receiver()
    widget, activate, deactivate = dp.build_panel(win)
    card = next(c for c in widget.cards if c.spec.key == "sensors")
    card.adapter = receiver
    monkeypatch.setattr(dp, "decoder_status", lambda spec, *args: (True, []))
    monkeypatch.setattr(ais.SdrRunner, "_conflicts", lambda self: [])
    monkeypatch.setattr(ais.SdrRunner, "_take_lock", lambda self: True)
    monkeypatch.setattr(ais.SdrRunner, "_drop_lock", lambda self: None)
    accept = False

    def confirm(parent, text, title, **kwargs):
        assert parent is card
        assert text == "The radio is in use by Radio. Take it over for 433 and 868 MHz sensors?"
        assert kwargs["default"] == "no" and kwargs["yes"] == "Take over"
        events.append("confirm")
        return accept

    monkeypatch.setattr(dialogs, "confirm", confirm)
    try:
        activate()
        card.btn.click()
        assert events == ["confirm"]
        assert panel.sdr is engine and win.res_held == {"sdr": "Radio"}
        assert not receiver.running() and "cancelled" in card.message
        accept = True
        card.btn.click()
        assert events == ["confirm", "confirm", "stop radio", "start decoder"]
        assert receiver.running() and panel.sdr is None and not win.res_held
        assert card.btn.text() == "Stop"
    finally:
        deactivate()
        widget.close()


def test_live_watchlist_events_reach_notifications(tmp_path, monkeypatch):
    import threading
    from PyQt6.QtWidgets import QApplication
    from ops_agent import ais, dab, navtex, remotes_rx, subghz_survey
    from ops_gui.watchlist import WatchList

    qt = QApplication.instance() or QApplication([])
    notifications = []
    gui_thread = threading.get_ident()
    nmea = next(ais.replay_lines("tests/data/ais_traffic.txt"))
    ship = ais.Assembler().line(nmea)

    class W:
        theme = "dark"
        watchlist = WatchList()

        def notify_user(self, **hit):
            assert threading.get_ident() == gui_thread
            notifications.append(hit)

    win = W()
    for kind, value in (("word", "distress"), ("callsign", "BAW1"),
                        ("icao", "abc123"), ("mmsi", "%09d" % ship["mmsi"])):
        assert win.watchlist.add(kind, value)

    widget, _, off = dp.build_panel(win)
    cards = {card.spec.key: card for card in widget.cards}

    def attach(key, adapter):
        cards[key].adapter = adapter
        return adapter

    try:
        sensors = attach("sensors", dp.make_sensors())
        marine = attach("ais", dp.make_ais())
        aprs = attach("aprs", dp.make_aprs(str(tmp_path)))
        adsb = attach("adsb", dp.AdsbAdapter(read=lambda _: (
            '{"aircraft":[{"hex":"abc123","flight":"BAW1 "},{"hex":"ffffff","seen":999}]}')))
        hfdl = attach("hfdl", dp.HfdlAdapter())
        nav = attach("navtex", dp.NavtexAdapter())
        radio = attach("dab", dp.DabAdapter())
        same = attach("same", dp.SameAdapter())
        recordings = [attach(key, dp.RecordingAdapter(key, read=lambda _: ["distress"]))
                      for key in ("tetra", "epirb")]
        survey = attach("subghz", dp.SubghzAdapter(survey=lambda: (True, "done", [{}])))
        remotes = attach("remotes", dp.RemotesAdapter(listing=lambda: []))
        monkeypatch.setattr(subghz_survey, "summary", lambda _: "distress")
        monkeypatch.setattr(remotes_rx, "readings_from_captures", lambda *a, **kw: [("capture", "distress")])
        for adapter in recordings + [survey]:
            adapter._background = lambda job: job()

        def receive():
            sensors.runner.on_line('{"model":"distress","id":7}')
            sensors.runner.on_line("not json")
            marine.runner.on_line(nmea)
            aprs.runner.on_line("[0] BAW1>APRS:hello")
            adsb.start()
            hfdl.tracker.add_frame({"kind": "lpdu", "icao": "abc123", "text": "distress"})
            nav.log.add(navtex.NavtexMessage("A", "A", "01", text="distress"))
            radio.runner.stations.merge("11D", "Ensemble", 1, [dab.Station(1, "Distress", "11D")])
            same.runner.decoder.on_alert({"event_name": "Distress", "states": []})
            for adapter in recordings:
                adapter.start("recording")
            # A recording summary is only display text. Exercise the separate
            # structured event path with a different watch word.
            recordings[1].heard("beacon", {}, "recorded BAW1")
            survey.start()
            remotes.start()
            # Repeat the same event to exercise the shared WatchList's de-duplication.
            marine.runner.on_line(nmea)
            sensors.runner.on_line('{"model":"distress","id":7}')

        worker = threading.Thread(target=receive)
        worker.start()
        worker.join()
        qt.processEvents()
        assert all(hit["source"] == "watch" and hit["level"] == "warn" for hit in notifications)
        sources = [hit["body"].split()[2] for hit in notifications]
        assert sorted(sources) == sorted(["sensors", "ais", "aprs", "adsb", "adsb",
                                          "hfdl", "hfdl", "navtex", "dab", "same",
                                          "tetra", "epirb", "subghz", "remotes"])
        assert any("epirb" in hit["body"] and "BAW1" in hit["body"] for hit in notifications)
        assert not any("epirb" in hit["body"] and "distress" in hit["body"] for hit in notifications)
        assert any("in mmsi:" in hit["body"] for hit in notifications)
        assert any("in hex:" in hit["body"] for hit in notifications)
        assert any("in text: distress" in hit["body"] for hit in notifications)

        # The next event uses the live settings list, including newly added rules.
        assert win.watchlist.add("word", "weather")
        sensors.runner.on_line('{"model":"weather","id":8}')
        qt.processEvents()
        assert len(notifications) == 15
        assert "weather" in notifications[-1]["title"]
    finally:
        off()
        widget.close()


def test_survey_card_runs_judges_and_reports(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    from ops_agent import subghz_survey as sg
    qt = QApplication.instance() or QApplication([])
    monkeypatch.setattr(sg, "CAPDIR", str(tmp_path))
    monkeypatch.setattr(dp, "decoder_status", lambda spec, which=None: (True, []))

    class W:
        theme = "dark"

        def say(self, *args):
            pass

    widget, _, off = dp.build_panel(W())
    try:
        card = next(c for c in widget.cards if c.spec.key == "subghz")
        assert next(c for c in widget.cards if c.spec.key == "remotes").btn is not None
        frame = sg.assess({"bits": 24, "rows": [{"bits": 24, "hex": "8e 1c b4",
                                                 "binary": sg.hex_to_bits("8e1cb4", 24)}],
                           "flex": {"m": "OOK_PWM", "s": 320, "l": 960}})
        windows = [(True, "1 package heard", [frame]), (True, "1 package heard", [frame]),
                   (False, "Busy: another screen has the dongle", [])]
        card.adapter = adapter = dp.SubghzAdapter(survey=lambda: windows.pop(0))
        jobs = []
        adapter._background = lambda job: jobs.append(job) or (True, "Working")

        def run():
            adapter.status = jobs.pop()()[1]
            card.tick()

        card.band.setCurrentIndex(0)
        card.toggle()
        assert "Press the button once now" in card.state.text() and "315" in card.state.text()
        run()
        assert adapter.mhz == 315.0 and "Press 1 of 3" in card.state.text() and card.next_btn.isEnabled()
        card.toggle()
        run()
        assert "FIXED code" in card.box.toPlainText().splitlines()[0]
        card.toggle()
        run()
        assert "Busy" in card.state.text() and len(adapter.session.presses) == 2
        card.next_btn.click()
        assert not card.next_btn.isEnabled() and card.report_btn.isEnabled()
        card.report_btn.click()
        run()
        report, = tmp_path.iterdir()
        assert report.name in card.state.text() and "FIXED" in report.read_text()
        monkeypatch.setattr(sg, "save_report", lambda verdicts: (_ for _ in ()).throw(OSError("disk full")))
        card.report_btn.click()
        try:
            jobs.pop()()
        except OSError:
            pass                                         # _Adapter._background turns this into the status line
    finally:
        off()
        widget.close()
        qt.processEvents()
