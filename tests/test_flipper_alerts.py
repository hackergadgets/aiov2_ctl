"""Notification forwarding uses only mocked detection and serial commands."""
from unittest.mock import Mock

from ops_gui import data, notify


def test_alerts_are_opt_in_and_attached(monkeypatch):
    alerts = notify.FlipperAlerts()
    attached = Mock(return_value=False)
    monkeypatch.setattr(data, "flipper_plugged", attached)
    thread = Mock()
    monkeypatch.setattr(notify.threading, "Thread", thread)
    monkeypatch.delenv("AIO_FLIPPER_ALERTS", raising=False)
    alerts({"source": "mesh"})
    attached.assert_not_called()
    monkeypatch.setenv("AIO_FLIPPER_ALERTS", "1")
    alerts({"source": "mesh"})
    attached.assert_called_once()
    thread.assert_not_called()
    attached.return_value = True
    alerts({"source": "gps"})
    thread.assert_not_called()
    alerts({"source": "mesh"})
    alerts({"source": "rails"})
    thread.assert_called_once()


def test_alert_worker_releases_lock_after_timeout(monkeypatch):
    alerts = notify.FlipperAlerts()
    alerts.busy.acquire()
    run = Mock(side_effect=notify.subprocess.TimeoutExpired("aiov2_ctl", 10))
    monkeypatch.setattr(notify.subprocess, "run", run)
    alerts.send()
    assert not alerts.busy.locked()
    assert run.call_args.args[0] == ["aiov2_ctl", "--flipper", "alert", "--yes"]
    assert run.call_args.kwargs["timeout"] == 10
