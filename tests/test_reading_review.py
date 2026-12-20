"""Only synthetic observations. Never start a session, chart worker or radios."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_gui import dialogs, everything, reading_review as review, survey


@pytest.mark.parametrize("age", [None, -1, 21, True, float("nan"), float("inf")])
def test_bad_or_stale_source_age(age):
    part = {"state": "active", "age": age, "data": {"survey_aps": [{"last": 100}]}}
    assert "stale" in review.status(part, "survey_aps", 100)


def test_old_observations_do_not_become_fresh_on_refresh():
    rows = survey.ap_rows({"t": 100, "aps": [{"last": 60}, {}, {"last": 110}]})
    assert rows[0]["last"] == 60 and "last" not in rows[1]
    part = {"state": "active", "age": 1, "data": {"survey_aps": rows}}
    assert "no recent" in review.status(part, "survey_aps", 101)
    rows.append({"last": 92})
    assert "9 s old" in review.status(part, "survey_aps", 101)
    part["state"] = "idle"
    assert review.status(part, "survey_aps", 101) == "idle"


def test_missing_input_and_zero_counts_are_inconclusive(monkeypatch):
    monkeypatch.setattr(review.radio_snapshot, "capture", Mock(side_effect=RuntimeError))
    session = SimpleNamespace(samples=[{"wifi": {"nets": 0}, "bt": {"addrs": -1},
                                         "sdr": {"noise_db": float("nan")}}, {}])
    text = review.report(None, session)
    assert text.count("unavailable") == 3
    assert "1 of 2 samples" in text and text.count("no recorded values") == 2
    assert "cannot establish" in text and "zero counts do not rule out" in text


def test_review_button_reads_only_cached_state(monkeypatch):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(review.time, "time", lambda: 100)
    held = SimpleNamespace(feed=True, snapshot_at=99, ap_list=[{"last": 95, "ssid": "PRIVATE"}])
    bt = SimpleNamespace(feed=True, last_snap={"t": 99, "devices": [{"last": 97, "addr": "PRIVATE"}]})
    sdr = SimpleNamespace(active=True, last_fft_success_time=97, spectrum=[-85, -84])
    win = SimpleNamespace(wifi_panel=SimpleNamespace(survey=held),
                          pages={"Bluetooth": bt, "SDR": SimpleNamespace(sdr=sdr)})
    info = Mock()
    monkeypatch.setattr(dialogs, "info", info)
    page = everything.build_page(win)
    try:
        page.review_readings.click()
        text = info.call_args.args[1]
        assert "5 s old" in text and "3 s old" in text and "one receiver window" in text
        assert "PRIVATE" not in text and "cannot establish" in text
        assert page.writer is page.session is None and not page.timer.isActive()
        held.ap_list = []
        bt.feed = None
        sdr.spectrum = []
        page.review_readings.click()
        text = info.call_args.args[1]
        assert "no observations" in text and "idle" in text and "no current spectrum" in text
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_full_review_fits_short_screen(monkeypatch):
    from PyQt6.QtWidgets import QApplication, QDialog
    from ops_gui import style
    app = QApplication.instance() or QApplication([])
    previous = style.SPECTRAL, style.theme()
    held = {key: {"state": "active", "age": 1, "data": {field: [{"last": 10}]}}
            for key, _, field in review.SOURCES}
    monkeypatch.setattr(review.radio_snapshot, "capture", Mock(return_value=held))
    session = SimpleNamespace(samples=[{"wifi": {"nets": 0}, "bt": {"addrs": 0},
                                         "sdr": {"noise_db": -80}}] * 5000)
    sizes = []
    def measure(dialog):
        dialog.show()
        app.processEvents()
        sizes.append(dialog.size())
        dialog.reject()
    monkeypatch.setattr(QDialog, "exec", measure)
    try:
        for skin in (None, "orbiter", "cyber", "terminal"):
            style.switch(app, skin, save=False)
            dialogs.info(None, review.report(None, session), title="Reading coverage", text_width=620)
            assert sizes[-1].height() <= 480 and sizes[-1].width() <= 1280
    finally:
        style.switch(app, previous[0], mode=previous[1], save=False)
