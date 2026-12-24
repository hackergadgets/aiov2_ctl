"""ADS-B on a readsb built without RTL-SDR support (#549): stub programs and fake systemd, never the real ones."""
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import aiov2_ctl as a

REPO = Path(__file__).resolve().parents[1]
STOCK = ('RECEIVER_OPTIONS="--device 0 --device-type rtlsdr --gain auto --ppm 0"\n'
         'DECODER_OPTIONS="--max-range 450 --write-json-every 1"\n'
         'NET_OPTIONS="--net --net-ri-port {port} --net-ro-port 30002"\nJSON_OPTIONS="--json-location-accuracy 2"\n')
PATIENCE = 120                                                  # each start reads all of aiov2_ctl.py, slow on a busy machine
SHORT, LONG = "*5d4ca7f9b2e1c3;", "*8d4ca7f958b982d690c8ac2863a7ab12;"
DEBIAN = "SDR type 'aiov2-check' not recognized; supported SDR types are:\\n  modesbeast\\n  gnshulc\\n  ifile\\n  none\\n"

STUB_READSB = f'''#!{sys.executable}
import os, sys, time
if "ifile" not in sys.argv:
    sys.stderr.write("{DEBIAN}" + os.environ.get("EXTRA_TYPE", ""))
    sys.exit(1)
open(os.environ["LOG"] + ".decoder", "w").write(" ".join(sys.argv[1:]))
mode = os.environ.get("DECODER", "")
sys.stderr.write("noise\\n" * 5000)
while data := sys.stdin.buffer.read(65536):
    print("{SHORT}\\n{LONG}\\n*0000;\\n{LONG.upper()}\\nhex: 8d\\n*8d4c;x\\n" + "z" * 9000, flush=True)
    if mode == "die":
        sys.stderr.write("the decoder is unwell\\n"); sys.exit(7)
'''
STUB_RTL = f'''#!{sys.executable}
import os, signal, sys, time
def bye(*_):
    open(os.environ["LOG"] + ".tidy", "w").close(); os._exit(0)
signal.signal(signal.SIGTERM, bye)
open(os.environ["LOG"] + ".receiver", "w").write(" ".join(sys.argv[1:]))
sys.stderr.write("  0:  Realtek, SN: 12345\\n" + "noise\\n" * 5 + os.environ.get("SAYS", ""))
sys.stderr.flush()
if os.environ.get("RECEIVER") == "die":
    sys.exit(1)
signal.signal(signal.SIGPIPE, signal.SIG_DFL)
while True:
    os.write(1, bytes(65536)); time.sleep(0.05)
'''


@pytest.fixture
def programs(tmp_path, monkeypatch):
    folder = tmp_path / "bin"
    folder.mkdir()
    for name, text in (("readsb", STUB_READSB), ("rtl_sdr", STUB_RTL)):
        (folder / name).write_text(text)
        (folder / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    monkeypatch.setenv("LOG", str(tmp_path / "log"))
    return tmp_path


@pytest.fixture
def server():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.settimeout(PATIENCE)
        yield listener


def feed(port, **env):
    text = STOCK.format(port=port).replace('"', "")
    options = dict(line.split("=", 1) for line in text.splitlines())
    return subprocess.Popen([sys.executable, str(REPO / "aiov2_ctl.py"), "--adsb-feed"], text=True,
                            env={**os.environ, **options, **env}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def read_some(link, size=200):
    link.settimeout(PATIENCE)
    data = b""
    while len(data) < size:
        more = link.recv(4096)
        assert more
        data += more
    return data.decode()


def children(pid):
    return Path(f"/proc/{pid}/task/{pid}/children").read_text().split()


def test_only_whole_messages_arrive_and_it_reconnects_and_stops_cleanly(programs, server):
    run = feed(server.getsockname()[1])
    try:
        for _ in range(2):                                      # the second time readsb has restarted
            link, _ = server.accept()
            assert set(read_some(link).split("\n")[:-1]) <= {SHORT, LONG}
            link.close()
        kids = children(run.pid)
        assert len(kids) == 2
        run.send_signal(signal.SIGTERM)
        out, _ = run.communicate(timeout=PATIENCE)
    finally:
        run.kill()
    assert run.returncode == 0
    assert not any(Path(f"/proc/{k}").exists() for k in kids)
    assert Path(programs / "log.tidy").exists()                 # asked to go, not killed
    assert out.count("\n") < 10 and "noise" not in out
    assert Path(programs / "log.receiver").read_text() == "-d 0 -f 1090000000 -s 2400000 -"
    assert Path(programs / "log.decoder").read_text() == "--device-type ifile --ifile - --iformat UC8 --raw"


@pytest.mark.parametrize("env, code, words", [
    ({"RECEIVER": "die", "SAYS": "No supported devices found.\n"}, a.FEED_NO_DONGLE, "No supported devices"),
    ({"RECEIVER": "die", "SAYS": "usb_claim_interface error -6\n"}, a.FEED_FAILED, "Another program"),
    ({"SAYS": "No supported tuner found\n"}, a.FEED_NO_DONGLE, "tuner does not"),
    ({"DECODER": "die"}, a.FEED_FAILED, "the decoder is unwell"),
])
def test_either_program_going_ends_the_feed_with_the_right_reason(programs, env, code, words):
    run = feed(1, **env)                                        # nothing listens on port 1, which must not matter
    try:
        kids, end = set(), time.monotonic() + PATIENCE
        while len(kids) < 2 and run.poll() is None and time.monotonic() < end:
            time.sleep(0.02)
            kids.update(children(run.pid))
        out, _ = run.communicate(timeout=PATIENCE)
    finally:
        run.kill()
    assert (run.returncode, words in out) == (code, True), out
    assert "SN:" not in out and out.count("noise") <= 6
    assert not any(Path(f"/proc/{k}").exists() for k in kids)


def test_a_silent_dongle_ends_the_feed(programs, monkeypatch, capsys):
    monkeypatch.setattr(a, "FEED_STALL_S", 1)
    monkeypatch.setattr(a, "_bytes_written", lambda pid: 7)
    monkeypatch.setenv("RECEIVER_OPTIONS", "--device-type rtlsdr")
    monkeypatch.setenv("NET_OPTIONS", "--net-ri-port 1")
    assert a.adsb_feed_command() == a.FEED_NO_DONGLE
    assert "sent nothing" in capsys.readouterr().out


def test_a_missing_program_or_bad_option_is_not_a_lost_dongle(programs, monkeypatch, capsys):
    monkeypatch.setenv("RECEIVER_OPTIONS", "--gain loud")
    assert a.adsb_feed_command() == a.FEED_BAD_OPTION
    monkeypatch.setenv("RECEIVER_OPTIONS", "--gain auto")
    monkeypatch.setenv("NET_OPTIONS", "")
    monkeypatch.setenv("PATH", "/nowhere")
    assert a.adsb_feed_command() == a.FEED_BAD_OPTION
    assert "apt install rtl-sdr" in capsys.readouterr().out


@pytest.mark.parametrize("options, extra", [
    ("--gain auto", []), ("--gain=-10", []), ("--gain 42.1 --ppm=-3", ["-g", "42.1", "-p", "-3"]),
    ("--gain 0", ["-g", "0.1"]), ("--device 0 --device=7", []),
])
def test_receiver_options(options, extra):
    plan = a.adsb_feed_plan(options.split())
    assert plan["receiver"] == ["rtl_sdr", "-d", "7" if "=7" in options else "0", "-f", "1090000000",
                                "-s", "2400000", *extra, "-"]
    assert (plan["host"], plan["port"]) == ("127.0.0.1", 30001)


def test_ports_and_refusals():
    assert a.adsb_feed_plan(["--net-ri-port=0,31001"])["port"] == 31001
    for bad in (["--net-ri-port", "0"], ["--net-ri-port", "x"], ["--net-only"], ["--device-type", "modesbeast"],
                ["--ppm", "x"], ["--gain", ""]):
        with pytest.raises(ValueError):
            a.adsb_feed_plan(bad)


def test_the_splitter_never_holds_a_long_line():
    s = a.LineSplitter(10)
    assert s.feed(b"ab\ncd") == [b"ab"]
    assert s.feed(b"x" * 50) == [] and s.part == b""
    assert s.feed(b"y" * 50) == [] and s.part == b""
    assert s.feed(b"end\nok\n") == [b"ok"]


def test_both_kinds_of_readsb(programs, monkeypatch):
    assert a.readsb_reads_rtlsdr() is False
    monkeypatch.setenv("EXTRA_TYPE", "  rtlsdr\n")
    assert a.readsb_reads_rtlsdr() is True


def test_any_doubt_counts_as_support(monkeypatch):
    for answer in (FileNotFoundError(), subprocess.TimeoutExpired("readsb", 5)):
        def run(*_, answer=answer, **__):
            raise answer
        monkeypatch.setattr(a.subprocess, "run", run)
        assert a.readsb_reads_rtlsdr() is True
    for text in (b"", b"unrecognized option", b"supported SDR types are:\n"):
        monkeypatch.setattr(a.subprocess, "run", lambda *_, text=text, **__: subprocess.CompletedProcess([], 1, text))
        assert a.readsb_reads_rtlsdr() is True


class System:
    """The files under /etc in a folder of their own, and the systemctl calls."""
    def __init__(self, tmp_path, monkeypatch):
        self.calls, self.reads = [], False
        self.paths = {}
        for name in ("ADSB_FEED_PATH", "ADSB_FEED_DROPIN_PATH", "ADSB_FEED_BIASTEE_PATH", "ADSB_FEED_ENV_PATH",
                     "READSB_DEFAULTS_PATH", "SDR_BIASTEE_DROPIN_PATH"):
            path = tmp_path / getattr(a, name).lstrip("/")
            path.parent.mkdir(parents=True, exist_ok=True)
            monkeypatch.setattr(a, name, str(path))
            self.paths[name] = path
        self.defaults = self.paths["READSB_DEFAULTS_PATH"]
        self.defaults.write_text(STOCK.format(port=30001))
        monkeypatch.setattr(a, "readsb_reads_rtlsdr", lambda: self.reads)
        monkeypatch.setattr(a.shutil, "which", lambda name, **_: "/usr/bin/" + name)
        monkeypatch.setattr(a, "call_command", lambda argv, **_: self.calls.append(argv[1:]) or 0)

    def there(self, name):
        return self.paths[name].exists()


@pytest.fixture
def system(tmp_path, monkeypatch):
    return System(tmp_path, monkeypatch)


def test_the_feed_goes_in_once_and_never_starts_readsb_or_touches_its_settings(system):
    before = system.defaults.read_bytes()
    assert a.sync_adsb_feed()[0] == "done"
    assert a.sync_adsb_feed() == ("already", "")
    assert system.calls == [["daemon-reload"], ["try-restart", "readsb.service"]]
    assert 'RECEIVER_OPTIONS="--net-only"' in system.paths["ADSB_FEED_ENV_PATH"].read_text()
    assert system.defaults.read_bytes() == before
    assert [level for level, _ in a.check_adsb_feed()] == ["ok"]


def test_it_goes_again_when_readsb_learns_to_read_the_dongle(system):
    a.sync_adsb_feed()
    system.reads, system.calls[:] = True, []
    assert a.ADSB_FEED_FIX in a.adsb_problem()
    assert a.sync_adsb_feed()[0] == "done"
    assert not any(system.there(n) for n in system.paths if n.startswith("ADSB"))
    assert system.calls == [["stop", a.ADSB_FEED_SERVICE], ["daemon-reload"], ["try-restart", "readsb.service"]]
    assert a.sync_adsb_feed() == ("already", "") and a.check_adsb_feed() == []


@pytest.mark.parametrize("reads, options", [(True, "--device-type rtlsdr"), (False, "--net-only"),
                                            (False, "--device-type modesbeast")])
def test_nothing_is_written_when_it_is_not_needed(system, reads, options):
    system.reads = reads
    system.defaults.write_text(f'RECEIVER_OPTIONS="{options}"\n')
    assert a.sync_adsb_feed() == ("already", "")
    assert system.calls == [] and not system.there("ADSB_FEED_PATH") and a.check_adsb_feed() == []


def test_the_bias_tee_moves_to_whatever_opens_the_dongle_and_back(system):
    system.paths["SDR_BIASTEE_DROPIN_PATH"].write_text(a.SDR_BIASTEE_DROPIN)
    assert a.biastee_dropin_path() == a.SDR_BIASTEE_DROPIN_PATH
    a.sync_adsb_feed()
    assert a.biastee_dropin_path() == a.ADSB_FEED_BIASTEE_PATH
    assert system.there("ADSB_FEED_BIASTEE_PATH") and not system.there("SDR_BIASTEE_DROPIN_PATH")
    assert a._un_adsb_feed({}, {}) == ("done", "") and a._un_adsb_feed({}, {}) == ("already", "")
    assert system.paths["SDR_BIASTEE_DROPIN_PATH"].read_text() == a.SDR_BIASTEE_DROPIN
    assert not system.paths["ADSB_FEED_BIASTEE_PATH"].parent.exists()
    assert system.calls[-1] == ["daemon-reload"]                # an uninstall leaves readsb as it is


def test_a_missing_feed_is_named_with_the_command_that_fixes_it(system, capsys, monkeypatch):
    assert "without RTL-SDR support" in a.adsb_problem() and "--install --only sdr" in a.adsb_problem()
    monkeypatch.setattr(a, "read_rails", lambda: {})
    assert a.rail_check_command() == 0
    assert "WARN  ADS-B" in capsys.readouterr().out
    monkeypatch.setattr(a.shutil, "which", lambda name, **_: None)
    assert a.check_adsb_feed() == []


def test_the_plans_say_what_is_written_and_removed():
    steps = {s["id"]: s for s in a.install_plan(["sdr", "adsb"], {}, {})}
    for step in ("sdr.recovery", "adsb.feed"):
        assert a.ADSB_FEED_SERVICE in steps[step]["detail"] and a.step_action(steps[step])
    assert list(steps).index("adsb.apt") < list(steps).index("adsb.feed") < list(steps).index("adsb.hold")
    there = a.uninstall_plan(["sdr"], {"present": {"adsb-feed"}})
    assert a.uninstall_action(next(s for s in there if s["id"] == "un.sdr.adsb-feed")) is a._un_adsb_feed
    assert not any(s["id"] == "un.sdr.adsb-feed" for s in a.uninstall_plan(["sdr"], {"present": set()}))


def test_the_units_belong_together():
    unit = a.ADSB_FEED_UNIT
    for line in ("BindsTo=readsb.service", "PartOf=readsb.service", "User=readsb", "AIOV2_ADSB_FEED=1",
                 f"RestartPreventExitStatus={a.FEED_BAD_OPTION}", "--sdr-recovery prestart", "--sdr-recovery poststop"):
        assert line in unit
    assert "[Install]" not in unit
    assert f"Wants={a.ADSB_FEED_SERVICE}" in a.ADSB_FEED_DROPIN
    assert f"EnvironmentFile=-{a.ADSB_FEED_ENV_PATH}" in a.ADSB_FEED_DROPIN


# ---- the rail is only ever cycled for the dongle

@pytest.fixture
def ended(monkeypatch):
    cycles = []
    monkeypatch.setattr(a, "measured_sdr_state", lambda: True)
    monkeypatch.setattr(a, "rtlsdr_in_use", lambda: False)
    monkeypatch.setattr(a, "cycle_sdr_rail", lambda: cycles.append(1) or True)
    monkeypatch.setattr(a, "rtlsdr_high_speed", lambda: True)
    for name in ("RECEIVER_OPTIONS", "DECODER_OPTIONS", "NET_OPTIONS", "JSON_OPTIONS", "INVOCATION_ID"):
        monkeypatch.delenv(name, raising=False)

    def run(status, **env):
        cycles.clear()
        for name, value in {"SERVICE_RESULT": "exit-code", "EXIT_STATUS": str(status), **env}.items():
            monkeypatch.setenv(name, value)
        assert a.sdr_recovery("poststop") == 0
        return len(cycles)
    return run


def test_the_feed_cycles_the_rail_only_for_a_lost_dongle(ended, monkeypatch):
    got = {status: ended(status, AIOV2_ADSB_FEED="1") for status in (1, 2, 3, 4, "KILL")}
    assert got == {1: 0, 2: 0, 3: 0, 4: 1, "KILL": 0}
    monkeypatch.setattr(a, "rtlsdr_high_speed", lambda: False)      # the bias tee hook found no tuner
    assert (ended(1, AIOV2_ADSB_FEED="1"), ended(2, AIOV2_ADSB_FEED="1")) == (1, 0)


def test_readsb_cycles_the_rail_only_when_its_options_were_fine(ended, monkeypatch):
    monkeypatch.setattr(a, "readsb_reads_rtlsdr", lambda: False)
    assert ended(1) == 0
    monkeypatch.setattr(a, "readsb_reads_rtlsdr", lambda: True)
    assert (ended(1), ended(64)) == (1, 0)
    log = ["readsb: unrecognized option '--wrong'"]
    monkeypatch.setattr(a.GpioController, "run", lambda cmd: log[0])
    assert ended(1, INVOCATION_ID="abc") == 0
    log[0] = "rtlsdr: error opening the RTLSDR device: No such device"
    assert ended(1, INVOCATION_ID="abc") == 1


def test_the_decoder_step_does_not_loop_through_power_cycles(system, monkeypatch, capsys):
    ready = []
    monkeypatch.setattr(a, "ensure_rtlsdr_ready", lambda: ready.append(1) or True)
    monkeypatch.setattr(a.time, "sleep", lambda s: None)
    answers = iter([False, True])
    monkeypatch.setattr(a, "readsb_service_running", lambda: next(answers))
    assert a.ensure_adsb_decoder() is None
    assert system.there("ADSB_FEED_PATH") and ["start", "readsb"] in system.calls
    before = system.defaults.read_bytes()
    monkeypatch.setattr(a, "readsb_service_running", lambda: False)
    ready.clear()
    a.stop_temp_decoder(a.ensure_adsb_decoder())
    assert len(ready) == 1 and system.defaults.read_bytes() == before


# ---- who has the dongle

def proc(pid, name, ppid=1, args=None):
    return {"pid": pid, "ppid": ppid, "name": name, "args": args or [name]}


FEEDING = [proc(10, "readsb", args=["readsb", "--net-only"]),
           proc(20, "python3", args=["/usr/bin/python3", "/usr/local/bin/aiov2_ctl", "--adsb-feed"]),
           proc(21, "rtl_sdr", 20), proc(22, "readsb", 20, ["readsb", "--device-type", "ifile"])]


def held(feed, processes, readsb="active"):
    units = {"readsb.service": (True, readsb), "ais-catcher.service": (False, "inactive"),
             a.ADSB_FEED_SERVICE: (True, feed)}
    return {"readable": True, "holders": a.sdr_holders(units, processes), "units": units, "sdrpp": True, "ais": True,
            "rail": "on", "display": True, "root": False}


def test_the_feed_is_shown_as_readsb_and_stopping_readsb_frees_the_dongle():
    state = held("active", FEEDING)
    assert [(h["id"], h["owner"], h["kind"]) for h in state["holders"]] == [("readsb.service", "adsb", "service")]
    assert [h["id"] for h in a.sdr_owner_plan("sdrpp", state)["stops"]] == ["readsb.service"]
    assert a.sdr_owner_plan("adsb", state)["start"] == ""
    # between two tries it still wants the dongle
    assert [h["owner"] for h in held("activating", FEEDING[:1])["holders"]] == ["adsb"]
    # while it goes, the dongle is not free yet
    assert held("deactivating", FEEDING[1:], "inactive")["holders"]


def test_a_readsb_whose_feed_gave_up_is_started_again():
    state = held("failed", FEEDING[:1])
    assert state["holders"] == [] and a.sdr_owner_plan("adsb", state)["start"] == "service"


def test_giving_readsb_the_dongle_waits_for_aircraft_json(monkeypatch):
    answers, waits = iter([False, False, True, True]), []
    monkeypatch.setattr(a.GpioController, "_run_service", lambda *_: 0)
    monkeypatch.setattr(a, "sdr_unit_state", lambda unit: (True, "active"))
    monkeypatch.setattr(a, "readsb_json_present", lambda: next(answers))
    monkeypatch.setattr(a.time, "sleep", waits.append)
    assert a._sdr_start({"owner": "adsb", "start": "service"}) == "" and len(waits) == 4
    monkeypatch.setattr(a, "readsb_json_present", lambda: False)
    assert "aircraft.json" in a._sdr_adsb_wait(3)
    monkeypatch.setattr(a, "sdr_unit_state", lambda unit: (True, "active" if unit == "readsb.service" else "activating"))
    assert a.ADSB_FEED_SERVICE in a._sdr_adsb_wait(3)
    monkeypatch.setattr(a, "sdr_unit_state", lambda unit: (True, "activating"))
    assert "did not stay up" in a._sdr_adsb_wait(3)


def test_a_readsb_that_cannot_work_is_refused_before_anything_stops(system, monkeypatch, capsys):
    did = []
    monkeypatch.setattr(a, "sdr_owner_state", lambda: held("inactive", [proc(9, "sdrpp")], "inactive"))
    monkeypatch.setattr(a, "_sdr_stop", did.append)
    assert a.sdr_owner_command("adsb") == 1 and a.sdr_owner_command("adsb", yes=True) == 1
    assert did == [] and a.ADSB_FEED_FIX in capsys.readouterr().err
