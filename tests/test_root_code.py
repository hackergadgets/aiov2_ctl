"""Root loads only code that root alone can change, and the active Wi-Fi commands neither follow links nor stop
what they did not start."""
import ast
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import aiov2_ctl as ctl
from ops_gui import wifi_active as wa

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def root_umask():
    """Root's umask. Debian 13 gives an ordinary user 002, and then the group could write to every folder made here."""
    before = os.umask(0o022)
    yield
    os.umask(before)


@pytest.fixture
def system(root_umask, monkeypatch, tmp_path):
    """A pretend file system under tmp_path: every entry belongs to root unless it is in `theirs`. This process is root."""
    real, real_fstat = os.lstat, os.fstat
    held = SimpleNamespace(theirs=set(), code=tmp_path / "usr/local/lib/aiov2_ctl", checkout=tmp_path / "home/checkout")

    def owned(path, st):
        mine = any(Path(path) == t or t in Path(path).parents for t in held.theirs)
        mode = st.st_mode if tmp_path in Path(path).parents else st.st_mode & ~0o022
        return SimpleNamespace(st_uid=1000 if mine else 0, st_mode=mode)
    monkeypatch.setattr(ctl, "_root_alone", lambda path: (lambda st: st.st_uid == 0 and (
        stat.S_ISLNK(st.st_mode) or not st.st_mode & 0o022))(owned(path, real(path))))
    monkeypatch.setattr(ctl, "ROOT_CODE_DIR", str(held.code))
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    monkeypatch.setattr(sys, "path", list(sys.path))
    for name in [n for n in sys.modules if n.split(".")[0] in ("ops_gui", "ops_agent")]:
        monkeypatch.delitem(sys.modules, name)
    held.theirs.add(tmp_path / "home")
    for package in ("ops_gui", "ops_agent"):
        folder = held.checkout / package
        folder.mkdir(parents=True)
        (folder / "__init__.py").write_text("")
        (folder / "wifi_active.py").write_text("WHERE = 'checkout'\n")
        (folder / "btnames.py").write_text("WHERE = 'checkout'\n")
    monkeypatch.setattr(ctl, "CONTROLLER_PATH", str(held.checkout / "aiov2_ctl.py"))
    monkeypatch.setattr(ctl, "source_repo", lambda: None)
    yield held
    for name in [n for n in sys.modules if n.split(".")[0] in ("ops_gui", "ops_agent")]:
        sys.modules.pop(name)


def put_copy(held):
    for package, name in (("ops_gui", "wifi_active"), ("ops_agent", "btnames")):
        folder = held.code / package
        folder.mkdir(parents=True, mode=0o755)
        (folder / "__init__.py").write_text("")
        (folder / f"{name}.py").write_text("WHERE = 'root copy'\n")
    for entry in (held.code, *held.code.rglob("*")):
        entry.chmod(0o755 if entry.is_dir() else 0o644)


def test_root_never_loads_the_persons_checkout(system):
    assert ctl._ops_bases() == []
    assert ctl._wifi_active_import() is None
    assert ctl._ops_agent_module("btnames") is None
    assert "root-owned" in ctl._ops_missing("not here")


def test_root_loads_its_own_copy_and_drops_places_others_can_change(system):
    put_copy(system)
    sys.path.insert(0, str(system.checkout))
    sys.path.insert(0, "")
    assert ctl._wifi_active_import().WHERE == "root copy"
    assert ctl._ops_agent_module("btnames").WHERE == "root copy"
    assert str(system.checkout) not in sys.path and "" not in sys.path


def test_anyone_else_still_uses_the_checkout(system, monkeypatch):
    put_copy(system)
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 1000)
    assert ctl._wifi_active_import().WHERE == "checkout"


@pytest.mark.parametrize("spoil", ["file", "folder", "above", "writable", "link"])
def test_a_copy_someone_else_can_change_is_refused(system, spoil):
    put_copy(system)
    file = system.code / "ops_agent/btnames.py"
    if spoil == "writable":
        file.chmod(0o666)
    elif spoil == "link":
        file.unlink()
        file.symlink_to(system.checkout / "ops_agent/btnames.py")
    else:
        system.theirs.add({"file": file, "folder": file.parent, "above": system.code.parent}[spoil])
    assert ctl._ops_bases() == [] and ctl._ops_agent_module("btnames") is None


def test_a_folder_above_the_copy_that_others_can_write_to_is_refused(system):
    put_copy(system)
    assert ctl._ops_bases() == [system.code]
    system.code.parent.chmod(0o775)
    assert ctl._ops_bases() == []
    with pytest.raises(OSError, match="someone other than root"):
        ctl.install_root_code(ROOT)


def test_the_real_check_reads_owner_and_mode(tmp_path, monkeypatch):
    file = tmp_path / "x"
    file.write_text("")
    now = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o644)
    monkeypatch.setattr(ctl.os, "lstat", lambda path: now)
    assert ctl._root_alone(file)
    for uid, mode in ((1000, 0o644), (0, 0o664), (0, 0o646)):
        now.st_uid, now.st_mode = uid, stat.S_IFREG | mode
        assert not ctl._root_alone(file)


def test_the_installer_puts_the_copy_in_place(system):
    assert ctl.install_root_code(ROOT) is True
    assert ctl._ops_bases() == [system.code]
    assert (system.code / "ops_agent/__init__.py").read_text() == ""            # not the app's own, which starts everything
    assert (system.code / "ops_gui/wifi_active.py").read_bytes() == (ROOT / "ops_gui/wifi_active.py").read_bytes()
    assert all(not p.stat().st_mode & 0o022 for p in system.code.rglob("*"))
    assert ctl.install_root_code(ROOT) is False
    (system.code / "ops_gui/old.py").write_text("x")
    (system.code / "ops_gui/wifi_active.py").write_text("x")
    assert ctl.install_root_code(ROOT) is True
    assert not (system.code / "ops_gui/old.py").exists()


def test_the_installer_replaces_a_copy_someone_else_could_change(system):
    put_copy(system)
    (system.code / "ops_gui/planted.py").write_text("x")
    system.theirs.add(system.code / "ops_gui/planted.py")
    assert ctl.install_root_code(ROOT) is True
    assert not (system.code / "ops_gui/planted.py").exists()


def test_a_lone_file_leaves_the_copy_alone(system, tmp_path):
    put_copy(system)
    assert ctl.install_root_code(tmp_path / "home") is False
    assert ctl._wifi_active_import().WHERE == "root copy"


def test_the_sudoers_step_brings_the_copy_and_uninstall_takes_it_away(monkeypatch, tmp_path):
    came = []
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ctl, "install_root_code", lambda source: came.append(source) or True)
    monkeypatch.setattr(ctl, "setup_sudoers", lambda listening: 0)
    monkeypatch.setattr(ctl, "_file_is", lambda *a: True)
    assert ctl._act_core_sudoers({"listening": True}, {"source": (str(tmp_path / "aiov2_ctl.py"), None, {})}) == ("done", "")
    assert came == [tmp_path]
    monkeypatch.setattr(ctl, "install_root_code", lambda source: (_ for _ in ()).throw(OSError("full")))
    assert ctl._act_core_sudoers({}, {"source": (str(tmp_path / "aiov2_ctl.py"), None, {})})[0] == "failed"


def test_everything_the_copied_modules_load_is_copied_too():
    names = set(ctl.ROOT_CODE_FILES)
    for name in names:
        assert (ROOT / name).is_file(), name
        if not name.endswith(".py") or name.endswith("wifi_active.py"):          # its page parts are never run by root
            continue
        package = name.split("/")[0]
        for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").startswith("ops_")):
                base = package + ("/" + node.module.replace(".", "/") if node.module else "") if node.level else node.module.replace(".", "/")
                for alias in node.names:
                    wanted = [f"{base}/{alias.name}.py", f"{base}.py"]
                    if any((ROOT / w).is_file() for w in wanted) and "PyQt6" not in base:
                        assert names & set(wanted) or name in ("ops_gui/assess.py", "ops_gui/keyboard_fw.py"), (name, wanted)


def test_the_copy_really_loads_alone(system):
    ctl.install_root_code(ROOT)
    code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
            "import ops_gui.wifi_active, ops_gui.usb_guard, ops_gui.assess_drilldown, ops_gui.keyboard_fw\n"
            "from ops_agent import macmakers, btnames, cli_sense, csi, flock, bleadv, remoteid, traffic, wardrive16, handoff, power, gps\n"
            "assert macmakers.load()[6] and btnames.load()['co']\n"
            "assert all(m.__file__.startswith(sys.argv[1]) for n, m in sys.modules.items() if n.startswith('ops_') and m.__file__)")
    done = subprocess.run([sys.executable, "-I", "-c", code, str(system.code)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


# ---- the run log and the captures

def test_the_run_log_refuses_a_link_in_place_of_a_folder(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    other.chmod(0o755)
    for home in ("one", "two"):
        caps = Path(wa.captures_folder(str(tmp_path / home)))
        link = caps if home == "one" else caps.parent
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(other)
        with pytest.raises(OSError):
            wa.open_log(str(caps), 1000.0)
        assert other.stat().st_mode & 0o777 == 0o755 and not list(other.iterdir())


def test_a_file_already_waiting_under_the_name_is_never_written(tmp_path):
    caps, victim = tmp_path / "wifi-active" / "captures", tmp_path / "victim"
    caps.mkdir(parents=True)
    victim.write_text("mine")
    (caps / wa.log_name(1000.0)).symlink_to(victim)
    with pytest.raises(OSError):
        wa.open_log(str(caps), 1000.0)
    assert victim.read_text() == "mine"


def test_a_folder_of_someone_elses_is_refused(tmp_path):
    with pytest.raises(PermissionError):
        wa.open_folder(str(tmp_path / "wifi-active"), (os.getuid() + 1, os.getgid()))


def test_captures_are_handed_over_without_following_links(tmp_path):
    spool, caps = tmp_path / "spool", tmp_path / "wifi-active" / "captures"
    spool.mkdir()
    (spool / "recon-1.cap").write_bytes(b"\xff\x00frames")
    (spool / "link").symlink_to("/etc/passwd")
    with pytest.raises(OSError):
        ctl._wifi_active_keep(wa, str(spool), str(caps), None)
    (spool / "link").unlink()
    (caps / "recon-1.cap").unlink(missing_ok=True)
    assert ctl._wifi_active_keep(wa, str(spool), str(caps), None) == ["recon-1.cap"]
    assert (caps / "recon-1.cap").read_bytes() == b"\xff\x00frames"
    assert (caps / "recon-1.cap").stat().st_mode & 0o777 == 0o600


# ---- stop

def readable(monkeypatch):
    """This test is not root, so leave out the processes it may not look into."""
    real = Path.read_bytes

    def read(path):
        try:
            return real(path)
        except PermissionError:
            raise FileNotFoundError(path) from None
    monkeypatch.setattr(ctl.Path, "read_bytes", read)


def test_stop_ends_what_a_run_started_and_nothing_else(monkeypatch):
    readable(monkeypatch)
    monkeypatch.setattr(ctl, "WIFI_ACTIVE_MARK", f"AIOV2_TEST_RUN_{os.getpid()}")       # not those of a suite running beside this one
    env = dict(os.environ, **{ctl.WIFI_ACTIVE_MARK: "run-1"})
    ours = subprocess.Popen(["sh", "-c", "trap '' TERM; sleep 60 & while :; do sleep 0.1; done"], env=env, start_new_session=True)
    other = subprocess.Popen(["sleep", "60"])
    try:
        end = time.monotonic() + 60
        while len(ctl._wifi_active_ours("run-1")) < 2 and time.monotonic() < end:
            time.sleep(0.05)
        assert ours.pid in ctl._wifi_active_ours() and other.pid not in ctl._wifi_active_ours()
        assert not ctl._wifi_active_ours("run-2")
        ctl._wifi_active_end(wait=0.3)
        assert ctl._wifi_active_left(wait=60) == [] and not ctl._wifi_active_ours()
        assert other.poll() is None
    finally:
        for proc in (ours, other):
            proc.kill()
            proc.wait()


def test_stop_also_ends_what_was_started_while_it_was_looking(monkeypatch):
    alive, sent = {10: "sh"}, []

    def kill(pid, sig):
        sent.append((pid, sig))
        if sig == signal.SIGKILL:
            del alive[pid]
            if pid == 10:
                alive[11] = "sleep"                                         # its last act
    monkeypatch.setattr(ctl, "_wifi_active_ours", lambda run=None: dict(alive))
    monkeypatch.setattr(ctl.os, "kill", kill)
    monkeypatch.setattr(ctl.time, "sleep", lambda seconds: None)
    ctl._wifi_active_end(wait=0.05)
    assert not alive and sent == [(10, signal.SIGTERM), (10, signal.SIGKILL), (11, signal.SIGKILL)]


def test_a_run_marks_its_tool_and_hands_the_capture_over(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(ctl, "install_state", lambda: {})
    monkeypatch.setattr(ctl, "_wifi_active_installed", lambda state: True)
    monkeypatch.setattr(ctl, "_wifi_active_switch_on", lambda who: True)
    monkeypatch.setattr(ctl, "invoking_user", lambda *a: SimpleNamespace(pw_dir=str(tmp_path), pw_uid=os.getuid(), pw_gid=os.getgid()))
    monkeypatch.setattr(ctl, "_wifi_active_import", lambda: wa)
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    monkeypatch.setattr(ctl.GpioController, "get_gpio", staticmethod(lambda pin: False))
    monkeypatch.setattr(ctl.Telemetry, "power_summary", staticmethod(lambda: {"source": "AC"}))
    monkeypatch.setattr(ctl, "monitor_restore", lambda iface: None)
    monkeypatch.setattr(ctl, "_wifi_active_managed", lambda iface: True)
    monkeypatch.setattr(ctl, "_wifi_active_ours", lambda run=None: {})
    ran = []

    def call(argv, env=None, **_):
        ran.append((argv, env[ctl.WIFI_ACTIVE_MARK]))
        prefix = argv[argv.index("-w") + 1] if "-w" in argv else argv[argv.index("--write") + 1]
        assert not prefix.startswith(str(tmp_path))                         # never by name inside the person's home
        Path(prefix + "-01.cap").write_bytes(b"frames")
        return 0
    monkeypatch.setattr(ctl, "call_command", call)
    assert ctl.wifi_active_command(["recon", "--authorised", "--target", "aa:bb:cc:dd:ee:ff", "--target-kind", "bssid"]) == 0
    (argv, mark), = ran
    names = sorted(p.name for p in Path(wa.captures_folder(str(tmp_path))).iterdir())
    assert len(names) == 2 and names[0].endswith("-01.cap")
    assert not Path("/var/tmp", mark).exists()
