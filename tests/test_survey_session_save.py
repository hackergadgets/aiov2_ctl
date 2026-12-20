"""Only local synthetic session files. No radio or controller access."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import survey


@pytest.fixture
def recovered(tmp_path, monkeypatch):
    pytest.importorskip("PyQt6.QtWidgets")
    monkeypatch.setattr(survey, "captures_dir", lambda directory=None: str(tmp_path))
    monkeypatch.setattr(survey.position, "current", lambda win: None)
    monkeypatch.setattr(survey.sense, "air_available", Mock(side_effect=AssertionError("unexpected device check")))
    log = survey.WigleLog()
    log.nets["example"] = {"first": 1000, "rssi": -50, "lat": 1, "lon": 2,
                           "ssid": "example", "auth": "", "channel": ""}
    assert log.checkpoint()
    page = survey.build_page(SimpleNamespace(activity=Mock(), theme="dark", sync_wifi_monitor=Mock()))
    try:
        yield page
    finally:
        page.logscreen.timer.stop()
        page.logscreen.deleteLater()
        page.deleteLater()


def test_failed_save_blocks_replacement_and_keeps_private_copy(recovered, monkeypatch, tmp_path):
    page = recovered
    original = page.log
    with monkeypatch.context() as patch:
        patch.setattr(original, "save", Mock(side_effect=OSError("disk full")))
        page.logscreen.toggle()
    assert "disk full" in page.logscreen.note.text()
    assert page.log is original and page.recovered
    assert not page.timer.isActive()
    assert survey.WigleLog.recover().nets == original.nets
    assert page.save_log()
    assert len(list(tmp_path.glob("*.csv"))) == 1
    assert not page.recovered
    assert survey.WigleLog.recover() is None


def test_stopping_does_not_claim_a_failed_write_was_saved(recovered, monkeypatch):
    page = recovered
    page.feed = SimpleNamespace(stop=lambda: True)
    page.drive.setChecked(True)
    monkeypatch.setattr(page.log, "save", Mock(side_effect=OSError("disk full")))
    page.logscreen.toggle()
    assert "disk full" in page.logscreen.note.text()
    assert survey.WigleLog.recover().nets == page.log.nets
