"""The fan choice in Settings > Power and the RP1 reading on Home (#546). No real controller or pkexec is run."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import aiov2_ctl as a
from ops_gui import fan_settings as fan

CM4 = "This board has no fan control of its own. It needs a CM5; a CM4 has none, so there is nothing to choose."


def now(work, done):
    done(work())


@pytest.fixture
def controller(tmp_path, capsys, monkeypatch):
    """The real --fan command on a temporary config.txt, behind the interface the card uses."""
    boot, node = tmp_path / "config.txt", tmp_path / "proc/device-tree/cooling_fan"
    boot.write_text("[pi5]\n")
    node.mkdir(parents=True)
    (node / "status").write_bytes(b"okay\0")
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    calls = []

    def ask(args, timeout=20):
        calls.append(args)
        code = a.fan_command(args, tmp_path, boot)
        out, err = capsys.readouterr()
        return code == 0, (out if code == 0 else err or out).strip()

    return NS(ask=ask, calls=calls, boot=boot)


@pytest.fixture(autouse=True)
def asks(monkeypatch):
    monkeypatch.setattr(fan, "confirmed", lambda win, text: win.ask(text))


def window(yes=True):
    return NS(ask=Mock(return_value=yes), say=Mock(), activity=NS(add=Mock()))


def test_it_shows_the_controllers_change_and_makes_it_on_yes(controller):
    win, done = window(), Mock()
    fan.choose(win, "cool", done, controller.ask, now)
    text = win.ask.call_args.args[0]
    for line in a.fan_lines("cool"):
        assert line in text
    assert "backed up first" in text and fan.NOT_YET not in text and len(text.splitlines()) <= 18 and "Curve:" not in text
    assert controller.calls == [["cool"], ["cool", "--yes"]]
    assert "fan_temp0=45000" in controller.boot.read_text()
    assert "Restart" in win.say.call_args.args[0]
    done.assert_called_once_with()


def test_no_changes_nothing_and_a_refusal_is_said(controller):
    win = window(yes=False)
    fan.choose(win, "cool", Mock(), controller.ask, now)
    assert controller.calls == [["cool"]] and controller.boot.read_text() == "[pi5]\n" and not win.say.called
    fan.choose(win, "normal", Mock(), controller.ask, now)
    assert win.say.call_args.args[0] == "Nothing to change." and win.ask.call_count == 1
    controller.boot.write_text("dtparam=fan_temp0=40000\n")
    fan.choose(win, "cool", Mock(), controller.ask, now)
    assert "set by hand" in win.say.call_args.args[0] and win.ask.call_count == 1


def test_only_the_change_itself_runs_as_root():
    ran = []

    def run(args, **_):
        ran.append(args)
        return NS(returncode=126 if args[0] == fan.PKEXEC else 0, stdout="ok", stderr="")

    assert fan.ask_controller(["cool"], run=run) == (True, "ok")
    ok, words = fan.ask_controller(["cool", "--yes"], run=run)
    assert not ok and "cancelled" in words
    assert ran == [["aiov2_ctl", "--fan", "cool"], ["/usr/bin/pkexec", "/usr/local/bin/aiov2_ctl", "--fan", "cool", "--yes"]]
    assert fan.ask_controller([], run=Mock(side_effect=OSError("gone"))) == (False, "gone")


@pytest.mark.parametrize("status, held", [
    ("Fan:     found\nCurve:   cool", "cool"), ("Fan:     none found\nCurve:   normal", "normal"),
    ("Curve:   custom (set by hand in config.txt, left alone)", ""), (CM4, ""), ("Unknown command. Use --help", "")])
def test_the_card_hides_the_choice_when_there_is_none_and_says_why(status, held):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    root = widgets.QWidget()
    layout = widgets.QVBoxLayout(root)
    made = {}

    def choices(options, chosen):
        row = widgets.QWidget(root)
        for value, name in options:
            made[value] = widgets.QPushButton(name, row)
            made[value].setCheckable(True)
        return row, made

    lines = []
    refresh = fan.build(window(), layout, choices, lambda parent, title, hint, control: lines.append(control) or control,
                        lambda text: widgets.QLabel(text), lambda args: (True, status), now)
    refresh()
    assert lines[0].isHidden() is (not held)
    assert [name for name, b in made.items() if b.isChecked()] == ([held] if held else [])
    words = layout.itemAt(0).widget().text()
    assert words == (status.replace("     ", " ").replace("   ", " ") if "Use --help" not in status else "Update aiov2_ctl to set the fan here.")
    root.deleteLater()
    app.processEvents()


def test_home_shows_the_rp1_only_where_there_is_one(offline_layout, tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import app, data
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    assert data.save_settings({"guided_tour_seen": True, "theme": "dark", "home_tab": True})
    win = app.build_window()
    try:
        win.resize(1280, 720)
        win.show()
        home = win.pages["Home"]
        win.goto(list(win.names).index("Home"))
        home.set_slow({})
        assert len(home.content[("vit", 1)]) == 5
        plain = home.grab().toImage()
        home.set_slow({"rp1": 57.4})
        assert home.content[("vit", 1)][5] == "RP1 57C" and len(home.content[("vit", 0)]) == 5
        assert home.grab().toImage() != plain
    finally:
        win.close()
        offline_layout(win)
