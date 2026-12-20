"""Paired-phone health uses the existing controller snapshot, with no extra reads."""
import json
import subprocess
from unittest.mock import patch

import pytest

from ops_agent import webaccess


def snapshot(status):
    command = ["aiov2_ctl", "--status", "--json"]
    result = subprocess.CompletedProcess(command, 0, json.dumps(status))
    with patch.object(webaccess.subprocess, "run", return_value=result) as run:
        snap = webaccess.default_snapshot()
    run.assert_called_once_with(command, check=True, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=4)
    assert "private" not in json.dumps(snap, allow_nan=False)
    return snap


def test_health_separates_measured_and_predicted_readings():
    guard = dict(reading=True, uptime=127.85, volts_min=3.6, predicted_min_volts=3.2,
                 cutout_floor=3.3, under_floor=False, last_unclean={"path": "private"},
                 note="private", lat=2, serial="private")
    snap = snapshot(dict(battery_guard=guard, gauge_ignored=dict(ignored=0, taken=8, id="private"),
                         companions=[{"serial": "private"}], network="private", gps={"lat": 2}))
    assert snap["health"] == dict(uptime_seconds=127, gauge_ignored=0, gauge_taken=8,
                                  volts_min=3.6, predicted_min_volts=3.2, cutout_floor=3.3,
                                  under_floor=False)
    assert snap["gps"]["lat"] is None


@pytest.mark.parametrize("bad", [True, "private", float("nan"), float("inf"), -1, 10**400, None, {}])
def test_invalid_fields_are_unknown(bad):
    guard = dict(reading=True, uptime=bad, volts_min=bad, predicted_min_volts=bad,
                 cutout_floor=bad, under_floor=1)
    assert "health" not in snapshot(dict(battery_guard=guard, gauge_ignored=dict(ignored=bad, taken=8)))


@pytest.mark.parametrize("ignored,taken", [(0, 0), (5, 4), (1, True), (0, 9), (0, 1.5)])
def test_unusable_burst_does_not_report_clean_readings(ignored, taken):
    assert "health" not in snapshot(dict(gauge_ignored=dict(ignored=ignored, taken=taken)))


def test_rejected_samples_remain_visible_without_a_guard_reading():
    guard = dict(reading=False, under_floor=False, volts_min=4, uptime=12)
    snap = snapshot(dict(battery_guard=guard, gauge_ignored=dict(ignored=4, taken=4)))
    assert snap["health"] == dict(gauge_ignored=4, gauge_taken=4)
