"""The field log samples by elapsed time but queries journalctl by wall time."""
from types import SimpleNamespace
from unittest.mock import Mock

from ops_gui import fieldlog as fl, home_panel, position, statusbar


def test_clock_correction_does_not_pause_sampling_or_change_fix_duration(monkeypatch):
    timer = Mock()
    monkeypatch.setattr("PyQt6.QtCore.QTimer", lambda win: timer)
    def worker(target, daemon, args=()):
        return SimpleNamespace(start=lambda: target(*args) if len(args) > 1 else None)

    monkeypatch.setattr(fl, "threading", SimpleNamespace(Thread=worker))
    clock = SimpleNamespace(time=Mock(return_value=10000), monotonic=Mock(return_value=0))
    monkeypatch.setattr(fl, "time", clock)
    log = Mock(failure="")
    log.news.return_value = ""
    monkeypatch.setattr(fl, "FieldLog", lambda enabled: log)
    monkeypatch.setattr(statusbar, "read_stats", lambda *_: {})
    monkeypatch.setattr(home_panel, "scan_processes", lambda: (None, None))
    monkeypatch.setattr(fl, "state_fields", lambda *_: {})
    journal = Mock(return_value=SimpleNamespace(stdout=""))
    monkeypatch.setattr(fl, "subprocess", SimpleNamespace(run=journal))
    replies = iter([[], ['{"class":"TPV","mode":3,"lat":51,"lon":1}'], []])
    monkeypatch.setattr(position, "gpsd_lines", lambda *_: next(replies))
    fl.attach(SimpleNamespace(activity=SimpleNamespace(listeners=[]), snap={"rails": {"GPS": "on"}}))
    tick = timer.timeout.connect.call_args.args[0]
    tick()
    clock.time.return_value = 6400
    clock.monotonic.return_value = 5
    tick()
    log.event.assert_any_call("gps_first_fix", seconds_since_rail_on=5, mode=3)
    clock.time.return_value = 14000
    clock.monotonic.return_value = 6
    tick()
    assert journal.call_count == 1
    clock.time.return_value = 6425
    clock.monotonic.return_value = 30
    tick()
    assert journal.call_count == 2
    assert "--since=@6395" in journal.call_args.args[0]
