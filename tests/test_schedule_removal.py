"""A stale capture list must not remove a replacement sharing a job ID."""
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtWidgets import QCheckBox, QDialog

from ops_agent import capture_schedule as cs
from ops_gui import sdr_panel
from tests._settle import close_widget


def test_remove_compares_the_displayed_capture(tmp_path, monkeypatch, offline_layout):
    path = tmp_path / "schedule.json"
    schedule = cs.Schedule(path)
    first = schedule.add(cs.make_job("iq", 100, 1050, 1100), 1000)
    page, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), QCheckBox)
    page.sched_timer.stop()
    page.schedule = schedule
    page.finish_capture = Mock()
    monkeypatch.setattr(QDialog, "exec", lambda self: None)
    try:
        page.open_schedule()
        dialog = next(w for w in page.findChildren(QDialog) if hasattr(w, "selected_id"))
        other = cs.Schedule(path)
        other.remove(first.id)
        replacement = other.add(cs.make_job("audio", 105, 1200, 1250, job_id=first.id), 1000)
        schedule.list()  # The panel's timer may have reloaded the schedule behind the dialog.
        dialog.remove()
        assert other.list() == [replacement]
        assert "changed" in dialog.status.text().lower()
        page.finish_capture.assert_not_called()
        dialog.remove()
        assert other.list() == []
    finally:
        close_widget(page)


def test_recheck_after_stopping_capture(tmp_path, monkeypatch, offline_layout):
    path = tmp_path / "schedule.json"
    schedule = cs.Schedule(path)
    first = schedule.add(cs.make_job("iq", 100, 1050, 1100), 1000)
    page, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), QCheckBox)
    page.sched_timer.stop()
    page.schedule = schedule
    page.finish_capture = Mock()
    monkeypatch.setattr(QDialog, "exec", lambda self: None)
    try:
        page.open_schedule()
        dialog = next(w for w in page.findChildren(QDialog) if hasattr(w, "selected_id"))
        schedule.mark_running(first.id, "original.cu8")
        dialog.remove()
        page.finish_capture.assert_not_called()
        assert schedule.get(first.id).state == "running"
        replacement = cs.make_job("audio", 105, 1200, 1250, job_id=first.id)

        def stop(job, note):
            schedule.mark_failed(job.id, note, expected=job)
            other = cs.Schedule(path)
            other.remove(first.id)
            other.add(replacement, 1000)

        page.finish_capture.side_effect = stop
        dialog.remove()
        page.finish_capture.assert_called_once()
        assert schedule.list() == [replacement]
        assert "changed" in dialog.status.text().lower()
    finally:
        close_widget(page)
