"""Who gets the SDR dongle (#549). Fake service states and processes only: nothing real is stopped or started."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import aiov2_ctl as a
from ops_gui import sdr_owner as gui


def proc(pid, name, ppid=1, args=None):
    return {"pid": pid, "ppid": ppid, "name": name, "args": args or [name]}


def units(readsb=(True, "inactive"), ais=(False, "inactive")):
    return {"readsb.service": readsb, "ais-catcher.service": ais}


def state(services=None, processes=(), **over):
    services = services or units()
    return dict({"readable": None not in services.values(), "holders": a.sdr_holders(services, list(processes)),
                 "units": services, "sdrpp": True, "ais": True, "rail": "on", "display": True, "root": False}, **over)


READSB_ON = units(readsb=(True, "active"))
APP = proc(50, "python3", args=["/usr/bin/python3", "-m", "ops_gui"])


def ids(items):
    return [h["id"] for h in items]


def test_the_readsb_service_is_one_holder_not_two():
    held = a.sdr_holders(READSB_ON, [proc(10, "readsb")])
    assert [(h["id"], h["owner"], h["kind"]) for h in held] == [("readsb.service", "adsb", "service")]


def test_a_service_waiting_to_retry_counts_as_holding():
    assert ids(a.sdr_holders(units(readsb=(True, "activating")), [])) == ["readsb.service"]


def test_readsb_fed_over_the_network_is_left_alone():
    net = proc(10, "readsb", args=["readsb", "--net-only"])
    assert a.sdr_holders(READSB_ON, [net]) == []
    assert a.sdr_holders(units(), [proc(11, "readsb", 5, ["readsb", "--net-only"])]) == []


def test_what_the_app_started_is_the_apps_but_sdrpp_never_is():
    held = a.sdr_holders(units(), [APP, proc(51, "rtl_sdr", 50), proc(52, "sdrpp", 50), proc(53, "bash", 50),
                                   proc(54, "rtl_fm", 53), proc(60, "rtl_fm", 2), proc(70, "firefox")])
    assert [(h["id"], h["kind"]) for h in held] == [("rtl_sdr:51", "app"), ("sdrpp:52", "program"),
                                                    ("rtl_fm:54", "app"), ("rtl_fm:60", "program")]


def test_a_parent_loop_ends():
    assert a.sdr_holders(units(), [proc(1, "x", 2), proc(2, "rtl_fm", 1)])[0]["kind"] == "program"


@pytest.mark.parametrize("owner, stops, start, after", [
    ("app", ["readsb.service", "sdrpp:9"], "", "app"),
    ("adsb", ["sdrpp:9"], "", ""),
    ("ais", ["readsb.service", "sdrpp:9"], "", "ais"),
    ("sdrpp", ["readsb.service"], "", ""),
])
def test_everything_but_the_new_owner_is_stopped(owner, stops, start, after):
    plan = a.sdr_owner_plan(owner, state(READSB_ON, [proc(9, "sdrpp")]))
    assert (ids(plan["stops"]), plan["start"], plan["after"], plan["problem"]) == (stops, start, after, "")


def test_starts_and_the_rail_are_named():
    assert a.sdr_plan_lines(a.sdr_owner_plan("adsb", state(rail="off", processes=[proc(9, "sdrpp")]))) == [
        "Stops SDR++ (process 9).", "Switches the SDR rail on.", "Starts readsb.service."]
    assert a.sdr_plan_lines(a.sdr_owner_plan("sdrpp", state(READSB_ON))) == ["Stops readsb.service.", "Opens SDR++."]
    service = a.sdr_owner_plan("ais", state(units(ais=(True, "inactive"))))
    assert (service["start"], service["after"]) == ("service", "")
    assert a.sdr_owner_plan("app", state(rail="unknown"))["rail"] is False


@pytest.mark.parametrize("owner, over, words", [
    ("adsb", {"services": units(readsb=(False, "inactive"))}, "readsb is not installed"),
    ("ais", {"ais": False}, "AIS-catcher is not installed"),
    ("sdrpp", {"sdrpp": False}, "SDR++ is not installed"),
    ("sdrpp", {"root": True}, "without sudo"),
    ("sdrpp", {"display": False}, "needs the desktop"),
    ("app", {"services": units(readsb=None)}, "Could not read"),
])
def test_reasons_it_cannot_be_done(owner, over, words):
    assert words in a.sdr_owner_plan(owner, state(**over))["problem"]


def test_the_apps_own_ais_decoder_already_is_ais_catcher():
    plan = a.sdr_owner_plan("ais", state(processes=[APP, proc(51, "AIS-catcher", 50)]))
    assert (plan["stops"], plan["app"], plan["after"]) == ([], [], "")


class Board:
    """A pretend uConsole: stops and starts change what the next look finds."""
    def __init__(self, monkeypatch, services=None, processes=(), rail="on", stubborn=False, stop=0, start=0):
        self.services, self.processes = dict(services or units()), list(processes)
        self.rail, self.stubborn, self.stop, self.start = rail, stubborn, stop, start
        self.did = []
        monkeypatch.setattr(a, "sdr_owner_state", lambda: state(dict(self.services), self.processes, rail=self.rail))
        monkeypatch.setattr(a, "sdr_process_list", lambda: list(self.processes))
        monkeypatch.setattr(a, "sdr_unit_state", self.services.get)
        monkeypatch.setattr(a.GpioController, "_run_service", self.service)
        monkeypatch.setattr(a, "_sdr_rail_on", self.rail_on)
        monkeypatch.setattr(a.os, "kill", self.kill)
        monkeypatch.setattr(a.subprocess, "Popen", self.popen)
        monkeypatch.setattr(a.time, "sleep", lambda s: None)
        monkeypatch.setattr(a, "sdr_sound_note", lambda: "")
        monkeypatch.setattr(a, "readsb_json_present", lambda: True)

    def service(self, action, unit):
        self.did.append(f"{action} {unit}")
        code = getattr(self, action)
        if code == 0:
            self.services[unit] = (True, "active" if action == "start" else "inactive")
        return code

    def rail_on(self):
        self.did.append("rail")
        self.rail = "on"
        return True

    def kill(self, pid, sig):
        self.did.append(f"kill {pid} {int(sig)}")
        if not self.stubborn:
            self.processes = [p for p in self.processes if p["pid"] != pid]

    def popen(self, argv, **kw):
        assert kw["start_new_session"]
        self.did.append("open " + argv[0])
        return NS(poll=lambda: None)


def test_without_yes_nothing_is_touched(monkeypatch, capsys):
    board = Board(monkeypatch, READSB_ON, [proc(9, "gqrx")])
    for owner in a.SDR_OWNERS:
        assert a.sdr_owner_command(owner) == 0
    assert a.sdr_owner_command("status") == 0
    assert board.did == []
    out = capsys.readouterr().out
    assert "Stops readsb.service." in out and "Stops gqrx (process 9)." in out
    assert "Nothing has been changed. To do it: aiov2_ctl --sdr-owner sdrpp --yes" in out


def test_all_four_in_turn(monkeypatch, capsys):
    board = Board(monkeypatch, READSB_ON, rail="off")
    assert a.sdr_owner_command("sdrpp", yes=True) == 0
    assert board.did == ["stop readsb.service", "rail", "open sdrpp"]
    board.did.clear()
    board.processes = [proc(9, "sdrpp")]
    assert a.sdr_owner_command("adsb", yes=True) == 0
    assert board.did == ["kill 9 15", "start readsb.service"]
    board.did.clear()
    assert a.sdr_owner_command("ais", yes=True) == 0
    assert a.sdr_owner_command("app", yes=True) == 0
    assert board.did == ["stop readsb.service"]
    out = capsys.readouterr().out
    assert "Stopping SDR++ (process 9)." in out and "Stopping readsb.service." in out


def test_a_failed_stop_or_a_program_that_stays_starts_nothing(monkeypatch, capsys):
    board = Board(monkeypatch, READSB_ON, stop=1)
    assert a.sdr_owner_command("sdrpp", yes=True) == 1
    assert board.did == ["stop readsb.service"]
    assert "sudo systemctl stop readsb.service" in capsys.readouterr().err
    board = Board(monkeypatch, processes=[proc(9, "sdrpp")], stubborn=True)
    assert a.sdr_owner_command("adsb", yes=True) == 1
    assert board.did == ["kill 9 15"]
    assert "still has the dongle" in capsys.readouterr().err


def test_a_failed_start_does_not_bring_the_old_owner_back(monkeypatch, capsys):
    board = Board(monkeypatch, processes=[proc(9, "sdrpp")], start=1)
    assert a.sdr_owner_command("adsb", yes=True) == 1
    assert board.did == ["kill 9 15", "start readsb.service"]
    assert "Could not start readsb.service" in capsys.readouterr().err


def test_the_apps_receiver_is_never_stopped_from_outside(monkeypatch, capsys):
    board = Board(monkeypatch, processes=[APP, proc(51, "rtl_sdr", 50), proc(9, "sdrpp")])
    assert a.sdr_owner_command("adsb", yes=True) == 1
    assert board.did == []
    assert "Stop it there first" in capsys.readouterr().err


def test_only_what_the_question_named_is_stopped(monkeypatch, capsys):
    board = Board(monkeypatch, READSB_ON, [proc(9, "gqrx")])
    assert a.sdr_owner_command("sdrpp", yes=True, expected="readsb.service") == 1
    assert a.sdr_owner_command("sdrpp", yes=True, expected="") == 1
    assert board.did == []
    assert "since you were asked" in capsys.readouterr().err
    assert a.sdr_owner_command("sdrpp", yes=True, expected="readsb.service,gqrx:9") == 0


def test_a_reused_process_number_is_not_signalled(monkeypatch):
    board = Board(monkeypatch, processes=[proc(9, "bash")])
    assert a._sdr_stop({"id": "gqrx:9", "kind": "program"}) is True
    assert board.did == []


def test_reading_services_and_processes(monkeypatch, tmp_path):
    monkeypatch.setattr(a.GpioController, "run", lambda argv: "LoadState=loaded\nActiveState=active")
    assert a.sdr_unit_state("readsb.service") == (True, "active")
    monkeypatch.setattr(a.GpioController, "run", lambda argv: "LoadState=not-found\nActiveState=inactive")
    assert a.sdr_unit_state("readsb.service") == (False, "inactive")
    monkeypatch.setattr(a.GpioController, "run", lambda argv: None)
    assert a.sdr_unit_state("readsb.service") is None
    for pid, stat in ((7, "7 (odd) name) S 3 0"), (8, "8 (sdrpp) Z 1 0")):
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "stat").write_text(stat)
        (tmp_path / str(pid) / "cmdline").write_bytes(b"a\0b\0")
    (tmp_path / "9").mkdir()
    assert a.sdr_process_list(tmp_path) == [{"pid": 7, "ppid": 3, "name": "odd) name", "args": ["a", "b", ""]}]


def test_the_sound_note_is_for_debian_13_without_the_sink(tmp_path):
    trixie = {"ID": "debian", "VERSION_ID": "13"}
    config = tmp_path / "config.json"
    assert "linux_pulseaudio_sink" in a.sdr_sound_note(trixie, config)
    assert "linux_pulseaudio_sink" in a.sdr_sound_note(trixie)           # SDR++ has never been opened
    config.write_text('{"moduleInstances": {"Out": {"module": "linux_pulseaudio_sink"}}}')
    assert a.sdr_sound_note(trixie, config) == ""
    assert a.sdr_sound_note({"ID": "debian", "VERSION_ID": "12"}, tmp_path / "none") == ""


def test_the_command_line(monkeypatch):
    monkeypatch.setattr(a, "apply_configured_resistance", lambda: None)
    monkeypatch.setattr(a, "unfinished_notice_for", lambda *x: None)
    for argv, expected in ((["--sdr-owner"], ("status", False, False, None)),
                           (["--sdr-owner", "SDRPP", "--yes"], ("sdrpp", True, False, None)),
                           (["--sdr-owner", "app", "--json"], ("app", False, True, None))):
        command = Mock(return_value=0)
        monkeypatch.setattr(a, "sdr_owner_command", command)
        with pytest.raises(SystemExit):
            a.main(argv)
        command.assert_called_once_with(*expected)
    with pytest.raises(SystemExit) as stop:
        a.main(["--sdr-owner", "gqrx"])
    assert stop.value.code
    assert "--sdr-owner" in a.HELP_TEXT and "--sdr-owner" in a.BASH_COMPLETION


# ---- the app
def window(yes=True, **over):
    win = NS(asked=[], said=[], opened=[], pages={}, auto_rails={"SDR"}, snap={"rails": {"SDR": "on"}})
    win.ask = lambda text: win.asked.append(text) or yes
    win.say = lambda text, seconds=6: win.said.append(text)
    win.open_tab = lambda name, then: win.opened.append(name) or then()
    win.__dict__.update(over)
    return win


def controller(monkeypatch, board_args, calls):
    """The app's calls answered by the real controller code over a pretend board."""
    import contextlib
    import io
    board = Board(monkeypatch, **board_args)

    def ask(args, timeout=20):
        calls.append(args)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = a.sdr_owner_command(args[0], "--yes" in args, "--json" in args,
                                       args[-1] if "--expected" in args else None)
        return code == 0, (out if code == 0 else err).getvalue().strip()
    return board, ask


def now(work, done):
    done(work())


def test_no_leaves_everything_alone(monkeypatch):
    calls = []
    board, ask = controller(monkeypatch, {"services": READSB_ON}, calls)
    win, done = window(yes=False), Mock()
    gui.choose(win, "sdrpp", done, ask, now)
    assert win.asked == ["Give the SDR dongle to SDR++?\n\nStops readsb.service.\nOpens SDR++."]
    assert (calls, board.did) == ([["sdrpp", "--json"]], [])
    assert win.auto_rails == {"SDR"} and win.sdr_owner_busy is False
    done.assert_called_once()


def test_yes_stops_the_apps_radio_first_and_passes_on_what_was_named(monkeypatch):
    from ops_gui import controls
    calls = []
    board, ask = controller(monkeypatch, {"services": READSB_ON}, calls)
    stopped = Mock()
    monkeypatch.setattr(controls, "stop_radio", stopped)
    win = window(pages={"SDR": NS(sdr=object(), starting=False)})
    gui.choose(win, "sdrpp", None, ask, now)
    assert "Stops the radio in this app.\nStops readsb.service." in win.asked[0]
    stopped.assert_called_once_with(win)
    assert calls[1] == ["sdrpp", "--yes", "--expected", "readsb.service"]
    assert board.did == ["stop readsb.service", "open sdrpp"]
    assert win.said == ["SDR++ has the dongle now."] and win.auto_rails == set()


def test_choosing_the_app_opens_the_sdr_tab_and_starts_it(monkeypatch):
    calls = []
    board, ask = controller(monkeypatch, {"services": READSB_ON}, calls)
    panel = NS(sdr=None, starting=False, retry=Mock())
    win = window(pages={"SDR": panel})
    gui.choose(win, "app", None, ask, now)
    assert board.did == ["stop readsb.service"] and win.opened == ["SDR"]
    panel.retry.assert_called_once()


def test_choosing_ais_starts_the_apps_decoder(monkeypatch):
    calls = []
    _, ask = controller(monkeypatch, {"services": READSB_ON}, calls)
    card = NS(spec=NS(key="ais"), running=lambda: False, toggle=Mock())
    win = window(pages={"Decoders": NS(cards=[card])})
    gui.choose(win, "ais", None, ask, now)
    assert "Starts the AIS decoder in this app." in win.asked[0]
    card.toggle.assert_called_once()


def test_ais_already_running_here_is_left_running(monkeypatch):
    _, ask = controller(monkeypatch, {"processes": [APP, proc(51, "AIS-catcher", 50)]}, [])
    card = NS(spec=NS(key="ais"), running=lambda: True)
    win = window(pages={"Decoders": NS(cards=[card])})
    gui.choose(win, "ais", None, ask, now)
    assert win.asked == [] and win.said == ["AIS-catcher already has the dongle."]


def test_failures_and_an_old_controller_are_said(monkeypatch):
    _, ask = controller(monkeypatch, {"services": READSB_ON, "stop": 1}, [])
    win = window()
    gui.choose(win, "sdrpp", None, ask, now)
    assert "Could not stop readsb.service" in win.said[0]
    for answer in ((False, "Usage"), (True, "not json"), (True, "[]"), OSError("x")):
        win = window()
        gui.choose(win, "app", None, None, lambda work, done, answer=answer: done(answer))
        assert win.said == [gui.OLD] and win.asked == [] and win.sdr_owner_busy is False


def test_the_apps_radio_waits_for_the_rail_to_show():
    win, waits = window(snap={"rails": {"SDR": "off"}}), []
    gui.start_ours(win, "ais", lambda ms, fn: waits.append(fn))
    assert win.opened == [] and len(waits) == 1
    win.snap = {"rails": {"SDR": "on"}}
    waits.pop()()
    assert win.opened == ["Decoders"]


def test_words_are_plain():
    plan = {"stops": [], "app": False, "lines": ["Opens SDR++."], "after": "", "problem": "", "note": "Add the sink."}
    assert gui.question("sdrpp", plan, False).endswith("Add the sink.")
    assert [k for k, _ in gui.CHOICES] == list(a.SDR_OWNERS)
    assert gui.shown("a\nChange it with: x") == "a"
    assert gui.read_plan((True, json.dumps(plan))) == plan


@pytest.mark.parametrize("size", [(1280, 350), (800, 360)])
@pytest.mark.parametrize("depth", [False, True])
def test_the_busy_card_offers_the_choice_and_fits(monkeypatch, tmp_path, size, depth):
    from PyQt6.QtCore import QRect, Qt
    from PyQt6.QtGui import QFontMetrics
    from PyQt6.QtWidgets import QApplication, QCheckBox
    from ops_gui import sdr_panel as sp, style

    qt = QApplication.instance() or QApplication([])
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(style, "DEPTH_CONTROLS", depth)
    picked = Mock()

    class Switch(QCheckBox):
        def show_state(self, on):
            self.setChecked(bool(on))

    monkeypatch.setattr(gui, "pick", picked)
    win = NS(theme="dark")
    panel, _, _ = sp.build_panel(win, Switch)
    try:
        panel.resize(*size)
        panel.show()
        panel.show_no_radio("No RTL-SDR device or tools")
        assert not panel.owner_btn.isVisible()
        panel.show_no_radio("Dongle is busy. Another program (readsb, rtl_fm, gqrx) has it open")
        qt.processEvents()
        button = panel.owner_btn
        assert button.isVisible() and button.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert not button.geometry().intersects(panel.retry_btn.geometry())
        assert button.width() >= button.fontMetrics().horizontalAdvance(button.text())
        view = panel.view.geometry()
        text = QRect(*sp.empty_state_layout(view.width(), view.height(), retry=True, owner=True)[0])
        assert not text.translated(view.topLeft()).intersects(button.geometry())
        flags = Qt.AlignmentFlag.AlignCenter.value | Qt.TextFlag.TextWordWrap.value
        assert QFontMetrics(style.pixel_font(16)).boundingRect(text, flags, panel.view.message).height() <= text.height()
        button.click()
        picked.assert_called_once_with(win)
        panel.deactivate()
        assert not button.isVisible()
    finally:
        panel.close()


def test_the_settings_card_has_the_four_choices_and_only_asks(offline_layout, monkeypatch, tmp_path):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QPushButton
    from ops_gui import app, data

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    data.save_settings({"theme": "dark", "guided_tour_seen": True})
    qt = QApplication.instance() or QApplication([])
    chosen = Mock()
    monkeypatch.setattr(gui, "choose", chosen)
    win = app.build_window()
    try:
        win.resize(1280, 480)
        win.show()
        win.open_tab("Settings")
        win.goto_settings("SDR")
        qt.processEvents()
        ais = next(b for b in win.findChildren(QPushButton) if b.text() == "AIS-catcher")
        row = ais.parentWidget().findChildren(QPushButton)
        assert [b.text() for b in row] == [name for _, name in gui.CHOICES]
        for b in row:
            assert b.isVisible() and not b.isCheckable() and b.focusPolicy() == Qt.FocusPolicy.StrongFocus
            assert b.width() >= b.fontMetrics().horizontalAdvance(b.text())
        chosen.assert_not_called()
        ais.click()
        assert chosen.call_args.args[:2] == (win, "ais")
    finally:
        offline_layout(win)
