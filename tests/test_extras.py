"""Extras from other people: the table, the commands, a run with a fake runner, and the installer's last step."""
import os
import re
import subprocess
from pathlib import Path

import pytest

import aiov2_ctl as a

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SHELL = re.compile(r"[;|&$`<>\n(){}*?]")
KEY = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nabc\n-----END PGP PUBLIC KEY BLOCK-----\n"
SOURCES = [extra for extra in a.EXTRAS if extra.kind == "source"]
MANUAL = [extra for extra in a.EXTRAS if extra.kind == "manual"]
KISMET = a.EXTRAS_BY_KEY["kismet"]


class Runner:
    """Stands in for the real one: notes each command, and plays curl by writing a key."""

    def __init__(self, fail="", key=KEY):
        self.seen, self.fail, self.key = [], fail, key

    def __call__(self, argv, **_kw):
        self.seen.append(tuple(argv))
        if "curl" in argv and self.fail != "curl":
            Path(argv[argv.index("-o") + 1]).write_bytes(self.key)
        return 1 if self.fail and self.fail in argv else 0


@pytest.fixture
def apt(tmp_path):
    (tmp_path / "sources.list.d").mkdir()
    return tmp_path


def files(folder):
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


def test_every_entry_is_complete_and_its_key_is_unique():
    assert len({extra.key for extra in a.EXTRAS}) == len(a.EXTRAS)
    for extra in a.EXTRAS:
        for field in ("key", "title", "about", "maker", "licence", "homepage", "size", "helps"):
            assert getattr(extra, field).strip(), (extra.key, field)
        assert extra.homepage.startswith("https://") and extra.kind in ("source", "manual")
        assert re.fullmatch(r"[a-z0-9-]+", extra.key)
        assert bool(extra.packages) == (extra.kind == "source"), extra.key
        assert not (extra.kind == "manual" and extra.repo), extra.key
        text = " ".join(str(part) for part in extra[:8]) + extra.note
        assert "\u2013" not in text and "\u2014" not in text
    assert {"kismet", "kiwix", "kiwix-books", "readsb", "satdump", "rtl433", "acarsdec", "dumpvdl2", "multimon",
            "direwolf", "aiscatcher"} <= set(a.EXTRAS_BY_KEY)


def test_recipes_are_plain_words_and_never_a_shell(apt):
    for extra in a.EXTRAS:
        recipes = [*extra.commands]
        if extra.kind == "source":
            recipes += a.extra_plan(extra, "trixie", "arm64", apt).commands
            assert not extra.commands
        for command in recipes:
            assert isinstance(command, tuple) and all(isinstance(word, str) and word for word in command)
            assert not any(SHELL.search(word) for word in command), command
            assert not {"sh", "bash"} & set(command)


@pytest.mark.parametrize("info,release", [
    ({"ID": "debian", "VERSION_CODENAME": "bookworm"}, "bookworm"), ({"ID": "raspbian", "VERSION_CODENAME": "bookworm"}, "bookworm"),
    ({"ID": "debian", "VERSION_CODENAME": "trixie"}, "trixie"), ({"ID": "kali", "VERSION_CODENAME": "kali-rolling"}, "kali"),
    ({"ID": "ubuntu", "VERSION_CODENAME": "noble"}, ""), ({}, "")])
def test_the_release_is_one_it_knows_or_nothing(info, release):
    assert a.extras_release(info) == release


@pytest.mark.parametrize("release", ["bookworm", "trixie", "kali"])
def test_kismet_uses_its_own_source_with_its_own_key(apt, release):
    plan = a.extra_plan(KISMET, release, "arm64", apt)
    assert not plan.problem
    assert f"URIs: https://www.kismetwireless.net/repos/apt/release/{release}\nSuites: {release}\n" in plan.source_text
    assert f"Signed-By: {apt}/keyrings/aiov2-extra-kismet.asc\n" in plan.source_text
    assert "trusted.gpg" not in plan.key_path + plan.source_text
    assert "--no-remove" in plan.commands[-1] and plan.commands[-1][-1] == "kismet"


def test_unsupported_systems_are_told_plainly_and_nothing_runs(apt):
    run = Runner()
    for plan, words in ((a.extra_plan(KISMET, "", "arm64", apt), "none of them"),
                        (a.extra_plan(KISMET, "trixie", "riscv64", apt), "processor (riscv64)"),
                        (a.extra_plan(a.EXTRAS_BY_KEY["meshcore"], "kali", "arm64", apt), "no packages for Kali")):
        assert words in plan.problem and not plan.commands
        assert a.run_extra(plan, True, run) == ("refused", plan.problem)
    assert run.seen == [] and files(apt) == []


def test_a_source_the_person_already_has_is_left_alone(apt):
    own = apt / "sources.list.d/kismet.list"
    own.write_text("deb [signed-by=/x] https://www.kismetwireless.net/repos/apt/git/trixie trixie main\n")
    plan = a.extra_plan(KISMET, "trixie", "arm64", apt)
    assert not plan.source_path and [command[0] for command in plan.commands] == ["apt-get", "apt-get"]
    assert a.run_extra(plan, True, Runner(fail="install"))[0] == "failed"
    assert files(apt) == ["sources.list.d/kismet.list"]
    own.write_text("# " + own.read_text())
    assert a.extra_plan(KISMET, "trixie", "arm64", apt).source_path


def test_detection_looks_for_every_program_and_the_apps_own_builds(tmp_path):
    kiwix, op25, ais = (a.EXTRAS_BY_KEY[k] for k in ("kiwix", "op25", "aiscatcher"))
    assert not a.extra_installed(kiwix, {"kiwix-serve": "/x"}.get, tmp_path)
    assert a.extra_installed(kiwix, {"kiwix-serve": "/x", "kiwix-desktop": "/y"}.get, tmp_path)
    assert a.extra_installed(op25, {"rx.py": "/x"}.get, tmp_path) and not a.extra_installed(op25, {}.get, tmp_path)
    assert not a.extra_installed(a.EXTRAS_BY_KEY["kiwix-books"], lambda _n: "/x", tmp_path)
    binary = tmp_path / ".local/share/aiov2_ctl/ais/current/bin/AIS-catcher"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    assert not a.extra_installed(ais, {}.get, tmp_path)
    binary.chmod(0o755)
    assert a.extra_installed(ais, {}.get, tmp_path)


def test_a_yes_runs_exactly_the_reviewed_commands(apt):
    plan, run = a.extra_plan(KISMET, "trixie", "arm64", apt), Runner()
    review = a.extras_review([plan])
    assert a.run_extra(plan, False, run)[0] == "refused" and run.seen == [] and files(apt) == []
    assert a.run_extra(plan, True, run)[0] == "done"
    assert tuple(run.seen) == plan.commands
    import shlex
    for command in run.seen:
        assert shlex.join(command) in review
    source, key = Path(plan.source_path), Path(plan.key_path)
    assert source.read_text() == plan.source_text and all(line in review for line in plan.source_text.splitlines())
    assert key.read_bytes() == KEY and key.stat().st_mode & 0o777 == 0o644 == source.stat().st_mode & 0o777
    assert files(apt) == ["keyrings/aiov2-extra-kismet.asc", "sources.list.d/aiov2-extra-kismet.sources"]


@pytest.mark.parametrize("runner,words", [(Runner(fail="curl"), "could not be reached"), (Runner(fail="update"), "refreshed"),
                                          (Runner(fail="install"), "could not install"),
                                          (Runner(key=b"<html>sign in to Wi-Fi</html>"), "not a signing key")])
def test_any_failure_takes_the_source_and_key_out_again(apt, runner, words):
    status, said = a.run_extra(a.extra_plan(KISMET, "trixie", "arm64", apt), True, runner)
    assert status == "failed" and words in said and "taken out again" in said
    assert files(apt) == []


def test_an_interruption_or_a_timeout_leaves_nothing_behind(apt):
    plan = a.extra_plan(KISMET, "trixie", "arm64", apt)

    def broken(error):
        def run(argv, **kw):
            if argv[-1] == "update":
                raise error
            return Runner()(argv, **kw)
        return run
    assert a.run_extra(plan, True, broken(subprocess.TimeoutExpired("apt-get", 1)))[0] == "failed"
    assert files(apt) == []
    with pytest.raises(KeyboardInterrupt):
        a.run_extra(plan, True, broken(KeyboardInterrupt()))
    assert files(apt) == []


@pytest.mark.parametrize("extra", MANUAL, ids=lambda extra: extra.key)
def test_manual_entries_are_shown_and_never_run(extra, capsys):
    run = Runner()
    assert a.run_extra(a.extra_plan(extra, "trixie", "arm64"), True, run)[0] == "refused"
    assert a.extras_command([extra.key, "--yes"], run, euid=0) == 1
    out = capsys.readouterr().out
    assert run.seen == [] and extra.homepage in out and "nothing was run for it" in out


def test_the_command_lists_them_and_shows_one_without_changing_anything(monkeypatch, capsys):
    monkeypatch.setattr(a, "extras_release", lambda info=None: "trixie")
    monkeypatch.setattr(a, "extras_machine", lambda: "arm64")
    run = Runner()
    assert a.extras_command([], run) == 0
    out = capsys.readouterr().out
    for extra in a.EXTRAS:
        assert f"{extra.key}: {extra.title} [" in out and f"Licence: {extra.licence}." in out and extra.homepage in out
    assert a.extras_command(["kismet"], run) == 0
    assert "Nothing was changed. To run this: sudo aiov2_ctl --extras kismet --yes" in capsys.readouterr().out
    assert a.extras_command(["nonsense"], run) == 1 and "no extra called nonsense" in capsys.readouterr().out
    assert a.extras_command(["--yes"], run) == 1 and a.extras_command(["kismet", "--now"], run) == 1
    assert run.seen == []
    assert "--extras" in a.HELP_TEXT and "--extras" in a.BASH_COMPLETION


def test_the_command_installs_with_a_yes_and_reports_each(monkeypatch, apt, capsys):
    real = a.extra_plan
    monkeypatch.setattr(a, "extra_plan", lambda extra: real(extra, "trixie", "arm64", apt))
    monkeypatch.setattr(a, "acquire_privileged_lock", lambda: None)
    asked = []

    def ask(args):
        asked.append(args)
        raise SystemExit(0)
    monkeypatch.setattr(a, "rerun_with_sudo", ask)
    run = Runner(fail="sox")
    with pytest.raises(SystemExit):
        a.extras_command(["kismet", "--yes"], run, euid=1000)
    assert asked == [["--extras", "kismet", "--yes"]] and run.seen == []
    assert a.extras_command(["kismet", "sox", "--yes"], run, euid=0) == 1
    out = capsys.readouterr().out
    good, bad = a.extras_results(out)
    assert good.startswith("Kismet: installed.") and bad.startswith("SoX: not installed. apt could not install it")
    assert a.extras_progress(out)[1] == "SoX (2 of 2)"
    assert a.extras_command(["wtype", "--yes"], run, euid=0) == 0


def test_progress_grows_and_never_claims_the_end():
    text = "Extra 1 of 2: A\nUnpacking a (1)\nFinished: A: installed.\nExtra 2 of 2: B\nSetting up b (1)\nFinished: B: installed.\n"
    seen = [a.extras_progress(text[:n])[0] for n in range(0, len(text) + 1, 5)]
    assert seen == sorted(seen) and seen[-1] < 100
    assert a.extras_results("no end yet") == []


def test_the_old_hint_points_to_the_new_step():
    assert "You can add it at the end, under Extras from other people." in a.PACKAGE_HINTS["kismet"]


@pytest.fixture
def page(apt):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    calls = []
    widget = a.build_extras_page("sudo", "/nowhere/aiov2_ctl", lambda: calls.append("back"), lambda: calls.append("close"),
                                 installed=lambda extra: extra.key == "sox",
                                 plan_for=lambda extra: a.extra_plan(extra, "kali", "arm64", apt))
    widget.calls = calls
    yield widget
    widget.close()
    app.processEvents()


def test_the_page_starts_with_nothing_ticked(page):
    assert not any(box.isChecked() for box in page.boxes.values()) and not page.review_button.isEnabled()
    assert set(page.boxes) == {extra.key for extra in SOURCES} and set(page.how_keys) == {extra.key for extra in MANUAL}
    assert not page.boxes["sox"].isEnabled() and page.states["sox"].text() == "installed"
    assert not page.boxes["meshcore"].isEnabled() and page.states["meshcore"].text() == "not for this system"
    from PyQt6.QtWidgets import QLabel
    text = "\n".join(label.text() for label in page.findChildren(QLabel))
    for extra in a.EXTRAS:
        assert f"Licence: {extra.licence}." in text and extra.homepage in text


def test_review_shows_the_exact_commands_and_a_stray_press_goes_back(page, apt, monkeypatch):
    page.show()
    page.boxes["kismet"].click()
    page.review_button.click()
    assert page.stack.currentIndex() == 1 and page.focusWidget() is page.no_button
    assert page.review_text.toPlainText() == a.extras_review([a.extra_plan(KISMET, "kali", "arm64", apt)])
    started = []
    from PyQt6.QtCore import QProcess
    monkeypatch.setattr(QProcess, "start", lambda _self, program, args: started.append([program, *args]))
    page.no_button.click()
    assert page.stack.currentIndex() == 0 and started == [] and page.boxes["kismet"].isChecked()
    page.review_button.click()
    page.yes_button.click()
    assert started == [["sudo", "-n", "/usr/bin/python3", "-u", "/nowhere/aiov2_ctl", "--extras", "kismet", "--yes"]]
    page.log.setPlainText("Extra 1 of 1: Kismet\nFinished: x\n\nResult\n  Kismet: not installed. No network.\n")
    page.finished(1)
    assert page.stage.text() == "Kismet: not installed. No network." and page.finish_button.isEnabled()
    page.again_button.click()
    assert not page.chosen()                               # each run is a fresh choice


def test_a_manual_entry_offers_copy_and_no_yes(page):
    page.show()
    page.how_keys["satdump"].click()
    assert page.stack.currentIndex() == 1 and page.yes_button.isHidden() and not page.copy_button.isHidden()
    assert "git clone" in page.review_text.toPlainText() and "https://github.com/SatDump/SatDump" in page.review_text.toPlainText()
    page.copy_button.click()
    assert page.review_note.text() == "Copied."


def test_keys_and_trackball_reach_everything(page):
    from PyQt6.QtCore import Qt
    page.show()
    for control in (*page.boxes.values(), *page.how_keys.values(), page.back_button, page.close_key, page.review_button):
        assert control.focusPolicy() & Qt.FocusPolicy.TabFocus, control
    page.back_button.click()
    page.close_key.click()
    assert page.calls == ["back", "close"]


def test_settings_opens_the_page():
    source = (Path(__file__).resolve().parents[1] / "ops_gui/settings_ui.py").read_text(encoding="utf-8")
    assert '["aiov2_ctl", "--extras", "--window"]' in source and '"Extras from other people"' in source


def test_a_failed_retry_leaves_a_working_source_and_key_as_they_were(apt):
    plan = a.extra_plan(KISMET, "trixie", "arm64", apt)
    assert a.run_extra(plan, True, Runner())[0] == "done"
    source, key = Path(plan.source_path), Path(plan.key_path)
    source.write_text("# as an earlier version wrote it\n")
    newer = KEY.replace(b"abc", b"xyz")
    for runner in (Runner(fail="curl"), Runner(fail="update", key=newer), Runner(fail="install", key=newer), Runner(key=b"<html>")):
        status, said = a.run_extra(plan, True, runner)
        assert status == "failed" and "is as it was" in said and "taken out" not in said
        assert source.read_text() == "# as an earlier version wrote it\n" and key.read_bytes() == KEY
        assert files(apt) == ["keyrings/aiov2-extra-kismet.asc", "sources.list.d/aiov2-extra-kismet.sources"]


def test_the_key_download_stops_at_the_size_limit_itself(apt):
    fetch = a.extra_plan(KISMET, "trixie", "arm64", apt).commands[0]
    limit = str(a.EXTRAS_KEY_LIMIT)
    assert fetch[:3] == ("prlimit", f"--fsize={limit}", "curl") and fetch[fetch.index("--max-filesize") + 1] == limit


def armoured(*packets):
    import base64
    return (b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nComment: x\n\n" + base64.encodebytes(b"".join(packets))
            + b"=abcd\n-----END PGP PUBLIC KEY BLOCK-----\n")


def test_a_pinned_fingerprint_is_checked_against_every_main_key(apt):
    import hashlib
    main, other = b"\x04\0\0\0\1\x16" + b"k" * 50, b"\x04\0\0\0\2\x16" + b"q" * 300
    under = b"\xb8" + bytes([len(main)]) + main                                # a key under the main one, old style
    first = b"\x98" + bytes([len(main)]) + main                                # old style, one length byte
    second = b"\xc6" + bytes([((len(other) - 192) >> 8) + 192, (len(other) - 192) & 255]) + other     # new style, two
    prints = [hashlib.sha1(b"\x99" + len(k).to_bytes(2, "big") + k).hexdigest().upper() for k in (main, other)]
    assert a.key_fingerprints(armoured(first, under)) == {prints[0]}
    assert a.key_fingerprints(armoured(first, second)) == set(prints)
    assert a.key_fingerprints(KEY) == a.key_fingerprints(armoured(first[:-1])) == set()
    spaced = " ".join(prints[0][i:i + 4] for i in range(0, 40, 4)).lower()
    pinned = KISMET._replace(repo=KISMET.repo._replace(fingerprint=spaced))
    plan = a.extra_plan(pinned, "trixie", "arm64", apt)
    for key in (KEY, armoured(second), armoured(first, second)):
        status, said = a.run_extra(plan, True, Runner(key=key))
        assert status == "failed" and "not the one that was expected" in said and files(apt) == []
    assert a.run_extra(plan, True, Runner(key=armoured(first, under)))[0] == "done"
