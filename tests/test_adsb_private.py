"""ADS-B for an ordinary user (--decode adsb, a scheduled decode and the Decoders card): stub programs, no dongle."""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import aiov2_ctl as a
from ops_agent import aircraft, cli_decode as cd, sensors433

REPO = Path(__file__).resolve().parents[1]
DEBIAN = "SDR type 'aiov2-check' not recognized; supported SDR types are:\\n  ifile\\n  none\\n"
MESSAGE = "*5d4ca7f9b2e1c3;"

# As readsb: lists its types, decodes standard input, takes raw messages when --net-only, or opens the dongle itself.
READSB = f'''#!{sys.executable}
import json, os, socket, sys, time
argv = sys.argv[1:]
def after(name): return argv[argv.index(name) + 1]
def wrote(heard):
    path = os.path.join(after("--write-json"), "aircraft.json")
    with open(path + ".new", "w") as f:
        json.dump({{"aircraft": [{{"hex": "4ca7f9", "flight": "TEST1", "lat": 53.4, "lon": -1.5}}] * heard}}, f)
    os.replace(path + ".new", path)
if "aiov2-check" in argv:
    sys.stderr.write("{DEBIAN}" + ("  rtlsdr\\n" if os.environ.get("DIRECT") else "")); sys.exit(1)
if "ifile" in argv:
    while sys.stdin.buffer.read(65536):
        print("{MESSAGE}", flush=True)
    sys.exit(0)
open(os.environ["LOG"], "a").write(json.dumps({{"argv": argv, "pid": os.getpid()}}) + "\\n")
if os.environ.get("SERVER") == "die":
    sys.exit(1)
if "--net-only" in argv:
    server = socket.create_server((after("--net-bind-address"), int(after("--net-ri-port"))))
    wrote(0)
    link, _ = server.accept()
    while link.recv(4096):
        wrote(1)
        time.sleep(0.05)
while "rtlsdr" in argv:
    wrote(1); time.sleep(0.1)
'''
RTL = f'''#!{sys.executable}
import json, os, sys, time
open(os.environ["LOG"], "a").write(json.dumps({{"argv": sys.argv, "pid": os.getpid()}}) + "\\n")
if os.environ.get("RECEIVER") == "die":
    sys.stderr.write("usb_claim_interface error -6\\n"); sys.exit(1)
while True:
    os.write(1, bytes(65536)); time.sleep(0.05)
'''


@pytest.fixture
def kit(tmp_path, monkeypatch):
    """Stub programs, a lock and a scratch folder of our own, and nothing else on the dongle."""
    for name in ("bin", "run", "tmp"):
        (tmp_path / name).mkdir()
    for name, text in (("readsb", READSB), ("rtl_sdr", RTL), ("ps", "#!/bin/sh\n"), ("systemctl", "#!/bin/sh\nexit 1\n")):
        (tmp_path / "bin" / name).write_text(text)
        (tmp_path / "bin" / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setenv("LOG", str(tmp_path / "log"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    monkeypatch.setattr(aircraft, "AIRCRAFT_FILE", str(tmp_path / "service.json"))
    monkeypatch.setattr(cd, "_for_receiver", lambda argv: [argv[0], "--device", "my dongle", *argv[1:]])

    def started():
        try:
            return [json.loads(line) for line in (tmp_path / "log").read_text().splitlines()]
        except OSError:
            return []
    return SimpleNamespace(path=tmp_path, started=started)


def all_gone(kit, wait=0.0):
    """Every program ended, the folder is cleared and the lock is free."""
    until = time.monotonic() + wait
    while True:
        left = [p for p in kit.started() if Path(f"/proc/{p['pid']}").exists()] or os.listdir(kit.path / "tmp")
        if not left or time.monotonic() > until:
            break
        time.sleep(0.1)
    assert not left
    lock = sensors433.Rtl433Runner(None)
    assert lock._take_lock()
    lock._drop_lock()


def test_a_readsb_without_rtlsdr_is_fed_and_all_is_cleared_away(kit):
    rows = cd.drive_adsb(2, True)
    assert [r["label"] for r in rows] == ["TEST1"] and "heard_by" not in rows[0]
    rtl, net = sorted(kit.started(), key=lambda p: "--net-only" in p["argv"])
    assert rtl["argv"][1:3] == ["-d", "my dongle"]
    words = net["argv"]
    port = int(words[words.index("--net-ri-port") + 1])
    assert words[words.index("--net-bind-address") + 1] == "127.0.0.1" and port > 1023
    assert all(words[words.index(f"--net-{n}-port") + 1] == "0" for n in ("ro", "sbs", "bi", "bo"))
    assert words[words.index("--write-json") + 1].startswith(str(kit.path / "tmp"))
    all_gone(kit)


def test_a_readsb_that_reads_the_dongle_still_does(kit, monkeypatch):
    monkeypatch.setenv("DIRECT", "1")
    assert [r["label"] for r in cd.drive_adsb(1, True)] == ["TEST1"]
    only, = kit.started()
    assert only["argv"][:6] == ["--device", "my dongle", "--quiet", "--device-type", "rtlsdr", "--write-json"]
    all_gone(kit)


@pytest.mark.parametrize("env, words", [({"RECEIVER": "die"}, "Another program has the dongle"),
                                        ({"SERVER": "die"}, "lists the aircraft stopped"),
                                        ({"DIRECT": "1", "SERVER": "die"}, "plugged in")])
def test_a_program_that_fails_is_named_and_cleared_away(kit, monkeypatch, env, words):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(cd.DecodeError, match=words):
        cd.drive_adsb(20, True)
    all_gone(kit)


def test_a_taken_dongle_starts_nothing(kit):
    other = sensors433.Rtl433Runner(None)
    assert other._take_lock()
    try:
        with pytest.raises(cd.DecodeError) as err:
            cd.drive_adsb(1, True)
        assert err.value.code == cd.EXIT_BUSY and kit.started() == []
    finally:
        other._drop_lock()
    all_gone(kit)


def test_a_missing_rtl_sdr_is_said_before_anything_starts(kit, monkeypatch):
    real = cd.shutil.which
    monkeypatch.setattr(cd.shutil, "which", lambda name, **_: None if name == "rtl_sdr" else real(name))
    with pytest.raises(cd.DecodeError, match="rtl-sdr") as err:
        cd.drive_adsb(1, True)
    assert err.value.code == cd.EXIT_MISSING_TOOL and kit.started() == []


COMMAND = ("import sys; from ops_agent import cli_decode as cd; cd._for_receiver = lambda argv: argv; "
           "sys.exit(cd.main(['adsb', '--seconds', '60', '--json']))")


@pytest.mark.parametrize("how", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGKILL])
def test_every_way_of_stopping_the_command_frees_the_dongle(kit, how):
    run = subprocess.Popen([sys.executable, "-c", COMMAND], cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, start_new_session=True)
    try:
        until = time.monotonic() + 120
        while len(kit.started()) < 2 and time.monotonic() < until:
            time.sleep(0.05)
        assert len(kit.started()) == 2
        run.send_signal(how)
        out, err = run.communicate(timeout=50)               # well under the 60 seconds it would run by itself
    finally:
        run.kill()
    # A kill -9 cannot tidy up after itself: the feed sees that it has gone and does it.
    all_gone(kit, wait=10 if how == signal.SIGKILL else 0)
    if how != signal.SIGKILL:
        assert run.returncode == cd.EXIT_ERROR and out == "" and "Stopped." in err


def test_the_service_is_read_when_it_has_the_dongle(kit, capsys):
    Path(aircraft.AIRCRAFT_FILE).write_text('{"aircraft": [{"hex": "abc123", "flight": "SVC1", "lat": 1, "lon": 2}]}')
    holders = [{"id": "readsb.service"}]
    ctl = SimpleNamespace(sdr_owner_state=lambda: {"readable": True, "holders": holders})
    before = signal.getsignal(signal.SIGTERM)
    rows = cd.drive_adsb(1, True, lambda: cd.AdsbReceiver(lambda: ctl))
    assert rows[0]["label"] == "SVC1" and rows[0]["heard_by"] == "readsb.service"
    assert "readsb.service has the dongle" in capsys.readouterr().err
    assert kit.started() == [] and signal.getsignal(signal.SIGTERM) is before
    os.utime(aircraft.AIRCRAFT_FILE, (1, 1))                    # it stopped writing
    with pytest.raises(cd.DecodeError, match="stopped listing"):
        cd.drive_adsb(1, True, lambda: cd.AdsbReceiver(lambda: ctl))
    holders.clear()                                             # running, but on the network only: not its dongle
    assert not cd.AdsbReceiver()._service_has_dongle(ctl, aircraft.AIRCRAFT_FILE)


def test_a_private_feed_is_the_apps_and_not_the_services():
    def proc(pid, name, ppid, *args):
        return {"pid": pid, "ppid": ppid, "name": name, "args": [name, *args]}
    units = {"readsb.service": (True, "active"), "ais-catcher.service": (False, "inactive"),
             a.ADSB_FEED_SERVICE: (True, "activating")}
    mine = [proc(50, "python3", 1, "-m", "ops_gui"), proc(60, "python3", 50, "/x/aiov2_ctl.py", "--adsb-feed"),
            proc(61, "rtl_sdr", 60), proc(62, "readsb", 60, "--device-type", "ifile"), proc(63, "readsb", 60, "--net-only")]
    assert [(h["id"], h["kind"]) for h in a.sdr_holders(units, mine)] == [("readsb.service", "service"),
                                                                         ("rtl_sdr:61", "app")]


# ---- the card

def until(check, seconds=20):
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        time.sleep(0.05)
    assert check()


def test_the_card_listens_by_itself_and_lets_go(kit):
    from ops_gui import decoders_panel as dp
    asked = []
    card = dp.AdsbAdapter(path="/nope")
    assert card.start(request=lambda: asked.append(1) or "") == (True, "Starting") and asked
    assert card.receiving and card.running()
    until(lambda: card.poll()[0] and card.lines())
    assert card.status == "1 aircraft, heard by this card" and card.positions()[0][1] == "TEST1"
    begun = time.monotonic()
    card.stop()
    assert time.monotonic() - begun < 0.2 and not card.running()       # nothing waits on the window's thread
    if card.receiving:
        assert "letting go" in card.start()[1]
    until(lambda: not card.receiving)
    all_gone(kit)


def test_the_card_says_why_and_a_refusal_starts_nothing(kit, monkeypatch):
    from ops_gui import decoders_panel as dp
    card = dp.AdsbAdapter(path="/nope")
    assert card.start(request=lambda: "Take-over cancelled.") == (False, "Take-over cancelled.")
    assert not card.running() and card.run is None and kit.started() == []
    monkeypatch.setenv("RECEIVER", "die")
    assert card.start()[0]
    until(lambda: not card.poll()[0])
    assert "Another program" in card.status and not card.running() and not card.receiving
    all_gone(kit)


def test_the_card_counts_as_a_receiver_only_with_its_own(kit):
    from ops_gui import decoders_panel as dp, sdr_owner
    gate = threading.Event()
    live = SimpleNamespace(from_service=False, path="/nope", start=gate.wait, check=lambda: None, stop=lambda: None)
    card = SimpleNamespace(spec=SimpleNamespace(key="adsb"), adapter=dp.AdsbAdapter(path="/nope", live=lambda: live))
    card.running = card.adapter.running
    win = SimpleNamespace(pages={"Decoders": SimpleNamespace(cards=[card])})
    assert not dp.holds_receiver(card)
    card.adapter.start()
    assert dp.holds_receiver(card) and sdr_owner.radio_on(win, "adsb") and sdr_owner.radio_on(win, "ais")
    live.from_service = True
    gate.set()
    until(lambda: not card.adapter.receiving)
    assert card.running() and not dp.holds_receiver(card)
    card.adapter.stop()
    until(lambda: card.adapter.run.done)
