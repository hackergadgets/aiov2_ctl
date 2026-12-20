from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication, QPushButton

from ops_gui import gps_track as gps


@pytest.fixture
def page(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])

    class Switch(QPushButton):
        def show_state(self, value):
            self.on = value

    monkeypatch.setattr(gps.favourites, "load", lambda: {})
    monkeypatch.setattr(gps, "gps_dir", lambda: str(tmp_path))
    view = gps.build_page(None, Switch, lambda: None)
    yield view
    view.close()
    view.deleteLater()
    app.processEvents()


def fix(lat):
    return {"lat": lat, "lon": 1, "mode": 3}


def full(*a, **kw):
    raise OSError("storage full")


def test_collision_and_no_empty_file(page, tmp_path, monkeypatch):
    name = tmp_path / "track.gpx"
    monkeypatch.setattr(gps, "new_track_path", lambda: str(name))
    page.start()
    page.stop()
    assert not name.exists()
    page.start()
    name.write_bytes(b"older outing")
    page.feed(fix(1))
    page.stop()
    assert name.read_bytes() == b"older outing"
    assert Path(page.path).name == "track-2.gpx"
    assert Path(page.path).stat().st_mode & 0o777 == 0o600


def test_failed_checkpoint_and_final_save_keep_points_for_retry(page, monkeypatch):
    page.start()
    with monkeypatch.context() as m:
        m.setattr(gps, "publish_new", full)
        page.feed(fix(1))
        page.feed(fix(2))
        assert "unconfirmed" in page.note.text()
        page.leaving()
        assert not page.recording and page.retry_save
        page.switch.click()
        assert len(page.track) == 2 and not page.switch.on
        assert "retry" in page.note.text()
    page.switch.click()
    assert not page.retry_save and not page.recording and not page.switch.on
    assert Path(page.path).read_text().count("<trkpt ") == 2


def test_limit_and_failed_final_write_do_not_erase_checkpoint(page, monkeypatch):
    monkeypatch.setattr(gps, "MAX_POINTS", 2)
    page.start()
    page.feed(fix(1))
    with monkeypatch.context() as m:
        m.setattr(gps, "write_track", full)
        page.feed(fix(2))
        assert not page.recording and "limit" in page.note.text() and page.retry_save
        assert Path(page.path).read_text().count("<trkpt ") == 1
    page.toggle()
    assert Path(page.path).read_text().count("<trkpt ") == 2


def test_start_error_preserves_previous_trace(page, monkeypatch):
    page.start()
    page.feed(fix(1))
    page.stop()
    monkeypatch.setattr(gps, "new_track_path", full)
    page.start()
    assert not page.recording and not page.switch.on and len(page.track) == 1
    assert "storage full" in page.note.text()


def test_sparse_walk_checkpoints_without_another_fix(page, monkeypatch):
    from PyQt6.QtTest import QTest
    page.start()
    page.feed(fix(1))
    page.feed(fix(2))
    timer = page.checkpoint_timer
    assert timer.isActive() and timer.interval() == 30_000
    timer.start(1)
    for _ in range(100):
        QTest.qWait(10)
        if page.confirmed == 2:
            break
    assert page.confirmed == 2 and not timer.isActive() and page.recording
    assert Path(page.path).read_text().count("<trkpt ") == 2
    # Duplicate positions leave no dirty points and do not start another write.
    page.feed(fix(2))
    assert not timer.isActive()
    page.feed(fix(3))
    assert timer.isActive()
    page.leaving()
    assert not timer.isActive() and not page.recording and page.confirmed == 3


def test_timed_checkpoint_failure_retries_only_while_recording(page, monkeypatch):
    page.start()
    page.feed(fix(1))
    page.feed(fix(2))
    with monkeypatch.context() as m:
        m.setattr(gps, "write_track", full)
        page.checkpoint_timer.timeout.emit()
        assert page.checkpoint_timer.isActive() and "unconfirmed" in page.note.text()
        assert page.confirmed == 1 and page.recording
        page.stop()
        assert not page.checkpoint_timer.isActive() and page.retry_save
    page.checkpoint_timer.timeout.emit()
    assert page.retry_save and page.confirmed == 1
    page.toggle()
    assert page.confirmed == 2 and not page.retry_save


def test_count_checkpoint_cancels_pending_timer(page, monkeypatch):
    monkeypatch.setattr(gps, "SAVE_EVERY", 2)
    page.start()
    for lat in (1, 2, 3):
        page.feed(fix(lat))
    assert page.confirmed == 3 and not page.checkpoint_timer.isActive()


@pytest.mark.parametrize("replace", [False, True])
def test_changed_checkpoint_preserves_both_walks(page, replace):
    page.start()
    page.feed(fix(1))
    original = Path(page.path)
    other = gps.gpx_text([{"lat": 5, "lon": 1, "t": 1}])
    if replace:
        incoming = original.with_name("incoming.gpx")
        incoming.write_text(other)
        incoming.replace(original)
    else:
        original.write_text(other)
    page.feed(fix(2))
    page.checkpoint()
    assert original.read_text() == other
    resumed = Path(page.path)
    assert resumed != original
    assert resumed.read_text().count("<trkpt ") == 2
    page.feed(fix(3))
    page.stop()
    assert Path(page.path) == resumed
    assert resumed.read_text().count("<trkpt ") == 3
    assert original.read_text() == other


def test_changed_checkpoint_retries_without_overwriting_other_walk(page, monkeypatch):
    page.start()
    page.feed(fix(1))
    original = Path(page.path)
    original.write_text("restored walk")
    page.feed(fix(2))
    with monkeypatch.context() as m:
        m.setattr(gps, "publish_new", full)
        page.stop()
    assert page.retry_save and page.confirmed == 0
    assert "0 of 2" in page.note.text()
    page.toggle()
    assert not page.retry_save and page.confirmed == 2
    assert Path(page.path).read_text().count("<trkpt ") == 2
    assert original.read_text() == "restored walk"


def test_checkpoint_detects_equal_size_change_even_with_identical_timestamps(tmp_path, monkeypatch):
    path = tmp_path / "saved.gpx"
    path.write_bytes(b"first")
    old = path.stat()
    original = gps.os.stat

    def frozen(name, *args, **kwargs):
        if name == path:
            return old
        return original(name, *args, **kwargs)

    before = gps._checkpoint_stamp(path)
    path.write_bytes(b"other")
    with monkeypatch.context() as m:
        m.setattr(gps.os, "stat", frozen)
        assert gps._checkpoint_stamp(path) != before
