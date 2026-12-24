"""The guided kit test (#556): timers, Skip, End, and rails always put back. All rails here are fake."""
import json
import time
from types import SimpleNamespace

import pytest

from ops_gui import kit_test as kt
from ops_gui import reports


def test_what_may_run():
    off = {"GPS": "off", "SDR": "off", "LORA": "off", "USB": "off"}
    assert kt.cannot_run(kt.GPS, off, {"capacity": 80}) == ""
    assert kt.cannot_run(kt.LORA, off, None) == ""
    assert kt.cannot_run(kt.LORA, {"LORA": "on"}, None) == ""
    assert "brown-out" in kt.cannot_run(kt.USB, off, None, affected=True)
    assert "too low" in kt.cannot_run(kt.GPS, off, {"capacity": 9, "status": "Discharging"})
    assert kt.cannot_run(kt.GPS, off, {"capacity": 9, "status": "Charging"}) == ""
    assert "no such rail" in kt.cannot_run(kt.GPS, {}, None)
    assert kt.cannot_run(kt.SDR, {}, None, sdr_ready=True) == ""        # a USB receiver needs no rail
    assert kt.cannot_run(kt.SPEED, {}, None) == ""


def test_the_question_names_the_rails():
    off = {"GPS": "off", "SDR": "on", "LORA": "off", "USB": "off"}
    text = kt.question("all", off)
    assert "GPS" in text and "LoRa" in text and "USB" in text and "SDR" not in text and "Nothing transmits" in text
    assert kt.question("quick", off) == "" and kt.question("LORA", {"LORA": "on"}) == ""


def test_rail_check_output():
    text = "aiov2_ctl rail check (read only)\nPASS  GPS: the receiver is sending.\nFAIL  SDR: not on USB.\nSKIP  USB: rail off"
    assert kt.rail_line(text, "GPS") == ("pass", "the receiver is sending.")
    assert kt.rail_line(text, "SDR")[0] == "fail" and kt.rail_line(text, "USB")[0] == "skip"
    assert kt.rail_line("", "GPS")[0] == "skip"


def test_a_device_that_appears_late_is_found(monkeypatch):
    answers = ["SKIP  USB: not on USB", "SKIP  USB: not on USB", "PASS  USB: found"]
    now = [0.0]
    monkeypatch.setattr(reports, "_run", lambda args, timeout=20: answers.pop(0) if len(answers) > 1 else answers[0])
    nap = lambda s: now.__setitem__(0, now[0] + s)      # noqa: E731
    assert kt.rail_work("USB", 12, nap, lambda: now[0])() == ("pass", "found") and now[0] == 2
    answers[:] = ["SKIP  USB: not on USB"]
    assert kt.rail_work("USB", 12, nap, lambda: now[0])()[0] == "skip" and now[0] == 14      # it does give up


def test_a_rail_just_switched_on_is_left_on_long_enough(window, monkeypatch):
    monkeypatch.setattr(kt, "GROUPS", {**kt.GROUPS, "USB": ("USB", "", (kt.Check("usb", "USB", "u", lambda: ("skip", "none"),
                                                                               rail="USB", seconds=14, limit=70),))})
    overlay = window.begin("USB")
    overlay.job.result(5)
    window.clock.now = 6.0
    overlay.tick()
    overlay.tick()
    assert overlay.phase == "test"                      # its driver may still be loading
    window.clock.now = 14.5
    overlay.tick()
    assert overlay.phase == "restore"


def test_results_reach_the_report_and_clear_removes_them(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert kt.report_text() == "(not run)"
    kt.save([{"key": "gps", "title": "GPS", "state": "fail", "detail": "nothing heard"}], "GPS", True)
    assert "0 passed, 1 failed, 0 skipped, ended early" in kt.report_text() and "Failed: GPS: nothing heard" in kt.report_text()
    assert (tmp_path / "ops_gui/kit-test.json").stat().st_mode & 0o777 == 0o600
    (tmp_path / "ops_gui/kit-test.json").write_text("{broken")
    assert kt.report_text() == "(not run)"
    reports.clear_all()
    assert not (tmp_path / "ops_gui/kit-test.json").exists()
    assert "kit_test.report_text()" in open(reports.__file__).read()


def test_the_speed_check_cleans_up(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    state, detail = kt.speed_work()
    assert state == "pass" and "MB/s" in detail and not list((tmp_path / "ops_gui").iterdir())


@pytest.fixture
def window(offline_layout, tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtWidgets import QApplication
    from ops_gui import app, data
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    qt = QApplication.instance() or QApplication([])
    assert data.save_settings({"guided_tour_seen": True, "theme": "dark", "home_tab": True})
    snap = {"rails": {"GPS": "off", "SDR": "off", "LORA": "off", "USB": "off"}, "power": {"capacity": 80, "status": "Full"}}
    monkeypatch.setattr(data, "fetch_snapshot", lambda **kw: data.SnapshotResult(snap, None, ""))   # refreshes agree with it
    win = app.build_window()
    moves = []
    monkeypatch.setattr(data, "set_rail", lambda name, on, runner=None: moves.append((name, on)) or (True, ""))
    monkeypatch.setattr(reports, "_run", lambda args, timeout=20: "PASS  GPS: sending\nPASS  USB: found")
    monkeypatch.setattr("ops_gui.usb_guard.is_affected", lambda path=None: False)
    monkeypatch.setattr(win, "rail_done", lambda note: None)
    win.snap = snap
    win.resize(1280, 720)
    win.show()
    qt.processEvents()
    clock = SimpleNamespace(now=0.0)

    def until(test, step=1.0):
        end = time.monotonic() + 20
        while not test():
            assert time.monotonic() < end, "it never got there"
            clock.now += step
            win.tour_overlay.tick()
            qt.processEvents()
            time.sleep(0.005)

    def begin(group):
        win.nav_drop()
        win.tour_overlay = kt.make_overlay()(win, group, clock=lambda: clock.now)
        win.tour_overlay.show()
        win.tour_overlay.begin()
        return win.tour_overlay
    yield SimpleNamespace(win=win, moves=moves, until=until, begin=begin, clock=clock)
    if win.tour_overlay is not None:
        win.tour_overlay.timer.stop()
        win.tour_overlay.pool.shutdown(wait=True)
        win.tour_overlay = None
    win.close()
    offline_layout(win)


def test_a_rail_is_switched_checked_and_put_back(window):
    overlay = window.begin("GPS")
    window.until(lambda: overlay.phase == "done")
    assert window.moves == [("GPS", True), ("GPS", False)]
    assert [(r["key"], r["state"]) for r in overlay.results] == [("gps", "pass")]
    assert json.load(open(kt.path()))["ended_early"] is False
    overlay.dismiss()
    assert window.win.tour_overlay is None


def test_ending_early_puts_the_rail_back(window):
    overlay = window.begin("GPS")
    overlay.act("b")                                    # Escape, B or End
    assert overlay.phase == "restore"
    window.until(lambda: overlay.phase == "done")
    assert window.moves == [("GPS", True), ("GPS", False)]
    assert overlay.results[0]["state"] == "skip" and json.load(open(kt.path()))["ended_early"]


def test_quitting_puts_the_rail_back(window):
    overlay = window.begin("USB")
    overlay.quitting()
    overlay.quitting()
    assert window.moves == [("USB", True), ("USB", False)]


def test_closing_the_window_puts_the_rail_back(window):
    overlay = window.begin("GPS")
    window.win.close()
    overlay.quitting()
    assert window.moves == [("GPS", True), ("GPS", False)] and window.win.tour_overlay is None


def test_skip_moves_on_and_steps_wait_to_be_read(window):
    overlay = window.begin("quick")
    overlay.tick()
    assert overlay.index == 0                           # it passed at once, but there is time to read it
    overlay.press_right()
    assert overlay.index == 1 and overlay.results[0]["detail"] == "Skipped by hand"
    overlay.press_right()
    assert overlay.index == 2
    assert window.moves == []


def test_a_check_that_breaks_or_hangs_is_a_failure_and_the_test_goes_on(window, monkeypatch):
    def broken():
        raise RuntimeError("secret detail")
    checks = (kt.Check("a", "A", "a", broken, seconds=1), kt.Check("b", "B", "b", look=lambda o: None, seconds=1, limit=3))
    monkeypatch.setitem(kt.GROUPS, "quick", ("Quick check", "", checks))
    overlay = window.begin("quick")
    window.until(lambda: overlay.phase == "done")
    assert [r["state"] for r in overlay.results] == ["fail", "fail"]
    assert "secret" not in str(overlay.results) and "in time" in overlay.results[1]["detail"]


def test_no_means_nothing_happens(window, monkeypatch):
    monkeypatch.setattr(kt, "choose", lambda *_a: None)
    assert kt.start(window.win, "all") is False
    monkeypatch.setattr(window.win, "ask", lambda text: False)
    assert kt.start(window.win, "all", hands=False) is False
    assert window.moves == [] and window.win.tour_overlay is None


def test_a_radio_page_waits_for_its_rail_so_nothing_asks_twice(window, monkeypatch):
    asked, opened = [], []
    monkeypatch.setattr(window.win, "ask", lambda text: asked.append(text) or True)
    monkeypatch.setattr(window.win, "goto", lambda index: opened.append(window.win.names[index]))
    overlay = window.begin("GPS")
    window.win.names = list(window.win.names) + ["GPS"]
    overlay.tick()
    assert opened == [] and asked == []                 # the window still believes the rail is off
    window.win.snap = {"rails": {"GPS": "on"}}
    overlay.tick()
    assert opened == ["GPS"] and asked == []
    window.win.names.remove("GPS")


def test_it_survives_its_own_tab_changes_and_comes_back(window):
    from PyQt6.QtWidgets import QApplication
    window.win.goto_settings("Debug")
    seen = set()
    overlay = window.begin("quick")

    def done():
        QApplication.processEvents()
        seen.add(window.win.current_name())
        window.win.rebuild_tabs()                       # what a rail or a radio turning up does
        return overlay.phase == "done"
    window.until(done)
    assert "Home" in seen and window.win.tour_overlay is overlay
    assert overlay.early is False and window.win.current_name() == "Settings"


def finished(window, results, size=(1280, 720)):
    window.win.resize(*size)
    overlay = window.begin("quick")
    overlay.timer.stop()
    overlay.phase, overlay.saved, overlay.early, overlay.results = "done", True, False, results
    overlay.show_results()
    overlay.draw()                                      # once only, as the app does
    return overlay


def made(passed=0, failed=0, skipped=0):
    return [{"key": f"{state}{n}", "title": f"Step {n}", "state": state, "detail": "a long reason " * 8}
            for state, many in (("pass", passed), ("fail", failed), ("skip", skipped)) for n in range(many)]


@pytest.mark.parametrize("size", [(1280, 720), (1280, 480)])
@pytest.mark.parametrize("counts", [(17, 0, 0), (12, 3, 2), (0, 20, 0), (1, 0, 0)])
def test_the_results_are_whole_and_in_the_middle(window, size, counts):
    from PyQt6.QtWidgets import QLabel
    overlay = finished(window, made(*counts), size)
    card, area = overlay.card.geometry(), overlay.rect()
    assert area.contains(card) and abs(card.center().x() - area.center().x()) <= 1 and abs(card.center().y() - area.center().y()) <= 1
    shown = [w for w in overlay.ended.findChildren(QLabel) if w.isVisible()]
    assert sum(w.text() in ("PASS", "FAIL", "SKIP") for w in shown) == sum(counts)
    from PyQt6.QtCore import QPoint, QRect
    for w in (*shown, *overlay.buttons):
        assert overlay.card.rect().contains(QRect(w.mapTo(overlay.card, QPoint()), w.size())), w.text()
        assert w.parentWidget().rect().contains(w.geometry()) and w.height() >= min(16, w.sizeHint().height())
        assert not w.wordWrap() or w.height() >= w.heightForWidth(w.width()) if isinstance(w, QLabel) else True


@pytest.mark.parametrize("depth", [False, True])
@pytest.mark.parametrize(("failed", "press"), [(0, "Close"), (2, "Prepare report")])
def test_one_button_is_plainly_the_one_to_press(window, monkeypatch, depth, failed, press):
    from PyQt6.QtWidgets import QApplication
    from ops_gui import style
    monkeypatch.setattr(style, "DEPTH_CONTROLS", depth)
    overlay = finished(window, made(5, failed))
    ended = overlay.ended
    assert ended.primary.text() == press and QApplication.focusWidget() is ended.primary and overlay.buttons[1] is ended.primary
    assert not overlay.dismiss_button.isVisible() and not overlay.nav.isVisible()
    middle = [k.grab().toImage().pixelColor(12, k.height() // 2).name() for k in (ended.primary, ended.other)]
    assert middle[0] != middle[1]
    assert [k.height() for k in overlay.buttons] == [52, 52, 52]
    went = []
    monkeypatch.setattr(window.win, "goto_settings", went.append)
    monkeypatch.setattr(window.win, "prepare_report", lambda: went.append("made"), raising=False)
    overlay.act("a")
    assert window.win.tour_overlay is None and went == (["Debug", "made"] if failed else [])


def test_the_words_at_the_end():
    from ops_gui import kit_results as kr
    assert kr.heading(made(3)) == "All checks passed" and kr.heading(made(3, 1)) == "1 check failed"
    assert kr.heading(made(3, 2), True) == "2 checks failed" and kr.heading(made(3, 0, 1)) == "No checks failed"
    assert kr.heading(made(1, 0, 4), True) == "Test ended early"
    assert "Prepare report" in kr.advice(made(1, 1)) and "Close" in kr.advice(made(1))


def test_depth_keys_only_when_they_are_switched_on(window, monkeypatch):
    from ops_gui import ace_controls, style
    drawn = []
    monkeypatch.setattr(ace_controls, "paint_depth_face", lambda *a, **k: drawn.append(1))
    monkeypatch.setattr(style, "DEPTH_CONTROLS", False)
    overlay = window.begin("quick")
    overlay.timer.stop()
    overlay.grab()
    assert not drawn and overlay.nav.layout().spacing() == 6
    monkeypatch.setattr(style, "DEPTH_CONTROLS", True)
    overlay.refresh_geometry()
    overlay.grab()
    assert drawn and overlay.nav.layout().spacing() == 0


def test_the_radio_check_reads_what_the_page_drew():
    page = SimpleNamespace(sdr=object(), frames=SimpleNamespace(current=False, last_frame_at=None))
    overlay = SimpleNamespace(win=SimpleNamespace(pages={"SDR": page}))
    assert kt.look_sdr(overlay) is None
    page.frames = SimpleNamespace(current=True, last_frame_at=12.0)
    assert kt.look_sdr(overlay)[0] == "pass"
    page.sdr = None
    assert kt.look_sdr(overlay) is None


def test_the_command_waits_for_a_new_result(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    said, sent = [], []
    assert kt.command(["nonsense"], said.append) == 2 and "Usage" in said[-1]
    assert kt.command([], said.append, ask=lambda m: None) == 2 and "not running" in said[-1]
    assert kt.command([], said.append, ask=lambda m: "") == 2 and "Restart" in said[-1]
    assert kt.command([], said.append, ask=lambda m: "no: busy") == 2 and said[-1] == "busy"
    kt.save([{"key": "x", "title": "Old", "state": "fail", "detail": "old"}], "Old")

    def finish(state):
        def nap(_seconds):
            kt.save([{"key": "gps", "title": "GPS", "state": state, "detail": "d"}], "GPS")
        return nap
    ask = lambda m: sent.append(m) or "ok"      # noqa: E731
    assert kt.command(["GPS", "--yes"], said.append, ask, finish("pass")) == 0 and "Old" not in said[-1]
    assert kt.command(["gps"], said.append, ask, finish("fail")) == 1
    assert sent == ["kit-test GPS yes", "kit-test GPS"]
    assert kt.command(["all"], said.append, ask, lambda s: None, limit=2) == 2


def test_a_request_over_the_socket_starts_the_test_and_agrees_only_when_told(window, monkeypatch):
    import threading
    from PyQt6.QtWidgets import QApplication
    from ops_gui import single_instance
    win = window.win
    started = []
    monkeypatch.setattr(kt, "start", lambda w, group, agreed=False, speak=None, hands=None: started.append((group, agreed)))
    assert kt.request(win, "raise") is None
    assert kt.request(win, "kit-test nonsense").startswith("no")
    assert kt.request(win, "kit-test all maybe").startswith("no")
    assert kt.request(None, "kit-test all").startswith("no")
    name = f"aio_kit_test_{time.monotonic_ns()}"
    server = single_instance.start_server(name)
    single_instance.serve_raise_requests(server, lambda: None, lambda text: kt.request(win, text))
    try:
        for message, want in (("kit-test all yes", ("all", True)), ("kit-test GPS", ("GPS", False))):
            replies = []
            asker = threading.Thread(target=lambda m=message: replies.append(kt.send(m, name)))
            asker.start()
            end = time.monotonic() + 10
            while (asker.is_alive() or not started) and time.monotonic() < end:
                QApplication.processEvents()
                time.sleep(0.005)
            assert replies == ["ok"] and started == [want]
            started.clear()
    finally:
        server.close()
    assert kt.send("kit-test all", name) is None
    win.rail_busy = True
    assert "already running" in kt.request(win, "kit-test all")
    win.rail_busy = False


def test_the_dpad_step_plays_itself(window, monkeypatch):
    monkeypatch.setattr(kt, "own_keys", lambda: True)
    monkeypatch.setitem(kt.GROUPS, "quick", ("Quick check", "", (kt.KEYS,)))
    overlay = window.begin("quick")
    said = set()

    def done():
        said.add(overlay.doing)
        return overlay.phase == "done"
    window.until(done, step=0.3)
    assert overlay.results[0]["state"] == "pass", overlay.results
    assert {"Pressing down.", "Pressing left.", "Pressing up."} <= said
    assert window.win.nav_on is False and window.win.current_name() == "Home"
    monkeypatch.setattr(kt, "own_keys", lambda: False)
    overlay.dismiss()
    overlay = window.begin("quick")
    window.until(lambda: overlay.phase == "done", step=0.3)
    assert overlay.results[0]["state"] == "skip"        # the app works, but that says nothing of a missing keyboard


def test_own_keys(tmp_path):
    listing = tmp_path / "devices"
    listing.write_text('N: Name="ClockworkPI uConsole Keyboard"\n')
    assert kt.own_keys(listing) and not kt.own_keys(tmp_path / "none")


OWNER = "LoRa radio belongs to: Meshtastic (meshtastic)\n  Meshtastic  installed  {}\n  MeshCore    not found  stopped\nINFO  No mesh program is running.\n"


def test_lora_is_powered_without_the_mesh_and_put_back(window, monkeypatch):
    calls = []
    fake = SimpleNamespace(GPIO_MAP={"LORA": 16}, GpioController=SimpleNamespace(
        set_gpio=lambda pin, on: calls.append((pin, on)) or 0))
    monkeypatch.setattr("ops_gui.battery_guard.controller", lambda: fake)
    monkeypatch.setattr(reports, "_run", lambda args, timeout=20: OWNER.format("stopped"))
    monkeypatch.setitem(kt.GROUPS, "LORA", ("LoRa", "", (kt.Check("lora", "LoRa", "l", lambda: ("pass", "here"), rail="LORA"),)))
    overlay = window.begin("LORA")
    window.until(lambda: overlay.phase == "done")
    assert calls == [(16, True), (16, False)] and window.moves == []        # never the switch that starts the mesh
    assert overlay.results[0]["state"] == "pass"


def test_a_running_mesh_is_never_given_power(window, monkeypatch):
    monkeypatch.setattr("ops_gui.battery_guard.controller", lambda: pytest.fail("the rail was touched"))
    monkeypatch.setattr(kt, "quiet_lora", lambda on, ctl=None: pytest.fail("powered") if on else (True, ""))
    monkeypatch.setattr(reports, "_run", lambda args, timeout=20: OWNER.format("running"))
    overlay = window.begin("LORA")
    window.until(lambda: overlay.phase == "done")
    assert overlay.results[0]["state"] == "skip" and "could make it send" in overlay.results[0]["detail"]


def test_lora_work_lifts_reset_and_gives_it_back(monkeypatch):
    ran = []

    def run(args, timeout=20):
        ran.append(args)
        return OWNER.format("stopped") if "--lora-owner" in args else "25: no    pd | -- // GPIO25 = none"
    monkeypatch.setattr(reports, "_run", run)
    assert kt.lora_work(lambda: (True, "yes"), lambda s: None) == ("pass", "yes")
    assert ran[-2:] == [["pinctrl", "set", "25", "op", "dh"], ["pinctrl", "set", "25", "no", "pd"]]
    assert kt.lora_work(lambda: (None, "busy"), lambda s: None)[0] == "skip"
    monkeypatch.setattr(reports, "_run", lambda args, timeout=20: OWNER.format("running") if "--lora-owner" in args
                        else "PASS  LORA: meshtasticd is running")
    assert kt.lora_work(lambda: pytest.fail("the radio was touched"))[0] == "pass"


def test_the_dpad_step_behind_another_window_is_skipped_not_failed(window, monkeypatch):
    monkeypatch.setitem(kt.GROUPS, "quick", ("Quick check", "", (kt.KEYS,)))
    monkeypatch.setattr(kt, "in_front", lambda win: False)
    overlay = window.begin("quick")
    window.until(lambda: overlay.phase == "done")
    assert overlay.results[0]["state"] == "skip" and "another window" in overlay.results[0]["detail"]


def test_it_only_comes_forward_when_something_is_in_the_way(window, monkeypatch):
    calls = []
    for name in ("hide", "show", "showFullScreen"):
        monkeypatch.setattr(window.win, name, lambda name=name: calls.append(name))
    kt.come_forward(window.win)
    monkeypatch.setattr(kt, "in_front", lambda win: False)
    kt.come_forward(window.win)                             # no test running: it stays where it is
    assert calls == []
    window.begin("quick")
    kt.come_forward(window.win)
    assert calls == ["hide", "show"]


def test_a_finished_tests_results_do_not_block_the_next_one():
    from types import SimpleNamespace
    win = SimpleNamespace(tour_overlay=None)
    assert not kt.in_the_way(win)
    for phase, blocks in (("test", True), ("restore", True), ("done", False)):
        win.tour_overlay = SimpleNamespace(phase=phase)
        assert kt.in_the_way(win) is blocks
    win.tour_overlay = object()                             # the guide has no phase
    assert kt.in_the_way(win)


class FakeVoice:
    ready = True

    def __init__(self):
        self.said, self.is_busy, self.closed, self.hushed = [], False, False, 0

    def say(self, text):
        self.said.append(text)

    def busy(self):
        return self.is_busy

    def hush(self):
        self.hushed += 1

    def close(self):
        self.closed = True


@pytest.mark.parametrize("words,speak", [("", None), (" speak", True), (" yes quiet", False), (" quiet speak", "no"), (" speak speak", "no")])
def test_a_command_may_choose_the_voice_for_one_test(monkeypatch, words, speak):
    from types import SimpleNamespace
    from PyQt6 import QtCore
    asked = []
    monkeypatch.setattr(QtCore.QTimer, "singleShot", lambda _ms, work: work())
    monkeypatch.setattr(kt, "start", lambda win, group, **how: asked.append(how["speak"]))
    monkeypatch.setattr(kt.narrate, "tool", lambda: "espeak-ng")
    win = SimpleNamespace(tour_overlay=None, rail_busy=False, _closing=False)
    reply = kt.request(win, "kit-test quick" + words)
    assert (reply == "no: unknown test" and asked == []) if speak == "no" else (reply == "ok" and asked == [speak])
    monkeypatch.setattr(kt.narrate, "tool", lambda: None)
    assert kt.request(win, "kit-test quick speak") == "no: " + kt.narrate.MISSING


@pytest.mark.parametrize("setting,speak,heard", [(True, None, True), (False, None, False), (False, True, True), (True, False, False)])
def test_the_choice_for_one_test_beats_the_setting(window, monkeypatch, setting, speak, heard):
    voice = FakeVoice()
    monkeypatch.setattr(kt.narrate, "Narrator", lambda: voice)
    window.win.settings["narration"] = setting
    assert kt.start(window.win, "quick", agreed=True, speak=speak)
    overlay = window.win.tour_overlay
    assert (overlay.voice is voice) is heard and bool(voice.said) is heard
    if heard:
        count = len(overlay.checks)
        assert voice.said[0].startswith("Kit test. ") and voice.said[1].startswith(f"1 of {count}. ")
        overlay.verdict, overlay.job, voice.is_busy = ("pass", "all well"), None, True
        overlay.since = overlay.clock() - overlay.checks[0].seconds - 1
        overlay.tick()
        overlay.tick()
        assert overlay.index == 0 and voice.said.count("Passed. all well") == 1     # waits for its words, says them once
        voice.is_busy = False
        overlay.tick()
        assert overlay.index == 1 and voice.said[-1].startswith(f"2 of {count}. ")
        voice.is_busy, overlay.verdict = True, ("pass", "all well")
        overlay.since = overlay.clock() - 500
        overlay.tick()
        assert overlay.index == 2                                                    # a stuck voice does not hold it
    overlay.end()
    assert not heard or voice.hushed == 1


def test_guide_me_waits_for_each_press_and_hears_the_switch_go_back(window, monkeypatch):
    win, rails = window.win, window.win.snap["rails"]
    monkeypatch.setattr(kt, "choose", lambda *_a: kt.GUIDE)
    assert kt.start(win, "GPS")
    overlay = win.tour_overlay
    overlay.timer.stop()
    overlay.clock = lambda: window.clock.now
    overlay.turn_at = window.clock.now
    assert overlay.hands and overlay.hands_on and overlay.turn == "on" and not win.guide_has_keys()
    assert "switch GPS on" in overlay.description.text() and overlay.next_button.text() == "Do it for me"
    assert not overlay.mask().isEmpty() and overlay.mask().boundingRect() == overlay.card.geometry()
    for _ in range(20):
        window.clock.now += 1
        overlay.tick()
    assert overlay.turn == "on" and window.moves == []      # it waits, and switches nothing itself
    rails["GPS"] = "on"
    win.rebuild_tabs()
    overlay.tick()
    assert overlay.turn == "tab" or win.current_name() == "GPS"
    win.goto(win.names.index("GPS"))
    window.until(lambda: overlay.turn == "off")
    assert overlay.verdict[0] == "pass"
    rails["GPS"] = "off"
    window.until(lambda: overlay.phase == "done")
    assert window.moves == [] and overlay.results[0]["hand"] and win.guide_has_keys() and overlay.mask().isEmpty()
    assert "(done by hand)" in kt.report_text()


def test_a_guided_step_can_be_handed_over_and_never_sticks(window):
    kits = kt.make_overlay()
    for hand_over in (lambda o: o.press_right(), lambda o: None):               # the key, then simply waiting
        window.moves.clear()
        window.win.tour_overlay = overlay = kits(window.win, "GPS", clock=lambda: window.clock.now, hands=True)
        overlay.show()
        overlay.begin()
        assert overlay.turn == "on"
        hand_over(overlay)
        window.until(lambda o=overlay: o.phase == "done")
        assert window.moves == [("GPS", True), ("GPS", False)] and overlay.results[0]["state"] == "pass"
        overlay.dismiss()


def test_guided_lora_is_never_the_persons_switch(window):
    overlay = kt.make_overlay()(window.win, "LORA", clock=lambda: 0.0, hands=True)
    assert "on" not in overlay.turns_for(kt.LORA)           # that switch starts the mesh
    overlay.pool.shutdown()


def test_guided_dpad_and_ending_during_a_turn(window, monkeypatch):
    monkeypatch.setitem(kt.GROUPS, "quick", ("Quick check", "", (kt.KEYS,)))
    monkeypatch.setattr(kt, "own_keys", lambda: True)
    win = window.win
    win.tour_overlay = overlay = kt.make_overlay()(win, "quick", clock=lambda: window.clock.now, hands=True)
    overlay.show()
    overlay.begin()
    assert overlay.turn == "keys"
    target = win.nav_into_page(win.nav_widgets())
    win.nav_to(target)
    for way in ("down", "down", "right", "left", "up", "down"):
        overlay.tick()
        win.nav(way)
    window.until(lambda: overlay.phase == "done")
    assert overlay.results[0]["state"] == "pass" and overlay.results[0]["hand"]
    overlay.dismiss()
    win.tour_overlay = overlay = kt.make_overlay()(win, "GPS", clock=lambda: window.clock.now, hands=True)
    overlay.show()
    overlay.begin()
    overlay.act("b")
    assert not overlay.hands_on and win.guide_has_keys()
    window.until(lambda: overlay.phase == "done")
    assert window.moves == []


def test_the_choice_is_asked_once_and_no_starts_nothing(window, monkeypatch):
    from ops_gui import dialogs
    seen = []
    monkeypatch.setattr(dialogs, "menu", lambda parent, options, title, text: seen.append((options, text)))
    assert not kt.start(window.win, "GPS") and window.win.tour_overlay is None
    assert [o[0] for o in seen[0][0]] == ["Do it for me", "Guide me"] and "GPS" in seen[0][1]


def test_a_slow_app_is_not_called_an_old_one(tmp_path, monkeypatch):
    import socket
    from ops_gui import kit_test
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    said = []
    assert kit_test.send("kit-test quick", "gone", .2) is None
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(tmp_path / "slow"))
        server.listen(1)                                    # it takes the call and never answers
        assert kit_test.send("kit-test quick", "slow", .2) == kit_test.BUSY_APP
    assert kit_test.command(["quick"], say=said.append, ask=lambda _m: kit_test.BUSY_APP) == 2
    assert kit_test.command(["quick"], say=said.append, ask=lambda _m: "") == 2
    assert said[0].startswith("The Ops app is too busy") and said[1] == kit_test.OLD_APP
