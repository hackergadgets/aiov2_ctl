"""Copy selected, held readings on the GUI thread. Only the session worker touches MQTT."""
import threading
import time

from ops_agent import cli_link, mqtt_bridge
from ops_agent.mqtt_bridge import numeric_fields as _numbers
from . import gps_track, radio_snapshot


def _recent(stamp, now, limit=300):
    return type(stamp) in (int, float) and now - limit <= stamp <= now


def _sensor_values(device, now):
    """Device.last merges packets. Require recent evidence for each individual measurement."""
    history = getattr(device, "history", None)
    if history is None:  # Single-packet sources without a merged history.
        history = ((device.last_seen, device.last),)
    fields = {}
    for stamp, packet in reversed(history):
        for key, value in packet.items():
            if key in mqtt_bridge.SENSOR_UNITS and key not in fields:
                fields[key] = value if _recent(stamp, now) else None
    return _numbers(fields)


def _sky_current(win, now):
    panel = getattr(win, "gps_widget", None)
    engine = getattr(getattr(panel, "live", None) or panel, "gps", None)
    if not hasattr(engine, "last_sky_time"):
        return True  # Legacy snapshots without separate sky timing.
    from ops_agent.gps import STALL_AFTER
    return _recent(engine.last_sky_time, now, STALL_AFTER)


def readings(win, settings, now=None):
    """Return only approved fields. No engine is created, opened or polled."""
    now = time.time() if now is None else now
    allow = settings.get("allow", {})
    snap = win.snap or {}
    refreshed = getattr(getattr(win, "last_good_snapshot", None), "refreshed_at", None)
    snapshot_current = refreshed is None or _recent(refreshed, now, 15)
    if not snapshot_current:
        snap = {}
    yield from mqtt_bridge.power_readings(snap, allow)
    include = [key for key in ("gps", "mesh") if allow.get(key) is True]
    held = radio_snapshot.capture(win, include=include, wall_now=now) if include else {}
    if "gps" in held:
        data = held["gps"]["data"]
        active = snapshot_current and held["gps"]["state"] == "active"
        fix = data.get("fix") if active else None
        values = {"fix": bool(fix)}
        if active and _sky_current(win, now):
            values.update(_numbers({"satellites": data.get("used")}))
        if fix and settings.get("position") is True:
            values.update(_numbers(dict(latitude=fix.get("lat"), longitude=fix.get("lon"),
                                        altitude=gps_track.fix_height(fix) if fix.get("mode") == 3 else None)))
        yield "gps", (values,)
    if "mesh" in held and held["mesh"]["state"] == "active":
        for key, node in held["mesh"]["data"].get("node_info", {}).items():
            if not isinstance(node, dict):
                continue
            link = node.get("linkMetrics")
            values = {}
            if isinstance(link, dict) and _recent(link.get("time"), now):
                values.update(_numbers(dict(snr=link.get("rxSnr"), rssi=link.get("rxRssi"))))
            device = node.get("deviceMetrics")
            if isinstance(device, dict) and _recent(node.get("telemetryReceived"), now):
                battery = device.get("batteryLevel")
                if type(battery) in (int, float) and 0 <= battery <= 100:
                    values["battery"] = battery
            if values:
                yield "mesh_node", (key, None, values)
    if allow.get("sensors433") is True:
        from . import decoders_panel
        tracker = decoders_panel._SENSOR_TRACKER
        if tracker is not None:
            with tracker.lock:
                rows = [(d.key, None, _sensor_values(d, now))
                        for d in tracker.devices.values() if _recent(d.last_seen, now)]
            for row in rows:
                if row[2]:
                    yield "sensor433", row


class DesktopSession:
    """One explicit start per session, with a single replaceable batch and no offline queue."""

    def __init__(self, settings, factory=mqtt_bridge.MqttBridge, owner=cli_link._session):
        self.settings = settings
        self.bridge = factory(settings)
        self.owner = owner
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.pending = ()
        self.last_error = ""
        self.online = False
        self.thread = threading.Thread(target=self.run, name="MQTT telemetry", daemon=True)

    @property
    def client(self):
        return self.bridge.client if self.online else None

    @property
    def sent(self):
        return self.bridge.sent

    def stop(self):
        self.done.set()
        self.online = False
        with self.lock:
            self.pending = ()

    def sample(self, win):
        if self.online and not self.done.is_set():
            batch = tuple(readings(win, self.settings))
            with self.lock:
                if not self.done.is_set():
                    self.pending = batch

    def run(self):
        try:
            with self.owner("--mqtt") as session:
                if not session.acquire():
                    self.last_error = "Another MQTT session is active."
                    return
                try:
                    if self.done.is_set() or not any(self.settings["allow"].get(k) is True for k in mqtt_bridge.SOURCES):
                        return
                    if not self.bridge.start():
                        self.last_error = "Broker connection failed."
                        return
                    session.update(state="on", owner="desktop")
                    self.online = True
                    while not self.done.wait(0.25) and not session.stopping():
                        with self.lock:
                            batch, self.pending = self.pending, ()
                        for kind, args in batch:
                            if self.done.is_set() or session.stopping():
                                return
                            getattr(self.bridge, "publish_" + kind)(*args)
                            if self.bridge.client is None:
                                raise ConnectionError
                        if not self.bridge.client.connected:
                            raise ConnectionError
                        self.bridge.client.ping_if_due()
                finally:
                    self.bridge.stop()
        except Exception:
            # Broker errors can include credentials. Keep the status generic.
            self.last_error = "Bridge stopped. Check the broker and settings."
        finally:
            self.stop()
