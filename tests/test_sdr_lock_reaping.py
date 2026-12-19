"""Regression tests for the shared SDR dongle lock and pipeline reaping fixes.

The invariant under test: the per device lock fails closed (refuses on any lock error) and is released only
after the child radio process, or the whole pipeline, is confirmed reaped.
"""
import io
import os
import socketserver
import subprocess
import time
from unittest import mock

import pytest

from ops_agent import ais, dab, decoders, maplayer, mqtt_bridge, navtex, netscan
from ops_agent import rigctld, recorder, sensors433, traffic


class DummyProc:
    """A child that reaps cleanly: poll() starts alive, terminate()/kill() make it exit."""

    def __init__(self, stdout=None, stderr=None, code=None):
        if stdout is None:
            self.stdout = None
        elif hasattr(stdout, "read"):
            self.stdout = stdout
        else:
            self.stdout = iter(stdout)
        self.stderr = iter(stderr) if stderr is not None else None
        self.stdin = None
        self.pid = 1
        self.code = code
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15

    def kill(self):
        self.killed = True
        self.code = -9

    def wait(self, timeout=None):
        return self.code


class Ps:
    stdout = ""


# --------------------------------------------------------------------------- dab.py (finding 1)
def test_dab_take_lock_fails_closed_on_open_error(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    r = dab.DabRunner(run=lambda *a, **k: Ps(), which=lambda n: n)
    monkeypatch.setattr(os, "open", lambda *a, **k: (_ for _ in ()).throw(PermissionError()))
    assert r._take_lock() is False and r.lock_fd is None


def test_dab_take_lock_fails_closed_on_flock_oserror(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    import fcntl
    r = dab.DabRunner(run=lambda *a, **k: Ps(), which=lambda n: n)
    monkeypatch.setattr(fcntl, "flock", lambda *a, **k: (_ for _ in ()).throw(OSError("no locks")))
    assert r._take_lock() is False and r.lock_fd is None


def test_dab_spawn_refuses_after_cancel(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    calls = []
    r = dab.DabRunner(popen=lambda *a, **k: calls.append(a) or DummyProc(), which=lambda n: n)
    r._cancel.set()                     # a stop() landed first
    assert r._spawn(["welle-cli"], "welle-cli") is False
    assert calls == [] and r.proc is None   # never spawn after the lock is being released


def test_dab_clean_exit_releases_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    proc = DummyProc(stdout=[], stderr=[], code=0)   # exits cleanly straight away
    r = dab.DabRunner(popen=lambda *a, **k: proc, run=lambda *a, **k: Ps(), which=lambda n: n)
    r._gain = lambda: None
    r.stations.merge("12B", "", None, [dab.Station(0xC224, "BBC Radio 4", "12B")])
    ok, _ = r.play("12B|0xC224")
    assert ok
    for _ in range(200):
        if r.lock_fd is None:
            break
        time.sleep(0.01)
    assert r.lock_fd is None             # a clean exit still frees the dongle so a restart can relock


# --------------------------------------------------------------------------- ais.py (findings 3, 4)
def test_ais_teardown_reaps_whole_pipeline(monkeypatch, tmp_path):
    monkeypatch.setattr(sensors433, "_lock_path", lambda: str(tmp_path / "lock"))
    r = ais.AisRunner(ais.AisFeed(maplayer.TrackStore()))
    assert r._take_lock()
    upstream, downstream = DummyProc(), DummyProc()   # e.g. rtl_fm feeding Direwolf
    r.procs = [upstream, downstream]
    r._teardown()
    assert upstream.terminated and downstream.terminated    # upstream reaped, not left holding the dongle
    assert r.procs == [] and r.lock_fd is None


def test_ais_flock_oserror_fails_closed(monkeypatch, tmp_path):
    import fcntl
    monkeypatch.setattr(sensors433, "_lock_path", lambda: str(tmp_path / "lock"))
    monkeypatch.setattr(fcntl, "flock", lambda *a, **k: (_ for _ in ()).throw(OSError("no locks")))
    r = ais.AisRunner(ais.AisFeed(maplayer.TrackStore()))
    assert r._take_lock() is False and r.lock_fd is None


# --------------------------------------------------------------------------- navtex.py (finding 3)
def test_navtex_reader_reaps_proc_before_release(monkeypatch, tmp_path):
    r = navtex.NavtexRunner(log=None)
    r.lock_fd = os.open(str(tmp_path / "lock"), os.O_RDWR | os.O_CREAT, 0o600)
    proc = DummyProc()
    proc.stdout = io.BytesIO(b"")        # read() returns b"" straight away: EOF

    class Dec:
        def feed(self, samples):
            return []

    r._read(proc, Dec())
    assert proc.terminated and r.lock_fd is None


# --------------------------------------------------------------------------- decoders.py (finding 4)
def test_decoders_flock_oserror_fails_closed(monkeypatch, tmp_path):
    import fcntl
    monkeypatch.setattr(sensors433, "_lock_path", lambda: str(tmp_path / "lock"))
    monkeypatch.setattr(fcntl, "flock", lambda *a, **k: (_ for _ in ()).throw(OSError("no locks")))
    dec = decoders.DecoderRunner(decoder=None)
    assert dec._take_lock() is False and dec.lock_fd is None


# --------------------------------------------------------------------------- sensors433.py (findings 4, 5)
def test_sensors_flock_oserror_fails_closed(monkeypatch, tmp_path):
    import fcntl
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(fcntl, "flock", lambda *a, **k: (_ for _ in ()).throw(OSError("no locks")))
    r = sensors433.Rtl433Runner(tracker=None)
    assert r._take_lock() is False and r.lock_fd is None


def test_sensors_stop_joins_reader_threads(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    from ops_agent import sdr
    monkeypatch.setattr(sdr, "load_rf_gain", lambda: ("auto", None))
    monkeypatch.setattr(sdr, "load_ppm", lambda: 0)

    class FiniteProc:
        def __init__(self):
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")
            self.stdin = None
            self.pid = 1

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

    class Tracker:
        def add_line(self, line):
            pass

    r = sensors433.Rtl433Runner(Tracker(), popen=lambda *a, **k: FiniteProc(),
                                run=lambda *a, **k: Ps())
    ok, _ = r.start()
    assert ok
    r.stop()
    assert r.thread is None and r.stderr_thread is None and r.lock_fd is None


# --------------------------------------------------------------------------- sdr.py main receiver (finding 2)
def test_main_receiver_takes_and_releases_shared_lock(monkeypatch, tmp_path):
    import fcntl
    try:
        from .sdr_helpers import make_sdr
    except ImportError:
        from sdr_helpers import make_sdr
    from ops_agent import sdr as sdrmod

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    s = make_sdr()

    captured = []

    class P:
        def __init__(self, cmd, **kw):
            captured.append(cmd)
            self.stdout = mock.Mock()
            self.stdout.fileno = lambda: 0
            self.stdin = None
            self.stderr = None
            self._code = None

        def poll(self):
            return self._code

        def terminate(self):
            self._code = -15

        def kill(self):
            self._code = -9

        def wait(self, timeout=None):
            return self._code

    # Another SDR screen holds the dongle lock.
    held = os.open(sensors433._lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with mock.patch.object(sdrmod.subprocess, "Popen", P), \
            mock.patch.object(sdrmod.os, "set_blocking", lambda *a, **k: None):
        s.start_panadapter()
    assert captured == []                       # fail closed: never spawn into a contended dongle
    assert s.panadapter_lock_fd is None

    fcntl.flock(held, fcntl.LOCK_UN)
    os.close(held)

    with mock.patch.object(sdrmod.subprocess, "Popen", P), \
            mock.patch.object(sdrmod.os, "set_blocking", lambda *a, **k: None):
        s.start_panadapter()
    assert captured and captured[0][0] == "rtl_sdr"
    assert s.panadapter_lock_fd is not None      # held while rtl_sdr runs

    s.stop_panadapter()
    assert s.panadapter_lock_fd is None          # released after the child is reaped


# --------------------------------------------------------------------------- netscan.py (finding 7)
def test_netscan_stop_escalates_to_kill():
    class StubbornProc:
        def __init__(self):
            self.terminated = self.killed = False
            self._code = None

        def poll(self):
            return self._code

        def terminate(self):
            self.terminated = True   # ignores SIGTERM, stays running

        def kill(self):
            self.killed = True
            self._code = -9

        def wait(self, timeout=None):
            if self._code is None:
                raise subprocess.TimeoutExpired("nmap", timeout)
            return self._code

    r = netscan.NmapRunner("quick", "wifi")
    proc = StubbornProc()
    r.proc = proc
    r.stop()
    assert proc.terminated and proc.killed and r.stopped


# --------------------------------------------------------------------------- rigctld.py (finding 7)
def test_rigctld_registers_socket_in_accept_thread():
    srv = rigctld._Server(("127.0.0.1", 0), rigctld._Handler, bind_and_activate=True)
    seen = {}
    orig = socketserver.ThreadingMixIn.process_request

    def fake_super(self, request, client_address):
        seen["registered"] = request in self._requests

    socketserver.ThreadingMixIn.process_request = fake_super
    try:
        req = object()
        assert srv.verify_request(req, ("127.0.0.1", 1))
        srv.process_request(req, ("127.0.0.1", 1))
        assert seen["registered"] is True    # registered before the handler thread starts
    finally:
        socketserver.ThreadingMixIn.process_request = orig
        srv.server_close()


# --------------------------------------------------------------------------- mqtt_bridge.py (finding 7)
def test_mqtt_start_disconnects_previous_client():
    made = []

    class FakeClient:
        def __init__(self):
            self.disconnected = False

        def connect(self):
            pass

        def publish(self, *a, **k):
            pass

        def disconnect(self):
            self.disconnected = True

    def factory(settings):
        c = FakeClient()
        made.append(c)
        return c

    b = mqtt_bridge.MqttBridge(settings={"port": 1883}, client_factory=factory)
    assert b.start()
    first = b.client
    assert b.start()
    assert first.disconnected and b.client is not first   # old Paho client torn down, not orphaned


# --------------------------------------------------------------------------- recorder.py (finding 7)
def test_iq_recorder_enospc_on_close_still_finalises(tmp_path):
    import json
    w = recorder.IQWriter(100e6, 2_000_000, folder=str(tmp_path), min_free_bytes=0)
    w.write(b"\x00\x01\x02\x03")
    w._fh.close()                       # drop the real handle

    class BadFh:
        def close(self):
            raise OSError(28, "No space left on device")

    w._fh = BadFh()
    path = w.close()                    # must not raise
    meta = json.loads(open(recorder.sidecar_path(path)).read())
    assert meta["complete"] is True and meta.get("failed") is True


# --------------------------------------------------------------------------- traffic.py (finding 7)
def test_traffic_duplicate_start_does_not_orphan(monkeypatch):
    monkeypatch.setattr(traffic, "authorise", lambda *a, **k: None)
    started = []

    class Proc:
        def __init__(self):
            self.stdout = io.StringIO("")

        def poll(self):
            return None

    def popen(argv, **kw):
        p = Proc()
        started.append(p)
        return p

    cap = traffic.Capture("eth0", "192.168.0.0/24", popen=popen)
    cap.net = None
    cap.start()
    cap.start()                          # a second start must not spawn a second tcpdump
    assert len(started) == 1


# --------------------------------------------------------------------------- meshcore_engine.py (findings 4, 6)
def test_radiolock_flock_oserror_fails_closed(monkeypatch, tmp_path):
    import fcntl
    from ops_agent import meshcore_engine as mc
    lock = mc.RadioLock(path=str(tmp_path / "lora.lock"))
    monkeypatch.setattr(fcntl, "flock", lambda *a, **k: (_ for _ in ()).throw(OSError("no locks")))
    assert lock.take() is False and lock.fd is None


def test_meshcore_failed_post_connect_enforce_releases_radio():
    import types
    from ops_agent import meshcore_engine as mc

    class Settings:
        def __init__(self):
            self.share_position = self.allow_telemetry = self.autoconnect = True

        def clone(self):
            return self

    class C:
        def __init__(self):
            self.connected = False
            self.calls = 0

        def get_settings(self):
            self.calls += 1
            if self.calls >= 2:               # the post-connect enforcement fails
                raise RuntimeError("radio dropped")
            return Settings()

        def update_settings(self, s):
            pass

        def get_status(self):
            return types.SimpleNamespace(connected=self.connected)

        def connect(self):
            self.connected = True

        def disconnect(self):
            self.connected = False

        def list_messages(self, n):
            return []

    c = C()
    e = mc.MeshCoreEngine(lambda: c, start_threads=False)
    assert e.connect() is False
    assert c.connected is False               # radio released rather than left connected and unenforced


def test_mesh_switch_keeps_lock_when_workers_survive(tmp_path):
    import types
    from ops_agent import meshcore_engine as mc
    lock = mc.RadioLock(path=str(tmp_path / "lora.lock"))
    assert lock.take()

    class StuckEngine:
        connection_status = "busy"

        def close(self):
            return False                      # workers did not join in time

    sw = mc.MeshSwitch(engine_factory=lambda **k: None,
                       run=lambda *a, **k: types.SimpleNamespace(returncode=1),
                       lock=lock, service="meshtasticd", sleep=lambda s: None)
    sw.engine = StuckEngine()
    sw.mesh = "meshcore"
    ok, msg = sw.switch("off")
    assert not ok and "MeshCore workers did not stop" in msg
    assert lock.fd is not None                # the LoRa lock is kept, not handed off while workers run
