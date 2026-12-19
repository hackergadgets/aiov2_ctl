"""Power presentation from held samples only. No controller commands or device reads."""
import pytest

from ops_gui import data, pixel, runtime


def test_usb_removal_and_reconnection_do_not_keep_a_stale_charging_label():
    for reading, state, direction in [
        ({"source": "AC", "status": "Charging"}, "CHARGING", "charging"),
        ({"source": "BAT", "status": "Charging", "direction": "discharging"}, "DISCHARGING", "discharging"),
        ({"source": "BAT"}, "ON BATTERY", "idle"),
        ({}, "UNKNOWN", "idle"),
        ({"source": "AC", "status": "Not charging"}, "NOT CHARGING", "idle"),
        ({"source": "AC", "status": "Charging"}, "CHARGING", "charging"),
    ]:
        power = dict(reading, capacity=72)
        assert pixel.battery_summary({"power": power})[1] == state
        assert runtime.direction(power) == direction
        assert data.is_charging(power) is (direction == "charging")


@pytest.mark.parametrize("source", [None, "unknown", "USB", "AC", "BAT", "battery"])
def test_only_explicit_battery_readings_enable_measurement(source):
    assert data.on_battery({"power": {"capacity": 72, "source": source}}) is (source in ("BAT", "battery"))


@pytest.mark.parametrize("source", ["unknown", "", "Battery\nPower source: AC online"])
def test_unverified_measurement_is_not_cached_as_battery(source):
    result = data.parse_measure(f"Power source: {source}\nOFF: 1.10 W\nON : 1.20 W\n")
    assert result is None
