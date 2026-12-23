"""Stops that were lost or left the dongle held for a moment, found by review."""
import signal
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from ops_agent import cli_lorawan as cl, occupancy
from ops_gui import decoders_panel as dp, room_sweep_page as rp
from tests.test_lorawan import Kit, watcher  # noqa: F401  (no real systemd unit)


def test_a_stop_swallowed_by_sudo_still_stops_and_gives_the_mesh_back():
    """subprocess cannot end root's sudo, so the interrupt turned into an OSError that was taken for a failure."""
    kit, listened = Kit(), []
    plain = kit._run_service

    def service(action, name):
        code = plain(action, name)
        if action == "stop":
            try:
                signal.raise_signal(signal.SIGTERM)
            except KeyboardInterrupt:
                pass                                            # what the PermissionError did to it
        return code
    kit._run_service = service
    lock = SimpleNamespace(take=lambda: True, drop=lambda: None)
    old = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    try:
        code = cl.main(["--lorawan", "--seconds", "20", "--sf", "7", "--yes", "--live"], ctl=kit, lock=lock,
                       output=lambda *a, **k: listened.append(a) or "", sleep=lambda s: None)
    finally:
        for number, handler in old.items():
            signal.signal(number, handler)
    assert code == 0 and not listened and kit.did == ["stop", "start"] and kit.mesh


def test_stop_ends_the_sweep_that_is_running(monkeypatch):
    monkeypatch.setattr(occupancy.dongles, "with_device", lambda argv: ["sleep", "30"])
    rec = occupancy.Recorder(occupancy.Session(433.0, 434.0, 10))
    thread = threading.Thread(target=rec.record, kwargs={"passes": 2})
    begun = time.monotonic()
    thread.start()
    while rec.proc is None and time.monotonic() - begun < 10:
        time.sleep(0.01)
    proc = rec.proc
    rec.stop()
    thread.join(10)
    assert not thread.is_alive() and time.monotonic() - begun < 10 and proc.poll() is not None and rec.passes == 0


def test_a_sweep_that_hangs_is_ended(monkeypatch):
    monkeypatch.setattr(occupancy.dongles, "with_device", lambda argv: ["sleep", "30"])
    rec = occupancy.Recorder(occupancy.Session(433.0, 434.0, 10))
    with pytest.raises(subprocess.TimeoutExpired):
        rec._sweep([], 0.1)
    assert rec.proc is None


def test_a_look_waits_for_the_one_just_stopped(monkeypatch):
    tries = []

    def lock():
        tries.append(1)
        if len(tries) < 4:
            raise OSError
        raise RuntimeError("got there")
    with pytest.raises(RuntimeError, match="got there"):
        rp.take_look("x", present=lambda: [1], lock=lock, patience=5)
    assert len(tries) == 4


def card(key="adsb", **adapter):
    return SimpleNamespace(spec=SimpleNamespace(key=key), adapter=SimpleNamespace(**adapter), running=lambda: False)


def test_the_aircraft_card_has_the_dongle_until_it_lets_go():
    leaving = card(receiving=True)
    assert dp.holds_receiver(leaving) and not dp.holds_receiver(card(receiving=False))
    assert not dp.holds_receiver(card("ais"))
    naps = []

    def nap(seconds):
        naps.append(seconds)
        leaving.adapter.receiving = len(naps) < 5
    assert dp.wait_let_go([card("ais"), leaving], nap) and len(naps) == 5
    leaving.adapter.receiving = True
    assert not dp.wait_let_go([leaving], lambda s: None, seconds=0.01)
