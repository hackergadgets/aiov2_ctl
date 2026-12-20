# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Bluetooth tether keeper: the back-off ladders, give-up and ops mode, with NetworkManager mocked.

The Keeper's only IO is a small set of state files (pointed at a temp folder) and the injected Net, so a
whole session's worth of joins, refusals and recoveries runs without a phone, a radio or a screen.
"""
import json
import os

import pytest

from ops_agent import phone_link as pl


# ---- pure parsing ----

def test_parse_link_and_gateway():
    addr = "1: lo    inet 127.0.0.1/8 ...\n2: bnep0    inet 172.20.10.2/28 brd ..."
    assert pl.parse_link(addr) == ("bnep0", "172.20.10.2")
    assert pl.parse_link("no tether here") is None
    assert pl.parse_gateway("default via 172.20.10.1 dev bnep0") == "172.20.10.1"
    assert pl.parse_gateway("") is None


def test_parse_bdaddr_and_connected():
    assert pl.parse_bdaddr("bluetooth.bdaddr:AA:BB:CC:DD:EE:FF") == "AA:BB:CC:DD:EE:FF"
    assert pl.parse_bdaddr("nothing") is None
    assert pl.parse_connected("\tConnected: yes") is True
    assert pl.parse_connected("\tConnected: no") is False
    assert pl.parse_connected("no such field") is None


def test_backoff_wait_ladder_and_ops_cap():
    assert pl.backoff_wait(1) == pl.BACKOFF[0]
    assert pl.backoff_wait(99) == pl.BACKOFF[-1]        # saturates at the last rung
    assert pl.backoff_wait(99, ops_left=120) == pl.ACTIVE_RETRY   # ops caps it


# ---- a scriptable Net ----

class FakeNet:
    def __init__(self, exists=True, link=None, present=None, up_rc=0, up_quick=True):
        self._exists = exists
        self._link = link
        self._present = present
        self.up_rc = up_rc
        self.up_quick = up_quick
        self.downs = 0
        self.pings = []
        self.ping_rc = 0

    def exists(self):
        return self._exists

    def link(self):
        return self._link

    def present(self):
        return self._present

    def up(self):
        return self.up_rc, "out"

    def down(self):
        self.downs += 1

    def ping(self, ifc, gw):
        self.pings.append((ifc, gw))
        return self.ping_rc


class Clock:
    """A monotonic clock the test advances; up() is 'quick' or not by how far it jumps."""

    def __init__(self, net):
        self.net = net
        self.t = 1000.0

    def now(self):
        return self.t

    def monotonic(self):
        # Advance past QUICK_SECS when the fake says the join hung (phone not there).
        self.t += 0.01 if self.net.up_quick else (pl.QUICK_SECS + 1)
        return self.t


def _keeper(tmp_path, net):
    p = pl.Paths(
        state=str(tmp_path / "bt-link"), why=str(tmp_path / "bt-link.why"),
        join=str(tmp_path / "bt-link.join"), memory=str(tmp_path / "memory.json"),
        off=str(tmp_path / "off"), log=str(tmp_path / "log"), ops=str(tmp_path / "ops"),
        yield_files=(str(tmp_path / "bt-scan.busy"), str(tmp_path / "radio-silence.json")))
    clock = Clock(net)
    k = pl.Keeper(net=net, paths=p, now=lambda: clock.t, monotonic=clock.monotonic)
    return k, p, clock


def test_no_connection_waits_quietly(tmp_path):
    net = FakeNet(exists=False)
    k, p, _ = _keeper(tmp_path, net)
    assert k.step() == 30
    assert open(p.state).read().strip() == "idle"
    assert "no" in open(p.why).read().lower()


def test_off_switch_stops_everything(tmp_path):
    net = FakeNet(exists=True)
    k, p, _ = _keeper(tmp_path, net)
    with open(p.off, "w") as f:
        f.write("x")
    assert k.step() == 30
    assert net.downs == 0
    assert "off switch" in open(p.why).read()


def test_linked_pings_and_stays(tmp_path):
    net = FakeNet(exists=True, link=("bnep0", "172.20.10.2", "172.20.10.1"))
    k, p, _ = _keeper(tmp_path, net)
    assert k.step() == pl.KEEPALIVE
    assert net.pings == [("bnep0", "172.20.10.1")]
    assert open(p.state).read().strip() == "linked"


def test_linked_rejoins_after_missed_pings(tmp_path):
    net = FakeNet(exists=True, link=("bnep0", "172.20.10.2", "172.20.10.1"))
    net.ping_rc = 1
    k, p, _ = _keeper(tmp_path, net)
    waits = [k.step() for _ in range(pl.MISSES)]
    assert waits[-1] == 5              # after MISSES misses it drops and rejoins soon
    assert net.downs == 1


def test_join_success(tmp_path):
    # exists, not yet linked on the first look, then up() works and link() reports the tether.
    net = FakeNet(exists=True, link=None, up_rc=0, up_quick=True)
    k, p, _ = _keeper(tmp_path, net)

    calls = {"n": 0}
    base = net.link

    def link_then():
        calls["n"] += 1
        return None if calls["n"] == 1 else ("bnep0", "172.20.10.2", "172.20.10.1")
    net.link = link_then
    assert k.step() == pl.KEEPALIVE
    assert open(p.state).read().strip() == "linked"


def test_phone_away_backs_off(tmp_path):
    net = FakeNet(exists=True, link=None, up_rc=1, up_quick=False)   # join hangs then times out
    k, p, _ = _keeper(tmp_path, net)
    waits = [k.step() for _ in range(3)]
    assert waits == [pl.BACKOFF[0], pl.BACKOFF[1], pl.BACKOFF[2]]
    assert k.fails == 3 and k.refused == 0


def test_phone_refuses_then_gives_up(tmp_path):
    net = FakeNet(exists=True, link=None, up_rc=1, up_quick=True)    # up and gone at once: a refusal
    net._present = True
    k, p, _ = _keeper(tmp_path, net)
    waits = [k.step() for _ in range(len(pl.REFUSED) + 1)]
    assert waits[:len(pl.REFUSED)] == list(pl.REFUSED)
    assert waits[-1] == pl.GIVE_UP_LOOK       # after the last rung it stops trying
    assert k.gave_up is True
    assert os.path.exists(p.memory)           # the give-up is remembered across a reboot
    assert "stopped trying" in open(p.why).read()


def test_ops_mode_retries_a_refusing_phone_forever(tmp_path):
    import time
    net = FakeNet(exists=True, link=None, up_rc=1, up_quick=True)
    net._present = True
    p = pl.Paths(
        state=str(tmp_path / "bt-link"), why=str(tmp_path / "bt-link.why"),
        join=str(tmp_path / "bt-link.join"), memory=str(tmp_path / "memory.json"),
        off=str(tmp_path / "off"), log=str(tmp_path / "log"), ops=str(tmp_path / "ops"))
    clock = Clock(net)
    pl.set_ops(30, p)                        # the ops window is stamped with the real wall clock
    k = pl.Keeper(net=net, paths=p, now=time.time, monotonic=clock.monotonic)
    assert 1790 <= k.ops_secs() <= 1800
    waits = [k.step() for _ in range(8)]
    assert waits == [pl.ACTIVE_RETRY] * 8     # never gives up while ops mode is on
    assert k.gave_up is False
    assert "ops mode" in open(p.why).read()


def test_set_ops_off_clears_window(tmp_path):
    net = FakeNet(exists=True)
    k, p, _ = _keeper(tmp_path, net)
    pl.set_ops(10, p)
    assert k.ops_secs() > 0
    pl.set_ops(0, p)
    assert k.ops_secs() == 0
    assert not os.path.exists(p.ops)


def test_restart_after_give_up_gets_one_try(tmp_path):
    net = FakeNet(exists=True)
    _, p, _ = _keeper(tmp_path, net)
    with open(p.memory, "w") as f:
        json.dump({"gave_up_at": 1000.0}, f)       # it had stopped a moment ago
    net2 = FakeNet(exists=True, link=None, up_rc=1, up_quick=True)
    net2._present = True
    clock = Clock(net2)
    clock.t = 1001.0
    k = pl.Keeper(net=net2, paths=p, now=lambda: clock.t, monotonic=clock.monotonic)
    assert k.refused == len(pl.REFUSED)            # primed to stop again at the first refusal
    assert k.step() == pl.GIVE_UP_LOOK


def test_main_status_and_join_and_ops(tmp_path, capsys):
    net = FakeNet(exists=True, link=None)
    p = pl.Paths(
        state=str(tmp_path / "s"), why=str(tmp_path / "w"), join=str(tmp_path / "j"),
        memory=str(tmp_path / "m"), off=str(tmp_path / "o"), log=str(tmp_path / "l"),
        ops=str(tmp_path / "ops"))
    assert pl.main(["--status"], net=net, paths=p) == 0
    assert pl.main(["--join"], net=net, paths=p) == 0
    assert os.path.exists(p.join)
    assert pl.main(["--ops", "15"], net=net, paths=p) == 0
    assert os.path.exists(p.ops)
    assert pl.main(["--ops", "0"], net=net, paths=p) == 0
    assert not os.path.exists(p.ops)
    assert pl.main([], net=net, paths=p) == 2      # usage


# ---- yielding the radio to a Bluetooth scan or radio silence ----

def _hold(path, text="x"):
    with open(path, "w") as f:
        f.write(text)


class CountingNet(FakeNet):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.ups = 0

    def up(self):
        self.ups += 1
        return super().up()


def test_yielding_skips_join_and_counts_no_failure(tmp_path):
    net = CountingNet(exists=True, link=None, up_rc=1, up_quick=False)    # the phone is away
    k, p, _ = _keeper(tmp_path, net)
    assert k.step() == pl.BACKOFF[0] and k.fails == 1
    _hold(p.yield_files[0], str(os.getpid()))                            # a live scan holds the marker
    for _ in range(5):
        assert k.step() == pl.YIELD_LOOK
    assert net.ups == 1 and k.fails == 1                                 # no join, ladder untouched
    assert open(p.state).read().strip() == "yielding"
    assert "Bluetooth scan" in open(p.why).read()
    os.remove(p.yield_files[0])
    assert k.step() == pl.BACKOFF[1]                                     # resumes on the next rung
    assert net.ups == 2 and k.fails == 2
    assert open(p.state).read().strip() == "idle"


def test_yielding_skips_pings_and_keeps_misses(tmp_path):
    net = FakeNet(exists=True, link=("bnep0", "172.20.10.2", "172.20.10.1"))
    net.ping_rc = 1
    k, p, _ = _keeper(tmp_path, net)
    k.step()
    assert k.misses == 1
    _hold(p.yield_files[1], json.dumps({"before": {"bluetooth": True}, "since": 1}))
    for _ in range(pl.MISSES + 2):
        assert k.step() == pl.YIELD_LOOK
    assert len(net.pings) == 1 and k.misses == 1 and net.downs == 0
    assert "radio silence" in open(p.why).read()
    os.remove(p.yield_files[1])
    assert k.step() == pl.KEEPALIVE and len(net.pings) == 2


def test_yielding_keeps_a_give_up_and_its_reason(tmp_path):
    net = CountingNet(exists=True, link=None, up_rc=1, up_quick=True)
    net._present = True
    k, p, _ = _keeper(tmp_path, net)
    for _ in range(len(pl.REFUSED) + 1):
        k.step()
    assert k.gave_up
    ups = net.ups
    _hold(p.yield_files[1], "{}")
    assert k.step() == pl.YIELD_LOOK
    os.remove(p.yield_files[1])
    assert k.step() == pl.GIVE_UP_LOOK                                   # still stopped, still quiet
    assert k.gave_up and net.ups == ups and k.refused == len(pl.REFUSED) + 1
    assert "stopped trying" in open(p.why).read()


def test_stale_scan_marker_is_ignored(tmp_path, monkeypatch):
    net = CountingNet(exists=True, link=None, up_rc=1, up_quick=False)
    k, p, _ = _keeper(tmp_path, net)
    _hold(p.yield_files[0], "999999")
    monkeypatch.setattr(pl, "_pid_alive", lambda pid: False)              # the scan that wrote it has gone
    assert pl.yield_reason(p) is None
    assert k.step() == pl.BACKOFF[0] and net.ups == 1


def test_classifier_regression_quick_is_refusal_slow_is_absence(tmp_path):
    slow = FakeNet(exists=True, link=None, up_rc=1, up_quick=False)
    (tmp_path / "a").mkdir()
    k, _, _ = _keeper(tmp_path / "a", slow)
    assert k.step() == pl.BACKOFF[0] and (k.fails, k.refused) == (1, 0)
    quick = FakeNet(exists=True, link=None, up_rc=1, up_quick=True)
    (tmp_path / "b").mkdir()
    k2, _, _ = _keeper(tmp_path / "b", quick)
    assert k2.step() == pl.REFUSED[0] and (k2.fails, k2.refused) == (0, 1)
    assert pl.QUICK_SECS == 8.0


def test_run_loop_steps_and_sleeps(tmp_path):
    net = FakeNet(exists=False)
    k, p, _ = _keeper(tmp_path, net)
    slept = []
    assert pl.serve(k, sleep=slept.append, steps=3) == 0
    assert slept == [30, 30, 30]
    p2 = pl.Paths(**{n: getattr(p, n) for n in ("state", "why", "join", "memory", "off", "log", "ops")},
                  yield_files=p.yield_files)
    assert pl.main(["run"], net=net, paths=p2, sleep=slept.append, steps=1) == 0
    assert "started" in open(p2.log).read()


def test_bt_scan_writes_and_removes_the_busy_marker(tmp_path):
    import aiov2_ctl as a
    marker = tmp_path / "run" / "bt-scan.busy"
    with a.BtScanBusy(str(marker)):
        assert marker.read_text().strip() == str(os.getpid())
        p = pl.Paths(yield_files=(str(marker),))
        assert pl.yield_reason(p) == "a Bluetooth scan is running"
    assert not marker.exists()
    assert a.RADIO_SILENCE_PATH == pl.RADIO_SILENCE and a.BT_SCAN_BUSY_PATH == pl.BT_SCAN_BUSY


def test_unit_file():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    text = open(os.path.join(root, "ops_agent", "systemd", "digitalis-phone-link.service")).read()
    for line in ("Type=simple", "ExecStart=/usr/bin/python3 -I /usr/lib/aiov2-ops/ops_agent/phone_link.py --service ${OPS_SETTINGS}",
                 "Restart=on-failure", "WorkingDirectory=/", "WantedBy=multi-user.target"):
        assert line in text.splitlines()
    install = open(os.path.join(root, "install.sh")).read()
    deb = open(os.path.join(root, "tools", "build-deb.sh")).read()
    assert "aiov2-phone-link.service" in install and "aiov2-phone-link.service" in deb
    assert "enable --now digitalis" not in deb and "systemctl enable" not in install.replace(
        "sudo systemctl enable --now digitalis-phone-link.service\"", "")       # installed disabled


def test_net_panel_tether_row():
    from ops_gui import net_panel
    assert net_panel.tether_row(False, "linked").startswith("Phone tether: Tether keeper off")
    assert "paused" in net_panel.tether_row(True, "idle", paused=True)
    assert net_panel.tether_row(True, "linked") == "Phone tether: linked"
    assert (net_panel.tether_row(True, "yielding", "yielding: radio silence is on\n")
            == "Phone tether: yielding. Yielding: radio silence is on")
    assert net_panel.tether_row(True, "") == "Phone tether: no status from aiov2-phone-link.service (is it running?)"


def test_settings_gate_and_scan_pause(tmp_path):
    net = FakeNet(link=("bnep0", "172.20.10.2", "172.20.10.1"))
    k, p, _ = _keeper(tmp_path, net)
    k.enabled = lambda: False
    assert k.step() == 30
    assert not net.pings
    assert "disabled" in open(p.why).read()
    k.enabled = lambda: True
    net.pause_reason = lambda: "Bluetooth scan in progress"
    assert k.step() == 5
    assert not net.pings
    assert open(p.state).read().strip() == "paused"
    net.pause_reason = lambda: ""
    assert k.step() == pl.KEEPALIVE
    assert net.pings


def test_net_link_ignores_deactivated_connection():
    net = pl.Net()
    calls = []
    def run(args, timeout=30):
        calls.append(args)
        return 0, "GENERAL.STATE:deactivated"
    net._run = run
    assert net.link() is None
    assert len(calls) == 1


def test_service_settings_read_only_valid_json(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"tether_keeper": true}')
    assert pl.read_settings(path)["tether_keeper"] is True
    path.write_text("bad")
    assert pl.read_settings(path) == {}


def test_installer_phone_service_wiring(monkeypatch):
    import aiov2_ctl as ctl
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]
    writes, commands = {}, []
    monkeypatch.setattr(ctl, "_write_system_file", lambda path, text: writes.setdefault(path, text) is not None)
    def run(args, **kwargs):
        commands.append(args)
        return 0, "", ""
    status, _ = ctl._act_phone_services({"path": str(repo)}, {"home": "/home/shane"}, run=run)
    assert status == "done"
    assert commands == [["systemctl", "daemon-reload"]]
    for unit in ("aiov2-phone-link.service", "aiov2-phone-charge.service"):
        assert "--service" in writes["/etc/systemd/system/" + unit]
        assert "/home/shane/.config/ops_gui/settings.json" in writes["/etc/systemd/system/" + unit]


def test_backoff_classifier_explicit_absence_and_timing():
    assert not pl.refused_join(1, "Error: No suitable device found")
    assert not pl.refused_join(20, "connection failed")
    assert pl.refused_join(1, "connection failed")
    assert not pl.refused_join(2, "connection timed out")


def test_net_uses_only_the_profile_interface_and_gateway():
    net = pl.Net()
    def run(args, timeout=30):
        if "GENERAL.STATE" in args:
            return 0, "GENERAL.STATE:activated"
        if "GENERAL.DEVICES" in args:
            return 0, "bnep1"
        if args[:4] == ["ip", "-4", "-o", "addr"]:
            assert args[-2:] == ["dev", "bnep1"]
            return 0, "5: bnep1 inet 172.20.10.2/28"
        assert args[-2:] == ["dev", "bnep1"]
        return 0, "default via 172.20.10.1 dev bnep1"
    net._run = run
    assert net.link() == ("bnep1", "172.20.10.2", "172.20.10.1")


def test_never_join_non_bluetooth_profile():
    net = pl.Net()
    net._run = lambda args: (0, pl.CON if "NAME" in args else "wifi")
    assert not net.exists()
    assert pl.refused_join(25, "connection refused")


def test_scan_lock_excludes_the_service(monkeypatch, tmp_path):
    import aiov2_ctl as ctl
    import fcntl
    lock = str(tmp_path / "phone-bluetooth.lock")
    assert pl.SCAN_LOCK == ctl.BT_PHONE_LOCK
    monkeypatch.setattr(ctl, "BT_PHONE_LOCK", lock)
    monkeypatch.setattr(ctl.os, "geteuid", lambda: 0)
    busy = ctl.BtScanBusy
    monkeypatch.setattr(ctl, "BtScanBusy", lambda: busy(str(tmp_path / "bt-scan.busy")))
    def scan(*args):
        with open(lock, "a") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return "done"
    monkeypatch.setattr(ctl, "_bt_scan_run", scan)
    assert ctl.bt_scan_run("hci1", 5, None) == "done"
    with open(lock, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_replacement_link_does_not_inherit_keepalive_misses(tmp_path):
    net = FakeNet(link=("bnep0", "172.20.10.2", "172.20.10.1"))
    net.ping_rc = 1
    keeper, _, _ = _keeper(tmp_path, net)
    for _ in range(pl.MISSES - 1):
        keeper.step()
    net._link = ("bnep1", "172.20.10.3", "172.20.10.1")
    assert keeper.step() == pl.KEEPALIVE
    assert keeper.misses == 1 and net.downs == 0


def test_numeric_silence_marker_is_not_a_stale_scan_pid(tmp_path, monkeypatch):
    net = FakeNet(link=("bnep0", "172.20.10.2", "172.20.10.1"))
    keeper, paths, _ = _keeper(tmp_path, net)
    _hold(paths.yield_files[1], "999999")
    monkeypatch.setattr(pl, "_pid_alive", lambda pid: False)
    assert keeper.step() == pl.YIELD_LOOK
    assert not net.pings


def test_silence_precedes_an_unavailable_profile_and_preserves_backoff(tmp_path):
    keeper, paths, _ = _keeper(tmp_path, FakeNet(exists=False))
    keeper.gave_up, keeper.refused = True, len(pl.REFUSED) + 1
    _hold(paths.yield_files[1], "{}")
    assert keeper.step() == pl.YIELD_LOOK
    assert keeper.gave_up and keeper.refused == len(pl.REFUSED) + 1


def test_invalid_marker_bytes_still_yield(tmp_path):
    keeper, paths, _ = _keeper(tmp_path, FakeNet())
    with open(paths.yield_files[1], "wb") as stream:
        stream.write(b"\xff")
    assert keeper.step() == pl.YIELD_LOOK


def test_interrupted_run_does_not_leave_a_live_link_indicator(tmp_path):
    net = FakeNet(link=("bnep0", "192.0.2.2", "192.0.2.1"))
    _, paths, _ = _keeper(tmp_path, net)

    def interrupt(_seconds):
        assert (tmp_path / "bt-link").read_text().strip() == "linked"
        raise KeyboardInterrupt

    assert pl.main(["run"], net=net, paths=paths, sleep=interrupt) == 0
    assert (tmp_path / "bt-link").read_text().strip() == "idle"
    assert (tmp_path / "bt-link.why").read_text().strip() == "service stopped"
    assert net.downs == 0


def test_malformed_persistent_window_does_not_override_backoff(tmp_path):
    keeper, paths, _ = _keeper(tmp_path, FakeNet())
    _hold(paths.ops, '{"until":1e999}')
    assert keeper.ops_secs() == 0


def test_silence_during_a_fake_attempt_does_not_count_as_a_refusal(tmp_path):
    net = FakeNet()
    keeper, paths, _ = _keeper(tmp_path, net)

    def interrupted():
        _hold(paths.yield_files[1], "{}")
        return 1, "interrupted"

    net.up = interrupted
    assert keeper.step() == pl.YIELD_LOOK
    assert keeper.state == "yielding" and not keeper.refused and not keeper.fails


def test_service_rejects_ambiguous_or_partial_opt_in(tmp_path):
    from ops_agent.phone_link import read_settings
    path = tmp_path / "settings.json"
    path.write_text('{"tether_keeper":true}')
    assert read_settings(path)["tether_keeper"] is True
    path.write_text('{"tether_keeper":false,"tether_keeper":true}')
    assert not read_settings(path)
    path.write_bytes(b'{"tether_keeper":true}'.ljust(1024 * 1024) + b'{}')
    assert not read_settings(path)
