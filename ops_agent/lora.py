import collections
import copy
import inspect
import math
import os
import queue
import subprocess
import threading
import time
from datetime import datetime

from . import bootstrap, companions, handoff
from .power import debug, log
from . import delivery, geo, nodeid

PROXIMITY_RADII_KM = (0.25, 0.5, 1.0, 2.0, 5.0, 10.0)


def _pubsub():
    """The publish and subscribe bus the Meshtastic library announces packets and connection changes on, or
    None when it is not installed. A function of its own so a test can put a stand-in in its place."""
    try:
        from pubsub import pub
        return pub
    except Exception:
        return None


SERIAL_CANDIDATES = ("/dev/ttyACM0", "/dev/ttyUSB0", "/dev/ttyACM1", "/dev/ttyUSB1")

# USB chips that Meshtastic boards actually use, as (vendor id, product id or None for any, name). A serial port
# whose USB identity is not one of these is never opened: it may be a GPS, a Flipper, a modem or anything else.
MESHTASTIC_USB_CHIPS = (
    ("303a", None, "Espressif USB (ESP32-S3/C3)"),
    ("10c4", "ea60", "Silicon Labs CP210x"),
    ("1a86", None, "WCH CH340/CH9102"),
    ("239a", None, "Adafruit nRF52"),
    ("2e8a", None, "Raspberry Pi RP2040"),
)


def usb_chip(identity):
    """The name of the Meshtastic chip a (vendor, product) identity is, or None when it is not one of them."""
    if not identity:
        return None
    vid, pid = (str(x or "").lower() for x in identity)
    for chip_vid, chip_pid, name in MESHTASTIC_USB_CHIPS:
        if vid == chip_vid and (chip_pid is None or pid == chip_pid):
            return name
    return None


def _sysfs_usb_identity(device):
    """(vendor, product) for a tty from /sys/class/tty/<name>/device: the USB device is that directory's parent
    (ttyACM) or grandparent (ttyUSB), the first one up the tree with an idVendor file."""
    here = os.path.realpath(os.path.join("/sys/class/tty", os.path.basename(device), "device"))
    for _ in range(4):
        try:
            with open(os.path.join(here, "idVendor")) as v, open(os.path.join(here, "idProduct")) as p:
                return v.read().strip().lower(), p.read().strip().lower()
        except OSError:
            here = os.path.dirname(here)
    return None


def usb_identity(device):
    """(vendor id, product id) as four hex digits each for a serial device, or None when it cannot be read. pyserial's
    port list when the library is there, otherwise sysfs. A function of its own so a test can put a stand-in in its
    place."""
    try:
        from serial.tools import list_ports
        for port in list_ports.comports():
            if port.device == device and port.vid is not None:
                return f"{port.vid:04x}", f"{(port.pid or 0):04x}"
    except Exception:
        pass
    return _sysfs_usb_identity(device)


def choose_serial_port(devices, identify):
    """(the port to open or None, the reason in words). Only a port whose USB identity is a chip Meshtastic boards
    use qualifies; the first such port is chosen. Nothing is left to the library's auto-detection."""
    notes = []
    for device in devices:
        short = device.split("/")[-1]
        try:
            identity = identify(device)
        except Exception:
            identity = None
        if not identity:
            notes.append(f"{short}: USB identity unknown")
            continue
        label = f"{identity[0]}:{identity[1]}"
        chip = usb_chip(identity)
        if chip:
            return device, f"{short} is a {chip} ({label})"
        notes.append(f"{short} ({label}) is not a chip Meshtastic boards use")
    if not notes:
        return None, "No USB serial devices found"
    return None, "No Meshtastic radio on USB serial: " + "; ".join(notes)


CHANNEL_DISABLED, CHANNEL_PRIMARY = 0, 1          # the library's Channel.Role values (SECONDARY is 2)


DEFAULT_PSK = b"\x01"           # the library's shorthand for Meshtastic's well-known default key
KEY_NONE, KEY_DEFAULT, KEY_PUBLIC_VARIANT, KEY_PRIVATE, KEY_UNKNOWN = (
    "none", "default", "public_variant", "private", "unknown")


def channel_key_kind(settings, primary=False, modem_preset=None):
    """What kind of key a channel uses, from the library's channel settings (Channel.settings): "none" (not
    encrypted), "default" (Meshtastic's public default key), "public_variant" (a simple variant of that public key),
    "private" (a real key someone chose) or "unknown" (anything else, or no key information).

    Assumption, from the library's protobuf and not checked on a radio: `psk` is bytes. An empty psk means no
    encryption at all, and so does the single byte 0; a single byte 1 stands for the default key (the key everyone with Meshtastic has); every other
    single byte (2 to 255) is that same key with its last byte moved on by that much, so just as public (a radio
    seen with the byte 73 is why this is not only 2 to 10); 16 or 32 bytes are a real key.
    When the settings carry no psk, a primary channel with an empty name on the LongFast preset is the
    out-of-the-box channel and so counts as the default. Nothing else is guessed."""
    if settings is None:
        return KEY_UNKNOWN
    psk = getattr(settings, "psk", None)
    if psk is not None:
        if isinstance(psk, int):                # bytes(n) is n zero bytes, not a key: it cannot be told
            return KEY_UNKNOWN
        try:
            key = bytes(psk)
        except (TypeError, ValueError):
            return KEY_UNKNOWN
        if not key or key == b"\x00":           # no key, or the single byte 0, which Meshtastic defines as "no crypto"
            return KEY_NONE
        if key == DEFAULT_PSK:
            return KEY_DEFAULT
        if len(key) == 1:                       # 2 to 255: the public default key with its last byte moved on
            return KEY_PUBLIC_VARIANT
        if len(key) in (16, 32):
            return KEY_PRIVATE
        return KEY_UNKNOWN
    name = getattr(settings, "name", None)
    if primary and name is not None and not str(name).strip() and modem_preset == "LongFast":
        return KEY_DEFAULT
    return KEY_UNKNOWN


def configured_channels(channels, modem_preset=None):
    """The channels set up on the radio, from the library's channel objects (interface.localNode.channels): a list
    of {"index", "name", "primary"}, the primary first and then by index, disabled ones left out. The primary's name
    may be empty, which means the radio's default. None when there is nothing usable, so the caller can fall back
    to the channels heard lately. Only reads the objects: the radio's configuration is never changed."""
    try:
        items = list(channels or [])
    except TypeError:
        return None
    found = []
    for ch in items:
        try:
            role = int(getattr(ch, "role", CHANNEL_DISABLED) or 0)
            index = int(getattr(ch, "index", 0) or 0)
        except (TypeError, ValueError):
            continue
        if role == CHANNEL_DISABLED:
            continue
        settings = getattr(ch, "settings", None)
        name = getattr(settings, "name", "") or ""
        found.append({"index": index, "name": str(name).strip(), "primary": role == CHANNEL_PRIMARY,
                      "key": channel_key_kind(settings, role == CHANNEL_PRIMARY, modem_preset),
                      # whether the radio is set to pass this channel to and from an internet (MQTT) server
                      "uplink": bool(getattr(settings, "uplink_enabled", False)),
                      "downlink": bool(getattr(settings, "downlink_enabled", False))})
    found.sort(key=lambda c: (not c["primary"], c["index"]))
    return found or None


# The library's LoRa modem presets (Config.LoRaConfig.ModemPreset) by number, written as the radio names a primary
# channel whose own name is empty. An assumption from the library's protobuf, not checked against a radio.
MODEM_PRESETS = ("LongFast", "LongSlow", "VeryLongSlow", "MediumSlow", "MediumFast", "ShortSlow", "ShortFast",
                 "LongModerate", "ShortTurbo")


def modem_preset_name(lora_config):
    """The preset the radio is set to ("LongFast"), from the library's LoRa config (interface.localNode.localConfig
    .lora), or None when it is not using a preset or the config is not available. Only reads it."""
    if lora_config is None or not getattr(lora_config, "use_preset", False):
        return None
    try:
        number = int(getattr(lora_config, "modem_preset", 0) or 0)
    except (TypeError, ValueError):
        return None
    return MODEM_PRESETS[number] if 0 <= number < len(MODEM_PRESETS) else None


SERIES_LIMIT = 60                   # readings kept per node and per figure, in memory only


def append_reading(series, when, value, limit=SERIES_LIMIT):
    """A node's short history of one figure with a new reading added: a list of (time, value), oldest first, at
    most `limit` long. A missing or unusable reading (None, not a number, not finite) changes nothing; a reading
    that arrives out of order goes in its place by time; a second reading at the same time replaces the first."""
    points = [p for p in (series or []) if isinstance(p, (list, tuple)) and len(p) == 2]
    try:
        when, value = float(when), float(value)
    except (TypeError, ValueError):
        return points[-limit:] if limit > 0 else []
    if not (math.isfinite(when) and math.isfinite(value)):
        return points[-limit:] if limit > 0 else []
    points = [p for p in points if p[0] != when] + [(when, value)]
    points.sort(key=lambda p: p[0])
    return points[-limit:] if limit > 0 else []


def explain_tcp_failure(exc, host, port):
    """A short, useful status line for a failed Meshtastic TCP connection."""
    local = host in ("localhost", "127.0.0.1", "::1")
    if isinstance(exc, ConnectionRefusedError) or "refused" in str(exc).lower():
        if local:
            return ("meshtasticd is not running. Turn the LORA rail on, then: "
                    "sudo systemctl start meshtasticd")
        return f"Nothing is listening on {host}:{port}"
    if isinstance(exc, (TimeoutError, OSError)) and "timed out" in str(exc).lower():
        return f"Timed out reaching {host}:{port}"
    return str(exc)[:50]


RECONNECT_BASE_SECONDS = 2.0        # the wait before the first reconnect attempt
RECONNECT_CAP_SECONDS = 30.0        # the longest we ever wait between attempts
CONNECT_WAIT_SECONDS = 10.0         # caller deadline; a stuck library call keeps its sole attempt slot
CLEANUP_WAIT_SECONDS = 0.1          # wait briefly for ordinary cleanup, never indefinitely


def reconnect_delay(attempt, base=RECONNECT_BASE_SECONDS, cap=RECONNECT_CAP_SECONDS):
    """Seconds to wait before reconnect attempt `attempt` (1 is the first after a drop).

    The wait doubles each failed attempt and is capped, so a radio that will not answer is retried
    steadily rather than in a tight spin. Attempt 0 (a first connection) waits nothing.
    """
    if attempt <= 0:
        return 0.0
    delay = min(cap, base)
    if delay <= 0:
        return delay
    for _ in range(attempt - 1):
        if delay >= cap:
            break
        delay = min(cap, delay * 2)
    return delay


def sendtext_params(send_text):
    """What interface.sendText() will accept: (the set of its parameter names, whether it takes **kwargs). The
    reflection is pulled out of send_message so the decision that uses it can be tested with a plain function.
    None when the signature cannot be read, which the caller treats as the modern library."""
    try:
        sig = inspect.signature(send_text)
    except (TypeError, ValueError):
        return None
    names = set(sig.parameters)
    var_kw = any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values())
    return names, var_kw


def sendtext_call(params, channel, want_ack):
    """Work out the single sendText() call to make: (kwargs, whether an acknowledgement will really be asked for,
    error or None). The whole point is that it is decided up front, from the library's actual signature, so a send
    is never repeated to cope with a wrong guess at the API. An error means the request cannot be honoured and
    nothing must be sent: a channel the installed library cannot select is reported plainly rather than silently
    sent on channel 0. An acknowledgement the library cannot ask for is dropped (the text still goes), since the
    message itself is the point and wantAck only adds mesh retries."""
    if params is None:
        names, var_kw = set(), True                 # signature unknown: assume the modern keyword API
    else:
        names, var_kw = params
    supports_channel = var_kw or "channelIndex" in names
    supports_ack = var_kw or "wantAck" in names
    kwargs = {}
    if channel:
        if not supports_channel:
            return None, False, f"channel {channel} not supported by this Meshtastic version"
        kwargs["channelIndex"] = channel
    elif supports_channel:
        kwargs["channelIndex"] = 0
    effective_ack = bool(want_ack)
    if want_ack:
        if supports_ack:
            kwargs["wantAck"] = True
        else:
            effective_ack = False
    return kwargs, effective_ack, None


# ---- bounds on what is kept from the radio (issue #257): node metadata, histories and series cannot grow
# without limit, and a single packet cannot carry an unbounded amount of text into memory.
MAX_NODES = 250                     # the most nodes kept at once; the least recently heard are evicted past this
NODE_TTL_SECONDS = 24 * 3600        # a node not heard here for this long is dropped (measured on the monotonic clock)
MAX_TEXT_LENGTH = 800               # a received or sent message is kept at most this long; the rest is dropped


class LoRa:
    ACTIVE_CHANNEL_WINDOW_SECONDS = 1800

    def __init__(self):
        self.lock = threading.RLock()
        self.persist_callback = None
        self.active = False
        self.interface = None
        self.messages = []
        self.max_messages = 20
        self.activities = []
        self.max_activities = 40
        # Chat (text messages and check-ins) is also kept on its own, so a burst of telemetry or position
        # packets cannot push it out of `activities`. Memory only: nothing here is written to disk.
        self.chat = []
        self.max_chat = 300
        self.node_info = {}
        self.node_history = {}
        self.node_series = {}               # node -> {"battery": [(time, %)], "snr": [(time, dB)]}, as heard here
        # When this node was last heard from, on the monotonic clock, so the oldest can be evicted and long-silent
        # ones dropped without trusting a node's own (possibly wrong, possibly jumped) idea of the time. Only nodes
        # actually heard here get an entry, so state put in by a test or restored from disk is never aged out.
        self._node_seen = {}
        self.nodes_evicted = 0              # how many nodes have been dropped for age or to stay under the cap
        self.packets_rejected = 0           # how many incoming packets were dropped as malformed or oversized
        self.max_track_points = 8
        self.recent_alerts = []
        self.max_alerts = 6
        self.recent_checkins = []
        self.max_checkins = 6
        self.channel_activity = {}
        self.configured_channels = None     # the radio's own channel list, when the connection gives it
        self.modem_preset = None            # the radio's preset name ("LongFast"), when the connection gives it
        self.mqtt_enabled = None            # whether the radio's own MQTT module is switched on, when it says
        self.selected_channel = 0
        self.auto_follow_channel = False
        self.channel_locked = False
        self.proximity_radius_km = 1.0
        self.proximity_state = {}
        self.connecting = False
        self.connection_status = "Not started"
        # Connection lifecycle. A generation is bumped every time a connection is torn down, so a callback or a
        # connect result left over from an old attempt can be recognised and ignored. The chosen device is kept
        # so a reconnect goes back to the same radio instead of re-scanning, and the backoff spaces out retries.
        self._generation = 0
        self._conn_generation = -1
        self._closed = False
        self._transport = None
        self._attempt_thread = None
        self._cleanup_thread = None
        self._cleanup_queue = collections.deque()
        self._listeners = ()
        self.device = None
        self.reconnect_attempt = 0
        self.next_connect_time = 0.0
        self.last_rx_time = None
        self.last_rx_summary = None
        self.last_tx_time = None
        self.last_tx_status = None
        self.last_tx_ok = None
        self.conflict_processes = []
        self._bus = None                    # the bus this is subscribed on, while it is
        self._seen_packets = collections.deque(maxlen=200)
        self.deliveries = {}                # packet id -> the delivery record of a sent message still awaiting an answer
        # answers that came before send_message() had registered the message they answer (the library's reader
        # thread can publish one while sendText() is still returning): packet id -> reason, the newest few only
        self._early_answers = collections.OrderedDict()
        # request ids of our own messages the routing listener has just answered: the bus also hands the same
        # routing packet to the "meshtastic.receive" listener, which must then leave it out of Activity
        self._answered = collections.deque(maxlen=50)

        if not bootstrap.MESHTASTIC_AVAILABLE:
            debug("LoRa: meshtastic library not available")
            log("LoRa: Install with 'pip3 install meshtastic'")
            self.connection_status = "Library not installed"

        handoff.register_radio("LORA", self)

    def _persist_state(self):
        callback = self.persist_callback
        if callable(callback):
            try:
                callback()
            except Exception as e:
                debug(f"LoRa: persist callback failed: {e}")

    def held_readings(self, *, include_nodes=True):
        """Copy the observations without advancing delivery state or reading the serial interface."""
        with self.lock:
            return {
                "active": self.active, "connection_status": self.connection_status,
                "last_rx_time": self.last_rx_time, "self_id": self._own_id_locked(),
                "last_tx_time": self.last_tx_time if self.last_tx_ok else None,
                "node_info": copy.deepcopy(self.node_info) if include_nodes else {},
                "recent_alerts": copy.deepcopy(self.recent_alerts),
            }

    def snapshot(self):
        with self.lock:
            self._update_deliveries_locked(time.monotonic())
            self_id = self._own_id_locked()
            selected_channel, best_channel, active_channels = self._effective_selected_channel_locked()
            return {
                "active": self.active,
                "connecting": self.connecting,
                "connection_status": self.connection_status,
                "reconnect_attempt": self.reconnect_attempt,
                "next_connect_time": self.next_connect_time,
                "lifecycle_busy": self._attempt_thread is not None or self._cleanup_thread is not None,
                "messages": copy.deepcopy(self.messages),
                "activities": copy.deepcopy(self.activities),
                "chat": copy.deepcopy(self.chat),
                "node_info": copy.deepcopy(self.node_info),
                "node_history": copy.deepcopy(self.node_history),
                "node_series": copy.deepcopy(self.node_series),
                "recent_alerts": copy.deepcopy(self.recent_alerts),
                "recent_checkins": copy.deepcopy(self.recent_checkins),
                "channel_activity": copy.deepcopy(self.channel_activity),
                "configured_channels": copy.deepcopy(self.configured_channels),
                "modem_preset": self.modem_preset,
                "mqtt_enabled": self.mqtt_enabled,
                "active_channels": active_channels,
                "selected_channel": selected_channel,
                "best_channel": best_channel,
                "auto_follow_channel": self.auto_follow_channel,
                "channel_locked": self.channel_locked,
                "proximity_radius_km": self.proximity_radius_km,
                "last_rx_time": self.last_rx_time,
                "last_rx_summary": self.last_rx_summary,
                "last_tx_time": self.last_tx_time,
                "last_tx_status": self.last_tx_status,
                "last_tx_ok": self.last_tx_ok,
                "conflict_processes": copy.deepcopy(self.conflict_processes),
                "self_id": self_id,
                # what the memory bounds have done, for the panel and the tests (issue #257)
                "limits": {"nodes": len(self.node_info), "evicted": self.nodes_evicted,
                           "rejected": self.packets_rejected},
            }

    def _own_id_locked(self):
        """This radio's own node, written the way the node list writes its nodes ("!xxxxxxxx"), or None. The
        library gives it as a number; left as a number it never matched a name in the list, so the app did
        not know which node was its own."""
        iface = self.interface
        if not iface:
            return None
        number = getattr(getattr(iface, "myInfo", None), "my_node_num", None)
        for attr in ("localNode", "myNode"):
            if number is None:
                number = getattr(getattr(iface, attr, None), "nodeNum", None)
        return nodeid.canonical(number)

    # ---- hearing from the radio
    # The library publishes every packet, and the loss of the connection, on a bus (pubsub). It used to offer a
    # hook on the connection object as well, and this code set that; the library on a uConsole today has no such
    # hook, so nothing was ever received: connected, a node list, and no messages.
    def _listen(self):
        """Subscribe with callbacks bound to this exact interface and generation.

        Bus calls run outside the state lock. A subscription completing after teardown removes itself;
        its captured generation makes a callback harmless even when the library supplies no interface.
        """
        with self.lock:
            iface, gen = self.interface, self._generation
            if (not self.active and not self.connecting) or iface is None or self._closed:
                return False
            if self._listeners and self._conn_generation == gen:
                return self._bus is not None

        def receive(packet, interface=None):
            self._on_receive(packet, interface, _generation=gen, _interface=iface)

        def routing(packet, interface=None):
            self._on_routing(packet, interface, _generation=gen, _interface=iface)

        def lost(interface=None):
            self._on_lost(interface, _generation=gen, _interface=iface)

        listeners = ((receive, "meshtastic.receive"),
                     (routing, "meshtastic.receive.routing"),
                     (lost, "meshtastic.connection.lost"))
        bus = _pubsub()
        with self.lock:
            if gen != self._generation or self.interface is not iface or self._closed:
                return False
            self._conn_generation = gen
            self._bus = bus
            self._listeners = listeners
        try:
            if bus is None:
                if hasattr(iface, "messageReceived"):
                    iface.messageReceived = receive
                return False
            for listener, topic in listeners:
                bus.subscribe(listener, topic)
                with self.lock:
                    stale = gen != self._generation or self.interface is not iface or self._closed
                if stale:
                    self._unsubscribe(bus, listeners)
                    return False
            return True
        except Exception:
            self._unsubscribe(bus, listeners)
            raise

    def _stop_listening(self):
        with self.lock:
            bus, self._bus = self._bus, None
            listeners, self._listeners = self._listeners, ()
        self._cleanup(None, bus, listeners)

    def _unsubscribe(self, bus, listeners):
        """Remove only the captured connection's listeners, never a replacement's callbacks."""
        if bus is None:
            return
        for listener, topic in listeners:
            try:
                bus.unsubscribe(listener, topic)
            except Exception as e:
                debug(f"LoRa: unsubscribe failed: {e}")

    def _cleanup(self, iface, bus, listeners):
        """Queue detached resources on one cleanup worker; return within the caller deadline.

        No new connection starts while cleanup remains blocked. Together with the single attempt slot this
        bounds retained resources to the detached connection and, at most, one late constructor result.
        """
        if iface is None and bus is None:
            return
        done = threading.Event()
        with self.lock:
            self._cleanup_queue.append((iface, bus, listeners, done))
            if self._cleanup_thread is None:
                self._cleanup_thread = threading.Thread(target=self._run_cleanup, name="lora-cleanup", daemon=True)
                self._cleanup_thread.start()
        done.wait(CLEANUP_WAIT_SECONDS)

    def _run_cleanup(self):
        while True:
            with self.lock:
                if not self._cleanup_queue:
                    self._cleanup_thread = None
                    return
                iface, bus, listeners, done = self._cleanup_queue.popleft()
            try:
                self._unsubscribe(bus, listeners)
                self._close_interface(iface)
            finally:
                done.set()

    def _close_interface(self, iface):
        """Close a radio interface on its lifecycle worker, OUTSIDE the state lock."""
        if iface is not None:
            try:
                iface.close()
            except Exception as e:
                debug(f"LoRa: close failed: {e}")

    def _drop_connection_locked(self):
        """Forget the current interface and bus and bump the generation so anything still in flight for this
        connection is ignored. Must hold the lock. Returns (interface, bus, listeners) for the caller to close and
        unsubscribe OUTSIDE the lock, so a slow radio cannot block a snapshot or shutdown."""
        iface, self.interface = self.interface, None
        bus, self._bus = self._bus, None
        listeners, self._listeners = self._listeners, ()
        self.active = False
        self._generation += 1
        # Delivery tracking belongs to the connection that was torn down: a packet id is only unique within one
        # connection, so an answer on the next connection must not land on a message from this one. Forget both
        # the messages still awaiting an answer and the early answers none of them claimed (issue #256).
        self.deliveries.clear()
        self._early_answers.clear()
        return iface, bus, listeners

    def _schedule_retry_locked(self):
        """Space out the next connect attempt after a failure or a drop. Must hold the lock."""
        self.reconnect_attempt += 1
        self.next_connect_time = time.time() + reconnect_delay(self.reconnect_attempt)

    def _on_receive(self, packet, interface=None, *, _generation=None, _interface=None):
        """Accept a packet only while its captured connection is still current."""
        try:
            with self.lock:
                if not self._callback_current_locked(interface, _generation, _interface):
                    return
                if not isinstance(packet, dict):
                    self.packets_rejected += 1
                    return
                mark = (packet.get("from"), packet.get("id"))
                if mark[1] is not None:
                    if mark in self._seen_packets:
                        return
                    self._seen_packets.append(mark)
                reply = delivery.routing_reply(packet)
                if reply is not None and (reply[0] in self.deliveries or reply[0] in self._answered):
                    return
                self._handle_packet(packet)
        except Exception as e:
            debug(f"LoRa: packet handler error: {e}")

    def _on_routing(self, packet, interface=None, *, _generation=None, _interface=None):
        """Only a routing answer from the current connection can update its delivery records."""
        try:
            with self.lock:
                if not self._callback_current_locked(interface, _generation, _interface):
                    return
                reply = delivery.routing_reply(packet)
                if reply is None:
                    return
                request, reason = reply
                now = time.monotonic()
                record = self.deliveries.get(request)
                if record is None:
                    self._prune_early_answers_locked(now)
                    self._early_answers[request] = (reason, now)
                    while len(self._early_answers) > 20:
                        self._early_answers.popitem(last=False)
                    return
                record.update(delivery.after_routing(record, reason))
                self._answered.append(request)
                if delivery.can_forget(record, now):
                    self.deliveries.pop(request, None)
            debug(f"LoRa: answer for packet {request}: {reason}")
        except Exception as e:
            debug(f"LoRa: routing handler error: {e}")

    def _update_deliveries_locked(self, now):
        """Mark messages that have waited too long as not acknowledged, and stop following old ones. `now` is a
        monotonic reading, so a wall-clock jump never moves a deadline."""
        for key, record in list(self.deliveries.items()):
            record.update(delivery.after_time(record, now))
            if delivery.can_forget(record, now):
                del self.deliveries[key]
        self._prune_early_answers_locked(now)

    def _prune_early_answers_locked(self, now):
        """Drop answers that arrived before their message and that no message has claimed within the time a
        message could still be registering. Must hold the lock."""
        for key, value in list(self._early_answers.items()):
            stamp = value[1] if isinstance(value, tuple) else None
            if stamp is None or (now - stamp) >= delivery.EARLY_ANSWER_TTL_SECONDS:
                self._early_answers.pop(key, None)

    def _callback_current_locked(self, interface, generation=None, expected_interface=None, *, allow_connecting=False):
        gen = self._conn_generation if generation is None else generation
        return (not self._closed and gen == self._generation and (self.active or (allow_connecting and self.connecting))
                and self.interface is not None
                and (expected_interface is None or self.interface is expected_interface)
                and (interface is None or interface is self.interface))

    def _on_lost(self, interface=None, *, _generation=None, _interface=None):
        """Detach this exact connection, then clean up with a bounded wait off the state lock."""
        with self.lock:
            if not self._callback_current_locked(interface, _generation, _interface, allow_connecting=True):
                return
            resources = self._drop_connection_locked()
            self.connecting = False
            self.connection_status = "Connection lost"
            self._schedule_retry_locked()
        self._cleanup(*resources)
        log("LoRa: mesh connection lost")

    def close(self):
        """Permanently stop this engine. Old attempts cannot revive it; off/on uses a new engine."""
        with self.lock:
            self._closed = True
            self.connecting = False
            resources = self._drop_connection_locked()
            self.connection_status = "Closed"
        self._cleanup(*resources)

    def _append_bounded(self, bucket, item, max_items):
        bucket.append(item)
        if len(bucket) > max_items:
            bucket.pop(0)

    def _append_activity(self, item):
        self._append_bounded(self.activities, item, self.max_activities)
        if isinstance(item, dict) and item.get("kind") in ("text", "checkin"):
            self._append_bounded(self.chat, item, self.max_chat)

    def _normalize_channel(self, channel):
        try:
            return int(channel)
        except (TypeError, ValueError):
            return 0

    def _active_channels_locked(self):
        now = time.time()
        channels = []
        for channel, stats in sorted(self.channel_activity.items()):
            last_seen = stats.get("last_seen")
            if last_seen is None or (now - last_seen) > self.ACTIVE_CHANNEL_WINDOW_SECONDS:
                continue
            item = {
                "channel": int(channel),
                "count": int(stats.get("count", 0)),
                "rx_count": int(stats.get("rx_count", 0)),
                "tx_count": int(stats.get("tx_count", 0)),
                "last_seen": last_seen,
            }
            channels.append(item)
        channels.sort(key=lambda item: (-(item["last_seen"] or 0), -item["count"], item["channel"]))
        return channels

    def _scouted_channels_locked(self):
        channels = self._active_channels_locked()
        if not channels:
            return channels

        scout = {item["channel"]: dict(item) for item in channels}
        for item in scout.values():
            item["unique_nodes"] = 0
            item["text_count"] = 0
            item["telemetry_count"] = 0
            item["position_count"] = 0
            item["checkin_count"] = 0
            item["avg_rssi"] = None
            item["avg_snr"] = None
            item["score"] = 0.0

        node_sets = {channel: set() for channel in scout}
        rssi_samples = {channel: [] for channel in scout}
        snr_samples = {channel: [] for channel in scout}

        for activity in self.activities:
            channel = self._normalize_channel(activity.get("channel", 0))
            if channel not in scout:
                continue
            from_id = str(activity.get("from_id", ""))
            if from_id and from_id != "Me":
                node_sets[channel].add(from_id)
            kind = activity.get("kind")
            if kind == "text":
                scout[channel]["text_count"] += 1
            elif kind == "checkin":
                scout[channel]["checkin_count"] += 1
            elif kind == "telemetry":
                scout[channel]["telemetry_count"] += 1
            elif kind == "position":
                scout[channel]["position_count"] += 1

            if not activity.get("sent"):
                rx_rssi = activity.get("rx_rssi")
                rx_snr = activity.get("rx_snr")
                if rx_rssi is not None:
                    try:
                        rssi_samples[channel].append(float(rx_rssi))
                    except (TypeError, ValueError):
                        pass
                if rx_snr is not None:
                    try:
                        snr_samples[channel].append(float(rx_snr))
                    except (TypeError, ValueError):
                        pass

        for checkin in self.recent_checkins:
            channel = self._normalize_channel(checkin.get("channel", 0))
            if channel in scout:
                scout[channel]["checkin_count"] += 1

        now = time.time()
        for channel, item in scout.items():
            item["unique_nodes"] = len(node_sets[channel])
            if rssi_samples[channel]:
                item["avg_rssi"] = sum(rssi_samples[channel]) / len(rssi_samples[channel])
            if snr_samples[channel]:
                item["avg_snr"] = sum(snr_samples[channel]) / len(snr_samples[channel])

            age = max(0.0, now - (item["last_seen"] or now))
            freshness = max(0.0, 20.0 - min(20.0, age / 15.0))
            traffic = min(item["rx_count"], 10) * 3.0 + min(item["tx_count"], 5) * 1.0
            nodes = min(item["unique_nodes"], 6) * 6.0
            text = min(item["text_count"], 6) * 3.0
            telemetry = min(item["telemetry_count"] + item["position_count"], 6) * 2.0
            checkins = min(item["checkin_count"], 4) * 5.0
            quality = 0.0
            if item["avg_snr"] is not None:
                quality += max(0.0, min(10.0, item["avg_snr"] + 5.0))
            if item["avg_rssi"] is not None:
                quality += max(0.0, min(10.0, (item["avg_rssi"] + 120.0) / 2.0))
            item["score"] = round(freshness + traffic + nodes + text + telemetry + checkins + quality, 1)

        ranked = sorted(
            scout.values(),
            key=lambda item: (-item["score"], -(item["last_seen"] or 0), -item["count"], item["channel"]),
        )
        return ranked

    def _effective_selected_channel_locked(self, active_channels=None):
        if active_channels is None:
            active_channels = self._scouted_channels_locked()
        best_channel = active_channels[0]["channel"] if active_channels else None
        active_channel_ids = [item["channel"] for item in active_channels]
        selected_channel = self.selected_channel
        # The channel the person chose stays chosen. It used to be swapped for the busiest one whenever it had
        # been quiet for a while, locked or not, so a message could go out on a channel nobody picked. Only
        # Follow, when the channel is not locked, moves it.
        if self.auto_follow_channel and not self.channel_locked and best_channel is not None:
            selected_channel = best_channel
        self.selected_channel = selected_channel
        return selected_channel, best_channel, active_channels

    def _remember_channel_activity(self, channel, sent=False):
        channel = self._normalize_channel(channel)
        now = time.time()
        with self.lock:
            stats = self.channel_activity.setdefault(
                channel,
                {"count": 0, "rx_count": 0, "tx_count": 0, "last_seen": None},
            )
            stats["count"] += 1
            if sent:
                stats["tx_count"] += 1
            else:
                stats["rx_count"] += 1
            stats["last_seen"] = now
            self._effective_selected_channel_locked()
        self._persist_state()

    def cycle_active_channel(self, step):
        with self.lock:
            active_channels = self._scouted_channels_locked()
            channels = [item["channel"] for item in active_channels]
            if not channels:
                return None
            current_channel, _, _ = self._effective_selected_channel_locked(active_channels)
            if self.auto_follow_channel and not self.channel_locked:
                self.channel_locked = True
            # The chosen channel may no longer be one of the active ones (it went quiet, or it was restored from a
            # saved state that no longer matches what is on the air). Treat that as sitting before the list so a
            # press steps straight into the active set instead of raising ValueError on .index().
            try:
                current = channels.index(current_channel)
            except ValueError:
                current = 0
            self.selected_channel = channels[(current + step) % len(channels)]
            selected = self.selected_channel
        self._persist_state()
        return selected

    def set_selected_channel(self, channel):
        selected = self._normalize_channel(channel)
        with self.lock:
            self.selected_channel = selected
        self._persist_state()
        return selected

    def jump_to_best_channel(self):
        with self.lock:
            _, best_channel, active_channels = self._effective_selected_channel_locked()
            if not active_channels or best_channel is None:
                return None
            self.selected_channel = best_channel
        self._persist_state()
        return best_channel

    def toggle_auto_follow_channel(self):
        with self.lock:
            self.auto_follow_channel = not self.auto_follow_channel
            enabled = self.auto_follow_channel
            selected_channel, _, _ = self._effective_selected_channel_locked()
        self._persist_state()
        return enabled, selected_channel

    def toggle_channel_lock(self):
        with self.lock:
            self.channel_locked = not self.channel_locked
            locked = self.channel_locked
            selected_channel, _, _ = self._effective_selected_channel_locked()
        self._persist_state()
        return locked, selected_channel

    def _append_alert(self, message, *, kind="info"):
        with self.lock:
            entry = {"time": datetime.now().strftime("%H:%M:%S"), "message": message,
                     "kind": kind, "recorded_at": time.time()}
            if self.recent_alerts and self.recent_alerts[-1]["message"] == message:
                return
            self._append_bounded(self.recent_alerts, entry, self.max_alerts)
        self._persist_state()

    def _append_checkin(self, entry):
        if not isinstance(entry, dict):
            return
        with self.lock:
            self._append_bounded(self.recent_checkins, entry, self.max_checkins)
        self._persist_state()

    def adjust_proximity_radius(self, step):
        with self.lock:
            radii = PROXIMITY_RADII_KM
            try:
                idx = min(range(len(radii)), key=lambda i: abs(radii[i] - self.proximity_radius_km))
            except ValueError:
                idx = 2
            idx = max(0, min(len(radii) - 1, idx + step))
            new_radius = radii[idx]
            if abs(new_radius - self.proximity_radius_km) < 1e-9:
                return self.proximity_radius_km
            self.proximity_radius_km = new_radius
            self.proximity_state = {}
            message = f"Proximity ring set to {self.proximity_radius_km:.2f}km"
        self._append_alert(message)
        log(f"LoRa: {message}")
        return new_radius

    def _set_tx_status(self, ok, status):
        with self.lock:
            self.last_tx_ok = ok
            self.last_tx_status = status
            self.last_tx_time = time.time()

    def _detect_serial_conflicts(self, device_paths):
        conflicts = []
        try:
            result = subprocess.run(
                ["lsof", "-t"] + list(device_paths),
                capture_output=True,
                text=True,
                timeout=1,
            )
        except Exception:
            return conflicts

        pids = [pid.strip() for pid in result.stdout.splitlines() if pid.strip()]
        for pid in pids:
            try:
                proc_info = subprocess.run(
                    ["ps", "-p", pid, "-o", "comm="],
                    capture_output=True,
                    text=True,
                    timeout=1,
                )
            except Exception:
                continue
            proc_name = proc_info.stdout.strip() or "unknown"
            conflicts.append({"pid": pid, "name": proc_name})
        return conflicts

    def _node_entry(self, node_id):
        with self.lock:
            for key in (node_id, str(node_id)):
                info = self.node_info.get(key)
                if isinstance(info, dict):
                    return info
            return None

    def _remember_node_info(self, node_id, **sections):
        if node_id is None:
            return

        key = str(node_id)
        with self.lock:
            entry = self.node_info.get(key)
            if not isinstance(entry, dict):
                entry = {}
                self.node_info[key] = entry
            self._mark_node_seen_locked(key)

            for name, value in sections.items():
                if not isinstance(value, dict) or not value:
                    continue
                current = entry.get(name)
                if isinstance(current, dict):
                    current.update(value)
                else:
                    entry[name] = dict(value)
                if name == "position":
                    self._remember_node_position(key, value)

    def _position_timestamp(self, position):
        if not isinstance(position, dict):
            return time.time()
        raw = position.get("time")
        if raw is None:
            return time.time()
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return time.time()
        if value > 1_000_000_000_000:
            value /= 1000.0
        return value

    def _remember_node_position(self, node_id, position):
        if not isinstance(position, dict):
            return
        where = geo.latlon(position)
        if where is None:
            return
        lat, lon = where

        point = {
            "time": self._position_timestamp(position),
            "lat": lat,
            "lon": lon,
            "alt": position.get("altitude"),
        }
        key = str(node_id)
        with self.lock:
            history = self.node_history.setdefault(key, [])
            if history:
                last = history[-1]
                if abs(last["lat"] - point["lat"]) < 1e-6 and abs(last["lon"] - point["lon"]) < 1e-6:
                    if abs(last["time"] - point["time"]) < 1:
                        return
            history.append(point)
            if len(history) > self.max_track_points:
                del history[:-self.max_track_points]

    def _remember_position_received(self, node_id, position, packet):
        """Note when this app received a node's position, apart from when the node was last heard: a node heard a
        minute ago may still be showing a position it sent hours ago. When the new position carries no time of its
        own, a time kept from an older position must not go on standing for it, so it is removed."""
        if node_id is None:
            return
        received = packet.get("rxTime") if isinstance(packet, dict) else None
        try:
            received = float(received) if received else time.time()
        except (TypeError, ValueError):
            received = time.time()
        with self.lock:
            entry = self.node_info.get(str(node_id))
            if not isinstance(entry, dict):
                return
            entry["positionReceived"] = received
            stored = entry.get("position")
            if isinstance(stored, dict) and not position.get("time"):
                stored.pop("time", None)

    def _remember_telemetry_received(self, node_id, packet):
        """Note when this app received a node's own report of its battery and channel use: the library keeps the
        figures but not when they came, and the node details say how old they are."""
        if node_id is None:
            return
        received = packet.get("rxTime") if isinstance(packet, dict) else None
        try:
            received = float(received) if received else time.time()
        except (TypeError, ValueError):
            received = time.time()
        with self.lock:
            entry = self.node_info.get(str(node_id))
            if isinstance(entry, dict):
                entry["telemetryReceived"] = received

    def _remember_readings(self, packet):
        """Add this packet's signal-to-noise as heard here, and the battery level the node reported in it, to the
        node's short history. A level over 100 means external power, not a level, and is not kept."""
        node_id = packet.get("fromId") if isinstance(packet, dict) else None
        if node_id is None:
            return
        when = packet.get("rxTime") or time.time()
        battery = self._extract_metrics(packet).get("batteryLevel")
        try:
            if battery is not None and float(battery) > 100:
                battery = None
        except (TypeError, ValueError):
            battery = None
        with self.lock:
            series = self.node_series.setdefault(str(node_id), {})
            for name, value in (("snr", packet.get("rxSnr")), ("battery", battery)):
                if value is not None:
                    series[name] = append_reading(series.get(name), when, value, SERIES_LIMIT)

    def _remember_link_metrics(self, node_id, packet):
        if node_id is None or not isinstance(packet, dict):
            return
        metrics = {}
        if packet.get("rxRssi") is not None:
            metrics["rxRssi"] = packet.get("rxRssi")
        if packet.get("rxSnr") is not None:
            metrics["rxSnr"] = packet.get("rxSnr")
        if packet.get("hopLimit") is not None:
            metrics["hopLimit"] = packet.get("hopLimit")
        if packet.get("hopStart") is not None:
            metrics["hopStart"] = packet.get("hopStart")
        if metrics:
            metrics["time"] = time.time()
            self._remember_node_info(node_id, linkMetrics=metrics)

    def _node_name(self, node_id):
        info = self._node_entry(node_id)
        if isinstance(info, dict):
            user = info.get("user", {})
            return user.get("shortName") or user.get("longName") or str(node_id)
        return str(node_id)

    def _portnum_name(self, packet):
        decoded = packet.get("decoded", {}) if isinstance(packet, dict) else {}
        portnum = decoded.get("portnum") or packet.get("portnum") or "UNKNOWN_APP"
        portnum = str(portnum)
        if "." in portnum:
            portnum = portnum.rsplit(".", 1)[-1]
        return portnum

    def _extract_metrics(self, packet):
        decoded = packet.get("decoded", {}) if isinstance(packet, dict) else {}
        candidates = []
        if isinstance(decoded, dict):
            candidates.append(decoded)
            candidates.extend(value for value in decoded.values() if isinstance(value, dict))
            # the library gives a telemetry packet as decoded["telemetry"]["deviceMetrics"], one level further down
            for value in list(candidates[1:]):
                candidates.extend(inner for inner in value.values() if isinstance(inner, dict))

        metrics = {}
        for candidate in candidates:
            for key in (
                "batteryLevel",
                "voltage",
                "channelUtilization",
                "airUtilTx",
                "uptimeSeconds",
            ):
                value = candidate.get(key)
                if value is not None and key not in metrics:
                    metrics[key] = value
        return metrics

    def _parse_checkin_text(self, text):
        if not isinstance(text, str):
            return None
        text = text.strip()
        if not text.startswith("CHECKIN "):
            return None
        result = {"raw": text, "note": ""}
        for token in text.split()[1:]:
            if "=" not in token:
                if result["note"]:
                    result["note"] += " "
                result["note"] += token
                continue
            key, value = token.split("=", 1)
            if key == "lat":
                try:
                    result["lat"] = float(value)
                except ValueError:
                    pass
            elif key == "lon":
                try:
                    result["lon"] = float(value)
                except ValueError:
                    pass
            elif key == "alt":
                try:
                    result["alt"] = float(value)
                except ValueError:
                    result["alt"] = value
            elif key == "note":
                result["note"] = value.replace("_", " ")
        return result if "lat" in result and "lon" in result else None

    def _remember_checkin(self, node_name, node_id, parsed, sent=False, channel=0):
        if not parsed:
            return
        self._append_checkin(
            {
                "time": datetime.now().strftime("%H:%M:%S"),
                "from": node_name,
                "from_id": str(node_id),
                "channel": self._normalize_channel(channel),
                "lat": parsed.get("lat"),
                "lon": parsed.get("lon"),
                "alt": parsed.get("alt"),
                "note": parsed.get("note") or "",
                "sent": sent,
            }
        )

    def format_checkin_message(self, location, note=""):
        if not isinstance(location, dict):
            return None
        lat = location.get("lat")
        lon = location.get("lon")
        if lat is None or lon is None:
            return None
        parts = [f"CHECKIN lat={float(lat):.5f}", f"lon={float(lon):.5f}"]
        alt = location.get("alt")
        if "mode" in location and location["mode"] != 3:
            alt = None
        if alt is not None:
            try:
                parts.append(f"alt={float(alt):.0f}")
            except (TypeError, ValueError):
                pass
        if note:
            safe_note = "_".join(str(note).strip().split())
            if safe_note:
                parts.append(f"note={safe_note}")
        return " ".join(parts)

    def update_proximity(self, local_position, distance_fn):
        if not isinstance(local_position, dict):
            return
        lat = local_position.get("lat")
        lon = local_position.get("lon")
        own = geo.latlon({"latitude": lat, "longitude": lon})
        if own is None:
            return
        with self.lock:
            node_items = list(self.node_info.items())
        for node_id, info in node_items:
            pos = info.get("position") if isinstance(info, dict) else None
            if not isinstance(pos, dict):
                continue
            where = geo.latlon(pos)
            if where is None:
                continue
            try:
                distance_km = distance_fn(own[0], own[1], where[0], where[1])
            except (TypeError, ValueError):
                continue
            inside = distance_km <= self.proximity_radius_km
            with self.lock:
                previous = self.proximity_state.get(str(node_id))
            if previous is None:
                with self.lock:
                    self.proximity_state[str(node_id)] = inside
                continue
            if previous != inside:
                name = self._node_name(node_id)
                state = "entered" if inside else "left"
                message = f"{name} {state} {self.proximity_radius_km:.1f}km ring ({distance_km:.1f}km)"
                self._append_alert(message, kind="proximity")
                log(f"LoRa: {message}")
                with self.lock:
                    self.proximity_state[str(node_id)] = inside

    def stale_nodes(self, stale_after_seconds=900):
        stale = []
        now = time.time()
        with self.lock:
            node_items = list(self.node_info.items())
        for node_id, info in node_items:
            if not isinstance(info, dict):
                continue
            last_heard = info.get("lastHeard") or info.get("lastHeardTime")
            if last_heard is None:
                position = info.get("position")
                if isinstance(position, dict):
                    last_heard = position.get("time")
            if last_heard is None:
                continue
            try:
                value = float(last_heard)
            except (TypeError, ValueError):
                continue
            if value > 1_000_000_000_000:
                value /= 1000.0
            age = max(0.0, now - value)
            if age >= stale_after_seconds:
                stale.append((str(node_id), age))
        stale.sort(key=lambda item: item[1], reverse=True)
        return stale

    def _build_activity(self, packet, sent=False, text_override=None):
        decoded = packet.get("decoded", {}) if isinstance(packet, dict) else {}
        timestamp = datetime.now().strftime("%H:%M:%S")
        from_id = packet.get("fromId", "Me" if sent else "Unknown")
        node_name = "Me" if sent else self._node_name(from_id)
        portnum = self._portnum_name(packet)
        channel = self._normalize_channel(packet.get("channel", 0))

        summary = "Packet received"
        kind = "event"

        text = text_override if text_override is not None else decoded.get("text")
        if isinstance(text, str) and len(text) > MAX_TEXT_LENGTH:
            text = text[:MAX_TEXT_LENGTH]           # bound what a single packet can bring into memory (issue #257)
        if isinstance(text, str) and text.strip():
            kind = "text"
            summary = text.strip().replace("\n", " ")
            parsed_checkin = self._parse_checkin_text(text)
            if parsed_checkin:
                kind = "checkin"
                note = parsed_checkin.get("note")
                suffix = f" {note}" if note else ""
                summary = f"Check-in {parsed_checkin['lat']:.5f},{parsed_checkin['lon']:.5f}{suffix}"
                self._remember_checkin(node_name, from_id, parsed_checkin, sent=sent, channel=channel)
        elif not decoded and packet.get("encrypted") is not None:
            # the library hands on a packet it could not decrypt with "encrypted" and no "decoded": a direct message
            # encrypted to another node, or a channel this radio has no key for. Its content is not shown.
            kind = "encrypted"
            summary = "Encrypted, cannot be read here"
        else:
            position = decoded.get("position")
            if isinstance(position, dict) and position:
                self._remember_node_info(from_id, position=position)
                self._remember_position_received(from_id, position, packet)
                lat = position.get("latitude")
                lon = position.get("longitude")
                alt = position.get("altitude")
                pos_bits = []
                if lat is not None and lon is not None:
                    pos_bits.append(f"{lat:.5f},{lon:.5f}")
                if alt is not None:
                    pos_bits.append(f"{alt}m")
                summary = "Pos " + (" ".join(pos_bits) if pos_bits else "update")
                kind = "position"
            else:
                user = decoded.get("user")
                if isinstance(user, dict) and user:
                    self._remember_node_info(from_id, user=user)
                    short = user.get("shortName") or user.get("longName") or "update"
                    summary = f"Identity {short}"
                    kind = "user"
                else:
                    metrics = self._extract_metrics(packet)
                    if metrics:
                        self._remember_node_info(from_id, deviceMetrics=metrics)
                        self._remember_telemetry_received(from_id, packet)
                        parts = []
                        battery = metrics.get("batteryLevel")
                        voltage = metrics.get("voltage")
                        channel_use = metrics.get("channelUtilization")
                        air_use = metrics.get("airUtilTx")
                        if battery is not None:
                            parts.append(f"{battery}%")
                        if voltage is not None:
                            parts.append(f"{voltage}V")
                        if channel_use is not None:
                            parts.append(f"Ch {channel_use}%")
                        if air_use is not None:
                            parts.append(f"Air {air_use}%")
                        summary = "Telemetry " + (" ".join(parts) if parts else "update")
                        kind = "telemetry"
                    else:
                        summary = portnum.replace("_APP", "").replace("_", " ").title()

        activity = {
            "time": timestamp,
            "from": node_name,
            "from_id": str(from_id),
            # where the packet went: "^all" (everyone on the channel) or a node. This app only ever sends to everyone.
            "to_id": "^all" if sent else (packet.get("toId") if packet.get("toId") is not None else packet.get("to")),
            "channel": channel,
            "portnum": portnum,
            "kind": kind,
            "summary": summary,
            "sent": sent,
            "rx_snr": packet.get("rxSnr"),
            "rx_rssi": packet.get("rxRssi"),
            "hop_limit": packet.get("hopLimit"),
            "hop_start": packet.get("hopStart"),
            "packet_id": packet.get("id"),          # the radio's id for this packet, when it gave one
            "stamp": time.time(),                   # exact time, so two events in one second differ
        }
        return activity

    def connect(self):
        """Try the retained transport, with one underlying attempt and a bounded caller wait.

        Python cannot cancel a blocked library constructor. Its daemon keeps the single attempt slot until
        it returns, so retries cannot accumulate threads or open the same device concurrently. Late results
        are discarded by generation. close() disables future attempts on this engine.
        """
        if not bootstrap.MESHTASTIC_AVAILABLE or not handoff.radio_available("LORA"):
            return
        done = threading.Event()
        with self.lock:
            if (self._closed or self.connecting or self.active or self._attempt_thread is not None
                    or self._cleanup_thread is not None or time.time() < self.next_connect_time):
                return
            if self._transport is None:
                self._transport = (("tcp", bootstrap.MESHTASTIC_HOST, bootstrap.MESHTASTIC_PORT)
                                   if bootstrap.MESHTASTIC_HOST else ("serial",))
            self._generation += 1
            gen = self._generation
            self.connecting = True
            self._attempt_thread = threading.Thread(target=self._run_connect, args=(gen, done),
                                                    name="lora-connect", daemon=True)
            worker = self._attempt_thread
        worker.start()
        if not done.wait(CONNECT_WAIT_SECONDS):
            with self.lock:
                if gen != self._generation or self._closed or self._attempt_thread is None:
                    return
                resources = self._drop_connection_locked()
                self.connecting = False
                self.connection_status = "Connection timed out; waiting for radio operation to finish"
                self._schedule_retry_locked()
            self._cleanup(*resources)

    def _run_connect(self, gen, done):
        try:
            with self.lock:
                if gen != self._generation or self._closed:
                    return
                transport = self._transport
            if transport[0] == "tcp":
                self._connect_tcp(gen, transport[1], transport[2])
            else:
                self._connect_serial(gen)
        except Exception as exc:
            self._connection_failed(gen, f"Connection failed: {str(exc)[:60]}")
        finally:
            with self.lock:
                if self._attempt_thread is threading.current_thread():
                    self.connecting = False
                    self._attempt_thread = None
            done.set()

    def _connection_failed(self, gen, status):
        with self.lock:
            if gen != self._generation or self._closed:
                return
            self.connection_status = status
            self._schedule_retry_locked()

    def _connection_progress(self, gen, status):
        with self.lock:
            if gen != self._generation or self._closed:
                return False
            self.connection_status = status
            return True

    def _commit_connection(self, iface, status, gen):
        with self.lock:
            stale = gen != self._generation or self.active or self._closed
            if not stale:
                self.interface = iface
                self.connection_status = "Subscribing to Meshtastic..."
        if stale:
            self._close_interface(iface)   # still on the sole attempt worker; do not release its slot early
            return False
        try:
            self._listen()
        except Exception as exc:
            with self.lock:
                if gen != self._generation or self._closed:
                    return False
                resources = self._drop_connection_locked()
                self.connection_status = f"Listening failed: {str(exc)[:50]}"
                self._schedule_retry_locked()
            self._cleanup(*resources)
            return False
        with self.lock:
            if gen != self._generation or self.interface is not iface or self._closed:
                return False
            self.active = True
            self.connection_status = status
            self.reconnect_attempt = 0
            self.next_connect_time = 0.0
            return True

    def _connect_tcp(self, gen, host, port):
        if not self._connection_progress(gen, f"Connecting to {host}:{port}..."):
            return
        try:
            iface = bootstrap._create_tcp_interface(host, port)
        except Exception as exc:
            self._connection_failed(gen, f"Failed (TCP): {explain_tcp_failure(exc, host, port)}")
            return
        if self._commit_connection(iface, "Connected (TCP)", gen):
            log("LoRa: Meshtastic mesh connected (TCP)")

    def _choose_device(self):
        """Keep a selected device even while unplugged; never silently move to another serial radio."""
        with self.lock:
            device = self.device
        if device:
            if os.path.exists(device):
                return device, f"reusing {device.split('/')[-1]}"
            return None, f"Waiting for selected LoRa device {device}"
        found_devices = [dev for dev in SERIAL_CANDIDATES if os.path.exists(dev)]
        companion_tty = companions.companion_ports(companions.get_companions())
        found_devices = [dev for dev in found_devices if dev not in companion_tty]
        if not found_devices:
            return None, "No serial devices found"
        port, why = choose_serial_port(found_devices, usb_identity)
        log(f"LoRa: {why}")
        return port, why

    def _connect_serial(self, gen):
        if not self._connection_progress(gen, "Checking for serial devices..."):
            return
        port, why = self._choose_device()
        if port is None:
            self._connection_failed(gen, why)
            return
        with self.lock:
            if gen != self._generation or self._closed:
                return
            self.device = port
        # Scanning /proc and calling library code can stall; neither holds the state lock.
        conflicts = self._detect_serial_conflicts([port])
        with self.lock:
            if gen != self._generation or self._closed:
                return
            self.conflict_processes = conflicts
        if conflicts:
            labels = ", ".join(f"{item['name']}:{item['pid']}" for item in conflicts[:3])
            self._connection_failed(gen, f"Serial busy: {labels}")
            return
        if not self._connection_progress(gen, "Connecting to Meshtastic..."):
            return
        try:
            iface = bootstrap.meshtastic.serial_interface.SerialInterface(devPath=port)
        except Exception as exc:
            self._connection_failed(gen, f"Failed ({port.split('/')[-1]}): {str(exc)[:50]}")
            return
        if self._commit_connection(iface, f"Connected (serial: {why})", gen):
            log("LoRa: Meshtastic mesh connected")

    def _mark_node_seen_locked(self, node_id, now=None):
        """Note that a node was heard here just now, on the monotonic clock, and keep the node collections within
        their bounds. Must hold the lock."""
        if node_id is None:
            return
        self._node_seen[str(node_id)] = time.monotonic() if now is None else now
        self._prune_nodes_locked()

    def _prune_nodes_locked(self, now=None):
        """Keep the node metadata, histories and series bounded (issue #257): drop a node not heard here for
        longer than NODE_TTL_SECONDS, and, if there are still more than MAX_NODES, evict the least recently heard
        until there are not. A node with no 'heard here' time (state put in by a test or restored from disk) is
        never aged out, only counted when evicting to stay under the cap. Must hold the lock."""
        now = time.monotonic() if now is None else now
        expired = [key for key, seen in self._node_seen.items() if (now - seen) >= NODE_TTL_SECONDS]
        for key in expired:
            self._evict_node_locked(key)
        if len(self.node_info) > MAX_NODES:
            # oldest first; a node never heard here (no timestamp) sorts oldest so it goes before heard ones
            ordered = sorted(self.node_info, key=lambda key: self._node_seen.get(key, float("-inf")))
            for key in ordered[:len(self.node_info) - MAX_NODES]:
                self._evict_node_locked(key)

    def _evict_node_locked(self, key):
        """Forget everything kept about one node. Must hold the lock."""
        existed = self.node_info.pop(key, None) is not None
        self.node_history.pop(key, None)
        self.node_series.pop(key, None)
        self.proximity_state.pop(key, None)
        self._node_seen.pop(key, None)
        if existed:
            self.nodes_evicted += 1

    def _handle_packet(self, packet):
        """Handle incoming Meshtastic packet"""
        try:
            with self.lock:
                activity = self._build_activity(packet, sent=False)
                self._remember_link_metrics(packet.get("fromId"), packet)
                self._remember_readings(packet)
                self._remember_channel_activity(activity["channel"], sent=False)
                self.last_rx_time = time.time()
                self.last_rx_summary = f"{activity['from']}: {activity['summary']}"

                if activity["kind"] in ("text", "checkin"):
                    self._append_bounded(
                        self.messages,
                        {
                            "time": activity["time"],
                            "from": activity["from"],
                            "text": activity["summary"],
                            "channel": activity["channel"],
                            "sent": False,
                        },
                        self.max_messages,
                    )
                self._append_activity(activity)
            if activity["kind"] in ("text", "checkin"):
                debug(f"LoRa RX: [{activity['from']}] {activity['summary']}")
                log(
                    f"LoRa: {activity['from']}: "
                    f"{activity['summary'][:30]}{'...' if len(activity['summary']) > 30 else ''}"
                )
            else:
                debug(f"LoRa RX {activity['portnum']}: {activity['summary']}")
                log(f"LoRa: {activity['from']} {activity['summary'][:40]}")
        except Exception as e:
            debug(f"LoRa: packet parse error: {e}")

    def refresh_nodes(self):
        """Read cached library metadata off the lock, then apply it only to the same live connection."""
        with self.lock:
            if not self.active or self.interface is None or self._closed:
                return
            iface, gen = self.interface, self._generation
        nodes = copy.deepcopy(getattr(iface, "nodes", None))
        try:
            preset = modem_preset_name(getattr(getattr(getattr(
                iface, "localNode", None), "localConfig", None), "lora", None))
        except Exception as exc:
            debug(f"LoRa: could not read the modem preset: {exc}")
            preset = None
        try:
            module = getattr(getattr(getattr(iface, "localNode", None), "moduleConfig", None), "mqtt", None)
            mqtt = None if module is None else bool(getattr(module, "enabled", False))
        except Exception as exc:
            debug(f"LoRa: could not read the MQTT setting: {exc}")
            mqtt = None
        try:
            channels = configured_channels(getattr(getattr(iface, "localNode", None), "channels", None), preset)
        except Exception as exc:
            debug(f"LoRa: could not read the configured channels: {exc}")
            channels = None
        with self.lock:
            if gen != self._generation or self.interface is not iface or not self.active or self._closed:
                return
            self.modem_preset, self.mqtt_enabled, self.configured_channels = preset, mqtt, channels
            if isinstance(nodes, dict) and nodes:
                for node_id, info in nodes.items():
                    key = str(node_id)
                    existing = self.node_info.get(key)
                    merged = copy.deepcopy(existing) if isinstance(existing, dict) else {}
                    if isinstance(info, dict):
                        for field, value in info.items():
                            if isinstance(value, dict) and isinstance(merged.get(field), dict):
                                merged[field].update(value)
                            else:
                                merged[field] = value
                        position = info.get("position")
                        if isinstance(position, dict):
                            self._remember_node_position(key, position)
                    self.node_info[key] = merged
                    self._node_seen[key] = time.monotonic()
                self._prune_nodes_locked()

    def _record_tx_failure(self, selected_channel, detail):
        """Note a send that did not go: the status line, one activity entry, and the logs. Returns False so a
        caller can `return self._record_tx_failure(...)`."""
        self._set_tx_status(False, f"Send failed: {detail[:40]}")
        self._append_activity(
            {
                "time": datetime.now().strftime("%H:%M:%S"),
                "from": "Me",
                "from_id": "Me",
                "channel": selected_channel,
                "portnum": "TEXT_MESSAGE_APP",
                "kind": "event",
                "summary": f"TX failed: {detail[:32]}",
                "sent": True,
                "rx_snr": None,
                "rx_rssi": None,
                "hop_limit": None,
                "hop_start": None,
            }
        )
        debug(f"LoRa: send failed: {detail}")
        log(f"LoRa: Send failed - {detail}")
        return False

    def connection_token(self):
        """Identify the connection on which a queued send was requested."""
        with self.lock:
            return (self._generation, self.interface) if self.active and self.interface is not None else None

    def _send_connection_current_locked(self, generation, interface):
        return (generation == self._generation and self.interface is interface
                and self.active and not self._closed)

    def _record_stale_send_locked(self, channel):
        """Keep an uncertain previous send visible without attaching it to the replacement connection."""
        summary = "TX outcome unknown: connection changed during send; not retried"
        self._append_activity({"time": datetime.now().strftime("%H:%M:%S"), "from": "Me", "from_id": "Me",
                               "channel": channel, "portnum": "TEXT_MESSAGE_APP", "kind": "event",
                               "summary": summary, "sent": True, "rx_snr": None, "rx_rssi": None,
                               "hop_limit": None, "hop_start": None})
        log(f"LoRa: {summary}")
        return False

    def send_message(self, text, channel_index=None, want_ack=False, *, _expected_connection=None,
                     _before_send=None):
        """Send a text message on the selected active channel. It is handed to the radio and nothing more is known,
        unless `want_ack` is True (the "Ask for acknowledgement" setting, off by default): then the library is asked
        for an acknowledgement, which makes the mesh retry and so the radio sends more, and the message's state
        follows the answer (ops_agent/delivery.py).

        The single call to the library is worked out up front from what its sendText() actually accepts
        (sendtext_call), so a send is never repeated to recover from a wrong guess at the API: a channel the
        library cannot select is reported and nothing is sent, an acknowledgement it cannot ask for is quietly
        dropped, and any exception the one call raises fails the send rather than triggering a second one that
        might put the same message on the air twice (issue #255)."""
        want_ack = delivery.want_ack_setting(want_ack)
        with self.lock:
            if (_expected_connection is not None
                    and (_expected_connection[0] != self._generation
                         or _expected_connection[1] is not self.interface)):
                return False
            active = self.active
            interface = self.interface
            gen = self._generation
            if channel_index is None:
                selected_channel, _, _ = self._effective_selected_channel_locked()
            else:
                selected_channel = self._normalize_channel(channel_index)
            if not active or not interface:
                self._set_tx_status(False, "Send failed: not connected")
                log("LoRa: Cannot send - not connected")
                return False

        requested_ack = want_ack
        kwargs, want_ack, error = sendtext_call(sendtext_params(interface.sendText), selected_channel, want_ack)
        with self.lock:
            if not self._send_connection_current_locked(gen, interface):
                log("LoRa: Connection changed before send; nothing sent")
                return False
            if error is not None:
                self._set_tx_status(False, f"Send failed: {error}")
                log(f"LoRa: {error}")
                return False

        # Optional final veto for a one-off notice. The check must run after signature inspection.
        if _before_send is not None and not _before_send():
            return False
        try:
            result = interface.sendText(text, **kwargs)        # the one and only send: never retried
        except Exception as e:
            with self.lock:
                if not self._send_connection_current_locked(gen, interface):
                    return self._record_stale_send_locked(selected_channel)
                return self._record_tx_failure(selected_channel, str(e))

        stored_text = text if len(text) <= MAX_TEXT_LENGTH else text[:MAX_TEXT_LENGTH]
        sent_id = delivery.packet_id(result)
        record = delivery.new_delivery(sent_id, want_ack, time.time(), time.monotonic())
        message = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "from": "Me",
            "text": stored_text,
            "channel": selected_channel,
            "sent": True,
            "packet_id": sent_id,
            "delivery": record,
        }
        with self.lock:
            if not self._send_connection_current_locked(gen, interface):
                return self._record_stale_send_locked(selected_channel)
            self._remember_channel_activity(selected_channel, sent=True)
            self._append_bounded(self.messages, message, self.max_messages)
            activity = self._build_activity(
                {
                    "fromId": "Me",
                    "id": sent_id,
                    "channel": selected_channel,
                    "decoded": {"text": stored_text, "portnum": "TEXT_MESSAGE_APP"},
                },
                sent=True,
                text_override=stored_text,
            )
            activity["delivery"] = record           # the same record: an answer shows wherever the message does
            self._append_activity(activity)
            if record["state"] == delivery.WAITING:
                early = self._early_answers.pop(sent_id, None)
                # an answer that beat the message here only counts if it has not since expired (issue #256)
                fresh = early is not None and (time.monotonic() - early[1]) < delivery.EARLY_ANSWER_TTL_SECONDS
                if fresh:
                    record.update(delivery.after_routing(record, early[0]))
                else:
                    self.deliveries[sent_id] = record
            ack_note = ""
            if requested_ack and not want_ack:
                ack_note = " (this Meshtastic library cannot request an acknowledgement)"
            elif record["state"] == delivery.WAITING:
                ack_note = " (asking for an acknowledgement)"
            self._set_tx_status(True, f"Handed to the radio, ch{selected_channel}: {text[:20]}" + ack_note)

        debug(f"LoRa TX ch{selected_channel}: {text}")
        log(f"LoRa: Sent on ch{selected_channel} '{text[:30]}{'...' if len(text) > 30 else ''}'")
        return True

    def get_status(self):
        """Return status string"""
        if not bootstrap.MESHTASTIC_AVAILABLE:
            return "meshtastic library not installed"

        with self.lock:
            if self.connecting:
                return self.connection_status

            if not self.active:
                return self.connection_status

            selected_channel, best_channel, _ = self._effective_selected_channel_locked()
            status_bits = [f"{len(self.node_info)} nodes", f"{len(self.messages)} msgs"]
            if self.channel_activity:
                channel_bits = [f"ch{selected_channel}"]
                if self.auto_follow_channel:
                    channel_bits.append("auto")
                if self.channel_locked:
                    channel_bits.append("lock")
                if best_channel is not None and selected_channel != best_channel:
                    channel_bits.append(f"best{best_channel}")
                status_bits.append(" ".join(channel_bits))
            if self.last_rx_time:
                status_bits.append(f"RX {int(max(0, time.time() - self.last_rx_time))}s ago")
            if self.last_tx_status:
                status_bits.append("TX ok" if self.last_tx_ok else "TX failed")
        return "Connected | " + " | ".join(status_bits)


class LoRaWorker:
    """Runs LoRa radio work on one background thread, off the caller's (Qt) thread (issue #254).

    The LoRa tab used to call send_message() straight from the send handler and refresh_nodes()/snapshot() from
    the refresh timer, all on the Qt thread, so a radio that was slow to answer froze the whole interface. Here
    every operation goes on a single bounded queue and runs on this one worker thread. Each finished operation
    produces a fresh snapshot, handed back through the `deliver` callback the panel gave (the panel turns it into
    a Qt signal, which is how a worker thread hands work back to the GUI thread safely). One queue and one thread
    mean a send and a refresh never overlap, and the GUI only ever reads a snapshot an operation has finished.

    A second send is refused while one is still in flight, so a double tap cannot put the same message on the air
    twice; refresh requests coalesce, so a burst of timer ticks cannot build the queue up. `deliver` is called
    with {"kind", "snapshot", "ok"}: kind is "refresh" or "send", snapshot is the engine snapshot (or None if it
    could not be taken), and ok is the send result for a send, otherwise None.
    """

    REFRESH, SEND = "refresh", "send"

    def __init__(self, engine, deliver, maxsize=64):
        self.engine = engine
        self.deliver = deliver
        self._queue = queue.Queue(maxsize=maxsize)
        self._thread = threading.Thread(target=self._run, name="lora-worker", daemon=True)
        self._lock = threading.Lock()
        self._send_in_flight = False
        self._refresh_queued = False
        self._stopped = False

    def start(self):
        self._thread.start()
        return self

    def submit_refresh(self):
        """Ask for a fresh snapshot. A refresh already waiting is not queued again. Returns True when one was
        queued, False when one was already waiting, the queue is full, or the worker has stopped."""
        with self._lock:
            if self._stopped or self._refresh_queued:
                return False
            self._refresh_queued = True
        if self._put((self.REFRESH, None)):
            return True
        with self._lock:
            self._refresh_queued = False
        return False

    def submit_send(self, text, channel_index=None, want_ack=False, *, deadline=None, expected_connection=None):
        """Queue one send. Refused (returns False) while a send is already in flight, so the same message cannot
        be sent twice from a double tap, and when the queue is full or the worker has stopped."""
        token_fn = getattr(self.engine, "connection_token", None)
        token = token_fn() if callable(token_fn) else None
        if callable(token_fn) and token is None:
            return False
        if expected_connection is not None and token != expected_connection:
            return False
        with self._lock:
            if self._stopped or self._send_in_flight:
                return False
            self._send_in_flight = True
        if self._put((self.SEND, (text, channel_index, want_ack, token, deadline))):
            return True
        with self._lock:
            self._send_in_flight = False
        return False

    def _put(self, op):
        try:
            self._queue.put_nowait(op)
            return True
        except queue.Full:
            return False

    def _run(self):
        while True:
            op = self._queue.get()
            if op is None:                          # the stop sentinel
                return
            with self._lock:
                if self._stopped:
                    return                         # queued work is cancelled, including sends before the sentinel
            kind, payload = op
            try:
                if kind == self.REFRESH:
                    with self._lock:
                        self._refresh_queued = False
                    self._do_refresh()
                elif kind == self.SEND:
                    self._do_send(payload)
            except Exception as e:                  # a worker thread must never die on a single bad operation
                debug(f"LoRa worker: {kind} failed: {e}")

    def _do_refresh(self):
        self.engine.refresh_nodes()
        self._emit(self.REFRESH, self._safe_snapshot(), None)

    def _do_send(self, payload):
        text, channel_index, want_ack, token, deadline = payload
        ok = False
        outcome_unknown = False
        expired = deadline is not None and time.monotonic() >= deadline
        try:
            kwargs = {"channel_index": channel_index, "want_ack": want_ack}
            if token is not None:
                kwargs["_expected_connection"] = token
            if not expired:
                ok = bool(self.engine.send_message(text, **kwargs))
        except Exception as e:
            # An exception may arrive after the radio accepted the text. Complete the
            # operation so the composer recovers, but never retry or claim it was not sent.
            outcome_unknown = True
            debug(f"LoRa worker: send outcome unknown: {type(e).__name__}")
        finally:
            with self._lock:
                self._send_in_flight = False
        try:
            current = self.engine.connection_token() if token is not None else None
            changed = token is not None and (current is None or current[0] != token[0] or current[1] is not token[1])
        except Exception:
            # The connection can disappear after the radio has accepted the text.
            changed = True
        self._emit(self.SEND, self._safe_snapshot(), ok, connection_changed=changed, expired=expired,
                   outcome_unknown=outcome_unknown)

    def _safe_snapshot(self):
        try:
            return self.engine.snapshot()
        except Exception as e:
            debug(f"LoRa worker: snapshot failed: {e}")
            return None

    def _emit(self, kind, snapshot, ok, connection_changed=False, expired=False, outcome_unknown=False):
        cb = self.deliver
        if cb is None:
            return
        try:
            result = {"kind": kind, "snapshot": snapshot, "ok": ok}
            if connection_changed:
                result["connection_changed"] = True
            if expired:
                result["expired"] = True
            if outcome_unknown:
                result["outcome_unknown"] = True
            cb(result)
        except Exception as e:
            debug(f"LoRa worker: deliver callback failed: {e}")

    def stop(self, join_timeout=2.0):
        """Stop the worker: no more operations are accepted, and the thread is asked to finish. Safe to call more
        than once, and from the Qt thread."""
        with self._lock:
            already = self._stopped
            self._stopped = True
        if not already:
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                try:                                # make room for the sentinel so the thread can see it
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(None)
                except queue.Full:
                    pass
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=join_timeout)
