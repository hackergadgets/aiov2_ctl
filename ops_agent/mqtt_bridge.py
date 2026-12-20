"""
MQTT bridge with Home Assistant discovery: publishes battery, power rails, GPS fix, rtl_433 sensors and mesh
nodes to a broker so Home Assistant picks them up as devices without any YAML.

paho-mqtt is used when it is importable; otherwise a small built in MQTT 3.1.1 client does the job. It is
publish only: CONNECT, PUBLISH at QoS 0, PINGREQ and DISCONNECT. Nothing is subscribed to and nothing on
the radio side transmits.

Privacy: every source has its own switch in the allow list and all are off by default. Position (latitude,
longitude, altitude) is never published unless the separate `position` switch is on, even when the GPS
source is allowed; with it off only the fix state and satellite count go out.

Settings are saved to ~/.config/ops-agent/mqtt_bridge.json, written atomically. Everything above
MqttBridge is pure (packet encoding, discovery payloads, filtering), so it can be tested without a broker.
"""
import hmac
import json
import math
import os
import re
import secrets
import socket
import stat
import struct
import threading
import time

from .preferences import PREFERENCES_DIR
from .persistence import atomic_write_bytes, atomic_write_text

STORE_PATH = os.path.join(PREFERENCES_DIR, "mqtt_bridge.json")

SOURCES = ("battery", "rails", "gps", "sensors433", "mesh")

DEFAULTS = {
    "enabled": False,
    "host": "localhost",
    "port": 1883,
    "username": "",
    "password": "",
    "client_id": "aiov2-ops",
    "base_topic": "aiov2",
    "discovery_prefix": "homeassistant",
    "keepalive": 60,
    "allow": {s: False for s in SOURCES},
    "position": False,
    "alias_seed": "",
}

try:  # optional
    import paho.mqtt.client as _paho  # type: ignore
except Exception:  # pragma: no cover - depends on the machine
    _paho = None


# ---------------------------------------------------------------- settings

PORT_ERROR = "Enter an MQTT port from 1 to 65535."


def valid_port(value):
    return type(value) is int and 1 <= value <= 65535


def parse_port(value):
    """Only explicit user input may be text. Never substitute another broker port."""
    if isinstance(value, str) and 1 <= len(value) <= 5 and value.isascii() and value.isdecimal():
        value = int(value)
    if not valid_port(value):
        raise ValueError(PORT_ERROR)
    return value


DAMAGED = "MQTT settings damaged. Enter the broker and port and save to keep the original in mqtt_bridge.json.corrupt."
UNREADABLE = "MQTT settings unreadable. Check file access before saving or connecting."


def _unique_settings(pairs):
    """Ambiguous broker or permission choices must not inherit the last occurrence."""
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError(DAMAGED)
    return values


def _read_store(path):
    """Return the original bytes for recovery. Never read through links or block on a pipe."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, {}
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(UNREADABLE)
        raw = stream.read()
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_settings)
        if (isinstance(data, dict) and isinstance(data.get("host", "localhost"), str)
                and data.get("host", "localhost").strip()):
            return raw, data
    except (ValueError, RecursionError):
        pass
    return raw, None


def load_settings(path=STORE_PATH):
    s = json.loads(json.dumps(DEFAULTS))
    try:
        _, data = _read_store(path)
    except OSError:
        return dict(s, host="", port=None, recovery_warning=UNREADABLE)
    if data is None:
        return dict(s, host="", port=None, recovery_warning=DAMAGED)
    if isinstance(data, dict):
        for k, v in data.items():
            if k == "allow" and isinstance(v, dict):
                for src in SOURCES:
                    if src in v:
                        s["allow"][src] = v[src] is True
            elif k in ("position", "enabled"):
                s[k] = v is True
            elif k == "port":
                # A damaged destination must not send credentials or data to the default broker.
                s[k] = v if valid_port(v) else None
            elif k == "keepalive":
                if type(v) is int and 1 <= v <= 65535:
                    s[k] = v
            elif k in DEFAULTS and k != "allow" and isinstance(v, str):
                s[k] = v
    # A later request for fix status alone must never revive location sharing.
    if not s["allow"]["gps"]:
        s["position"] = False
    return s


def update_fields(settings, host=None, port=None, base_topic=None, username=None, password=None):
    """Return a copy of settings with the broker fields the user typed folded in (#465). Pure: the GUI reads
    its entry boxes, this validates and merges them, save_settings writes the result. A None argument leaves a
    field unchanged; a blank host or topic falls back to the default; an invalid port raises ValueError."""
    out = json.loads(json.dumps(settings))
    if host is not None:
        out["host"] = str(host).strip() or DEFAULTS["host"]
    if base_topic is not None:
        out["base_topic"] = str(base_topic).strip() or DEFAULTS["base_topic"]
    if username is not None:
        out["username"] = str(username)
    if password is not None:
        out["password"] = str(password)
    if port is not None:
        out["port"] = parse_port(port)
    return out


def save_settings(settings, path=STORE_PATH):
    if not valid_port(settings.get("port")):
        raise ValueError(PORT_ERROR)
    raw, data = _read_store(path)
    if data is None:
        if not settings.get("host") or settings.get("enabled"):
            raise ValueError(DAMAGED)
        atomic_write_bytes(os.fspath(path) + ".corrupt", raw, mode=0o600)
    clean = dict(settings)
    clean.pop("recovery_warning", None)
    atomic_write_text(path, json.dumps(clean, indent=1), mode=0o600)


# ---------------------------------------------------------------- MQTT 3.1.1 packets

def _varint(n):
    out = bytearray()
    while True:
        b = n % 128
        n //= 128
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def _str(s):
    b = s.encode("utf-8") if isinstance(s, str) else bytes(s)
    return struct.pack("!H", len(b)) + b


def connect_packet(client_id, keepalive=60, username="", password="", status_topic=None):
    flags = 0x02  # clean session
    payload = _str(client_id)
    if status_topic:
        flags |= 0x24  # Will Flag and Will Retain, QoS 0
        payload += _str(status_topic) + _str("offline")
    if username:
        flags |= 0x80
        payload += _str(username)
        if password:
            flags |= 0x40
            payload += _str(password)
    var = _str("MQTT") + bytes([4, flags]) + struct.pack("!H", int(keepalive))
    body = var + payload
    return bytes([0x10]) + _varint(len(body)) + body


def publish_packet(topic, payload, retain=False):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    body = _str(topic) + payload
    return bytes([0x30 | (1 if retain else 0)]) + _varint(len(body)) + body


PINGREQ = b"\xc0\x00"
DISCONNECT = b"\xe0\x00"


def parse_packets(data):
    """Split a byte stream into (type, flags, body) tuples; for tests and CONNACK reading."""
    out, i = [], 0
    while i < len(data):
        h = data[i]
        i += 1
        mult, n = 1, 0
        while True:
            b = data[i]
            i += 1
            n += (b & 0x7F) * mult
            mult *= 128
            if not b & 0x80:
                break
        out.append((h >> 4, h & 0x0F, data[i:i + n]))
        i += n
    return out


class MiniClient:
    """Publish only MQTT 3.1.1 client over a plain TCP socket."""

    def __init__(self, host, port=1883, client_id="aiov2-ops", keepalive=60, username="", password="",
                 timeout=5.0, status_topic=None):
        self.host, self.port, self.client_id = host, int(port), client_id
        self.keepalive, self.username, self.password = int(keepalive), username, password
        self.timeout = timeout
        self.status_topic = status_topic
        self.sock = None
        self._last = 0.0
        self._lock = threading.Lock()

    @staticmethod
    def _expect(sock, expected):
        """The publish-only QoS 0 connection receives just CONNACK and PINGRESP."""
        while expected:
            chunk = sock.recv(len(expected))
            if not chunk or not expected.startswith(chunk):
                raise ConnectionError("Broker refused or interrupted the MQTT session.")
            expected = expected[len(chunk):]

    def connect(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        try:
            s.sendall(connect_packet(self.client_id, self.keepalive, self.username, self.password,
                                     self.status_topic))
            # Clean session requires session-present to be zero.
            self._expect(s, b"\x20\x02\x00\x00")
        except (OSError, ValueError, struct.error):
            s.close()
            raise
        self.sock = s
        self._last = time.monotonic()

    def publish(self, topic, payload, retain=False):
        with self._lock:
            if self.sock is None:
                raise ConnectionError("not connected")
            self.sock.sendall(publish_packet(topic, payload, retain))

    def ping_if_due(self, now=None):
        # A successful local write is not evidence that the broker is still
        # responding. Check even when regular telemetry fills the socket.
        now = time.monotonic() if now is None else now
        with self._lock:
            if self.sock is not None and now - self._last >= self.keepalive / 2:
                try:
                    self.sock.sendall(PINGREQ)
                    self._expect(self.sock, b"\xd0\x00")
                except OSError:
                    sock, self.sock = self.sock, None
                    sock.close()
                    raise
                self._last = now
                return True
        return False

    def disconnect(self):
        with self._lock:
            if self.sock is not None:
                try:
                    self.sock.sendall(DISCONNECT)
                except OSError:
                    pass
                self.sock.close()
                self.sock = None

    @property
    def connected(self):
        return self.sock is not None


class PahoClient:  # pragma: no cover - only when paho is installed
    def __init__(self, host, port=1883, client_id="aiov2-ops", keepalive=60, username="", password="",
                 timeout=5.0, status_topic=None):
        # The CLI and desktop end the session on disconnect. Only an explicit
        # restart should bring it online again and republish discovery.
        version = (_paho.CallbackAPIVersion.VERSION2,) if hasattr(_paho, "CallbackAPIVersion") else ()
        self.c = _paho.Client(*version, client_id=client_id, reconnect_on_failure=False)
        if status_topic:
            self.c.will_set(status_topic, "offline", qos=0, retain=True)
        if username:
            self.c.username_pw_set(username, password or None)
        self.host, self.port, self.keepalive = host, int(port), int(keepalive)
        self.timeout = timeout

    def connect(self):
        # connect() only opens TCP. Wait for the broker's CONNACK before
        # the foreground command reports that the bridge is running.
        answered = threading.Event()
        self.c.on_connect = lambda *args: answered.set()
        self.c.connect(self.host, self.port, self.keepalive)
        self.c.loop_start()
        if not answered.wait(self.timeout) or not self.connected:
            self.disconnect()
            raise ConnectionError("broker refused the connection or did not answer")

    def publish(self, topic, payload, retain=False):
        info = self.c.publish(topic, payload, qos=0, retain=retain)
        if info.rc != 0:
            raise ConnectionError("MQTT client rejected the publication")

    def ping_if_due(self, now=None):
        return False  # paho's loop handles keepalive

    def disconnect(self):
        try:
            self.c.disconnect()
        finally:
            self.c.loop_stop()

    @property
    def connected(self):
        return self.c.is_connected()


def make_client(settings, force_mini=False):
    args = (settings["host"], settings["port"], settings["client_id"], settings["keepalive"],
            settings.get("username", ""), settings.get("password", ""))
    topic = Discovery(settings).availability_topic
    if not force_mini and _paho is not None:
        try:
            return PahoClient(*args, status_topic=topic)
        except TypeError as exc:
            # Older Paho versions cannot turn off automatic reconnection.
            if "reconnect_on_failure" not in str(exc):
                raise
    return MiniClient(*args, status_topic=topic)


# ---------------------------------------------------------------- Home Assistant discovery

def slug(text):
    return re.sub(r"[^a-z0-9_]+", "_", str(text).lower()).strip("_") or "x"


# (key, name, unit, device_class, state_class)
BATTERY_FIELDS = (
    ("percent", "Battery", "%", "battery", "measurement"),
    ("voltage", "Battery voltage", "V", "voltage", "measurement"),
    ("current", "Battery current", "A", "current", "measurement"),
    ("charging", "Charging", None, None, None),
)
GPS_FIELDS = (
    ("fix", "GPS fix", None, None, None),
    ("satellites", "Satellites", None, None, "measurement"),
)
POSITION_FIELDS = (
    ("latitude", "Latitude", "°", None, None),
    ("longitude", "Longitude", "°", None, None),
    ("altitude", "Altitude", "m", "distance", "measurement"),
)
SENSOR_UNITS = {
    "temperature_C": ("°C", "temperature"), "temperature_F": ("°F", "temperature"),
    "humidity": ("%", "humidity"), "pressure_hPa": ("hPa", "pressure"), "pressure_kPa": ("kPa", "pressure"),
    "battery_ok": (None, None), "wind_avg_km_h": ("km/h", "wind_speed"), "wind_max_km_h": ("km/h", "wind_speed"),
    "wind_avg_m_s": ("m/s", "wind_speed"), "rain_mm": ("mm", "precipitation"), "power_W": ("W", "power"),
    "energy_kWh": ("kWh", "energy"), "rssi": ("dB", "signal_strength"), "snr": ("dB", None),
}
MESH_FIELDS = (
    ("snr", "SNR", "dB", None, "measurement"),
    ("rssi", "RSSI", "dBm", "signal_strength", "measurement"),
    ("battery", "Battery", "%", "battery", "measurement"),
    ("last_heard", "Last heard", None, "timestamp", None),
)


class Discovery:
    def __init__(self, settings):
        self.prefix = settings.get("discovery_prefix", "homeassistant").strip("/")
        self.base = settings.get("base_topic", "aiov2").strip("/")
        self.node = slug(settings.get("client_id", "aiov2-ops"))

    def state_topic(self, group, obj):
        return "%s/%s/%s/state" % (self.base, slug(group), slug(obj))

    @property
    def availability_topic(self):
        return "%s/status" % self.base

    def config(self, group, obj, key, name, unit=None, device_class=None, state_class=None, device=None):
        uid = "%s_%s_%s_%s" % (self.node, slug(group), slug(obj), slug(key))
        cfg = {
            "name": name,
            "unique_id": uid,
            "object_id": uid,
            "state_topic": self.state_topic(group, obj),
            # A sibling update resets Home Assistant's expiry on this shared
            # topic. Explicitly clear absent readings, preserving false and zero.
            "value_template": "{{ value_json.%s | default('None') }}" % slug(key),
            "availability_topic": self.availability_topic,
            "expire_after": 30,
            "device": device or {"identifiers": [self.node], "name": "AIO v2 uConsole", "manufacturer": "AceMedia"},
        }
        if unit:
            cfg["unit_of_measurement"] = unit
        if device_class:
            cfg["device_class"] = device_class
        if state_class:
            cfg["state_class"] = state_class
        topic = "%s/sensor/%s/%s/config" % (self.prefix, self.node, uid)
        return topic, cfg


def numeric_fields(values):
    if not isinstance(values, dict):
        return {}
    return {key: value for key, value in values.items()
            if type(value) is bool or type(value) is int and abs(value) < 2 ** 53
            or type(value) is float and math.isfinite(value)}


def power_readings(snap, allow):
    """Use the same approved controller fields for the CLI and desktop."""
    if not isinstance(snap, dict):
        return
    power = snap.get("power")
    if allow.get("battery") is True and isinstance(power, dict):
        values = numeric_fields(dict(percent=power.get("capacity"), voltage=power.get("voltage"),
                               current=power.get("current")))
        if power.get("direction") in ("charging", "discharging", "idle"):
            values["charging"] = power["direction"] == "charging"
        if values:
            yield "battery", (values,)
    rails = snap.get("rails") or {}
    if allow.get("rails") is True and isinstance(rails, dict):
        values = {k: {"on": v == "on"} for k, v in rails.items()
                  if k in ("USB", "LORA", "GPS", "SDR") and v in ("on", "off")}
        if values:
            yield "rails", (values,)


class BridgeLogic:
    """Turns source snapshots into (topic, payload, retain) messages, honouring the allow list."""

    def __init__(self, settings):
        self.settings = settings
        self.disc = Discovery(settings)
        self.announced = set()

    def allowed(self, source):
        return self.settings.get("allow", {}).get(source) is True

    def _emit(self, group, obj, values, fields, device=None):
        msgs = []
        state = {}
        for key, name, unit, dc, sc in fields:
            if key not in values:
                continue
            k = slug(key)
            state[k] = values[key]
            topic, cfg = self.disc.config(group, obj, key, name, unit, dc, sc, device)
            if topic not in self.announced:
                self.announced.add(topic)
                msgs.append((topic, json.dumps(cfg), True))
        if state:
            msgs.append((self.disc.state_topic(group, obj), json.dumps(state), False))
        return msgs

    def battery(self, snap):
        if not self.allowed("battery") or not snap:
            return []
        return self._emit("power", "battery", numeric_fields(snap), BATTERY_FIELDS)

    def rails(self, rails):
        """rails: {rail_name: {"voltage": V, "current": A, "on": bool}}."""
        if not self.allowed("rails") or not isinstance(rails, dict):
            return []
        msgs = []
        for rail, v in rails.items():
            fields = (("voltage", "%s voltage" % rail, "V", "voltage", "measurement"),
                      ("current", "%s current" % rail, "A", "current", "measurement"),
                      ("on", "%s on" % rail, None, None, None))
            msgs += self._emit("rails", rail, numeric_fields(v), fields)
        return msgs

    def gps(self, snap):
        if not self.allowed("gps") or not isinstance(snap, dict):
            return []
        # The desktop and CLI normally send a boolean. Older callers use a fix label.
        fix = snap.get("fix")
        values = numeric_fields(snap)
        if type(fix) is str and fix in ("2D", "3D"):
            values["fix"] = fix
        elif type(fix) is not bool:
            values.pop("fix", None)
        located = fix is True or (type(fix) is str and fix in ("2D", "3D"))
        for key, limit in (("latitude", 90), ("longitude", 180), ("altitude", None)):
            value = values.get(key)
            if isinstance(value, bool) or (value is not None and limit is not None and abs(value) > limit):
                values.pop(key, None)
        fields = GPS_FIELDS + (POSITION_FIELDS if located and self.settings.get("position") is True else ())
        return self._emit("gps", "fix", values, fields)

    def sensor433(self, device_key, model, fields_values):
        if not self.allowed("sensors433"):
            return []
        dev = {"identifiers": ["%s_433_%s" % (self.disc.node, slug(device_key))], "name": str(model),
               "via_device": self.disc.node}
        # CLI decoder records can contain free text or nested metadata even under
        # a known measurement key. Filter before announcing any discovery entity.
        fields_values = numeric_fields(fields_values)
        fields = []
        for k in fields_values:
            if k in SENSOR_UNITS:
                unit, dc = SENSOR_UNITS[k]
                state_class = "total" if dc == "energy" else "measurement" if unit else None
                fields.append((k, k.replace("_", " "), unit, dc, state_class))
        return self._emit("sensors433", device_key, fields_values, fields, dev)

    def mesh_node(self, node_id, name, values):
        if not self.allowed("mesh"):
            return []
        # The position switch covers only this kit's own GPS fix.
        fields = MESH_FIELDS
        dev = {"identifiers": ["%s_mesh_%s" % (self.disc.node, slug(node_id))], "name": str(name or node_id),
               "via_device": self.disc.node}
        readings = numeric_fields(values)
        stamp = values.get("last_heard") if isinstance(values, dict) else None
        if isinstance(stamp, str):
            from datetime import datetime
            try:
                heard = datetime.fromisoformat(stamp)
            except ValueError:
                pass
            else:
                if heard.tzinfo is not None:
                    readings["last_heard"] = heard.isoformat()
        return self._emit("mesh", node_id, readings, fields, dev)


# ---------------------------------------------------------------- runner

class MqttBridge:
    """Owns the client; the GUI or engine calls the publish_* methods from its existing poll ticks."""

    def __init__(self, settings=None, client_factory=make_client):
        self.settings = settings if settings is not None else load_settings()
        self.settings = dict(self.settings)
        if not self.settings.get("alias_seed"):
            self.settings["alias_seed"] = secrets.token_hex(32)
        self.logic = BridgeLogic(self.settings)
        self._factory = client_factory
        self.client = None
        self.last_error = ""
        self.sent = 0

    def start(self):
        # Tear down any existing client and its Paho network loop before making a new one, or the old
        # background thread survives and can reconnect behind the replacement.
        if self.client is not None:
            self.stop()
        if not valid_port(self.settings.get("port")):
            self.last_error = PORT_ERROR
            return False
        try:
            self.client = self._factory(self.settings)
            self.client.connect()
            self.client.publish(self.logic.disc.availability_topic, "online", retain=True)
            self.last_error = ""
            return True
        except (OSError, ValueError, RuntimeError):
            self.last_error = "Broker refused the connection or did not answer."
            self._disconnect()
            return False

    def _disconnect(self):
        client, self.client = self.client, None
        self.logic.announced.clear()
        if client is not None:
            try:
                client.disconnect()
            except (OSError, ValueError, RuntimeError):
                if not self.last_error:
                    self.last_error = "MQTT disconnect failed."

    def stop(self):
        try:
            if self.client is not None:
                self.client.publish(self.logic.disc.availability_topic, "offline", retain=True)
        except (OSError, ValueError, RuntimeError):
            self.last_error = "Could not publish offline status."
        finally:
            self._disconnect()

    def _unannounce(self, msgs):
        """Undo the announcement BridgeLogic recorded for config messages that were not published, so
        Home Assistant discovery is retried once the broker is back."""
        for topic, _payload, _retain in msgs:
            if topic.endswith("/config"):
                self.logic.announced.discard(topic)

    def _send(self, msgs):
        if self.client is None:
            self._unannounce(msgs)
            return 0
        try:
            for topic, payload, retain in msgs:
                self.client.publish(topic, payload, retain)
            self.client.ping_if_due()
        except (OSError, ValueError, RuntimeError):
            self.last_error = "Broker publication failed."
            self._disconnect()
            return 0
        self.sent += len(msgs)
        return len(msgs)

    def publish_battery(self, snap):
        return self._send(self.logic.battery(snap))

    def publish_rails(self, rails):
        return self._send(self.logic.rails(rails))

    def publish_gps(self, snap):
        return self._send(self.logic.gps(snap))

    def _alias(self, group, key):
        # Only a local pseudonym enters the retained discovery topic and device name.
        seed = self.settings["alias_seed"].encode()
        return hmac.digest(seed, f"{group}:{key}".encode(), "sha256").hex()[:16]

    def publish_sensor433(self, device_key, model, values):
        alias = self._alias("sensor", device_key)
        return self._send(self.logic.sensor433(alias, "Sensor " + alias, values))

    def publish_mesh_node(self, node_id, name, values):
        alias = self._alias("mesh", node_id)
        return self._send(self.logic.mesh_node(alias, "Node " + alias, values))
