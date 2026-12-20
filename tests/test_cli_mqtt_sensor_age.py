"""Foreground bridge freshness with a synthetic tracker and no broker or receiver."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import cli_link, sensors433


@pytest.fixture
def foreground(monkeypatch):
    tracker = sensors433.SensorTracker(store=SimpleNamespace(pinned=set()), clock=lambda: 5000)
    runner = Mock(status="Listening on 433.92 MHz")
    runner.start.return_value = True, runner.status
    runner.running.return_value = True
    monkeypatch.setattr(sensors433, "SensorTracker", lambda: tracker)
    monkeypatch.setattr(sensors433, "Rtl433Runner", lambda _: runner)
    monkeypatch.setattr(cli_link, "time", SimpleNamespace(monotonic=lambda: 100, sleep=lambda _: None))
    bridge = Mock(settings={"allow": {"sensors433": True}})
    session = Mock()
    session.stopping.side_effect = (False, True)
    return tracker, runner, bridge, session


def test_quiet_or_future_samples_do_not_refresh_mqtt_state(foreground):
    tracker, runner, bridge, session = foreground
    for number, stamp in enumerate((0, 4699, 5001)):
        device = tracker.add_reading({"model": "Example", "id": number, "temperature_C": 15}, now=stamp)
        if not number:
            tracker.store.pinned.add(device.key)
    # One new field must not revive an older field on a multi-sensor device.
    sensor = {"model": "Indoor", "id": 9}
    tracker.add_reading(dict(sensor, humidity=80, temperature_C=10), now=4699)
    tracker.add_reading(dict(sensor, temperature_C=19, battery_ok=1), now=4700)
    tracker.add_reading(dict(sensor, temperature_C=20), now=5000)
    cli_link._serve_mqtt(bridge, session)
    bridge.publish_sensor433.assert_called_once_with("Indoor|9|", "Indoor", {"temperature_C": 20, "battery_ok": 1})
    runner.stop.assert_called_once_with()


def test_clean_receiver_exit_does_not_report_listening(foreground):
    _, runner, bridge, session = foreground
    runner.running.return_value = False
    with pytest.raises(cli_link.CliError, match="receiver stopped"):
        cli_link._serve_mqtt(bridge, session)
    bridge.publish_sensor433.assert_not_called()
    runner.stop.assert_called_once_with()


def test_clock_step_does_not_revive_superseded_field(foreground):
    tracker, _, bridge, session = foreground
    station = {"model": "Weather", "id": 1}
    tracker.add_reading(dict(station, temperature_C=18), now=4990)
    tracker.add_reading(dict(station, temperature_C=19), now=5001)
    tracker.add_reading(dict(station, humidity=60), now=5000)
    cli_link._serve_mqtt(bridge, session)
    bridge.publish_sensor433.assert_called_once_with("Weather|1|", "Weather", {"humidity": 60})


@pytest.mark.parametrize("stamp", [None, 4990, 5001, 5000])
def test_no_sky_report_does_not_publish_a_false_zero(foreground, monkeypatch, stamp):
    from ops_agent import gps

    _, _, bridge, session = foreground
    bridge.settings["allow"] = {"gps": True}
    engine = Mock(last_sky_time=stamp, sky_sats=0)
    engine.current_fix.return_value = None
    monkeypatch.setattr(gps, "GPS", lambda: engine)
    monkeypatch.setattr(cli_link.time, "time", lambda: 5000, raising=False)
    cli_link._serve_mqtt(bridge, session)
    expected = {"fix": False}
    if stamp == 5000:
        expected["satellites"] = 0
    bridge.publish_gps.assert_called_once_with(expected)
