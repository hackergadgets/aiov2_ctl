"""
One shared connection to the mesh (the Meshtastic engine), kept for as long as anything wants it.

Without this the LoRa tab opened the connection when you looked at it and closed it when you left, so the app
could never tell you a message had arrived while you were on another tab. Now the hub keeps the connection
while the LoRa rail is on and either the LoRa tab is showing or you want mesh notifications. Every two seconds
it looks at what the engine has heard and turns new messages, check-ins and (if you asked) new nodes into
notifications. Kit alerts require opt-in. The manual pre-silence notice also requires Allow sending.

Every holder is told, through the same callback it registered with `acquire`, whenever the engine it was given
stops being usable (the rail went off, the connection died, or it was replaced) so nothing is left holding a
closed connection.
"""
import base64
import binascii
import logging
import re
import subprocess
import threading
import time

from . import kit_alerts, lora_panel, meshcore_link, notify

POLL_MS = 2000
POLL_FAILURES_BEFORE_DROP = 3        # a few bad polls in a row means the connection is really dead, not a blip
MESH_DEDUPE_SECONDS = 300.0          # one identical mesh notice at most per window, so a repeat is not a stream
KIT_WAIT_MS = 60000                  # how long a kit alert waits for the mesh to connect before it is dropped


CHANNEL_URL_PREFIX = "https://meshtastic.org/e/#"


def encode_channel_url(payload):
    """Encode serialised Meshtastic ChannelSet bytes for sharing."""
    if not payload:
        raise ValueError("Empty mesh channel settings.")
    return CHANNEL_URL_PREFIX + base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def parse_channel_url(url):
    """Decode the URL locally. Errors never include the link or its key material."""
    match = re.fullmatch(re.escape(CHANNEL_URL_PREFIX) + r"([A-Za-z0-9_-]+={0,2})", url.strip())
    if match:
        encoded = match.group(1)
        if "=" in encoded and len(encoded) % 4:
            raise ValueError("Enter a valid Meshtastic channel link.")
        try:
            payload = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
            if encode_channel_url(payload).split("#", 1)[1] == encoded.rstrip("="):
                return payload
        except (ValueError, binascii.Error):
            pass
    raise ValueError("Enter a valid Meshtastic channel link.")


def channel_set(url):
    """Validate the SDK's protobuf before any radio settings can be written."""
    from meshtastic.protobuf import apponly_pb2
    from ops_agent import lora
    try:
        settings = apponly_pb2.ChannelSet()
        settings.ParseFromString(parse_channel_url(url))
        if (not 1 <= len(settings.settings) <= 8 or not settings.HasField("lora_config")
                or any(lora.channel_key_kind(ch) == lora.KEY_UNKNOWN for ch in settings.settings)):
            raise ValueError
        return settings
    except Exception:
        raise ValueError("Invalid or unsupported Meshtastic channel settings.") from None


def channel_operation(engine, connection, url=None):
    """Share or apply a channel set on the same radio connection, in the hub worker."""
    if connection is None or engine.connection_token() != connection:
        raise ValueError("Mesh connection changed.")
    node = connection[1].localNode
    if not node.channels:
        raise ValueError("Radio channels are not available.")
    if url is None:
        exported = encode_channel_url(parse_channel_url(node.getURL(includeAll=True)))
        if engine.connection_token() != connection:
            raise ValueError("Mesh connection changed.")
        return exported
    settings = channel_set(url)
    if len(settings.settings) > len(node.channels):
        raise ValueError("The radio has too few channel slots.")
    # The SDK can log channel protobufs (including PSKs) at debug level.
    previous = logging.root.manager.disable
    logging.disable(max(previous, logging.DEBUG))
    try:
        if engine.connection_token() != connection:
            raise ValueError("Mesh connection changed.")
        node.setURL(encode_channel_url(settings.SerializeToString()))
    finally:
        logging.disable(previous)
        engine.refresh_nodes()
    if engine.connection_token() != connection:
        raise ValueError("Mesh connection changed.")
    return None


def mesh_should_tell(told, key, now, window=MESH_DEDUPE_SECONDS):
    """True the first time an identical (source, title, body) notice is seen, then False until the window has
    passed, so a continuing event is one notice and not a stream. `told` is a dict kept by the caller."""
    last = told.get(key)
    if last is not None and (now - last) < window:
        return False
    told[key] = now
    if len(told) > 512:
        for k, t in list(told.items()):
            if now - t >= window:
                del told[k]
    return True


def engine_result(engine):
    """What to hand the tabs once connecting has been tried: the engine when it really connected, otherwise no
    engine and the reason. It used to be handed over whether or not it had connected, so the tab said it was
    connected, and offered to send, on a connection that never opened."""
    if engine is not None and getattr(engine, "active", False):
        return {"hint": "", "lora": engine}
    reason = str(getattr(engine, "connection_status", "") or "").strip()
    if not reason or reason in ("Not started", "Connected", "Connected (TCP)"):
        reason = "The mesh did not answer."
    return {"hint": f"Mesh not connected: {reason}", "lora": None}


def close_engine(engine):
    """Run from a worker, never the Qt event thread."""
    if engine is not None:
        try:
            engine.close()
        except Exception:
            pass


def make_switch():
    from ops_agent.meshcore_engine import MeshSwitch
    return MeshSwitch()


def start_engine(rail, engine=None, switch=None, meshcore=False):
    """Try one connection in a worker, retaining an unsuccessful engine for its own retries.

    ``lora`` remains None unless connected; ``_engine`` is private hub state, never handed to a tab.
    With ``meshcore`` the radio goes to MeshCore through ``switch`` (a MeshSwitch); otherwise, if MeshCore had it,
    it is handed back to Meshtastic first, and then the Meshtastic path runs as before.
    """
    result = {"hint": "", "lora": None}
    try:
        if engine is not None and getattr(engine, "mesh", "") != ("meshcore" if meshcore else ""):
            close_engine(engine)              # the choice changed since this engine was made
            engine = None
        if engine is None and meshcore:
            engine = meshcore_link.MeshCoreLink(switch)
        elif engine is None:
            meshcore_link.prepare_meshtastic(switch)
            result["hint"] = meshcore_link.outside_owner_hint(meshcore_link.radio_owner())
            if result["hint"]:
                return result                 # the radio is someone else's: do not offer to start meshtasticd
            from ops_agent import bootstrap
            ok = bootstrap._ensure_meshtastic_import()
            bootstrap._apply_default_meshtastic_tcp({"LORA": True})
            active = subprocess.run(["systemctl", "is-active", "meshtasticd"], text=True,
                                    capture_output=True, timeout=5).stdout.strip() == "active"
            result["hint"] = lora_panel.hint(ok, active, rail)
            if result["hint"]:
                return result
            from ops_agent.lora import LoRa
            engine = LoRa()
        engine.connect()
        result = engine_result(engine)
    except Exception as e:
        result["hint"] = f"LoRa engine unavailable: {e}"
    result["_engine"] = engine
    return result


def kit_transmit(engine, texts, channel_index, silenced=None):
    """Send kit alerts (#487) on one engine, from a worker. Each text is checked again just before it goes:
    nothing is sent while radio silence is on, on MeshCore, or on a channel that is not private. Returns how
    many were handed to the radio."""
    from ops_agent import txguard
    silenced = silenced or txguard.radio_silenced
    sent = 0
    for text in texts:
        if engine is None or not getattr(engine, "active", False) or getattr(engine, "mesh", "") == "meshcore":
            break
        if silenced():
            break
        try:
            token = engine.connection_token()
            if token is None or kit_alerts.channel_refusal(engine.snapshot(), channel_index) or silenced():
                break
            if engine.send_message(text, channel_index=channel_index, want_ack=False, _expected_connection=token):
                sent += 1
        except Exception:
            break
    return sent


def _private_notice_channel(connection, index):
    """Compare the local channel across confirmation. Never display, log or persist key material."""
    from ops_agent import lora
    channels = connection[1].localNode.channels
    if kit_alerts.channel_refusal({"configured_channels": lora.configured_channels(channels)}, index):
        return None
    matches = [c for c in channels if c.index == index]
    if len(matches) != 1 or matches[0].role not in (1, 2):
        return None
    settings = matches[0].settings
    if (lora.channel_key_kind(settings) != lora.KEY_PRIVATE
            or settings.uplink_enabled is not False or settings.downlink_enabled is not False):
        return None
    return (settings.name, bytes(settings.psk), matches[0].role)


def silence_notice(hub, engine, cfg, allowed, confirm, done):
    """One immediate attempt on the connection the user confirms. Never acquire, queue or retry."""
    from ops_agent import txguard
    refused = "Notice blocked. Check sending, the private kit channel and radio silence."
    if (not cfg.get("enabled") or not cfg["sources"].get("silence")
            or engine is None or getattr(engine, "mesh", "") == "meshcore"):
        return refused
    index = cfg["channel_index"]
    saved = hub.kit_cfg  # the panel and hub load separate copies on startup
    try:
        token = engine.connection_token()
        original = _private_notice_channel(token, index) if token else None
    except Exception:
        return refused

    def ready():
        try:
            return (allowed() and hub.engine is engine and hub._usable and hub.wanted()
                    and hub.kit_cfg is saved and saved == cfg and cfg["enabled"] and cfg["channel_index"] == index
                    and cfg["sources"]["silence"] and engine.connection_token() == token
                    and _private_notice_channel(token, index) == original and not txguard.radio_silenced())
        except Exception:
            return False

    if not original or hub._kit_busy or hub.kit_queue or not ready():
        return refused
    text = kit_alerts.format_message(kit_alerts.PLANNED)
    if confirm(index, text) is not True:
        return "Notice cancelled."
    if hub._kit_busy or hub.kit_queue or not ready():
        return refused
    if not kit_alerts.should_send(cfg, kit_alerts.PLANNED, hub.kit_state):
        return "Notice blocked by the kit alert repeat or rate limit."
    deadline = time.monotonic() + 1.0

    def current():
        return ready() and time.monotonic() < deadline

    def work():
        ok = False
        try:
            if current():
                ok = engine.send_message(text, channel_index=index, want_ack=False,
                                         _expected_connection=token, _before_send=current)
        except Exception:
            pass  # unknown handoff, never try again
        finally:
            hub.signals.kit_done.emit()
            done(ok)

    hub._kit_busy = True
    try:
        threading.Thread(target=work, daemon=True).start()
    except RuntimeError:
        hub._kit_busy = False
        return "Could not start the notice."
    return ""


def build_hub(win):
    from PyQt6.QtCore import QObject, QTimer, pyqtSignal

    class Signals(QObject):
        ready = pyqtSignal(object)
        kit_done = pyqtSignal()

    class Hub:
        def __init__(self):
            self.engine, self.starting = None, False
            self.users = {}
            self.seen, self.known = None, set()
            self.next_try = 0.0
            self.last_nodes = 0.0
            self.poll_failures = self.start_failures = 0
            self._usable = False
            self._generation = 0
            self._job = None
            self._job_generation = -1
            self.switch = None               # the MeshSwitch, made on first use in a worker
            self.signals = Signals()
            self.signals.ready.connect(self.on_ready)
            self.signals.kit_done.connect(self._kit_finished)
            self.timer = QTimer()
            self.timer.timeout.connect(self.poll)
            # kit alerts (#487): opt in, set in the LoRa tab
            self.kit_cfg = kit_alerts.load()
            self.kit_state = kit_alerts.State()
            self.kit_queue, self._kit_busy = [], False
            listeners = getattr(win.notifier, "listeners", None)
            if isinstance(listeners, list):
                listeners.append(self.kit_listener)

        # ---- kit alerts (#487)
        def kit_listener(self, entry):
            """A notification was shown: pass it to the other kits when kit alerts allow it."""
            if entry.get("source") != "silence" and kit_alerts.should_send(self.kit_cfg, entry, self.kit_state):
                self.kit_send(kit_alerts.format_message(entry))

        def kit_send(self, text):
            if not self.kit_cfg.get("enabled") or not self.rail_on():
                return False
            self.kit_queue = (self.kit_queue + [text])[-5:]
            if "kit" not in self.users:
                self.acquire("kit", self._kit_ready)
                QTimer.singleShot(KIT_WAIT_MS, self._kit_give_up)
            return True

        def _kit_ready(self, result):
            if "kit" not in self.users or self._kit_busy:
                return
            engine = result.get("lora")
            if engine is None:
                if not self.wanted():
                    self.kit_queue = []
                    self.release("kit")
                return                       # still connecting: the next callback brings the engine
            texts, self.kit_queue = self.kit_queue, []
            if not texts:
                self.release("kit")
                return
            self._kit_busy = True
            cfg = self.kit_cfg
            channel = cfg.get("channel_index")
            from ops_agent import txguard

            def blocked():
                return (not cfg.get("enabled") or cfg is not self.kit_cfg or engine is not self.engine
                        or txguard.radio_silenced())

            def work():
                try:
                    kit_transmit(engine, texts, channel, silenced=blocked)
                finally:
                    self.signals.kit_done.emit()
            threading.Thread(target=work, daemon=True).start()

        def _kit_finished(self):
            self._kit_busy = False
            if "kit" not in self.users:
                return
            if self.kit_queue and self._usable and self.engine is not None:
                self._kit_ready({"lora": self.engine})
            elif not self.kit_queue:
                self.release("kit")

        def _kit_give_up(self):
            if "kit" in self.users and not self._kit_busy:
                self.kit_queue = []
                self.release("kit")

        def rail_on(self):
            return ((win.snap or {}).get("rails") or {}).get("LORA") == "on"

        def wanted(self):
            from ops_agent import handoff
            if not handoff.radio_available("LORA"):
                return False
            cfg = win.notifier.cfg
            return self.rail_on() and (bool(self.users) or bool(cfg.get("mesh") or cfg.get("nodes")))

        def _tell_users(self, result):
            public = {"hint": result.get("hint", ""), "lora": result.get("lora")}
            for cb in list(self.users.values()):
                cb(public)

        def _launch(self, kind, channel_url=None, connection=None, callback=None):
            # One hub job includes connection setup and polling. A blocked poll cannot pile up workers.
            if self._job is not None:
                return
            token, generation, engine = object(), self._generation, self.engine
            self._job = token
            self._job_generation = generation
            self.starting = kind == "connect"
            refresh = not self.users and time.time() - self.last_nodes > 30
            if refresh:
                self.last_nodes = time.time()

            meshcore = meshcore_link.use_meshcore(win)

            def work():
                result = {"_engine": engine}
                try:
                    if kind == "connect":
                        if self.switch is None and meshcore:
                            self.switch = make_switch()
                        if meshcore or self.switch is not None:
                            result = start_engine("on", engine, self.switch, meshcore)
                        else:                # MeshCore never chosen: exactly the old path
                            result = start_engine("on", engine)
                    elif kind == "channels":
                        try:
                            result["_channel_url"] = channel_operation(engine, connection, channel_url)
                        except (Exception, SystemExit):
                            result["_channel_failed"] = True
                        result["_channel_callback"] = callback
                    else:
                        if kind == "drop":
                            engine._on_lost()
                        elif refresh:
                            engine.refresh_nodes()
                        result.update(engine_result(engine))
                    current = result.get("_engine")
                    if kind != "channels" and current is not None and getattr(current, "active", False):
                        result["_snapshot"] = current.snapshot()
                except Exception as exc:
                    result["_error"] = str(exc)
                result.update(_token=token, _generation=generation, _kind=kind)
                self.signals.ready.emit(result)

            threading.Thread(target=work, daemon=True).start()

        def share_channels(self, engine, connection, callback, url=None):
            if (self._job is not None or self.engine is not engine or not self._usable
                    or getattr(engine, "mesh", "") == "meshcore" or not self.wanted()):
                return False
            self._launch("channels", url, connection, callback)
            return True

        def sync(self):
            """Keep the same engine and its selected radio while anything still wants the mesh."""
            if not self.wanted():
                if (self.engine is not None or self.timer.isActive() or
                        (self._job is not None and self._job_generation == self._generation)):
                    self.stop()
                return
            if not self.timer.isActive():
                self.timer.start(POLL_MS)    # failed initial attempts also need a timer to retry
            if self._job is not None:
                return
            engine = self.engine
            if engine is not None and getattr(engine, "active", False):
                return
            due = getattr(engine, "next_connect_time", self.next_try) if engine is not None else self.next_try
            if time.time() >= due:
                self._launch("connect")

        def acquire(self, who, callback):
            self.users[who] = callback
            if self.engine is not None and getattr(self.engine, "active", False) and self._usable:
                generation, engine = self._generation, self.engine
                def ready():
                    if (generation == self._generation and self.users.get(who) is callback
                            and self.engine is engine and getattr(engine, "active", False)):
                        callback({"hint": "", "lora": engine})
                QTimer.singleShot(0, ready)
            else:
                self.sync()
                if not self.starting:
                    callback(engine_result(self.engine) if self.rail_on() else
                             {"hint": lora_panel.hint(True, True, "off"), "lora": None})

        def release(self, who):
            self.users.pop(who, None)
            self.sync()

        def on_ready(self, result):
            if result.get("_token") is not self._job:
                return
            self._job = None
            self.starting = False
            engine = result.get("_engine")
            if result.get("_kind") == "channels":
                current = result.get("_generation") == self._generation and self.wanted()
                callback = result.get("_channel_callback")
                if callback is not None:
                    callback(bool(current and not result.get("_channel_failed")),
                             result.get("_channel_url") if current else None)
                self.sync()
                return
            if result.get("_generation") != self._generation or not self.wanted():
                if engine is not None and engine is not self.engine:
                    threading.Thread(target=lambda: close_engine(engine), daemon=True).start()
                if self.timer.isActive():
                    self.sync()
                return
            if result.get("_error"):
                if engine is not None:
                    self.engine = engine
                else:
                    from ops_agent.lora import reconnect_delay
                    self.start_failures += 1
                    self.next_try = time.time() + reconnect_delay(self.start_failures)
                if result.get("_kind") == "connect":
                    self._tell_users({"hint": f"Mesh not connected: {result['_error']}", "lora": None})
                self.poll_failures += 1
                if self.poll_failures >= POLL_FAILURES_BEFORE_DROP and self.engine is not None:
                    self.poll_failures = 0
                    self._usable = False
                    self._tell_users({"hint": "The mesh connection was lost. Reconnecting...", "lora": None})
                    self._launch("drop")
                return
            self.poll_failures = 0
            previous = self.engine
            self.engine = engine
            if engine is None:
                from ops_agent.lora import reconnect_delay
                self.start_failures += 1
                self.next_try = time.time() + reconnect_delay(self.start_failures)
                self._tell_users(result)
                return
            self.start_failures = 0
            usable = bool(getattr(engine, "active", False))
            if usable:
                snapshot = result.get("_snapshot") or {}
                if previous is not engine or self.seen is None:
                    self.seen = None
                    self.known = set(str(k) for k in (snapshot.get("node_info") or {}))
                was_usable, self._usable = self._usable, True
                if not was_usable:
                    self._tell_users({"hint": "", "lora": engine})
                if result.get("_kind") == "poll":
                    kit = []
                    if self.kit_cfg.get("enabled") and not kit_alerts.channel_refusal(
                            snapshot, self.kit_cfg["channel_index"]):
                        kit = kit_alerts.incoming(snapshot.get("activities"), self.seen, self.kit_cfg)
                    events, self.seen = notify.mesh_events(snapshot.get("activities"), self.seen, self.known)
                    told = getattr(self, "_mesh_told", None)
                    if told is None:
                        told = self._mesh_told = {}          # (source, title, body) -> last notify time
                    now_mesh = time.time()
                    heard = {summary for summary, _ in kit}
                    events = [e for e in events if not (e[0] == "mesh" and e[2] in heard)]
                    events += [notice for _, notice in kit]
                    for source, title, body, level in events:
                        if mesh_should_tell(told, (source, title, body), now_mesh):
                            win.notifier.add(source, title, body, level)
            else:
                self._usable = False
                self._tell_users(engine_result(engine))

        def stop(self, hint=""):
            """Invalidate pending results immediately; close the detached engine outside the Qt thread."""
            self.kit_queue = []
            self._generation += 1
            engine, self.engine = self.engine, None
            self._usable = False
            self.timer.stop()
            self.seen, self.known = None, set()
            self.next_try = 0.0
            self.start_failures = 0
            if engine is not None:
                threading.Thread(target=lambda: close_engine(engine), daemon=True).start()
            self._tell_users({"hint": hint, "lora": None})

        def restart(self):
            """The mesh choice changed: drop the engine now and connect again with the new one if still wanted."""
            self.stop()
            self.sync()

        def owner(self):
            """Which mesh holds the radio, as far as this app knows, without asking systemd on the Qt thread."""
            engine = self.engine
            if self.switch is not None and self.switch.mesh == "meshcore":
                return "meshcore"
            if engine is not None and getattr(engine, "active", False):
                return getattr(engine, "mesh", "") or "meshtastic"
            return "off"

        def poll(self):
            if not self.wanted():
                self.sync()
                return
            engine = self.engine
            if engine is None or not getattr(engine, "active", False):
                if self._usable:
                    self._usable = False
                    self._tell_users({"hint": "The mesh connection was lost. Reconnecting...", "lora": None})
                self.sync()
            else:
                self._launch("poll")

    return Hub()
