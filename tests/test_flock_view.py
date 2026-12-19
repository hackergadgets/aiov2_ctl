from types import SimpleNamespace

from ops_gui import flock_view, notify


def _win(on):
    told = []
    return SimpleNamespace(settings={"flock_watch": on}, notify_user=lambda *a: told.append(a)), told


def test_off_means_nothing_is_scored():
    win, told = _win(False)
    assert flock_view.check_wifi(win, [{"ssid": "Flock-a1b2c3", "bssid": "b4:1e:52:00:00:01"}]) == {}
    assert flock_view.check_ble(win, [{"addr": "b4:1e:52:00:00:01", "name": "FS-1234"}]) == {}
    assert told == [] and not hasattr(win, "flock_watch")


def test_on_marks_and_alerts_once_through_one_shared_watch():
    win, told = _win(True)
    aps = [{"ssid": "Flock-a1b2c3", "bssid": "b4:1e:52:00:00:01", "rssi": -60},
           {"ssid": "Home", "bssid": "00:11:22:33:44:55", "rssi": -50}]
    hits = flock_view.check_wifi(win, aps)
    assert list(hits) == ["b4:1e:52:00:00:01"]
    hit = hits["b4:1e:52:00:00:01"]
    assert flock_view.mark(hit).startswith("Flock camera? (")
    assert "hint, not proof" in flock_view.tip(hit)
    assert told and told[0][0] == "flock"
    flock_view.check_wifi(win, aps)
    assert len(told) == 1                       # repeat alerts are held back by the Watch
    assert flock_view.shared(win) is win.flock_watch
    assert flock_view.mark(None) == "" and flock_view.tip(None) == ""


def test_flock_is_a_notification_source():
    assert "flock" in notify.DEFAULTS and "flock" in dict(notify.SOURCES)
    assert "gnss" in notify.DEFAULTS
