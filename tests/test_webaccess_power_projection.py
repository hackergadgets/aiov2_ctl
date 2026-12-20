"""Controller and request doubles only. No services or network listeners."""
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent import webaccess as wa


def snapshot(monkeypatch, status):
    command = ["aiov2_ctl", "--status", "--json"]
    run = Mock(return_value=subprocess.CompletedProcess(command, 0, json.dumps(status)))
    monkeypatch.setattr(wa.subprocess, "run", run)
    result = wa.default_snapshot()
    run.assert_called_once_with(command, check=True, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=4)
    return result


def test_allowlisted_power_and_guard(monkeypatch):
    status = {"power": {"capacity": 50, "direction": "discharging", "power": 4, "current": 1.2,
                        "energy_full_wh": 20, "capacity_source": "gauge", "mode": "private"},
              "gauge_warning": False,
              "battery_guard": {"warning": "low", "reading": True, "safe_shutdown": False,
                                "load_shed": True, "note": "private", "last_unclean": {"path": "private"}},
              "companions": ["private"], "gps": {"lat": 3}}
    result = snapshot(monkeypatch, status)
    assert result["battery"] == dict(percent=50, volts=None, charging=False, watts=4, amps=1.2,
                                     runtime_minutes=150, gauge_warning=False, estimated=False)
    assert result["guard"] == dict(reading=True, warning="low", safe_shutdown=False, load_shed=True)
    assert "private" not in json.dumps(result)
    assert result["gps"]["lat"] is None


@pytest.mark.parametrize("bad", [True, -1, 10**400, float("inf"), float("nan"), "private", {}])
def test_malformed_data_cannot_escape(monkeypatch, bad):
    result = snapshot(monkeypatch, {"power": {"capacity": 40, "direction": "discharging",
                                              "energy_full_wh": 20, "power": bad, "current": bad},
                                    "gauge_warning": "private",
                                    "battery_guard": {"reading": False, "warning": "low",
                                                      "safe_shutdown": 1, "load_shed": "false"}})
    assert result["battery"] == dict(percent=40, volts=None, charging=False)
    assert result["guard"] == {"reading": False}
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("change", [{"power": 0}, {"direction": "charging"}, {"direction": "idle"},
                                    {"energy_full_wh": None}, {"energy_full_wh": 201}, {"capacity": False}])
def test_no_estimate_without_known_capacity_and_drain(monkeypatch, change):
    power = dict(capacity=50, direction="discharging", power=4, energy_full_wh=20)
    power.update(change)
    result = snapshot(monkeypatch, {"power": power, "battery_guard": {"reading": True, "warning": "private"}})
    assert "runtime_minutes" not in result["battery"]
    assert result["guard"] == {"reading": True}


@pytest.mark.parametrize("change,code,reason", [("expiry", 503, "off"), ("reopen", 503, "off"),
                                                 ("paired", 401, "pair"), ("full", 401, "login")])
def test_status_rechecks_access_after_blocking_snapshot(change, code, reason):
    clock = Mock(return_value=100)
    window = wa.AccessWindow(clock)
    window.open_for(10)
    passes = Mock()
    passes.paired.return_value = passes.full.return_value = True

    def snapshot_during_change():
        if change == "expiry":
            clock.return_value = 111
        elif change == "reopen":
            window.close()
            window.open_for(10)
        else:
            getattr(passes, change).return_value = False
        return {"reading": "private"}

    handler = SimpleNamespace(wa=SimpleNamespace(window=window, passes=passes, snapshot=snapshot_during_change),
                              path="/api/status", gate=lambda: True, headers={"Cookie": "test"},
                              server=SimpleNamespace(scheme="http"), json=Mock())
    wa.Handler.do_GET(handler)
    handler.json.assert_called_once_with(code, {"ok": False, reason: True})

def test_warned_gauge_suppresses_forecast_and_marks_estimated_capacity(monkeypatch):
    power = dict(capacity=40, direction="discharging", power=4, energy_full_wh=20, capacity_source="voltage")
    status = dict(power=power, gauge_warning=True)
    result = snapshot(monkeypatch, status)["battery"]
    assert result["estimated"] is True and result["gauge_warning"] is True
    assert "runtime_minutes" not in result
    del power["capacity_source"]
    status["battery_guard"] = dict(reading=True, percent=40, estimated=True)
    assert snapshot(monkeypatch, status)["battery"]["estimated"] is True
    status["battery_guard"]["percent"] = 50
    assert "estimated" not in snapshot(monkeypatch, status)["battery"]
