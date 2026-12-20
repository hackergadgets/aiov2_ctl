"""Synthetic readings only. Do not create broker sessions or receivers."""
from types import SimpleNamespace
import threading

from ops_agent.sensors433 import Device
from ops_gui import decoders_panel, mqtt_telemetry


def test_recent_sensor_packets_do_not_refresh_unrelated_or_evicted_measurements(monkeypatch):
    sensor = Device("example", "weather", 1, None, history_len=3)
    tracker = SimpleNamespace(lock=threading.Lock(), devices={"example": sensor})
    monkeypatch.setattr(decoders_panel, "_SENSOR_TRACKER", tracker)
    sensor.add({"temperature_C": 9}, 600)
    sensor.add({"humidity": 65}, 990)
    sensor.add({"rain_mm": 4}, 1000)

    def batch():
        return list(mqtt_telemetry.readings(SimpleNamespace(snap={}), {"allow": {"sensors433": True}}, now=1000))

    assert batch() == [("sensor433", ("example", None, {"humidity": 65, "rain_mm": 4}))]
    for _ in range(3):
        sensor.add({"rain_mm": 0}, 1000)
    assert batch() == [("sensor433", ("example", None, {"rain_mm": 0}))]
    assert sensor.last["humidity"] == 65


def test_gps_sky_expires_independently_and_two_dimensional_fix_has_no_height(monkeypatch):
    engine = SimpleNamespace(last_sky_time=990)
    win = SimpleNamespace(snap={}, gps_widget=SimpleNamespace(live=SimpleNamespace(gps=engine)))
    data = {"fix": {"mode": 2, "lat": 52, "lon": 0, "alt": 32}, "used": 5}
    held = {"gps": {"state": "active", "data": data}}
    monkeypatch.setattr(mqtt_telemetry.radio_snapshot, "capture", lambda *a, **kw: held)

    def gps():
        opts = {"allow": {"gps": True}, "position": True}
        return dict(mqtt_telemetry.readings(win, opts, now=1000))["gps"][0]

    assert gps() == {"fix": True, "latitude": 52, "longitude": 0}
    engine.last_sky_time = 999
    data["fix"]["mode"] = 3
    assert gps()["satellites"] == 5 and gps()["altitude"] == 32
    win.last_good_snapshot = SimpleNamespace(refreshed_at=970)
    assert gps() == {"fix": False}
