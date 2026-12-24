"""The whole jump from the original aiov2_ctl, with its own code doing its half, in a folder of its own.

Every system path in both programs is moved under a temporary folder and sudo, systemctl and pinctrl are stand-ins,
so nothing here can reach the computer it runs on. Two things are not real: the person, whose presses of Next and
Install come from a timer, and the installer at the end, where a recorder writes the record a finished install leaves."""
import getpass
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = "c21ca74"         # hackergadgets/aiov2_ctl main, 3 March 2026


def git(folder, *args, stdin=None, env=None):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=folder, check=True, input=stdin,
                          capture_output=True, text=True, env={**os.environ, **(env or {})}).stdout


def original_source():
    try:
        return git(ROOT, "show", f"{ORIGINAL}:aiov2_ctl.py")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("this checkout does not hold the original's history")


def moved(text, prefix):
    """The program with its system paths under `prefix`, and root played by a variable."""
    for old in ("/usr/local/", "/usr/share/applications", "/etc/"):
        text = text.replace(old, f"{prefix}{old}")
    text = text.replace('"/run"', f'"{prefix}/run"').replace('"/var/run"', f'"{prefix}/run"')
    text = text.replace('"/usr/bin/python3"', repr(sys.executable))
    first, rest = text.split("\n", 1)
    assert first.startswith("#!")
    return ("#!/usr/bin/env python3\nimport os as _os; _os.geteuid = lambda: int(_os.environ.get('FAKE_EUID', '1000'))\n" + rest)


def script(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


class Device:
    def __init__(self, tmp):
        self.prefix, self.home, self.bin, self.log = tmp / "system", tmp / "home", tmp / "bin", tmp / "log"
        self.bare, self.repo = tmp / "github.git", tmp / "home" / "aiov2_ctl"
        for folder in ("usr/local/bin", "usr/local/share", "usr/share/applications", "etc/bash_completion.d",
                       "etc/systemd/system", "run"):
            (self.prefix / folder).mkdir(parents=True)
        self.home.mkdir()
        self.bin.mkdir()
        self.log.write_text("")
        self.program = self.prefix / "usr/local/bin/aiov2_ctl"
        self.share = self.prefix / "usr/local/share/aiov2_ctl"
        script(self.bin / "python3", f'exec {sys.executable} "$@"\n')
        script(self.bin / "systemctl", f'echo "systemctl $*" >> {self.log}\ncase "$1" in is-*) exit 1;; esac\n')
        script(self.bin / "pinctrl", 'if [ "$1" = get ]; then echo "$2: op dl | lo"; fi\n')
        script(self.bin / "x-terminal-emulator", 'exec sh -c "$2"\n')
        script(self.bin / "sudo", f'''[ "$1" = -n ] && shift
echo "sudo $*" >> {self.log}
case " $* " in
  " true ") exit 0;;
  " -l ") exit 1;;
  *" --whole "*) exec {sys.executable} {self.bin}/recorder;;
esac
SUDO_USER={getpass.getuser()} FAKE_EUID=0 exec "$@"
''')
        (self.bin / "recorder").write_text(f'''import hashlib, json, pathlib
share = pathlib.Path({str(self.share)!r})
meta = json.loads((share / "install.json").read_text())
stamp = hashlib.sha256(pathlib.Path({str(self.program)!r}).read_bytes()).hexdigest()
meta.update(features=["core"], journal={{"completed": True}}, installed_by=stamp)
(share / "install.json").write_text(json.dumps(meta))
print("Result")
''')
        keep = ("LANG", "LC_ALL", "XDG_RUNTIME_DIR")
        self.env = {**{k: os.environ[k] for k in keep if k in os.environ}, "HOME": str(self.home),
                    "PATH": f"{self.bin}:{self.program.parent}:/usr/bin:/bin", "QT_QPA_PLATFORM": "offscreen",
                    "GIT_CONFIG_NOSYSTEM": "1"}

    def run(self, *argv, cwd=None, **env):
        return subprocess.run([str(a) for a in argv], cwd=cwd or self.home, env={**self.env, **env}, text=True,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=120)

    def old_tray(self, expression):
        """What a function of the original's program answers, as its tray runs them: old code, still in memory."""
        code = (f"import runpy, json\nold = runpy.run_path({str(self.home / 'old-tray.py')!r})\n"
                f"repo = {str(self.repo)!r}\nprint(json.dumps({expression}))")
        done = self.run(sys.executable, "-c", code)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def calls(self, word):
        return [line for line in self.log.read_text().splitlines() if word in line]

    def processes(self, word=""):
        found = []
        for name in os.listdir("/proc"):
            if name.isdigit():
                try:
                    argv = Path("/proc", name, "cmdline").read_bytes().decode().split("\0")
                except OSError:
                    continue
                if str(self.program) in argv and word in argv:
                    found.append(int(name))
        return found

    def outcome(self):
        try:
            return json.loads((self.home / ".config/aiov2_ctl/carry_on.json").read_text())["outcome"]
        except (OSError, ValueError):
            return None


@pytest.fixture
def device(tmp_path):
    old = original_source()
    made = Device(tmp_path)
    git(tmp_path, "clone", "-q", "--bare", "--shared", str(ROOT), str(made.bare))
    git(made.bare, "update-ref", "refs/heads/main", git(ROOT, "rev-parse", ORIGINAL + "^{commit}").strip())
    git(made.bare, "symbolic-ref", "HEAD", "refs/heads/main")
    git(made.home, "clone", "-q", "-b", "main", "--single-branch", "--no-tags", str(made.bare), str(made.repo))
    (made.home / "old-tray.py").write_text(moved(old, made.prefix))
    # Installed the way its README says, by its own installer, from the checkout.
    done = made.run("sudo", "python3", made.home / "old-tray.py", "--install", cwd=made.repo)
    assert done.returncode == 0, done.stdout + done.stderr
    assert made.program.read_text() == old
    made.program.write_text(moved(old, made.prefix))
    yield made
    for pid in made.processes():
        os.kill(pid, signal.SIGKILL)


PERSON = '''
_window = build_installer_window


def build_installer_window(*args, **kw):
    from PyQt6.QtCore import QTimer
    window = _window(*args, **kw)
    hand = QTimer(window)

    def press():
        page = window.stack.currentIndex()
        if window.finishing and page == 0:
            window.next_button.click()
        elif page == 1 and window.go_button.isEnabled():
            window.go_button.click()
    hand.timeout.connect(press)
    hand.start(200)
    return window

'''


def publish(device):
    """This working copy, as one fast-forward of the original's main."""
    head = git(ROOT, "rev-parse", "HEAD").strip()
    text = moved((ROOT / "aiov2_ctl.py").read_text(encoding="utf-8"), device.prefix)
    main = '\nif __name__ == "__main__":\n'
    assert text.count(main) == 1
    # What apt says about this computer has no place in a rehearsal.
    text = text.replace(main, '\ndef plan_package_preview(plan, state):\n    return {"errors": [], "notes": [], "token": "t", '
                              '"risk": False, "transactions": [], "unavailable": [], "downloads": {}}\n\n' + PERSON + main)
    blob = git(device.bare, "hash-object", "-w", "--stdin", stdin=text).strip()
    index = {"GIT_INDEX_FILE": str(device.bare / "rehearsal-index")}
    git(device.bare, "read-tree", head, env=index)
    git(device.bare, "update-index", "--cacheinfo", f"100755,{blob},aiov2_ctl.py", env=index)
    tree = git(device.bare, "write-tree", env=index).strip()
    commit = git(device.bare, "commit-tree", tree, "-p", head, "-m", "the pull request").strip()
    git(device.bare, "merge-base", "--is-ancestor", ORIGINAL, commit)
    git(device.bare, "update-ref", "refs/heads/main", commit)
    return text


def test_one_press_of_update_in_the_original_ends_in_a_finished_install(device):
    record = json.loads((device.share / "install.json").read_text())
    assert set(record) == {"repo_path", "remote", "branch"}
    assert device.run("sudo", "-n", device.program, "--boot-rail", "GPS", "on").returncode == 0
    assert not device.old_tray('old["check_update_available"](repo)')

    new = publish(device)
    assert device.old_tray('old["check_update_available"](repo)')               # "Update available -> Install"

    # The one press. These are the words its tray uses.
    assert '"x-terminal-emulator",\n                    "-e",\n                    "aiov2_ctl --update"' in original_source()
    done = device.run("x-terminal-emulator", "-e", "aiov2_ctl --update", DISPLAY=":99")
    assert done.returncode == 0 and "Install complete." in done.stdout, done.stdout + done.stderr
    assert device.program.read_text() == new
    # Only the original's code ran: it copied the file, and that is all.
    assert len(device.calls("--install --show-mesh-status")) == 1
    assert device.outcome() is None and not device.processes()

    # Its tray is still running the old code. Its recheck, its reading of the settings and its one call of this program.
    assert not device.old_tray('old["check_update_available"](repo)')
    assert device.run("sudo", "-n", device.program, "--boot-rail", "USB", "on").returncode == 0
    assert device.old_tray('old["get_rails_on_boot_config"](system_only=True)') == {
        "GPS": True, "LORA": False, "SDR": False, "USB": True}
    settings = (device.share / "config.json").read_bytes()

    # The boot service and a command over ssh change nothing about that.
    assert device.run(sys.executable, device.program, "--boot-rails-status").returncode == 0
    assert device.outcome() is None

    # The next login: the original's own login entry starts the tray, which is now this program.
    tray = subprocess.Popen([sys.executable, str(device.program), "--gui"], cwd=device.home, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env={**device.env, "DISPLAY": ":99"})
    try:
        until = time.monotonic() + 90
        while device.outcome() != "done" and time.monotonic() < until:
            assert device.outcome() != "failed"
            time.sleep(0.2)
        assert device.outcome() == "done"
        installs = device.calls("--whole")
        assert len(installs) == 1
        chosen = installs[0].split("--keep ")[1].split()[0].split(",")
        assert {"core", "tray"} <= set(chosen) and not {"app", "console"} & set(chosen)       # what was here, no more
        tray.wait(timeout=20)                                                 # closed, and a fresh one in its place
        while not device.processes("--gui") and time.monotonic() < until:
            time.sleep(0.1)
        assert len(device.processes("--gui")) == 1
    finally:
        if tray.poll() is None:
            tray.kill()
            tray.wait()

    # Settings as they were, and it never comes back.
    assert (device.share / "config.json").read_bytes() == settings
    for _ in range(2):
        assert device.run(sys.executable, device.program, "--boot-rails-status", DISPLAY=":99").returncode == 0
    time.sleep(1)
    assert len(device.calls("--whole")) == 1
