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
