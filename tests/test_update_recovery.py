"""An install or update that was cut off: what is noticed, what is put right, and what is never touched."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import aiov2_ctl as a
from tests.test_installer_first_run import base_state, needs

REPO = Path(__file__).resolve().parents[1]
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.com")
OLD = {"aiov2_ctl.py": "print('old')\n", "gone.py": "gone\n", "same.py": "same\n", "app/big.py": "old\n" * 50}
NEW = {"aiov2_ctl.py": "print('new')\n", "same.py": "same\n", "app/big.py": "new\n" * 50, "app/added.py": "added\n" * 9}


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, env=ENV, check=True, capture_output=True, text=True).stdout.strip()


def fill(repo, files):
    for path in [p for p in repo.rglob("*") if p.is_file() and ".git" not in p.relative_to(repo).parts]:
        path.unlink()
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "files")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def cut(tmp_path):
    """A checkout killed while git was moving it: a lock, one new file, one cut short, one gone, one added."""
    if not shutil.which("git"):
        pytest.skip("needs git")
    origin, checkout = tmp_path / "origin", tmp_path / "checkout"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    old = fill(origin, OLD)
    git(tmp_path, "clone", "-q", str(origin), str(checkout))
    new = fill(origin, NEW)
    git(origin, "tag", "v1.2.0")
    git(checkout, "fetch", "-q", "--no-tags", "origin", "main", f"+refs/tags/v*:{a.RELEASE_REFS}/v*")
    (checkout / ".git/index.lock").touch()
    (checkout / "aiov2_ctl.py").write_text(NEW["aiov2_ctl.py"])
    (checkout / "gone.py").unlink()
    (checkout / "app/big.py").write_text(NEW["app/big.py"][:30])
    (checkout / "app/added.py").write_text(NEW["app/added.py"])
    return SimpleNamespace(repo=checkout, old=old, new=new, origin=origin)


def test_a_half_moved_checkout_is_put_back_and_then_moves(cut):
    said = []
    assert a.mend_checkout(cut.repo, cut.new, said.append)
    assert not (cut.repo / ".git/index.lock").exists() and "cut off" in said[0]
    assert git(cut.repo, "status", "--porcelain") == "" and git(cut.repo, "rev-parse", "HEAD") == cut.old
    git(cut.repo, "merge", "-q", "--ff-only", cut.new)
    assert (cut.repo / "app/big.py").read_text() == NEW["app/big.py"] and not (cut.repo / "gone.py").exists()


@pytest.mark.parametrize("name,text", [("same.py", "mine\n"), ("aiov2_ctl.py", "mine\n"), ("app/added.py", "mine\n")])
def test_a_personal_edit_is_never_touched(cut, name, text):
    (cut.repo / name).write_text(text)
    before = {p: (cut.repo / p).read_text() for p in ("aiov2_ctl.py", "same.py", "app/big.py", "app/added.py")}
    said = []
    assert not a.mend_checkout(cut.repo, cut.new, said.append)
    assert {p: (cut.repo / p).read_text() for p in before} == before
    assert name in said[0] and "left alone" in said[0]
    git(cut.repo, "stash", "-u")                                      # the advice can be followed: the lock is gone


def test_nothing_is_done_while_git_is_working_there(cut, monkeypatch):
    monkeypatch.setattr(a, "git_at_work", lambda *_: True)
    said = []
    assert not a.mend_checkout(cut.repo, cut.new, said.append, wait=0)
    assert (cut.repo / ".git/index.lock").exists() and "Another git program" in said[0]


def test_a_git_program_that_is_about_to_end_is_waited_for(cut, monkeypatch):
    looks = [False, True, True]                                 # a fetch leaves one tidying up behind it
    monkeypatch.setattr(a, "git_at_work", lambda *_: looks.pop())
    assert a.mend_checkout(cut.repo, cut.new, lambda _: None) and not looks


def test_a_git_program_is_recognised_by_where_it_runs(tmp_path):
    repo, proc = tmp_path / "repo", tmp_path / "proc"
    for pid, name, where in (("10", "git", tmp_path), ("11", "bash", repo)):
        (proc / pid).mkdir(parents=True)
        (proc / pid / "comm").write_text(name + "\n")
        repo.mkdir(exist_ok=True)
        (proc / pid / "cwd").symlink_to(where)
    assert not a.git_at_work(repo, repo / ".git", proc)
    (proc / "11/comm").write_text("git-remote-http\n")
    assert a.git_at_work(repo, repo / ".git", proc)


def test_someone_elses_git_program_counts_until_it_has_ended(tmp_path):
    repo, proc = tmp_path / "repo", tmp_path / "proc"
    (proc / "12").mkdir(parents=True)
    (proc / "12/comm").write_text("git\n")
    (proc / "12/cwd").touch()                                   # where it runs cannot be read
    assert a.git_at_work(repo, repo / ".git", proc)
    (proc / "12/stat").write_text("12 (git) S 1 12 12 0")
    assert a.git_at_work(repo, repo / ".git", proc)
    (proc / "12/stat").write_text("12 (git) Z 1 12 12 0")       # ended, and nobody has collected it
    assert not a.git_at_work(repo, repo / ".git", proc)


@pytest.fixture
def updater(cut, monkeypatch):
    """The updater on that checkout, with the root half replaced by a list of what it was asked to install."""
    asked = []
    meta = {"repo_path": str(cut.repo), "branch": "main", "installed_by": a.file_stamp(cut.repo / "aiov2_ctl.py")}
    for name, value in {
            "release_matches": lambda *_: True, "release_starts": lambda *_: True, "signed_updates_required": lambda: False,
            "report_and_disable_mesh_autostart_if_default": lambda *_: None, "meshtastic_repo_notice": lambda: "",
            "load_install_meta": lambda *_a, **_k: meta, "INSTALLED_PATH": str(cut.repo / "aiov2_ctl.py"),
            "finish_update": lambda **kw: asked.append(kw["commit"]) or cut.code}.items():
        monkeypatch.setattr(a, name, value)
    cut.asked, cut.meta, cut.code = asked, meta, 0
    return cut


def test_the_updater_gets_past_it_by_itself_and_names_the_release(updater, capsys):
    assert a._update_self_locked(str(updater.repo), "main", True) == 0
    said = capsys.readouterr().out
    assert updater.asked == [updater.new] and git(updater.repo, "rev-parse", "HEAD") == updater.new
    assert "An update is ready: v1.2.0." in said and "changes of its own" not in said


def cut_before_git_wrote_anything_down(cut):
    """Only new files were made when it stopped, and no lock is left. git status does not count those."""
    git_index = cut.repo / ".git/index.lock"
    git_index.unlink()
    git(cut.repo, "restore", ".")
    (cut.repo / "app/added.py").write_text(NEW["app/added.py"][:20])
    assert git(cut.repo, "status", "--porcelain", "--untracked-files=no") == ""


def test_new_files_a_cut_off_move_left_do_not_stop_the_next_one(updater, capsys):
    cut_before_git_wrote_anything_down(updater)
    assert a.checkout_half_moved(updater.repo)
    assert a._update_self_locked(str(updater.repo), "main", True) == 0
    assert "put back as it was" in capsys.readouterr().out and updater.asked == [updater.new]
    assert (updater.repo / "app/added.py").read_text() == NEW["app/added.py"] and not a.checkout_half_moved(updater.repo)


def test_a_new_file_of_yours_in_the_way_is_named_and_left(updater, capsys):
    cut_before_git_wrote_anything_down(updater)
    (updater.repo / "app/added.py").write_text("mine\n")
    (updater.repo / "notes.txt").write_text("mine too\n")
    assert not a.checkout_half_moved(updater.repo)
    assert a._update_self_locked(str(updater.repo), "main", True) == 1
    said = capsys.readouterr().out
    assert "names as yours" in said and "app/added.py" in said and "notes.txt" not in said and not updater.asked
    assert (updater.repo / "app/added.py").read_text() == "mine\n" and git(updater.repo, "rev-parse", "HEAD") == updater.old


def test_a_move_git_refuses_is_still_an_unfinished_update(updater, monkeypatch, capsys):
    real = a.run_cmd
    monkeypatch.setattr(a, "run_cmd", lambda cmd, **kw: "merge" not in cmd and real(cmd, **kw))
    assert a._update_self_locked(str(updater.repo), "main", True) == 1 and "nothing was installed" in capsys.readouterr().out
    updater.meta["installed_by"] = a.file_stamp(updater.repo / "aiov2_ctl.py")
    assert a.read_update_mark(updater.repo)["commit"] == updater.new and a.pending_update() == "program"


def test_local_commits_are_refused_before_an_update_begins(updater, capsys):
    a.mend_checkout(updater.repo, updater.new, lambda _: None)
    git(updater.repo, "commit", "-q", "--allow-empty", "-m", "mine")
    assert a._update_self_locked(str(updater.repo), "main", True) == 1
    assert "local commits of its own" in capsys.readouterr().out and not a.read_update_mark(updater.repo)


def test_a_mix_of_two_versions_is_told_from_a_personal_edit(cut):
    assert a.checkout_half_moved(cut.repo)
    (cut.repo / "same.py").write_text("mine\n")
    assert a.checkout_half_moved(cut.repo)
    (cut.repo / ".git/index.lock").unlink()
    git(cut.repo, "stash", "-u")
    (cut.repo / "same.py").write_text("mine\n")
    assert not a.checkout_half_moved(cut.repo)


def test_an_update_that_never_recorded_its_end_is_unfinished_even_with_the_same_program(updater):
    updater.code = 1                                            # killed, or stopped, in the root half
    a._update_self_locked(str(updater.repo), "main", True)
    updater.meta["installed_by"] = a.file_stamp(updater.repo / "aiov2_ctl.py")
    assert a.update_state(updater.meta, updater.meta["installed_by"], updater.meta["installed_by"]) == ""
    assert a.pending_update() == "program"
    updater.code = 0
    assert a._update_self_locked(str(updater.repo), "main", True) == 0 and len(updater.asked) == 2
    assert a.pending_update() == "" and not a.read_update_mark(updater.repo)


def test_finishing_it_by_hand_counts_too(updater, monkeypatch):
    a.mend_checkout(updater.repo, updater.new, lambda _: None)
    a.write_update_mark(updater.repo, updater.new, "v1.2.0")
    updater.meta["installed_by"] = stamp = a.file_stamp(updater.repo / "aiov2_ctl.py")
    assert a.pending_update() == "program"
    monkeypatch.setattr(a, "_write_system_file", lambda *_: True)
    # An install from a checkout that never reached the update does not finish it.
    early = a._finalize_install_meta({"meta": updater.meta, "stamp": stamp, "requested": []}, [], completed=True)
    assert "finished_update" not in early
    git(updater.repo, "merge", "-q", "--ff-only", updater.new)
    updater.meta["installed_by"] = stamp = a.file_stamp(updater.repo / "aiov2_ctl.py")
    done = a._finalize_install_meta({"meta": updater.meta, "stamp": stamp, "requested": []}, [], completed=True)
    monkeypatch.setattr(a, "load_install_meta", lambda *_a, **_k: done)
    assert a.pending_update() == "" and done["release"] == "v1.2.0"


def test_a_note_that_is_damaged_or_a_link_is_not_believed(tmp_path):
    (tmp_path / ".git").mkdir()
    note = tmp_path / ".git" / a.UPDATE_MARK
    for text in ("", "[]", "{", json.dumps({"id": "x", "commit": "a" * 40, "release": ""}), "[" * 5000):
        note.write_text(text)
        assert a.read_update_mark(tmp_path) == {}
    a.write_update_mark(tmp_path, "a" * 40)
    assert a.read_update_mark(tmp_path)["commit"] == "a" * 40
    note.rename(tmp_path / "elsewhere")
    note.symlink_to(tmp_path / "elsewhere")
    assert a.read_update_mark(tmp_path) == {} and a.read_update_mark(None) == {}


def test_the_running_release_is_named_offline(cut, monkeypatch):
    a.mend_checkout(cut.repo, cut.new, lambda _: None)
    git(cut.repo, "merge", "-q", "--ff-only", cut.new)
    meta = {"repo_path": str(cut.repo)}
    monkeypatch.setattr(a, "load_install_meta", lambda *_a, **_k: meta)
    monkeypatch.setattr(a, "CONTROLLER_PATH", str(cut.repo / "aiov2_ctl.py"))
    assert a.running_release() == "v1.2.0"
    git(cut.repo, "commit", "-q", "--allow-empty", "-m", "later")
    assert a.running_release() == "1 change after v1.2.0"
    monkeypatch.setattr(a, "CONTROLLER_PATH", str(cut.repo / "same.py"))        # not what that checkout holds
    assert a.running_release() == ""
    meta.update(installed_by=a.file_stamp(cut.repo / "same.py"), release="v1.1.0")
    assert a.running_release() == "v1.1.0"


# ---- packages

class Packages:
    """A package system that is broken until the commands named in `fixes` have run."""

    def __init__(self, monkeypatch, removes="", fixes=("dpkg", "apt-get")):
        self.calls, self.removes, self.fixes = [], removes, set(fixes)
        monkeypatch.setattr(a, "charger_on_battery", lambda: False)
        monkeypatch.setattr(a.os, "listdir", lambda *_: [])

    def run(self, cmd, **_):
        if cmd == ["dpkg", "--audit"]:
            broken = not self.fixes <= {argv[0] for argv in self.calls}
            return 0, "readsb is half installed" if broken else "", ""
        return 0, self.removes if "-f" in cmd else "", ""

    def call(self, argv, **_):
        self.calls.append(argv)
        return 1 if argv[0] == "dpkg" else 0                    # as seen: dpkg alone did not put it right


def test_repair_runs_the_two_commands_in_the_order_that_worked(monkeypatch):
    packages, said = Packages(monkeypatch), []
    assert a.mend_packages(True, False, False, None, said.append, packages.run, packages.call)
    assert [(c[0], "-a" in c, "-f" in c) for c in packages.calls] == [("dpkg", True, False), ("apt-get", False, True)]
    assert "in order again" in said[-1]


def test_repair_of_packages_asks_shows_and_removes_nothing_by_itself(monkeypatch):
    packages, said = Packages(monkeypatch), []
    assert a.mend_packages(False, False, True, None, said.append, packages.run, packages.call)        # a dry run
    assert not a.mend_packages(False, True, False, lambda _: "n", said.append, packages.run, packages.call)
    assert not a.mend_packages(False, False, False, None, said.append, packages.run, packages.call)
    assert packages.calls == []
    packages = Packages(monkeypatch, removes="Remv gpsd [3.25]\n")
    assert not a.mend_packages(True, False, False, None, said.append, packages.run, packages.call)
    assert [c[0] for c in packages.calls] == ["dpkg"] and "gpsd" in "".join(said)
    packages = Packages(monkeypatch, fixes=("never",))
    assert not a.mend_packages(True, False, False, None, said.append, packages.run, packages.call)
    assert "still not in order" in said[-1]


def test_a_refused_install_gives_that_advice(monkeypatch):
    packages = Packages(monkeypatch)
    advice = a.install_readiness((), packages.run)[0][-1]
    assert advice.index("--repair") < advice.index("dpkg --configure -a") < advice.index("apt-get -f install")


@pytest.mark.parametrize("order,trouble,code", [(["--repair", "--yes"], False, 1), (["--yes"], None, 0)])
def test_the_repair_command_starts_with_the_packages(monkeypatch, order, trouble, code):
    from aio_controller import install
    asked = []
    monkeypatch.setattr(install, "mend_packages", lambda *args: asked.append(args[:3]) or trouble)
    monkeypatch.setattr(install, "acquire_privileged_lock", lambda: ("inherited", None))
    monkeypatch.setattr(install, "install_state", lambda **_: base_state())
    if trouble is None:
        monkeypatch.setattr(install, "_mend_packages_locked", lambda *_: pytest.fail("only repair does this"))
        monkeypatch.setattr(install, "run_install", lambda *_: [])
        assert install.install_command([*order, "--only", "core", "--dry-run"], state=base_state(), facts={}, euid=0,
                                       execute=lambda *_: [], say=lambda _: None, isatty=False) == code
    else:
        assert install.install_command(order, facts={}, euid=0, say=lambda _: None, isatty=False) == code
        assert asked == [(True, False, False)]


# ---- what this system does not carry, and what every install brings

def test_no_feature_fails_for_a_package_the_system_does_not_carry(monkeypatch):
    monkeypatch.setattr(a, "package_installed", lambda *_: False)
    monkeypatch.setattr(a, "package_available", lambda *_: False)
    monkeypatch.setattr(a, "_missing_decoder_tools", lambda _key: [])
    monkeypatch.setattr(a, "install_call", lambda *_a, **_k: pytest.fail("there is nothing to install"))
    for feature in a.FEATURES:
        if not feature["apt"]:
            continue
        plan = a._apt_step(feature["key"], {"unavailable": set(feature["apt"])})
        status, words = a._act_apt(plan[0], {"apt_updated": True})
        hard = set(feature["apt"]) - set(plan[0]["optional"])
        assert status == ("skipped" if hard else "note"), feature["key"]
        assert not hard or ("not available on this system" in words and "aiov2_ctl" in words), feature["key"]
        rows = a.feature_results([feature["key"]], [(plan[0], status, words)])
        assert rows[0][1] not in ("failed", "blocked")


def test_a_package_that_is_there_and_will_not_install_is_still_a_failure(monkeypatch):
    monkeypatch.setattr(a, "package_installed", lambda *_: False)
    monkeypatch.setattr(a, "package_available", lambda *_: True)
    monkeypatch.setattr(a, "install_call", lambda *_a, **_k: 100)
    assert a._act_apt(a._apt_step("windows", {})[0], {"apt_updated": True})[0] == "failed"


def test_an_update_brings_what_a_new_install_gets():
    state = base_state(app_source="/src")
    plan = a.install_plan(["app", "mesh"], {}, state)
    wanted = {p for step in plan if step["kind"] == "apt" for p in step["packages"]}
    assert {"age", "qrencode", "fonts-terminus", "fontconfig", "fonts-spleen"} <= wanted
    assert "app.fonts" in [step["id"] for step in plan]
    script = (REPO / "install.sh").read_text()
    assert "qrencode" not in script and "fc-scan" not in script
    assert "mesh" in a.features_in_place(base_state(installed={"meshtasticd"}, present={"exe"}))
    assert "fontconfig" not in a.packages_to_remove(["app"], ["app"], {"fontconfig", "age"})


def test_the_fonts_go_into_the_persons_own_folder(tmp_path, monkeypatch):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, text in {"fc-scan": "echo Family", "fc-list": "true", "fc-cache": "true"}.items():
        (tools / name).write_text("#!/bin/sh\n" + text + "\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(a, "as_user", lambda _user, cmd: cmd)
    step, ctx = {"path": str(REPO)}, {"user": "me"}
    assert a._act_fonts(step, ctx) == ("done", "")
    assert {p.name for p in (tmp_path / a.FONTS_HOME).iterdir()} == {p.name for p in (REPO / "tools/fonts").iterdir()
                                                                     if p.suffix in (".ttf", ".otf") or p.name == "OFL.txt"}
    assert a._act_fonts(step, ctx) == ("already", "")
    shutil.rmtree(tmp_path / a.FONTS_HOME)
    (tools / "fc-scan").write_text("#!/bin/sh\necho broken >&2; exit 1\n")
    status, words = a._act_fonts(step, ctx)
    assert status == "note" and "broken" in words


# ---- what --yes covers

@pytest.mark.parametrize("kind,name,asks", [
    ("install", "git", False), ("install", "python3-pyqt6:arm64", False), ("install", "python3-pyqt6.sip", False),
    ("upgrade", "git", True), ("upgrade", "python3-pyqt6", True), ("remove", "git", True), ("remove", "gpsd", True),
    ("install", "network-manager", True), ("install", "sudo", True), ("upgrade", "systemd", True),
    ("install", "linux-image-arm64", True), ("install", "gpsd", False), ("upgrade", "gpsd", False)])
def test_yes_covers_a_fresh_prerequisite_and_no_other_protected_change(kind, name, asks):
    assert a.protected_change(kind, name) is asks


def test_a_fresh_system_with_yes_needs_no_token(monkeypatch):
    monkeypatch.setattr(a, "install_readiness", lambda *_: ([], []))
    monkeypatch.setattr(a, "package_space", lambda *_: ([], []))
    report = a.package_preview([a.apt_install_argv(["git"])], run=lambda *_a, **_k: (0, "Inst git (1:2.47 Debian)\n", ""))
    assert not report["risk"] and a.approve_preview(report, None, False, None, lambda _: None)
    report = a.package_preview([a.apt_install_argv(["git"])], run=lambda *_a, **_k: (0, "Inst git [1:2.4] (1:2.47 Debian)\n", ""))
    assert report["risk"] and not a.approve_preview(report, None, False, None, lambda _: None)


# ---- words, uninstall and the fixes list

def test_a_long_list_of_changes_is_an_update_not_a_number():
    assert a.update_summary_line(606, "24 Dec 2026") == "An update is ready. Newest 24 Dec 2026."
    assert a.update_summary_line(3, "", "v1.2.0") == "An update is ready: v1.2.0."
    report = a.channel_report("main", {"main"}, ["x"] * 606, None)
    assert "An update is ready." in a.format_channel(report) and "606" not in a.format_channel(report)
    from ops_gui import features
    assert features.waiting_text(606) == "An update is ready" and features.waiting_text(2) == "2 changes waiting"


def test_check_update_with_nobody_there_ends_quietly(updater, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda *_: (_ for _ in ()).throw(EOFError()))
    monkeypatch.setattr(a, "update_self", lambda **_: pytest.fail("nobody agreed"))
    assert a.check_update_interactive() == 0 and "cancelled" in capsys.readouterr().out


def test_uninstall_takes_its_caches_fonts_and_empty_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(a, "as_user", lambda _user, cmd: cmd)
    kept = tmp_path / ".config/ops-agent/netscan"
    for folder in (*[tmp_path / tree for tree in a.APP_TREES], kept):
        folder.mkdir(parents=True)
    plan = a.uninstall_plan(["app", "sdr"], base_state(home=str(tmp_path)))
    step = next(s for s in plan if s["id"] == "un.app.caches")
    ctx = {"user": "me", "home": str(tmp_path)}
    assert a._un_user_trees(step, ctx) == ("done", "") and a._un_user_trees(step, ctx) == ("already", "")
    assert kept.is_dir() and not any((tmp_path / tree).exists() for tree in a.APP_TREES)
    assert a._un_user_trees({"trees": [str(kept)]}, ctx)[0] == "failed" and kept.is_dir()
    assert {f for s in plan for f in s.get("folders", ())} == {a.PHONE_DIR, "/etc/systemd/system/readsb.service.d"}
    empty, full = tmp_path / "empty", tmp_path / "full"
    empty.mkdir()
    (full / "theirs").mkdir(parents=True)
    a._un_units({"paths": (), "folders": (str(empty), str(full))}, {})
    assert not empty.exists() and full.is_dir()


def test_every_state_a_fix_can_have_is_printed():
    import ast
    for state in a.FIXES_STATES:
        for cls in ("safe", "consent", "document"):
            fix = a.Fix("name", "A title", cls, state, "none", detail="words")
            assert "A title" in a.format_fixes([fix])
    # Whatever the checks can say is one of those: the fourth word given to every Fix(...) in the source.
    used = set()
    for node in ast.walk(ast.parse((REPO / "aio_controller/fixes.py").read_text())):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Fix" and len(node.args) > 3:
            used |= {n.value for n in ast.walk(node.args[3]) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert {"n/a", "needed"} <= used <= set(a.FIXES_STATES)


# ---- install.sh

@needs
@pytest.mark.parametrize("own_copy", ["whole", "cut"])
def test_running_the_installer_again_gets_past_a_cut_off_update(cut, tmp_path, own_copy):
    """The checkout's own copy may be half written; then the published one does it."""
    real = (REPO / "aiov2_ctl.py").read_text()
    stub = '\nif __name__ == "__main__": print("RAN", {}, " ".join(sys.argv[1:]))\n'
    program = real.split('\nif __name__ == "__main__":')[0]
    files = {**OLD, "aiov2_ctl.py": program + stub.format(1)}, {**NEW, "aiov2_ctl.py": program + stub.format(2)}
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    origin = home / "hackergadgets/aiov2_ctl"
    origin.mkdir(parents=True)
    bin_dir.mkdir()
    git(origin, "init", "-q", "-b", "main")
    fill(origin, files[0])
    git(home, "clone", "-q", str(origin), str(home / "mine"))
    new = fill(origin, files[1])
    git(home / "mine", "fetch", "-q", "origin")
    (home / "mine/.git/index.lock").touch()
    (home / "mine/gone.py").unlink()
    text = files[1]["aiov2_ctl.py"]
    (home / "mine/aiov2_ctl.py").write_text(text if own_copy == "whole" else text[:len(text) // 2])
    (tmp_path / "published.py").write_text(text)
    (bin_dir / "sudo").write_text('#!/bin/sh\nexec "$@"\n')
    (bin_dir / "curl").write_text(f'#!/bin/sh\nwhile [ $# -gt 1 ]; do [ "$1" = -o ] && cp {tmp_path}/published.py "$2"; shift; done\n')
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    script = tmp_path / "install.sh"
    script.write_text((REPO / "install.sh").read_text().replace("github\\.com[:/]$REPO", "$REPO"))
    env = dict(ENV, HOME=str(home), AIOV2_DIR=str(home / "mine"), AIOV2_RECORD=str(tmp_path / "none.json"),
               PATH=f"{bin_dir}:{os.environ['PATH']}")
    done = subprocess.run(["sh", str(script), "--yes"], env=env, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    words = done.stdout + done.stderr
    assert "Traceback" not in words and "put back as it was" in words, words
    assert "RAN 2 --install --yes" in words and git(home / "mine", "rev-parse", "HEAD") == new, words


@needs
def test_the_installer_does_not_install_a_mix_of_two_versions(cut, tmp_path):
    """The program in the checkout is whole and a file of the person's own is changed as well: nothing goes in as root."""
    program = (REPO / "aiov2_ctl.py").read_text()
    (cut.repo / "aiov2_ctl.py").write_text(program)
    git(cut.repo, "remote", "set-url", "origin", "https://github.com/hackergadgets/aiov2_ctl.git")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "sudo").write_text("#!/bin/sh\necho RAN AS ROOT\n")
    (bin_dir / "sudo").chmod(0o755)
    env = dict(ENV, HOME=str(tmp_path), AIOV2_DIR=str(cut.repo), AIOV2_RECORD=str(tmp_path / "none.json"),
               PATH=f"{bin_dir}:{os.environ['PATH']}")
    done = subprocess.run(["sh", str(REPO / "install.sh"), "--yes"], env=env, capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL)
    words = done.stdout + done.stderr
    assert done.returncode != 0 and "RAN AS ROOT" not in words and "stash -u" in words, words
    assert (cut.repo / "aiov2_ctl.py").read_text() == program


@needs
def test_the_installer_says_a_sentence_about_half_a_program(cut, tmp_path):
    whole = (REPO / "aiov2_ctl.py").read_text()
    (cut.repo / "aiov2_ctl.py").write_text(whole.split('\nif __name__ == "__main__":')[0] + "\n")
    git(cut.repo, "remote", "set-url", "origin", "https://github.com/hackergadgets/aiov2_ctl.git")
    env = dict(ENV, HOME=str(tmp_path), AIOV2_DIR=str(cut.repo), AIOV2_RECORD=str(tmp_path / "none.json"))
    done = subprocess.run(["sh", str(REPO / "install.sh"), "--dry-run"], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "is not complete" in done.stderr and "Traceback" not in done.stderr
