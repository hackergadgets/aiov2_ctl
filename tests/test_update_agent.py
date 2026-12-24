"""An update that a script or an agent can look at and finish, and update panels that take the app's look."""
import json
import os

import pytest

import aiov2_ctl as a


def test_report_names_the_one_next_command_for_each_state():
    assert a.update_report("", "beta", "beta", "sudo", False, False, None)["next"] == ""
    assert a.update_report("", "beta", "beta", "sudo", False, False, None)["state"] == "current"
    assert a.update_report("program", "beta", "beta", "sudo", False, False, None)["next"] == "aiov2_ctl --update --yes"
    assert (a.update_report("installer", "beta", "beta", "sudo", False, False, None)["next"]
            == "aiov2_ctl --finish-update --yes")


def test_report_gives_no_next_command_while_another_install_runs():
    report = a.update_report("installer", "beta", "beta", "sudo", True, False, None)
    assert report["busy"] is True and report["next"] == ""


def test_report_has_fixed_keys_and_keeps_only_the_plain_parts_of_the_last_run():
    last = {"phase": "install", "outcome": "ok", "failed": [], "left": [], "restart": True, "finished": 5.0,
            "features": ["core"], "started": 1.0, "version": 1}
    report = a.update_report("", None, None, None, False, True, last, ["tray", "other"])
    assert sorted(report) == ["branch", "busy", "channel", "installer_open", "last", "next", "release_check",
                              "root", "stale",
                              "state", "version"]
    assert sorted(report["last"]) == ["failed", "finished", "left", "outcome", "phase", "restart"]
    assert report["stale"] == ["tray"] and report["installer_open"] is True
    json.dumps(report)


def test_stale_programs_are_the_ones_started_before_the_code_changed():
    started = {1: 100.0, 2: 300.0}.get
    assert a.stale_programs(200.0, {"tray": [1], "app": [2]}, started) == ["tray"]
    assert a.stale_programs(200.0, {"tray": [], "app": [1, 2]}, started) == ["app"]
    assert a.stale_programs(None, {"tray": [1]}, started) == []
    assert a.stale_programs(200.0, {"tray": [9]}, started) == []


def test_status_lines_say_what_to_run_and_what_is_still_old():
    report = a.update_report("installer", "beta", "beta", "sudo", False, True, {"phase": "install", "outcome": "ok"},
                             ["tray", "app"])
    text = "\n".join(a.update_status_lines(report))
    assert "Next: aiov2_ctl --finish-update --yes" in text
    assert "beta channel, branch beta" in text
    assert "An installer window is open" in text
    assert "the tray and the Ops app" in text


def test_lock_check_only_looks(tmp_path):
    path = tmp_path / "lock"
    assert a.privileged_lock_busy(path) is False            # no file: nothing holds it
    path.write_text("")
    assert a.privileged_lock_busy(path) is False
    token = a.acquire_privileged_lock(path=path, environ={})
    try:
        assert a.privileged_lock_busy(path) is True
    finally:
        a.release_lock(token)
    assert a.privileged_lock_busy(path) is False             # and looking did not keep it


def test_installer_window_check_asks_for_the_installed_program_only():
    seen = []

    def run(cmd, timeout=0):
        seen.append(cmd)
        return 1, "", ""
    assert a.installer_window_open(run) is False
    assert seen[0][:2] == ["pgrep", "-f"] and seen[0][2].endswith(" --(carry-on|installer)")
    assert a.installer_window_open(lambda cmd, timeout=0: (0, "12\n", "")) is True


def test_finish_does_nothing_when_there_is_nothing_to_finish(monkeypatch, capsys):
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(a, "pending_update", lambda: "")
    monkeypatch.setattr(a, "finish_update", lambda **_: pytest.fail("must not run the installer"))
    assert a.finish_update_command(["--yes"]) == 0
    assert "Nothing to finish" in capsys.readouterr().out


def test_finish_refuses_root_and_waits_for_another_install(monkeypatch, capsys):
    monkeypatch.setattr(a, "finish_update", lambda **_: pytest.fail("must not run the installer"))
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    assert a.finish_update_command(["--yes"]) == 1
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(a, "pending_update", lambda: "installer")
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: True)
    assert a.finish_update_command(["--yes"]) == 1
    assert "Another install is running" in capsys.readouterr().out


def test_finish_never_asks_without_a_terminal_unless_told_yes(monkeypatch, capsys):
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(a, "pending_update", lambda: "installer")
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: False)
    monkeypatch.setattr(a.sys.stdin, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(a, "finish_update", lambda **_: pytest.fail("must not run the installer"))
    assert a.finish_update_command([], ask=lambda _: pytest.fail("must not ask")) == 1
    assert "aiov2_ctl --finish-update --yes" in capsys.readouterr().out


def test_finish_with_yes_runs_the_installer_once_and_reports(monkeypatch, capsys):
    states = iter(["installer", ""])
    calls = []
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(a, "pending_update", lambda: next(states))
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: False)
    monkeypatch.setattr(a, "finish_update", lambda **kw: calls.append(kw) or 0)
    monkeypatch.setattr(a, "gather_update_report", lambda: a.update_report("", None, None, None, False, False, None, ["app"]))
    assert a.finish_update_command(["--yes"], ask=lambda _: pytest.fail("must not ask")) == 0
    assert calls == [{"two_steps": False, "choose": False}]
    out = capsys.readouterr().out
    assert "Update finished." in out and "the Ops app" in out


def test_finish_reports_an_installer_that_ran_but_left_it_unfinished(monkeypatch, capsys):
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(a, "pending_update", lambda: "installer")
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: False)
    monkeypatch.setattr(a, "finish_update", lambda **_: 0)
    assert a.finish_update_command(["--yes"]) == 1
    assert "still reads as unfinished" in capsys.readouterr().out


def test_new_code_in_the_checkout_goes_in_by_the_checked_update_path(monkeypatch):
    seen = []
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(a, "pending_update", lambda: "program")
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: False)
    monkeypatch.setattr(a, "finish_update", lambda **_: pytest.fail("must not skip the checks"))
    monkeypatch.setattr(a, "update_self", lambda confirmed=False: seen.append(confirmed) or 0)
    assert a.finish_update_command(["--yes"]) == 0 and seen == [True]


def test_both_commands_reject_stray_arguments(capsys):
    assert a.update_status_command(["--fetch"]) == 2
    assert a.finish_update_command(["--now"]) == 2


def test_finish_prompt_closes_itself_once_nothing_is_left():
    assert a.finish_prompt_stale(False) is True
    assert a.finish_prompt_stale(True) is False


def test_a_panel_stays_plain_when_the_app_is_not_there_or_its_look_fails():
    assert a.themed_panel(object(), module=lambda name: None, app=object()) is False

    class Broken:
        @staticmethod
        def style_panel(panel, app):
            raise RuntimeError("no fonts")
    assert a.themed_panel(object(), module=lambda name: Broken, app=object()) is False


def test_a_panel_takes_the_apps_look_when_it_is_there():
    seen = []

    class Look:
        @staticmethod
        def style_panel(panel, app):
            seen.append((panel, app))
    assert a.themed_panel("panel", module=lambda name: Look if name == "look" else None, app="app") is True
    assert seen == [("panel", "app")]


def test_tray_panels_and_the_installer_window_ask_for_the_look():
    import aio_controller.gui as gui
    import aio_controller.install as install
    import inspect
    assert inspect.getsource(gui).count("themed_panel(box)") == 2          # finish the update, and the battery one
    assert "apply_installer_look(app)" in inspect.getsource(install.run_installer)


def test_saved_look_is_read_and_never_written(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path))
    from PyQt6.QtWidgets import QApplication, QMessageBox
    from ops_gui import look, style
    app = QApplication.instance() or QApplication([])
    before = (dict(style.TOKENS["dark"]), dict(style.TOKENS["light"]), style.SPECTRAL, style.HIGH_CONTRAST,
              style.FONT_OVERRIDE)
    sheet = app.styleSheet()
    try:
        box = QMessageBox()
        assert look.style_panel(box, app, {"theme": "light", "accent": "#1f8a70"}) == "light"
        assert box.objectName() == "opsPanel" and "#opsPanel" in box.styleSheet()
        assert app.styleSheet() == sheet                       # the rest of the tray is left alone
        assert style.TOKENS["light"]["accent"].lower() == "#1f8a70"
        assert look.style_panel(QMessageBox(), app, {"theme": "dark"}) == "dark"
        assert look.style_panel(QMessageBox(), app, "not settings") in ("dark", "light")
        assert not (tmp_path / "config").exists()              # nothing saved
        assert look.panel_skin_dir().endswith("skin-panels")   # never the running app's own images
        assert not os.path.exists(os.path.join(str(tmp_path), ".cache", "ops_gui", "skin"))
    finally:
        style.set_feature(before[0]["accent"])
        style.set_spectral(before[2])
        style.set_contrast(before[3])
        style.set_font(before[4])


def test_installer_rules_never_size_the_tick_boxes():
    from ops_gui import look
    assert "indicator" not in a.INSTALLER_THEMED_STYLE
    assert "indicator" not in look.installer_sheet()
    assert "QLabel#heading" in look.installer_sheet()
    assert a.installer_themed_style(lambda name: None) == a.INSTALLER_THEMED_STYLE

    class Broken:
        @staticmethod
        def installer_sheet():
            raise RuntimeError("no look")
    assert a.installer_themed_style(lambda name: Broken) == a.INSTALLER_THEMED_STYLE
    assert a.installer_themed_style(lambda name: look) == look.installer_sheet()
