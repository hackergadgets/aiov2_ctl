"""Finishing an update the original aiov2_ctl started: when it is noticed, that it happens once, and what it runs."""
import json
import subprocess
import time
from types import SimpleNamespace
from unittest import mock

import pytest

import aiov2_ctl as a

OLD_META = {"repo_path": "/home/me/aiov2_ctl", "remote": "https://github.com/hackergadgets/aiov2_ctl.git", "branch": "main"}


def original(meta, installed="new", checkout="new", result=False):
    return a.installed_by_original(meta, lambda: installed, lambda: checkout, lambda: result)


def test_the_original_handover_is_recognised():
    assert original(OLD_META)
    assert original({k: v for k, v in OLD_META.items() if k != "remote"})        # it left this out when git failed


@pytest.mark.parametrize("meta", [
    None, [], {}, {"repo_path": "/x"}, {**OLD_META, "repo_path": ""}, {**OLD_META, "branch": None},
    {**OLD_META, "features": ["core"]},                                          # --install --only of ours
    {**OLD_META, "journal": {"completed": False}},                               # ours, stopped half way
    {**OLD_META, "features": ["core"], "journal": {"completed": True}, "installed_by": "new"}])
def test_our_own_installs_and_damaged_records_are_not(meta):
    assert not original(meta)


def test_not_when_the_programs_differ_or_an_install_of_ours_has_a_result():
    assert not original(OLD_META, checkout="newer")          # pulled and not put in place: --update does that
    assert not original(OLD_META, installed=None, checkout=None)
    assert not original(OLD_META, result=True)


def test_an_ordinary_computer_pays_for_no_hashing():
    never = mock.Mock(side_effect=AssertionError("read a file"))
    assert not a.installed_by_original({**OLD_META, "installed_by": "x"}, never, never, never)


@pytest.fixture
def device(monkeypatch, tmp_path):
    """A computer straight after the original's updater: its record and settings, this program installed."""
    home, repo, system = tmp_path / "home", tmp_path / "aiov2_ctl", tmp_path / "system"
    for folder in (home, repo, system):
        folder.mkdir()
    program = system / "aiov2_ctl"
    for path in (program, repo / "aiov2_ctl.py"):
        path.write_text("print('new')\n")
    (system / "install.json").write_text(json.dumps({**OLD_META, "repo_path": str(repo)}))
    (system / "config.json").write_text(json.dumps(
        {"rails_on_boot": {"GPS": True, "LORA": False, "SDR": False, "USB": True}, "mesh_on_boot": True}, indent=2))
    for name, value in {"CONTROLLER_PATH": str(program), "INSTALLED_PATH": str(program),
                        "INSTALL_META_PATH": str(system / "install.json"), "CONFIG_PATH": str(system / "config.json"),
                        "INSTALL_RESULT_PATH": str(system / "install-result.json"),
                        "privileged_lock_busy": lambda: False, "can_open_window": lambda: True}.items():
        monkeypatch.setattr(a, name, value)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(a.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(a, "USER_CONFIG_PATH", str(home / ".config" / "aiov2_ctl" / "config.json"))
    return SimpleNamespace(home=home, repo=repo, system=system, program=program, opened=[])


def test_the_first_command_opens_the_window(device):
    popen = mock.Mock()
    assert a.carry_on_from("--gui", [], popen) == "opened"
    assert popen.call_args.args[0] == ["/usr/bin/python3", str(device.program), "--carry-on"]
    assert popen.call_args.kwargs["start_new_session"] is True


@pytest.mark.parametrize("arg", ["--install", "--update", "--apply-boot-rails", "--version", "--uninstall", "--installer",
                                 "--carry-on", "--finish-update", "--update-status"])
def test_commands_that_must_stay_as_they_are_do_not(device, arg):
    popen = mock.Mock()
    assert a.carry_on_from(arg, [], popen) == "" and not popen.called


def test_not_while_something_is_installing_or_when_run_from_somewhere_else(device, monkeypatch):
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: True)
    assert not a.handover_waiting()
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: False)
    assert a.handover_waiting()
    monkeypatch.setattr(a, "CONTROLLER_PATH", str(device.repo / "aiov2_ctl.py"))
    assert not a.handover_waiting()


def test_it_runs_once_only(device):
    windows = []
    run = lambda **kw: windows.append(kw) or kw["carry_on"][1](False) or 0
    assert a.carry_on_command([], run) == 0 and len(windows) == 1
    assert a.carry_on_command([], run) == 1 and len(windows) == 1
    popen = mock.Mock()
    assert a.carry_on_from("--gui", [], popen) == "told" and not popen.called
    assert json.loads(a.carry_on_path().read_text())["outcome"] == "failed"
    assert a.carry_on_command(["--again"], run) == 0 and len(windows) == 2      # the tray's Finish now


def test_a_window_closed_before_installing_is_offered_again_with_the_tray_only(device):
    windows = []
    run = lambda **kw: windows.append(kw) or 0
    assert a.carry_on_command([], run) == 0 and json.loads(a.carry_on_path().read_text())["outcome"] == "later"
    popen = mock.Mock()
    assert a.carry_on_from("--status", [], popen) == "told" and not popen.called
    assert a.carry_on_from("--gui", [], popen) == "opened" and popen.called
    assert a.carry_on_command([], run) == 0 and len(windows) == 2


def test_a_try_that_cannot_be_written_down_is_not_made(device):
    (device.home / ".config").write_text("a file where the folder goes")
    window = mock.Mock()
    assert a.carry_on_command([], window) == 1 and not window.called


def test_with_no_screen_it_says_the_one_command_and_leaves_the_window_for_later(device, monkeypatch, capsys):
    monkeypatch.setattr(a, "can_open_window", lambda: False)
    monkeypatch.setattr(a.sys.stderr, "isatty", lambda: True, raising=False)
    assert a.carry_on_from("--status", [], mock.Mock()) == "told"
    said = capsys.readouterr()
    assert said.out == "" and "Your update has been downloaded" in said.err and "aiov2_ctl --finish-update" in said.err
    assert not a.carry_on_tried()


def test_ssh_is_not_a_screen_of_its_own(monkeypatch):
    monkeypatch.setenv("DISPLAY", "localhost:10.0")
    monkeypatch.setenv("SSH_CONNECTION", "1 2 3 4")
    assert not a.can_open_window()


def test_a_script_reading_the_answer_is_told_nothing(device, monkeypatch, capsys):
    monkeypatch.setattr(a, "can_open_window", lambda: False)
    a.carry_on_from("--status", [], mock.Mock())
    assert capsys.readouterr() == ("", "")
    assert a.carry_on_from("--status", ["--json"], mock.Mock()) == ""


def test_a_bad_ending_leaves_the_tray_and_the_settings_alone(device):
    before = (device.system / "config.json").read_bytes()
    a.claim_carry_on()
    replace = mock.Mock()
    a.carry_on_finished(False, replace)
    assert not replace.called and json.loads(a.carry_on_path().read_text())["outcome"] == "failed"
    assert a.carry_on_tried() and a.handover_waiting()
    assert (device.system / "config.json").read_bytes() == before


def test_a_good_ending_swaps_the_tray_only_if_there_was_one(device):
    popen, close = mock.Mock(), mock.Mock()
    assert not a.replace_trays(popen, lambda: [], close) and not popen.called
    assert a.replace_trays(popen, lambda: [41], close)
    close.assert_called_once_with([41])
    assert popen.call_args.args[0] == ["/usr/bin/python3", str(device.program), "--gui"]


def test_the_original_settings_are_read_where_they_are(device):
    """Same file, same keys, same service: there is nothing to convert, so nothing can be lost."""
    assert a.get_rails_on_boot_config(system_only=True) == {"GPS": True, "LORA": False, "SDR": False, "USB": True}
    assert a.read_boot_rail_config() == a.get_rails_on_boot_config()
    assert a.read_boot_flag(a.load_config(), "mesh_on_boot") is True
    assert a.RAILS_BOOT_SERVICE == "aiov2-rails-boot.service"
    assert a.is_tray_process(["/usr/bin/python3", str(device.program), "--gui"], "/")
    # the original's login entry is brought up to date, and only when there is one
    old_entry = "[Desktop Entry]\nExec=/usr/bin/python3 /usr/local/bin/aiov2_ctl --gui\n"
    assert a.autostart_is_stale(old_entry)


def test_the_rail_switch_of_the_old_tray_opens_it_as_the_person_not_as_root(device, monkeypatch):
    who = SimpleNamespace(pw_uid=1000, pw_gid=1000, pw_name="me", pw_dir=str(device.home))
    monkeypatch.setattr(a.os, "geteuid", lambda: 0)
    monkeypatch.setattr(a.os, "getgrouplist", lambda name, gid: [gid, 27])
    monkeypatch.setattr(a, "invoking_user", lambda: who)
    monkeypatch.setattr(a, "other_trays", lambda uid=None: [7])
    monkeypatch.setattr(a, "session_of", lambda pid: {"DISPLAY": ":0", "XDG_RUNTIME_DIR": "/run/user/1000"})
    popen = mock.Mock()
    assert a.carry_on_from("--boot-rail", ["GPS", "status"], popen) == "" and not popen.called
    assert a.carry_on_from("--boot-rail", ["GPS", "on"], popen) == "opened"
    how = popen.call_args.kwargs
    assert (how["user"], how["group"], how["extra_groups"]) == (1000, 1000, [1000, 27])
    assert how["env"]["DISPLAY"] == ":0" and how["env"]["HOME"] == str(device.home)
    popen.side_effect = OSError("no")
    assert a.carry_on_from("--boot-rail", ["GPS", "on"], popen) == ""                # and the rail still goes ahead
    a.claim_carry_on()
    popen = mock.Mock()
    assert a.carry_on_from("--boot-rail", ["GPS", "on"], popen) == "" and not popen.called


def test_session_is_read_from_the_tray_and_nothing_else_is_taken(tmp_path):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "environ").write_bytes(b"DISPLAY=:0\0LD_PRELOAD=/tmp/x.so\0WAYLAND_DISPLAY=wayland-0\0TOKEN=s\0")
    assert a.session_of(7, tmp_path) == {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}


# ---- what the original's tray, menu entry, login entry and boot service call ----------------------------------------

@pytest.fixture
def cli(device, monkeypatch, capsys):
    monkeypatch.setattr(a, "carry_on_from", lambda *_: "told")
    monkeypatch.setattr(a, "apply_configured_resistance", lambda: None)

    def run(*args, euid=1000):
        monkeypatch.setattr(a.os, "geteuid", lambda: euid)
        try:
            a.main(list(args))
            code = 0
        except SystemExit as exc:
            code = exc.code or 0
        return code, capsys.readouterr().out
    return run


@pytest.mark.parametrize(("feature", "state"), [("GPS", "off"), ("LORA", "on"), ("SDR", "on"), ("USB", "off")])
def test_the_trays_boot_rail_call_is_answered_as_the_original_did(cli, device, feature, state):
    """sudo -n aiov2_ctl --boot-rail FEATURE on|off: exit 0, and the file its tray reads every second."""
    assert cli("--boot-rail", feature, state, euid=0) == (0, f"{feature} boot state set to {state.upper()}\n")
    saved = json.loads((device.system / "config.json").read_text())
    assert saved["rails_on_boot"][feature] is (state == "on") and saved["mesh_on_boot"] is True
    assert set(saved["rails_on_boot"]) == {"GPS", "LORA", "SDR", "USB"}


def test_a_new_settings_file_can_be_read_by_the_tray(cli, device):
    (device.system / "config.json").unlink()
    assert cli("--boot-rail", "GPS", "on", euid=0)[0] == 0
    assert (device.system / "config.json").stat().st_mode & 0o044 == 0o044


def test_the_boot_service_call_sets_the_saved_rails(cli, monkeypatch):
    pins = {}
    monkeypatch.setattr(a.GpioController, "set_gpio", staticmethod(lambda pin, state: pins.update({pin: state}) or 0))
    monkeypatch.setattr(a.GpioController, "get_pin_state", staticmethod(lambda pin: (pins[pin], "pinctrl")))
    code, _ = cli("--apply-boot-rails", euid=0)
    assert code == 0 and pins == {27: True, 16: False, 7: False, 23: True}


def test_the_trays_update_call_still_offers_to_finish(cli, monkeypatch):
    called = mock.Mock(return_value=0)
    monkeypatch.setattr(a, "update_self", called)
    assert cli("--update")[0] == 0 and called.call_count == 1


def test_the_login_and_menu_entry_start_the_tray(cli, monkeypatch):
    started = mock.Mock()
    monkeypatch.setattr(a, "run_gui", started)
    cli("--gui")
    assert started.call_count == 1
    # The window is opening and the original's tray is still up: a second icon would only confuse.
    monkeypatch.setattr(a, "carry_on_from", lambda *_: "opened")
    monkeypatch.setattr(a, "other_trays", lambda: [9])
    cli("--gui")
    assert started.call_count == 1


def test_the_originals_status_answers_keep_their_words(cli, monkeypatch):
    monkeypatch.setattr(a.GpioController, "_service_enabled", staticmethod(lambda _: False))
    assert cli("--boot-rails-status") == (0, "GPIO rails on boot:\n  GPS  : ON\n  LORA : OFF\n  SDR  : OFF\n  USB  : ON\n")
    assert cli("--boot-rail", "gps", "status") == (0, "GPS boot state: ON\n")
    assert cli("--mesh-on-boot", "status") == (
        0, "Meshtastic autostart: disabled | mesh_on_boot: on (override enabled)\n")


# ---- the checks before anything runs as root -------------------------------------------------------------------------

def git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=folder, check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    home, work, repo = tmp_path / "home", tmp_path / "work", tmp_path / "repo"
    home.mkdir()
    monkeypatch.setattr(a, "RELEASE_CHECK_PATH", str(home / "release_check.json"))
    monkeypatch.setattr(a, "signed_updates_required", lambda: False)
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    (work / "aiov2_ctl.py").write_text("print()\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "one")
    git(tmp_path, "clone", "-q", str(work), str(repo))
    return repo


def test_a_repository_with_no_releases_is_fine(checkout):
    assert a.handover_problem(str(checkout), "main", wait=0) == ""


def test_changed_files_and_a_refused_release_stop_it(checkout, monkeypatch):
    monkeypatch.setattr(a, "check_release", lambda *_: ("refused", "These files are not the ones that were published."))
    assert "not the ones that were published" in a.handover_problem(str(checkout), "main", wait=0)
    (checkout / "aiov2_ctl.py").write_text("changed\n")
    assert "changed by hand" in a.handover_problem(str(checkout), "main", wait=0)
    assert "not there" in a.handover_problem(None, "main")


def test_it_waits_for_the_network_then_gives_up(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(a, "fetch_update_target", mock.Mock(side_effect=RuntimeError("no route")))
    said = a.handover_problem("/x", "main", wait=20, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
    assert "could not be reached: no route" in said and now[0] == 20


# ---- the window --------------------------------------------------------------------------------------------------------

STATE = {"user": "me", "home": "/home/me", "app_source": "/x", "old_checkout": False, "installed": set(), "unavailable": set(),
         "sudoers_listening": False, "present": {"exe", "completion", "rails-unit", "desktop-entry", "autostart"},
         "no_package_lists": False, "missing_radio_tools": {}, "wiki_pictures": {"count": 0, "bytes": 0}, "remote": None}


@pytest.fixture
def window(device, monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    seen = SimpleNamespace(argv=tmp_path / "argv", ended=[], report={"errors": [], "notes": [], "token": "t", "risk": False})
    monkeypatch.setattr(a, "plan_package_preview", lambda plan, state: dict(seen.report))
    monkeypatch.setattr(a, "big_downloads", lambda plan, report=None: [])

    def recorder(how, program, mode, keys=(), **_):
        return ["/bin/sh", "-c", f'printf "%s\\n" "$@" > {seen.argv}; exit ${{CODE:-0}}', "sh", *a.installer_arguments(mode, keys)]
    monkeypatch.setattr(a, "installer_argv", recorder)
    seen.win = a.build_installer_window(state=dict(STATE), facts={"aio_board": True, "internal_card": False,
                                                                  "flipper": False, "desktop": True}, how="sudo")

    def pump(ready):
        until = time.monotonic() + 20
        while not ready() and time.monotonic() < until:
            app.processEvents()
            time.sleep(0.01)
        assert ready()

    def run(problem="", tick=(), install=True):
        win = seen.win
        win.carry_on(lambda: problem, seen.ended.append)
        assert win.stack.currentIndex() == 0 and not seen.argv.exists()
        for key in tick:
            win.toggle(key)
        got = []
        win.preview_finished.connect(lambda *_: got.append(1))
        win.next_button.click()
        pump(lambda: got)
        assert win.stack.currentIndex() == 1 and not seen.argv.exists()
        if install:
            win.go_button.click()
            pump(lambda: seen.ended or win.stack.currentIndex() != 2)
        return seen
    seen.run = run
    yield seen
    seen.win.close()
    app.processEvents()


def test_the_window_starts_from_what_was_here_and_installs_only_that(window):
    window.run()
    assert window.ended == [True]
    argv = window.argv.read_text().split()
    assert argv[:2] == ["--apply", "--keep"] and argv[3:] == ["--whole", "--yes"]
    assert argv[2].split(",") == a.recorded_features({}, STATE)
    assert "tray" in argv[2] and not {"app", "console"} & set(argv[2].split(","))
    assert "Your settings were kept" in window.win.done_label.text() and not window.win.finishing


def test_the_window_says_that_nothing_is_installed_until_it_is_asked(window):
    window.win.carry_on(lambda: "", window.ended.append)
    assert window.win.message.text() == a.CARRY_ON_CHOICE and window.win.repair_button.isHidden()
    window.win.close()
    assert not window.ended and not window.argv.exists()


def test_what_is_ticked_goes_in_as_well(window):
    window.run(tick=["app"])
    assert window.ended == [True] and {"core", "tray", "app"} <= set(window.argv.read_text().split()[2].split(","))


def test_what_the_original_put_here_can_be_left_out(window):
    window.run(tick=["tray"], install=False)
    assert window.win.removing and window.win.go_button.text() == "Remove and install"
    window.win.go_button.click()
    assert "tray" not in window.win.chosen


def test_a_failed_install_says_the_one_command_and_can_be_tried_again(window, monkeypatch):
    monkeypatch.setenv("CODE", "1")
    window.run()
    assert window.ended == [False] and a.UPDATE_NEXT["installer"] in window.win.done_label.text()
    assert window.win.finishing


def test_a_failed_check_runs_nothing_as_root(window):
    window.run("These files are not the ones that were published.", install=False)
    assert not window.win.go_button.isEnabled() and not window.ended and not window.argv.exists()
    assert "not the ones that were published" in window.win.plan_text.toPlainText()


def test_protected_changes_carry_the_plan_that_was_agreed_to(window):
    window.report["risk"] = True
    window.run()
    assert "--approve-plan=t" in window.argv.read_text().split()


def test_a_big_download_still_asks_and_no_leaves_only_that_out(window, monkeypatch):
    item = {"key": "media", "title": "Media", "bytes": 200 * 10 ** 6}
    monkeypatch.setattr(a, "big_downloads", lambda plan, report=None: [item] if any(s["feature"] == "media" for s in plan) else [])
    asked = []
    monkeypatch.setattr(window.win, "agree_to_download", lambda which: asked.append(which["key"]) and False)
    window.run(tick=["app", "media"])
    assert asked == ["media"] and not window.argv.exists() and window.win.stack.currentIndex() == 1
    assert "media" not in window.win.chosen and "app" in window.win.chosen


def test_a_whole_list_is_a_complete_install_and_an_added_one_is_not():
    assert a.parse_install_args(["--only", "core", "--whole"])["whole"] is True
    assert a.parse_install_args(["--only", "core"])["whole"] is False


@pytest.mark.parametrize(("flags", "whole"), [(["--whole"], True), ([], False)])
def test_a_whole_install_is_recorded_as_finished(monkeypatch, flags, whole):
    seen = []
    monkeypatch.setattr(a, "load_install_meta", lambda: dict(OLD_META))
    a.install_command(["--only", ",".join(a.plain_selection({}, STATE)[0]), "--yes", *flags], facts={}, state=dict(STATE),
                      euid=0, isatty=False, say=lambda _: None,
                      execute=lambda plan, ctx, say: seen.append(ctx["full_install"]) or [])
    assert seen == [whole]


def test_the_tray_with_no_screen_says_an_update_is_unfinished(device, monkeypatch, capsys):
    monkeypatch.setattr(a, "is_ssh_session", lambda: False)
    monkeypatch.setattr(a, "has_desktop_session", lambda: False)
    for waiting, state, told in ((True, "", a.CARRY_ON_NOTICE), (False, "program", a.PENDING_NOTICE),
                                 (False, "installer", a.UNFINISHED_NOTICE), (False, "", None)):
        monkeypatch.setattr(a, "handover_waiting", lambda waiting=waiting: waiting)
        monkeypatch.setattr(a, "pending_update", lambda state=state: state)
        with pytest.raises(SystemExit):
            a.run_gui()
        said = capsys.readouterr().out
        assert "No graphical session" in said and (told in said if told else "update" not in said)


def test_the_notice_and_the_status_name_the_same_command(device):
    state = a.pending_update()
    assert a.handover_waiting() and a.UPDATE_NEXT[state].removesuffix(" --yes") in a.CARRY_ON_NOTICE


@pytest.mark.parametrize(("tty", "args", "words"), [(True, [], False), (True, ["--yes"], True)])
def test_finishing_in_a_terminal_lets_the_person_choose(device, monkeypatch, tty, args, words):
    ran = []
    monkeypatch.setattr(a.sys.stdin, "isatty", lambda: tty, raising=False)
    monkeypatch.setattr(a, "privileged_lock_busy", lambda: False)
    monkeypatch.setattr(a, "is_trusted_file", lambda path: True)
    monkeypatch.setattr(a, "install_call", lambda cmd: ran.append(cmd) or 0)
    real = a.finish_update
    monkeypatch.setattr(a, "finish_update", lambda **kw: real(run=a.install_call, **kw))
    a.finish_update_command(args, ask=lambda _: pytest.fail("asked twice"))
    assert len(ran) == 1 and "--install" in ran[0] and ("--yes" in ran[0]) is words


FRESH = dict(STATE, present=set(), installed=set())


def first_install(monkeypatch, args, state, tty=True, chosen=None, meta=None):
    seen = SimpleNamespace(offered=None, ran=[])
    monkeypatch.setattr(a, "load_install_meta", lambda: meta)

    def pick(picker, *_):
        seen.offered = picker.selected()
        return chosen or picker.selected()
    seen.code = a.install_command(args, facts={}, state=dict(state), euid=0, isatty=tty, say=lambda _: None, ask=lambda _: "y",
                                  pick=pick, execute=lambda plan, ctx, say: seen.ran.append(ctx) or [])
    return seen


@pytest.mark.parametrize("args", [[], ["--bootstrap"]])
def test_a_first_install_in_a_terminal_opens_on_the_list(monkeypatch, args):
    seen = first_install(monkeypatch, args, FRESH, chosen=["core"])
    assert set(seen.offered) == set(a.default_features())
    assert seen.ran[0]["requested"] == ["core"] and seen.ran[0]["full_install"] is True


def test_the_originals_owner_is_offered_what_they_have(monkeypatch):
    seen = first_install(monkeypatch, [], STATE, meta=dict(OLD_META))
    assert seen.offered == a.recorded_features({}, STATE) and seen.ran[0]["full_install"] is True


@pytest.mark.parametrize(("args", "meta"), [(["--bootstrap", "--yes"], None), (["--only", "core"], None),
                                            ([], {"features": ["core"]})])
def test_the_list_is_not_forced_on_anybody_who_has_chosen(monkeypatch, args, meta):
    seen = first_install(monkeypatch, args, FRESH, meta=meta)
    assert seen.offered is None and seen.ran
