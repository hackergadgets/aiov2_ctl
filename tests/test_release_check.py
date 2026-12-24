"""A release that does not match its checksums, or does not start, is refused before anything moves. All offline."""
import importlib.util
import io
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

import aiov2_ctl as ctl

ROOT = Path(__file__).resolve().parents[1]
TAG = "v1.0.0-beta.2"
STARTS = 'import sys\nif sys.argv[1:] == ["--version"]:\n    print("aiov2_ctl test")\n'
spec = importlib.util.spec_from_file_location("release_checksums", ROOT / "tools" / "release-checksums.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, files, message="Release"):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "--", *files)
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """An installed checkout one release behind its origin, with every way out of the test replaced."""
    class World:
        origin, checkout = tmp_path / "origin", tmp_path / "checkout"
        served = None                     # what GitHub answers: bytes, None for 404, or an exception
        asked = []

        def get(self, url):
            self.asked.append(url)
            if isinstance(self.served, Exception):
                raise self.served
            return self.served

        def sums(self):
            return ctl.format_checksums(TAG, self.release, ctl.commit_checksums(self.origin, self.release)).encode()

        def update(self):
            return ctl._update_self_locked(str(self.checkout), "beta", True)

        def head(self):
            return git(self.checkout, "rev-parse", "HEAD")

    w = World()
    w.asked = []
    w.origin.mkdir()
    git(w.origin, "init", "-b", "beta")
    w.old = commit(w.origin, {"aiov2_ctl.py": STARTS, "ops_gui/app.py": "old = 1\n"}, "Installed")
    git(tmp_path, "clone", str(w.origin), str(w.checkout))
    w.release = commit(w.origin, {"aiov2_ctl.py": STARTS + "# new\n", "ops_gui/app.py": "new = 1\n",
                                  "img/a file.txt": "x\n", "empty": ""})
    git(w.origin, "tag", TAG)
    w.finish = Mock(return_value=0)
    monkeypatch.setattr(ctl, "RELEASE_CHECK_PATH", str(tmp_path / "config" / "release_check.json"))
    monkeypatch.setattr(ctl, "signed_updates_required", lambda: False)
    monkeypatch.setattr(ctl, "report_and_disable_mesh_autostart_if_default", Mock())
    monkeypatch.setattr(ctl, "finish_update", w.finish)
    monkeypatch.setattr(ctl, "file_stamp", lambda path: None)
    monkeypatch.setattr(ctl, "web_url_from_origin", lambda url: "https://github.com/someone/thing")
    real = ctl.check_release
    monkeypatch.setattr(ctl, "check_release", lambda *args: real(*args, get=w.get))
    monkeypatch.setattr(urllib.request, "urlopen", Mock(side_effect=AssertionError("used the network")))
    return w


def test_release_with_matching_checksums_is_installed(world, capsys):
    world.served = world.sums()
    assert world.update() == 0
    assert world.asked == [f"https://github.com/someone/thing/releases/download/{TAG}/SHA256SUMS"]
    world.finish.assert_called_once_with(two_steps=True, commit=world.release)
    assert world.head() == world.release
    saved = ctl.load_release_check()
    assert (saved["outcome"], saved["release"], saved["commit"]) == ("verified", TAG, world.release)
    assert "Every file matches" in capsys.readouterr().out


def test_release_without_checksums_updates_as_before_with_a_note(world, capsys):
    assert world.update() == 0
    world.finish.assert_called_once_with(two_steps=True, commit=world.release)
    assert ctl.load_release_check()["outcome"] == "not-provided"
    assert "published without checksums" in capsys.readouterr().out


def altered(world, how):
    text = world.sums().decode()
    lines = text.splitlines(keepends=True)
    return {
        "changed": text.replace(lines[2][:64], "0" * 64),
        "listed file missing": text + "1" * 64 + "  not/there.py\n",
        "file not listed": "".join(lines[:-1]),
        "other release": text.replace(TAG, "v1.0.0-beta.1"),
        "moved tag": text.replace(world.release, world.old),
        "cut off in a line": text[:-9],
        "no names": "".join(lines[2:]),
        "listed twice": text + lines[-1],
        "web page": "<html>\n",
        "empty": "",
    }[how].encode()


@pytest.mark.parametrize("how, why", [
    ("changed", "not the ones that were published"), ("listed file missing", "missing: not/there.py"),
    ("file not listed", "not in its checksum file: ops_gui/app.py"), ("other release", "different release"),
    ("moved tag", "tag may have been moved"), ("cut off in a line", "cut off"),
    ("no names", "which release"), ("listed twice", "twice"), ("web page", "not a checksum"), ("empty", "cut off")])
def test_tampered_or_incomplete_release_is_refused_and_nothing_moves(world, capsys, how, why):
    world.served = altered(world, how)
    assert world.update() == 1
    world.finish.assert_not_called()
    assert world.head() == world.old
    assert (world.checkout / "ops_gui/app.py").read_text() == "old = 1\n"
    saved = ctl.load_release_check()
    assert saved["outcome"] == "refused" and why in saved["reason"]
    out = capsys.readouterr().out
    assert saved["reason"] in out and "carries on" in out


def test_a_tag_moved_after_publishing_is_refused(world):
    world.served = world.sums()
    world.release = commit(world.origin, {"ops_gui/app.py": "other = 1\n"}, "Slipped in")
    git(world.origin, "tag", "-f", TAG)
    assert world.update() == 1
    assert world.head() == world.old
    assert "tag may have been moved" in ctl.load_release_check()["reason"]


def test_failed_download_is_refused_and_a_later_try_works(world):
    world.served = OSError("no route")
    assert world.update() == 1
    assert len(world.asked) == 2 and world.head() == world.old
    assert "Try again later" in ctl.load_release_check()["reason"]
    world.served = world.sums()
    assert world.update() == 0
    assert ctl.load_release_check()["outcome"] == "verified"


@pytest.mark.parametrize("program", ["def broken(:\n", "import not_a_module_anywhere\n" + STARTS,
                                     STARTS + "sys.exit(3)\n", '# "--version" is never answered\n'])
def test_version_that_does_not_start_is_refused_before_anything_moves(world, program, capsys):
    world.release = commit(world.origin, {"aiov2_ctl.py": program}, "Broken")
    git(world.origin, "tag", "-f", TAG)
    world.served = world.sums()
    assert world.update() == 1
    world.finish.assert_not_called()
    assert world.head() == world.old
    saved = ctl.load_release_check()
    assert saved["outcome"] == "refused" and "does not start" in saved["reason"]


def test_new_version_that_hangs_or_cannot_be_read_is_a_problem(world):
    slow = commit(world.origin, {"aiov2_ctl.py": STARTS + "import time\ntime.sleep(30)\n"}, "Slow")
    assert "within 0.5 seconds" in ctl.new_version_problem(world.origin, slow, timeout=0.5)
    git(world.origin, "rm", "-q", "aiov2_ctl.py")
    git(world.origin, "commit", "-m", "Gone")
    assert "could not be tried" in ctl.new_version_problem(world.origin, "HEAD")


def test_version_from_before_the_flag_is_compiled_and_never_run(world):
    old = commit(world.origin, {"aiov2_ctl.py": "raise SystemExit('ran')\n"}, "Old stable")
    assert ctl.new_version_problem(world.origin, old) == ""
    bad = commit(world.origin, {"aiov2_ctl.py": "def broken(:\n"}, "Broken old stable")
    assert "does not start" in ctl.new_version_problem(world.origin, bad)


def test_the_real_program_passes_the_start_check(world):
    real = commit(world.origin, {"aiov2_ctl.py": Path(ctl.__file__).read_text(encoding="utf-8")}, "Real")
    assert ctl.new_version_problem(world.origin, real) == ""


def test_new_code_already_in_the_checkout_is_checked_too(world, monkeypatch):
    git(world.checkout, "pull", "--quiet", "--ff-only")
    monkeypatch.setattr(ctl, "pending_update", lambda: "program")
    world.served = altered(world, "changed")
    assert world.update() == 1
    world.finish.assert_not_called()
    world.served = world.sums()
    assert world.update() == 0
    world.finish.assert_called_once_with(two_steps=True, commit=world.release, choose=False)


def test_channel_switch_is_refused_and_stays_where_it_was(world):
    git(world.checkout, "switch", "--quiet", "-c", "main")
    world.served = altered(world, "changed")
    assert ctl._switch_channel_locked(str(world.checkout), "main", "beta", True) == 1
    assert git(world.checkout, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    world.finish.assert_not_called()
    world.served = world.sums()
    assert ctl._switch_channel_locked(str(world.checkout), "main", "beta", True) == 0
    world.finish.assert_called_once()
    assert world.finish.call_args.kwargs["commit"] == world.release == world.head()


def test_an_untagged_channel_or_another_host_asks_nothing(world):
    assert ctl.check_release(world.origin, "", world.release, "https://github.com/a/b")[0] == "not-provided"
    assert ctl.check_release(world.origin, TAG, world.release, None)[0] == "not-provided"
    assert world.asked == []


def test_status_reports_a_refusal_without_changing_the_other_keys(world, monkeypatch, capsys):
    world.served = altered(world, "changed")
    world.update()
    monkeypatch.setattr(ctl, "load_install_meta", lambda: {})
    monkeypatch.setattr(ctl, "_run_text", lambda *a, **kw: (1, "", ""))
    monkeypatch.setattr(ctl, "privileged_lock_busy", lambda: False)
    monkeypatch.setattr(ctl, "load_install_result", lambda: None)
    capsys.readouterr()
    assert ctl.update_status_command(["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["version"] == 1 and report["state"] == "current" and report["next"] == ""
    assert report["release_check"]["outcome"] == "refused" and report["release_check"]["release"] == TAG
    assert ctl.update_status_command([]) == 0
    assert f"Refused: {TAG} was not installed." in capsys.readouterr().out


def test_an_old_refusal_goes_once_the_channel_has_moved_on(world, monkeypatch):
    ctl.save_release_check("refused", "v1.0.0-beta.1", "f" * 40, "It did not match.")
    git(world.checkout, "pull", "--quiet", "--ff-only")
    monkeypatch.setattr(ctl, "pending_update", lambda: "")
    monkeypatch.setattr(ctl, "meshtastic_repo_notice", lambda: "")
    assert world.update() == 0
    assert ctl.load_release_check() is None


def test_unreadable_or_unknown_saved_result_reads_as_none(world):
    path = Path(ctl.RELEASE_CHECK_PATH)
    path.parent.mkdir()
    for text in ("{", "[]", '{"outcome": "fine"}'):
        path.write_text(text)
        assert ctl.load_release_check() is None


def test_a_result_that_cannot_be_saved_does_not_change_the_answer(world, monkeypatch, tmp_path):
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(ctl, "RELEASE_CHECK_PATH", str(tmp_path / "file" / "release_check.json"))
    assert world.update() == 0


class Reply(io.BytesIO):
    def __init__(self, data, url="https://cdn.invalid/x", length=None):
        super().__init__(data)
        self.headers, self._url = {"Content-Length": str(len(data) if length is None else length)}, url

    def geturl(self):
        return self._url


def test_download_tells_missing_from_broken(monkeypatch):
    def answer(result):
        monkeypatch.setattr(urllib.request, "urlopen", Mock(**(
            {"side_effect": result} if isinstance(result, Exception) else {"return_value": result})))
        return ctl.download_checksums("https://github.com/a/b")
    assert answer(Reply(b"ok")) == b"ok"
    assert answer(urllib.error.HTTPError("u", 404, "Not Found", {}, None)) is None
    for bad in (urllib.error.HTTPError("u", 503, "Busy", {}, None), urllib.error.URLError("down"),
                Reply(b"short", length=99), Reply(b"x", url="http://cdn.invalid/x"),
                Reply(b"x" * (ctl.CHECKSUMS_LIMIT + 1))):
        with pytest.raises(OSError):
            answer(bad)


def test_tool_writes_a_file_the_updater_and_sha256sum_accept(world, tmp_path, capsys):
    out = tmp_path / "SHA256SUMS"
    (world.origin / "ops_gui/app.py").write_text("not committed\n")
    assert tool.main([TAG, "--repo", str(world.origin), "--output", str(out)]) == 0
    assert out.read_bytes() == world.sums()
    world.served = out.read_bytes()
    assert world.update() == 0
    done = subprocess.run(["sha256sum", "-c", "--strict", str(out)], cwd=world.checkout, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert tool.main([TAG, "--repo", str(world.origin), "--check", str(out)]) == 0
    out.write_bytes(altered(world, "changed"))
    assert tool.main([TAG, "--repo", str(world.origin), "--check", str(out)]) == 1
    assert "not the ones that were published" in capsys.readouterr().err


def test_tool_refuses_a_release_that_does_not_start_or_does_not_exist(world, tmp_path):
    out = tmp_path / "SHA256SUMS"
    assert tool.main(["v9.9.9", "--repo", str(world.origin), "--output", str(out)]) == 1
    commit(world.origin, {"aiov2_ctl.py": "def broken(:\n"}, "Broken")
    git(world.origin, "tag", "v1.0.0-beta.3")
    assert tool.main(["v1.0.0-beta.3", "--repo", str(world.origin), "--output", str(out)]) == 1
    assert not out.exists()
    with pytest.raises(SystemExit):
        tool.main(["beta"])


def test_tool_runs_as_a_script():
    done = subprocess.run([sys.executable, "-B", str(ROOT / "tools/release-checksums.py"), "--help"],
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0 and "SHA256SUMS" in done.stdout


def test_awkward_file_names_cannot_get_into_a_checksum_file():
    for name in ("a\nb", "a\\b"):
        with pytest.raises(ValueError):
            ctl.format_checksums(TAG, "a" * 40, {name: "0" * 64})
