"""A new owner's first run, and what the installer reads, writes down and takes away: package lists, other languages,
addresses with tokens in them, and re-running install.sh."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest import mock

import pytest

import aiov2_ctl as a
from aio_controller import install

REPO = Path(__file__).resolve().parents[1]
MISSING, FRESH, OLD = ({"present": False, "age": None}, {"present": True, "age": 60}, {"present": True, "age": 90000})


def base_state(lists=True, **more):
    return {"user": "me", "home": "/home/me", "app_source": None, "old_checkout": False, "installed": set(),
            "unavailable": set(), "sudoers_listening": False, "present": set(), "no_package_lists": not lists, **more}


@pytest.mark.parametrize(("lists", "installed", "fetches"), [
    (MISSING, set(), True), (OLD, set(), True), (FRESH, set(), False), (MISSING, {"gpsd"}, False)])
def test_lists_are_fetched_only_when_a_plan_needs_them_and_they_are_missing_or_old(lists, installed, fetches):
    plan = [{"kind": "apt", "packages": ("gpsd",)}, {"kind": "copy"}]
    calls = []
    got = a.fetch_lists_for(plan, {"installed": installed}, lambda _: None, lists, lambda argv, **_: calls.append(argv) or 0)
    assert got == fetches and calls == ([list(a.LISTS_UPDATE)] if fetches else [])


def test_a_fetch_that_fails_says_so_and_goes_on_to_the_preview():
    said = []
    assert not a.fetch_lists_for([{"kind": "apt", "packages": ("gpsd",)}], {}, said.append, MISSING, lambda *_a, **_k: 100)
    assert "could not be fetched" in said[-1]


def first_run(monkeypatch, args, works=True):
    """A run on a fresh image: no lists until apt-get update has worked."""
    events, said, have = [], [], []

    def call(argv, *_):
        events.append("update")
        have.extend([1] if works else [])
        return 0 if works else 100

    def preview(_plan, state):
        events.append("preview")
        missing = state["no_package_lists"]
        return {"errors": ["no lists"] if missing else [], "notes": [], "token": "t", "transactions": [], "unavailable": [],
                "risk": False, "downloads": {}}
    for name, stand_in in {
            "install_state": lambda **_: base_state(bool(have)), "_apt_call": call, "plan_package_preview": preview,
            "lists_info": lambda: FRESH if have else MISSING, "load_install_meta": lambda: {}, "hardware_facts": lambda: {},
            "acquire_privileged_lock": lambda: ("inherited", None), "install_source": lambda _s=None: (None, None, {}),
            "file_stamp": lambda _p: "s", "write_install_result": lambda _r: True, "_finalize_install_meta": lambda *_a, **_k: {}}.items():
        monkeypatch.setattr(install, name, stand_in)
    ran = mock.Mock(return_value=[])
    monkeypatch.setattr(install, "run_install", ran)
    code = install.install_command(args, execute=ran, isatty=False, euid=0, say=said.append)
    return code, events, "\n".join(said), ran


def test_a_fresh_image_gets_its_lists_before_the_preview(monkeypatch):
    code, events, _said, ran = first_run(monkeypatch, ["--yes", "--only", "gps"])
    assert events[:2] == ["update", "preview"] and code == 0 and ran.called


def test_a_dry_run_contacts_nothing_and_a_dead_network_installs_nothing(monkeypatch):
    assert first_run(monkeypatch, ["--dry-run", "--only", "gps"])[1] == ["preview"]
    code, events, _said, ran = first_run(monkeypatch, ["--yes", "--only", "gps"], works=False)
    assert code == 1 and events == ["update", "preview"] and not ran.called


def test_the_message_before_anything_is_installed_names_only_what_the_system_has(monkeypatch):
    monkeypatch.setattr(install, "package_preview", lambda *_a, **_k: {"errors": [], "notes": []})
    step = {"id": "gps.apt", "feature": "gps", "kind": "apt", "packages": ("gpsd",), "detail": ""}
    words = install.plan_package_preview([step], base_state(False))["errors"][-1]
    assert "sudo apt-get update" in words and "aiov2_ctl" not in words


@pytest.mark.parametrize(("how", "asked"), [("sudo", True), ("pkexec", False)])
def test_the_window_fetches_missing_lists_when_root_needs_no_password(monkeypatch, how, asked):
    import time
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    have, calls = [], []
    monkeypatch.setattr(a, "install_state", lambda *_a, **_k: base_state(bool(have)))
    monkeypatch.setattr(a, "package_lists_present", lambda *_a, **_k: bool(have))
    monkeypatch.setattr(a, "_apt_call", lambda argv, *_: calls.append(argv) or have.append(1) or 0)
    monkeypatch.setattr(a, "plan_package_preview", lambda _plan, state: {
        "errors": ["no lists"] if state["no_package_lists"] else [], "notes": [], "token": "t"})
    window = a.build_installer_window(how=how)
    try:
        window.show_plan("install")
        end = time.monotonic() + 5
        while "Checking packages" in window.plan_summary.text() and time.monotonic() < end:
            app.processEvents()
            time.sleep(.01)
        assert calls == ([["sudo", "-n", *a.LISTS_UPDATE]] if asked else [])
        assert window.go_button.isEnabled() == asked
        assert any(step["id"].endswith("no-lists") for step in window.plan) != asked
    finally:
        window.preview_generation += 1
        window.close()
        app.processEvents()


# ---- a system in another language

GERMAN = """#!/bin/sh
if [ "$LC_ALL" = C ] && [ -z "$LANGUAGE" ]; then echo "gpsd:"; echo "  Installed: (none)"; echo "  Candidate: 3.25"
else echo "gpsd:"; echo "  Installiert:           (keine)"; echo "  Installationskandidat: 3.25"; fi
"""


def test_packages_are_found_on_a_system_in_german(monkeypatch, tmp_path):
    tool = tmp_path / "apt-cache"
    tool.write_text(GERMAN)
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")
    assert a.package_available("gpsd")
    assert a.read_policy(["gpsd"]) == {"gpsd": {"installed": None, "candidate": "3.25"}}
    assert a.hackergadgets_repo_available()
    assert os.environ["LC_ALL"] == "de_DE.UTF-8"


def test_every_program_whose_words_are_read_answers_in_english(monkeypatch):
    seen = {}
    monkeypatch.setattr(install.subprocess, "run", lambda cmd, **kw: seen.update({cmd[0]: kw["env"]}) or mock.Mock(returncode=0, stdout="", stderr=""))
    for tool in ("apt-cache", "/usr/bin/apt-get", "dpkg", "dpkg-query", "systemctl", "git"):
        install._run_text([tool])
    assert seen.pop("git") is None
    assert all(env["LC_ALL"] == "C" and "LANGUAGE" not in env for env in seen.values())


# ---- the install record

@pytest.mark.parametrize(("url", "kept"), [
    ("https://me:ghp_secret@github.com/AceMedia/aiov2_ctl.git", "https://github.com/AceMedia/aiov2_ctl.git"),
    ("https://ghp_secret@github.com/AceMedia/aiov2_ctl", "https://github.com/AceMedia/aiov2_ctl"),
    ("https://git.example/x.git?private_token=secret", "https://git.example/x.git"),
    ("ssh://git:secret@example.com:22/x.git", "ssh://git@example.com:22/x.git"),
    ("git@github.com:AceMedia/aiov2_ctl.git", "git@github.com:AceMedia/aiov2_ctl.git"),
    ("https://github.com/AceMedia/aiov2_ctl.git", "https://github.com/AceMedia/aiov2_ctl.git"),
    ("/srv/git/x.git", "/srv/git/x.git"), (None, None)])
def test_an_address_is_written_down_without_its_token(url, kept):
    assert a.without_credentials(url) == kept
    assert json.loads(a.install_record_text({"remote": url, "branch": "main"})) == {"remote": kept, "branch": "main"}


def test_every_write_of_the_record_goes_through_it():
    text = (REPO / "aio_controller/install.py").read_text()
    assert text.count("_write_system_file(INSTALL_META_PATH, ") == 3 and "INSTALL_META_PATH, json.dumps" not in text


# ---- install.sh

STUB = """import subprocess, sys
def get_git_branch(repo): return 'main'
def signed_updates_required(): return True
def fetch_update_target(repo, branch, timeout=30):
    subprocess.check_call(['git', 'fetch', '-q', 'origin'], cwd=repo)
    if {refuse}: raise RuntimeError('No signed release is available on this channel.')
    return subprocess.check_output(['git', 'rev-parse', 'origin/main'], cwd=repo, text=True).strip()
def resolve_verified_commit(repo, ref, signed):
    assert signed
    return ref, ''
if __name__ == '__main__': print('STUB', {version}, ' '.join(sys.argv[1:]))
"""


def rerun(tmp_path, program, folder="mine", edit=None):
    """Run install.sh with a checkout that is one commit behind. `program` is the checkout's own aiov2_ctl.py."""
    env = dict(os.environ, HOME=str(tmp_path), AIOV2_DIR=str(tmp_path / "mine"), AIOV2_RECORD=str(tmp_path / "none.json"),
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com",
               PATH=f"{tmp_path / 'bin'}:{os.environ['PATH']}")

    def git(*args, cwd):
        subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)
    origin, bin_dir = tmp_path / "hackergadgets/aiov2_ctl", tmp_path / "bin"
    origin.mkdir(parents=True)
    bin_dir.mkdir()
    (bin_dir / "sudo").write_text('#!/bin/sh\nexec "$@"\n')
    (bin_dir / "sudo").chmod(0o755)
    git("init", "-q", "-b", "main", ".", cwd=origin)
    (origin / "aiov2_ctl.py").write_text(program(1))
    git("add", ".", cwd=origin)
    git("commit", "-qm", "one", cwd=origin)
    git("clone", "-q", str(origin), str(tmp_path / folder), cwd=tmp_path)
    if edit:
        with open(tmp_path / folder / "aiov2_ctl.py", "a") as f:
            f.write(edit)
    # The script only takes a checkout of this project, so the address says so while git fetches from the folder.
    script = (REPO / "install.sh").read_text().replace("github\\.com[:/]$REPO", "$REPO")
    assert "github\\.com" not in script
    script = script.replace('REPO_URL="https://github.com/$REPO.git"', f'REPO_URL="{origin}"')
    (tmp_path / "install.sh").write_text(script)
    (origin / "aiov2_ctl.py").write_text(program(2))
    git("commit", "-qam", "two", cwd=origin)
    return subprocess.run(["sh", str(tmp_path / "install.sh"), "--yes"], env=env, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)


needs = pytest.mark.skipif(not shutil.which("git") or not os.path.exists("/etc/os-release") or os.geteuid() == 0,
                           reason="needs git, a Debian-like system and an ordinary user")


@needs
def test_running_it_again_updates_through_the_same_checks_as_the_updater(tmp_path):
    done = rerun(tmp_path, lambda n: STUB.format(refuse=False, version=n))
    assert "updated the checkout" in done.stdout and "STUB 2 --install --yes" in done.stdout, done.stdout + done.stderr


@needs
def test_running_it_again_does_not_take_code_the_updater_would_refuse(tmp_path):
    done = rerun(tmp_path, lambda n: STUB.format(refuse=True, version=n))
    assert "No signed release" in done.stdout and "could not be updated" in done.stdout
    assert "STUB 1 --install --yes" in done.stdout and "STUB 2" not in done.stdout


@needs
def test_a_checkout_too_old_for_that_is_pulled_as_before(tmp_path):
    done = rerun(tmp_path, lambda n: f"import sys\nif __name__ == '__main__': print('STUB', {n}, ' '.join(sys.argv[1:]))\n")
    assert "STUB 2 --install --yes" in done.stdout, done.stdout + done.stderr


def plain(n):
    return f"import sys\nif __name__ == '__main__': print('STUB', {n}, ' '.join(sys.argv[1:]))\n"


@needs
def test_an_old_copy_with_edits_is_left_alone_and_the_new_version_goes_in(tmp_path):
    done = rerun(tmp_path, plain, folder="aiov2_ctl", edit="# mine\n")
    assert "STUB 2 --install --yes" in done.stdout, done.stdout + done.stderr
    assert done.stdout.count("left alone") == 1 and (tmp_path / "mine/.git").is_dir()
    assert (tmp_path / "aiov2_ctl/aiov2_ctl.py").read_text() == plain(1) + "# mine\n"


@needs
def test_an_old_copy_without_edits_is_still_updated_in_place(tmp_path):
    done = rerun(tmp_path, plain, folder="aiov2_ctl")
    assert "STUB 2 --install --yes" in done.stdout and not (tmp_path / "mine").exists(), done.stdout + done.stderr


@needs
def test_edits_to_this_version_are_still_what_is_installed(tmp_path):
    done = rerun(tmp_path, lambda n: plain(n) + "# \"--bootstrap\"\n", folder="aiov2_ctl", edit="# mine\n")
    assert "STUB 1 --install --yes" in done.stdout and "has changes of your own" in done.stdout, done.stdout + done.stderr


def test_every_download_has_a_limit_on_standing_still():
    text = (REPO / "install.sh").read_text()
    for line in text.splitlines():
        if " clone --quiet " in line or " pull --ff-only" in line:
            assert "http.lowSpeedLimit=" in line and "http.lowSpeedTime=" in line
        if line.lstrip().startswith("curl "):
            assert "--connect-timeout" in line and "--speed-time" in line
        if line.lstrip().startswith("wget "):
            assert "--timeout=" in line
