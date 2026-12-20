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


def test_missing_port_never_probed(monkeypatch):
    probe = Mock(return_value={"connected": True})
    monkeypatch.setattr(data, "fetch_flipper_status", probe)
    for devices in (None, 2, [], ["bad"], [{"kind": "flipper", "tty": None}], [{"kind": "esp32"}]):
        assert data.companion_status({"devices": devices}) == data.FLIPPER_ABSENT
    probe.assert_not_called()
    assert data.companion_status({"devices": [{"kind": "flipper", "tty": "fake"}]}) == probe.return_value
    probe.assert_called_once()


def test_settings_follows_detection_and_unplug():
    from types import SimpleNamespace
    from ops_gui.settings_ui import follow_companion
    win = SimpleNamespace(flip_shown=False)
    tabs, bridge, panel = Mock(), Mock(), object()
    tabs.indexOf.return_value = 4
    follow_companion(win, bridge, tabs, panel)
    tabs.setTabVisible.assert_called_with(4, False)
    on_detection = bridge.flipper.connect.call_args.args[0]
    for visible in (True, False):
        win.flip_shown = visible
        on_detection({})
        tabs.setTabVisible.assert_called_with(4, visible)


def test_late_refresh_after_window_closes():
    from PyQt6 import sip
    from PyQt6.QtCore import QObject, pyqtSignal
    from ops_gui.app import _refresh_emit

    class Bridge(QObject):
        flipper = pyqtSignal(dict)

    bridge = Bridge()
    seen = []
    bridge.flipper.connect(seen.append)
    assert _refresh_emit(bridge, "flipper", {"present": True})
    sip.delete(bridge)
    assert not _refresh_emit(bridge, "flipper", {})
    assert seen == [{"present": True}]
