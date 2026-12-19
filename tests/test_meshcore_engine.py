"""Tests for ops_agent.meshcore_engine with a fake MeshCore client (the library is optional and never imported).

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the
MIT licence (the mock client idea from his meshd.py tests).
"""
import threading
import types

import pytest

from ops_agent import meshcore_engine as mc


class Settings:
    def __init__(self, **k):
        self.share_position, self.allow_telemetry, self.autoconnect = True, True, True
        self.__dict__.update(k)

    def clone(self):
        return Settings(**self.__dict__)


class FakeClient:
    def __init__(self):
        self.settings = Settings()
        self.connected = False
        self.msgs = []
        self.sent = []
        self.fail_connect = None

    def get_settings(self):
        return self.settings

    def update_settings(self, s):
        self.settings = s

    def get_status(self):
        return types.SimpleNamespace(connected=self.connected)

    def connect(self):
        if self.fail_connect:
            raise RuntimeError(self.fail_connect)
        self.connected = True

    def disconnect(self):
        self.connected = False

    def list_messages(self, n):
        return list(self.msgs)

    def poll_events(self, n):
        return [{"type": "packet"}]

    def send_message(self, ch, text):
        self.sent.append((ch, text))
        return types.SimpleNamespace(message_id="out1", delivered=None)

    def send_advert(self, route_type):
        return {"success": True}


def msg(i, out=False):
    return types.SimpleNamespace(message_id=i, channel_id="public", sender_id="ab12", body="hi", is_outgoing=out)


def engine(client):
    return mc.MeshCoreEngine(lambda: client, start_threads=False)


def test_text_ok_limits():
    assert mc.text_ok("  hi ") == "hi"
    with pytest.raises(ValueError):
        mc.text_ok("")
    with pytest.raises(ValueError):
        mc.text_ok("e" * 134)
    with pytest.raises(ValueError):
        mc.text_ok("é" * 67)          # 134 bytes of UTF-8


def test_connect_enforces_locked_settings():
    c = FakeClient()
    e = engine(c)
    assert e.connect() and e.active
    assert not c.settings.share_position and not c.settings.allow_telemetry and not c.settings.autoconnect


def test_scan_dedupes_and_skips_old_and_outgoing():
    c = FakeClient()
    c.msgs = [msg("old")]
    e = engine(c)
    e.connect()
    heard = []
    e.listeners.append(heard.append)
    c.msgs += [msg("a"), msg("b", out=True)]
    e.poll_once()
    e.poll_once()
    assert [m["id"] for m in heard] == ["a"]
    assert e.packets == 2


def test_sending_off_by_default_then_allowed():
    c = FakeClient()
    e = engine(c)
    e.connect()
    with pytest.raises(PermissionError):
        e.send_message("hello")
    with pytest.raises(PermissionError):
        e.send_advert()
    e.allow_sending = True
    e.send_message("hello")
    assert c.sent == [("public", "hello")] and not e.pending


def test_connect_failure_and_job_network():
    c = FakeClient()
    c.fail_connect = "busy"
    e = engine(c)
    assert not e.connect() and "busy" in e.connection_status
    run = lambda *a, **k: types.SimpleNamespace(stdout="home\njob-acme\n", returncode=0)
    e2 = mc.MeshCoreEngine(lambda: FakeClient(), job_prefix="job-", run=run, start_threads=False)
    assert not e2.connect() and "job-acme" in e2.connection_status


def test_close_drops_queue_and_disconnects():
    c = FakeClient()
    e = mc.MeshCoreEngine(lambda: c, poll_s=0.01)
    e.connect()
    e.close()
    assert not c.connected and not e.active and e.threads == []


class FakeLock:
    def __init__(self):
        self.held = False

    def take(self):
        self.held = True
        return True

    def drop(self):
        self.held = False


def make_switch(client, active=None):
    state = {"mt": active if active is not None else True}
    calls = []

    def run(argv, **k):
        calls.append(list(argv))
        rc = 0
        if argv[:2] == ["systemctl", "is-active"]:
            rc = 0 if state["mt"] else 3
        elif argv[:2] == ["systemctl", "stop"]:
            state["mt"] = False
        elif argv[:2] == ["systemctl", "start"]:
            state["mt"] = True
        return types.SimpleNamespace(returncode=rc, stdout="")

    lock = FakeLock()
    sw = mc.MeshSwitch(lambda: mc.MeshCoreEngine(lambda: client, start_threads=False),
                       run=run, lock=lock, sleep=lambda s: None)
    return sw, calls, state, lock


def test_switch_stops_meshtastic_before_meshcore():
    c = FakeClient()
    sw, calls, state, lock = make_switch(c)
    ok, _ = sw.switch("meshcore")
    assert ok and sw.mesh == "meshcore" and lock.held and c.connected and not state["mt"]
    assert calls.index(["systemctl", "stop", "meshtasticd"]) < calls.index(["aiov2_ctl", "LORA", "on"])


def test_switch_back_stops_meshcore_first_and_off():
    c = FakeClient()
    sw, calls, state, lock = make_switch(c, active=False)
    sw.switch("meshcore")
    ok, _ = sw.switch("meshtastic")
    assert ok and not c.connected and not lock.held and state["mt"] and sw.engine is None
    ok, _ = sw.switch("off")
    assert ok and not state["mt"] and calls[-1] == ["aiov2_ctl", "LORA", "off"]
    assert sw.switch("bogus")[0] is False


def test_connect_fails_closed_when_settings_unreadable():
    # If the radio settings cannot be read, we cannot be sure position sharing and telemetry are
    # off, so connect must refuse rather than go on the air.
    c = FakeClient()

    def boom():
        raise RuntimeError("radio link down")
    c.get_settings = boom
    e = engine(c)
    assert e.connect() is False and not e.active and not c.connected
    assert "refusing" in e.connection_status or "radio link down" in e.connection_status


def test_radio_lock_fails_closed_on_open_error(monkeypatch):
    lock = mc.RadioLock(path="/some/lock")
    monkeypatch.setattr(mc.os, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    assert lock.take() is False and lock.fd is None


def test_connect_refuses_while_old_workers_run():
    # A worker that outlived a previous close() must not be abandoned: reconnecting would clear the
    # shutdown event and revive it beside new workers, so connect refuses until it has ended.
    c = FakeClient()
    e = mc.MeshCoreEngine(lambda: c, start_threads=False)
    gate = threading.Event()
    t = threading.Thread(target=gate.wait, daemon=True)
    t.start()
    e.threads = [t]
    try:
        assert e.connect(join_timeout=0.05) is False
        assert "still running" in e.connection_status and not c.connected
    finally:
        gate.set()
        t.join(1)


def test_switch_off_reports_failure_when_rail_stays_on():
    c = FakeClient()
    state = {"mt": False}

    def run(argv, **k):
        rc = 0
        if argv[:2] == ["systemctl", "is-active"]:
            rc = 0 if state["mt"] else 3
        elif argv[:2] == ["systemctl", "stop"]:
            state["mt"] = False
        elif argv == ["aiov2_ctl", "LORA", "off"]:
            rc = 1                      # the rail command failed: the radio may still transmit
        return types.SimpleNamespace(returncode=rc, stdout="")

    sw = mc.MeshSwitch(lambda: mc.MeshCoreEngine(lambda: c, start_threads=False),
                       run=run, lock=FakeLock(), sleep=lambda s: None)
    ok, msg = sw.switch("off")
    assert ok is False and "still be transmitting" in msg and "rail" in msg


def test_switch_failed_start_frees_radio():
    c = FakeClient()
    c.fail_connect = "no radio"
    sw, _, _, lock = make_switch(c, active=False)
    ok, m = sw.switch("meshcore")
    assert not ok and "no radio" in m and not lock.held and sw.mesh == "off"
