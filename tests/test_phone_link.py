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
        off=str(tmp_path / "off"), log=str(tmp_path / "log"), ops=str(tmp_path / "ops"))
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
