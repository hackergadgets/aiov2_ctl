"""
MeshCore on the LoRa radio, and the switch that decides which mesh has the radio.

Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the
MIT licence. The engine is his share/meshd.py MeshCore class (locked companion settings, enforce, the poll and
scan loop with message id dedupe, the one at a time send queue, the repeater console and telemetry capture, the
133 byte text limit) and the switch is his share/kit/digi-mesh arbiter (stop the other mesh first, wait for it to
let go, escalate, then bring the rail up), both adapted to run in process behind one engine interface.

Changes from his version:
- no UNIX socket server and no second Python: the app and the CLI hold the engine directly;
- no /opt/digitalis paths, no fixed desktop user, no os._exit to free the radio: stop() closes the client, joins
  its threads and only then drops the radio lock, so the next engine starts on a free radio;
- meshcore_console internals are never patched; the client is built by a factory (MeshcoreClient by default) and
  only its public methods are called, each one guarded so a missing method costs a feature, not the engine;
- sending (messages and adverts) is off until allow_sending is set, matching the LoRa tab's Allow sending switch;
- the customer job network guard is a configurable name prefix, off unless set.

Third party: meshcore_console (the uConsole MeshCore client) is not on PyPI and its licence could not be confirmed
here, so it is never bundled; it is imported only if installed. openhop-core, which it uses, is MIT (PyPI 1.1.4,
github.com/openhop-dev/openhop-core). The alternative companion library meshcore (meshcore_py) is MIT too.
Nothing here logs message text, keys or passwords.
"""
import collections
import os
import subprocess
import threading
import time
import uuid

NAME = "MeshCore"
MAX_TEXT = 133                     # bytes of UTF-8 in one MeshCore message
LOCKED = {"share_position": False, "allow_telemetry": False, "autoconnect": False}
LOCK_NAME = "lora"                 # the per device lock name in aiov2_ctl's lock directory
MESHES = ("meshtastic", "meshcore", "off")
RELEASE_WAIT_S = 15.0


def clip(s, n):
    s = str("" if s is None else s)
    return s if len(s) <= n else s[:n - 1] + "..."


def ep(dt):
    """A datetime as seconds since 1970 (None stays None)."""
    try:
        return None if dt is None else round(dt.timestamp(), 1)
    except (AttributeError, ValueError, OverflowError, OSError):
        return None


def text_ok(text, limit=MAX_TEXT):
    """The text to send, stripped, or ValueError when it is empty or too long for one message."""
    t = str(text or "").strip()
    if not t:
        raise ValueError("nothing to send")
    n = len(t.encode("utf-8"))
    if n > limit:
        raise ValueError(f"too long for {NAME}: {n} bytes, at most {limit}")
    return t


def job_network(prefix, run=subprocess.run):
    """The name of an active NetworkManager connection starting with prefix, if any (None when prefix is unset)."""
    if not prefix:
        return None
    try:
        out = run(["nmcli", "-t", "-f", "NAME", "connection", "show", "--active"],
                  capture_output=True, text=True, timeout=6).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return next((line for line in (out or "").splitlines() if line.startswith(prefix)), None)


def holds_radio(pid, proc="/proc"):
    """Whether a process has the LoRa chip's GPIO or SPI device open."""
    d = os.path.join(proc, str(pid), "fd")
    try:
        names = os.listdir(d)
    except OSError:
        return False
    for n in names:
        try:
            target = os.readlink(os.path.join(d, n))
        except OSError:
            continue
        if target.startswith("/dev/gpiochip") or target.startswith("/dev/spidev"):
            return True
    return False


def _lock_path():
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not (base and os.path.isdir(base)):
        import tempfile
        base = os.path.join(tempfile.gettempdir(), f"aiov2_ctl-{os.getuid()}")
        os.makedirs(base, mode=0o700, exist_ok=True)
    return os.path.join(base, f"aiov2_ctl-{LOCK_NAME}.lock")


class RadioLock:
    """The same flock pattern sensors433.py uses for the SDR, here for the LoRa radio."""

    def __init__(self, path=None):
        self.path = path or _lock_path()
        self.fd = None

    def take(self):
        import fcntl
        if self.fd is not None:
            return True
        try:
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            return False          # cannot open the lock file: refuse rather than assume the radio is free
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            return False          # held by something else, or the lock call failed: refuse either way
        self.fd = fd
        return True

    def drop(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None


class MeshEngine:
    """What a mesh engine offers the hub and the tabs. The Meshtastic LoRa class already has the same shape:
    active, connection_status, connect(), close(), send_message(), get_status()."""

    mesh = ""
    active = False
    connection_status = "Not started"
    allow_sending = False

    def connect(self):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

    def send_message(self, text, channel_index=None, want_ack=False):
        raise NotImplementedError

    def get_status(self):
        return {"mesh": self.mesh, "active": self.active, "status": self.connection_status}


def default_client_factory():
    """MeshcoreClient from meshcore_console, if it is installed. Imported, never patched."""
    from meshcore_console.meshcore.client import MeshcoreClient
    return MeshcoreClient()


class MeshCoreEngine(MeshEngine):
    """A MeshCore companion: never repeats, shares no position, answers no telemetry, and sends only when allowed."""

    mesh = "meshcore"

    def __init__(self, client_factory=default_client_factory, *, job_prefix=None, run=subprocess.run,
                 clock=time.time, poll_s=0.3, start_threads=True):
        self.factory = client_factory
        self.job_prefix = job_prefix
        self.run = run
        self.clock = clock
        self.poll_s = poll_s
        self.start_threads = start_threads
        self.lock = threading.RLock()
        self.c = None
        self.active = False
        self.connection_status = "Not started"
        self.allow_sending = False
        self.err = None
        self.seen = set()
        self.messages = collections.deque(maxlen=300)   # heard messages, newest last
        self.pending = []
        self.sendq = collections.deque()
        self.sendev = threading.Event()
        self.admin = {}                                 # repeater name -> its console lines (this run only)
        self.telem = {}
        self.packets = 0
        self.quitting = threading.Event()
        self.threads = []
        self.listeners = []

    # --- client ---------------------------------------------------------------------------------------------
    def _call(self, name, *a, default=None, **k):
        fn = getattr(self.c, name, None) if self.c is not None else None
        if fn is None:
            return default
        try:
            return fn(*a, **k)
        except Exception:
            return default

    def enforce(self):
        """Put the locked settings back if anything turned them on. Returns the names it set off.

        Fails closed: if the radio settings cannot be read we cannot be sure position sharing and
        telemetry are off, so we raise rather than let the connection proceed."""
        get = getattr(self.c, "get_settings", None) if self.c is not None else None
        if get is None:
            raise RuntimeError("cannot read radio settings: refusing to enable receive-only mode")
        s = get()
        if s is None:
            raise RuntimeError("radio settings unavailable: refusing to enable receive-only mode")
        bad = [k for k, v in LOCKED.items() if getattr(s, k, v) != v]
        if bad:
            s2 = s.clone() if hasattr(s, "clone") else s
            for k in bad:
                setattr(s2, k, LOCKED[k])
            self.c.update_settings(s2)
        return bad

    def on(self):
        st = self._call("get_status")
        return bool(getattr(st, "connected", False))

    def connect(self, join_timeout=3.0):
        with self.lock:
            if self.active and self.on():
                return True
            j = job_network(self.job_prefix, self.run)
            if j:
                self.connection_status = f"A job network is up ({j}): MeshCore stays off"
                return False
            # Workers left over from a previous run must have ended before we clear the shutdown
            # event, or they would resume alongside the new workers. quitting is still set here if
            # close() did not manage to join them, so this join lets them finish.
            survivors = [t for t in self.threads
                         if t.is_alive() and t is not threading.current_thread()]
            if survivors:
                # Signal the leftovers to stop before joining, or they never exit (they only check
                # quitting) and the join below cannot succeed, so every future connect would refuse.
                self.quitting.set()
                self.sendev.set()
            for t in survivors:
                t.join(join_timeout)
            self.threads = [t for t in self.threads if t.is_alive()]
            if self.threads:
                self.active = False
                self.connection_status = "Previous MeshCore workers are still running"
                return False
            try:
                if self.c is None:
                    self.c = self.factory()
                self.enforce()
                self.seen = {m.message_id for m in (self._call("list_messages", 100000, default=[]) or [])}
                self.c.connect()
                self.enforce()
            except Exception as exc:
                rep = getattr(exc, "report", None)
                msg = str(exc) or exc.__class__.__name__
                if rep is not None:
                    msg = "the radio is busy: " + "; ".join(
                        str(getattr(x, "description", x)) for x in getattr(rep, "conflicts", []))
                # Post-connect enforcement can fail after connect() already took the radio. Release it
                # rather than leave it held with position sharing and telemetry possibly still on.
                try:
                    if self.c is not None and self.on():
                        self.c.disconnect()
                except Exception:
                    pass
                self.err = clip(msg, 200)
                self.connection_status = self.err
                self.active = False
                return False
            self.err = None
            self.active = True
            self.connection_status = "Connected"
            self.quitting.clear()
            if self.start_threads:
                self.threads = [threading.Thread(target=self._loop, daemon=True, name="meshcore-poll"),
                                threading.Thread(target=self._sender, daemon=True, name="meshcore-send")]
                for t in self.threads:
                    t.start()
            return True

    def close(self, join_timeout=3.0):
        """Clean stop: threads end, the client lets go of the radio, queued sends are dropped (never sent later)."""
        self.quitting.set()
        self.sendev.set()
        for t in self.threads:
            if t is not threading.current_thread():
                t.join(join_timeout)
        # Keep any worker that did not stop in time so connect() must join or refuse it before a
        # reconnect, rather than silently dropping the reference and reviving it later.
        self.threads = [t for t in self.threads if t.is_alive() and t is not threading.current_thread()]
        with self.lock:
            if self.c is not None:
                try:
                    if self.on():
                        self.c.disconnect()
                except Exception:
                    pass
            self.sendq.clear()
            self.pending.clear()
            self.active = False
            self.connection_status = "Stopped"
        return not self.threads        # True only when every worker has actually stopped

    # --- receiving ------------------------------------------------------------------------------------------
    def _loop(self):
        while not self.quitting.is_set():
            self.poll_once()
            self.quitting.wait(self.poll_s)

    def poll_once(self):
        try:
            for e in self._call("poll_events", 200, default=[]) or []:
                self.on_event(e)
            self.scan()
            if self.active and not self.on():
                self.active = False
                self.connection_status = "Lost the radio"
        except Exception as exc:
            self.err = exc.__class__.__name__

    def on_event(self, e):
        t, d = str(e.get("type")), e.get("data") or {}
        if t in ("packet", "raw_packet"):
            self.packets += 1
        elif t == "radio_error":
            self.err = clip(d.get("message"), 200)
        elif t == "repeater_command_response":
            self.admin.setdefault(d.get("peer_name") or "?", collections.deque(maxlen=80)).append(
                {"t": round(self.clock(), 1), "cmd": clip(d.get("command"), 120), "ok": bool(d.get("success")),
                 "reply": clip(d.get("response_text"), 1200)})
        elif t == "telemetry_response":
            self.telem[d.get("peer_name") or "?"] = {"t": round(self.clock(), 1), "data": d.get("data")}

    def scan(self):
        new = []
        for m in self._call("list_messages", 300, default=[]) or []:
            if m.message_id in self.seen:
                continue
            self.seen.add(m.message_id)
            if getattr(m, "is_outgoing", False):
                continue
            item = {"id": m.message_id, "thread": "mc:" + str(m.channel_id), "from": m.sender_id, "text": m.body,
                    "t": ep(getattr(m, "created_at", None)), "snr": getattr(m, "snr", None),
                    "rssi": getattr(m, "rssi", None), "hops": getattr(m, "path_len", None)}
            self.messages.append(item)
            new.append(item)
        for item in new:
            for cb in list(self.listeners):
                try:
                    cb(item)
                except Exception:
                    pass
        return new

    def nodes(self):
        out = []
        for p in self._call("list_peers", default=[]) or []:
            lat, lon = getattr(p, "latitude", None), getattr(p, "longitude", None)
            if lat is None or lon is None or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
                lat = lon = None
            path = getattr(p, "last_path", None)
            out.append({"id": "mc:" + str(p.peer_id), "name": getattr(p, "display_name", p.peer_id),
                        "kind": "repeater" if getattr(p, "is_repeater", False) else "companion",
                        "last": ep(getattr(p, "last_advert_time", None)), "snr": getattr(p, "snr", None),
                        "hops": len(path) if path is not None else None, "lat": lat, "lon": lon,
                        "telem": self.telem.get(p.peer_id)})
        return out

    def threads_list(self):
        return [{"id": "mc:" + ch.channel_id, "name": getattr(ch, "display_name", ch.channel_id),
                 "kind": "dm" if getattr(ch, "kind", "") == "dm" else "channel",
                 "unread": int(getattr(ch, "unread_count", 0) or 0)}
                for ch in self._call("list_channels", default=[]) or []]

    def get_status(self):
        return {"mesh": self.mesh, "active": self.active, "status": self.connection_status, "error": self.err,
                "allow_sending": self.allow_sending, "packets": self.packets, "heard": len(self.messages),
                "pending": len(self.pending)}

    # --- sending (off by default) ---------------------------------------------------------------------------
    def _need_send(self):
        if not self.allow_sending:
            raise PermissionError("sending is off: turn on Allow sending first")
        if not (self.active and self.on()):
            raise ValueError("MeshCore is not on the air")

    def send_message(self, text, channel_index=None, want_ack=False):
        """Queue text for a channel id (default 'public'). Returns the pending id."""
        t = text_ok(text)
        self._need_send()
        ch = str(channel_index if channel_index is not None else "public")
        if ch.startswith("mc:"):
            ch = ch[3:]
        p = {"id": "p" + uuid.uuid4().hex[:10], "thread": "mc:" + ch, "text": t, "status": "sending"}
        self.pending.append(p)
        self.sendq.append((ch, t, p))
        self.sendev.set()
        if not self.start_threads:
            self.drain_sends()
        return p["id"]

    def _sender(self):
        while not self.quitting.is_set():
            self.sendev.wait(1.0)
            self.sendev.clear()
            self.drain_sends()

    def drain_sends(self):
        results = []
        while self.sendq and not self.quitting.is_set():
            ch, text, p = self.sendq.popleft()
            try:
                if not (self.allow_sending and self.on()):
                    raise ValueError("sending stopped before this went out")
                m = self.c.send_message(ch, text)
                self.seen.add(getattr(m, "message_id", None))
                p["status"] = "failed" if getattr(m, "delivered", None) is False else "sent"
            except Exception as exc:
                p["status"] = "failed"
                p["error"] = clip(str(exc) or exc.__class__.__name__, 160)
            finally:
                if p in self.pending:
                    self.pending.remove(p)
                results.append(p)
        return results

    def send_advert(self, route="flood"):
        self._need_send()
        r = self.c.send_advert(route_type="direct" if route == "direct" else "flood") or {}
        return bool(r.get("success"))


class MeshSwitch:
    """One mesh on the LoRa radio at a time: 'meshtastic' (meshtasticd), 'meshcore' (MeshCoreEngine) or 'off'.

    Every switch stops what has the radio first and waits for it to let go before starting the next.
    Commands are argv lists through run (systemctl and aiov2_ctl), so tests pass a fake."""

    def __init__(self, engine_factory=MeshCoreEngine, *, run=subprocess.run, lock=None, job_prefix=None,
                 aiov2_ctl="aiov2_ctl", service="meshtasticd", sleep=time.sleep, release_wait=RELEASE_WAIT_S):
        self.engine_factory = engine_factory
        self.run = run
        self.lock = lock if lock is not None else RadioLock()
        self.job_prefix = job_prefix
        self.aio = aiov2_ctl
        self.service = service
        self.sleep = sleep
        self.release_wait = release_wait
        self.engine = None
        self.mesh = "off"
        self.mutex = threading.Lock()

    def _cmd(self, argv):
        try:
            return self.run(argv, capture_output=True, text=True, timeout=20).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def meshtastic_active(self):
        return self._cmd(["systemctl", "is-active", "--quiet", self.service])

    def _stop_meshtastic(self):
        if not self.meshtastic_active():
            return True
        self._cmd(["systemctl", "stop", self.service])
        waited = 0.0
        while self.meshtastic_active() and waited < self.release_wait:
            self.sleep(0.5)
            waited += 0.5
        return not self.meshtastic_active()

    def _stop_meshcore(self, release=True):
        """Stop the MeshCore engine and release the radio lock. Returns True only when the engine fully
        stopped; if its workers did not join in time the lock is kept, so the radio is not handed to
        anything else while our workers may still be driving it."""
        stopped = True
        if self.engine is not None:
            stopped = self.engine.close()
            if stopped:
                self.engine = None
        if stopped and release:
            self.lock.drop()
        return stopped

    def switch(self, target):
        """Returns (ok, message)."""
        if target not in MESHES:
            return False, f"unknown mesh: {target}"
        with self.mutex:
            if target == "meshcore":
                j = job_network(self.job_prefix, self.run)
                if j:
                    return False, f"A job network is up ({j}): MeshCore stays off"
            # A fresh CLI switch has no engine of its own. Another process
            # may still hold the radio. Lock before changing service or rail.
            if not self.lock.take():
                return False, "Something else holds the LoRa radio"
            if not self._stop_meshcore(release=False):
                return False, "MeshCore workers did not stop; not switching"
            try:
                if target in ("meshcore", "meshtastic"):
                    # Tell the controller who has the radio first. Without this, switching the LORA rail on
                    # below starts meshtasticd again on a radio that was just handed to MeshCore. An older
                    # controller does not know the command; that is not a reason to refuse the switch.
                    self._cmd([self.aio, "--lora-owner", target])
                if target == "meshcore":
                    if not self._stop_meshtastic():
                        return False, "Meshtastic did not let go of the radio"
                    if not self._cmd([self.aio, "LORA", "on"]):
                        return False, "Could not confirm LoRa rail power"
                    self.engine = (self.engine_factory(job_prefix=self.job_prefix) if self.job_prefix
                                   else self.engine_factory())
                    if not self.engine.connect():
                        why = self.engine.connection_status
                        self._stop_meshcore(release=False)
                        self.mesh = "off"
                        return False, f"MeshCore did not start: {why}"
                    self.mesh = "meshcore"
                    return True, "MeshCore is on the air as a companion"
                if target == "meshtastic":
                    if not self._cmd([self.aio, "LORA", "on"]):
                        return False, "Could not confirm LoRa rail power"
                    self._cmd(["systemctl", "reset-failed", self.service])
                    ok = self.meshtastic_active() or self._cmd(["systemctl", "start", self.service])
                    self.mesh = "meshtastic" if ok else "off"
                    return ok, "Meshtastic is running" if ok else "Meshtastic did not start"
                stopped = self._stop_meshtastic()
                rail_off = self._cmd([self.aio, "LORA", "off"])
                self.mesh = "off" if stopped else "meshtastic"
                if stopped and rail_off:
                    return True, "MeshCore and Meshtastic off, LoRa rail off"
                parts = []
                if not stopped:
                    parts.append("Meshtastic did not stop")
                if not rail_off:
                    parts.append("the LoRa rail did not turn off")
                return False, "Radio may still be transmitting: " + "; ".join(parts)
            finally:
                if self.engine is None:
                    self.lock.drop()

    def status(self):
        return {"mesh": self.mesh, "meshtastic": self.meshtastic_active(),
                "meshcore": self.engine.get_status() if self.engine else None}
