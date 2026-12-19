"""Copy selected, held readings on the GUI thread. Only the session worker touches MQTT."""
import math
import threading
import time

from ops_agent import cli_link, mqtt_bridge
from . import radio_snapshot


def _numbers(values):
    return {key: value for key, value in values.items()
            if type(value) is bool or type(value) is int and abs(value) < 2 ** 53
            or type(value) is float and math.isfinite(value)}


def _recent(stamp, now):
    return type(stamp) in (int, float) and now - 300 <= stamp <= now


def readings(win, settings, now=None):
    """Return only approved fields. No engine is created, opened or polled."""
    now = time.time() if now is None else now
    allow = settings.get("allow", {})
    snap = win.snap or {}
    refreshed = getattr(getattr(win, "last_good_snapshot", None), "refreshed_at", None)
    if refreshed is not None and not now - 15 <= refreshed <= now:
        snap = {}
    power = snap.get("power")
    if allow.get("battery") is True and power:
        values = _numbers(dict(percent=power.get("capacity"), voltage=power.get("voltage"),
                               current=power.get("current")))
        if power.get("direction") in ("charging", "discharging", "idle"):
            values["charging"] = power["direction"] == "charging"
        if values:
            yield "battery", (values,)
    rails = snap.get("rails") or {}
    if allow.get("rails") is True:
        values = {k: {"on": v == "on"} for k, v in rails.items()
                  if k in ("USB", "LORA", "GPS", "SDR") and v in ("on", "off")}
        if values:
            yield "rails", (values,)
    include = [key for key in ("gps", "mesh") if allow.get(key) is True]
    held = radio_snapshot.capture(win, include=include, wall_now=now) if include else {}
    if "gps" in held:
        data = held["gps"]["data"]
        fix = data.get("fix") if held["gps"]["state"] == "active" else None
        values = {"fix": bool(fix)}
        if held["gps"]["state"] == "active":
            values.update(_numbers({"satellites": data.get("used")}))
        if fix and settings.get("position") is True:
            values.update(_numbers(dict(latitude=fix.get("lat"), longitude=fix.get("lon"),
                                        altitude=fix.get("alt"))))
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
                rows = [(d.key, None, _numbers({k: v for k, v in d.last.items() if k in mqtt_bridge.SENSOR_UNITS}))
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
