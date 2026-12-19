"""Synthetic frames and writer counters only. The panel is never activated."""
from types import SimpleNamespace

import pytest

from ops_gui import clicks, waterfall_fps as fps


def writer():
    return SimpleNamespace(stopped=None, meta={"bytes": 700, "dropped_bytes": 10})


def test_two_windows_count_only_fresh_paints_and_writer_deltas():
    meter = fps.Comparison()
    fd, settings, rec = object(), (2400000, 800, 300, False), writer()
    assert "first" in meter.begin(0, 0, fd, settings, rec)
    assert not meter.running
    meter.begin(0, 0, fd, settings, None)
    for n in range(1, 301):
        meter.paint(n)
        meter.paint(n)
    assert meter.poll(29.9, 300, fd, settings, None) is None
    assert "10.00 FPS" in meter.poll(30, 300, fd, settings, None)
    meter.begin(40, 305, fd, settings, rec)
    meter.paint(305)
    for n in range(306, 546):
        meter.paint(n)
    rec.meta.update(bytes=144000700, dropped_bytes=42)
    meter.poll(70, 605, fd, settings, rec)
    assert "8.00 FPS" in meter.report and "-2.00 FPS" in meter.report
    assert "59 skipped, 1 pending" in meter.report
    assert "288.00 MB/min, 32 dropped bytes" in meter.report
    assert not meter.running and meter.writer is None


@pytest.mark.parametrize("change", ["capture", "settings", "writer", "stopped", "cancel"])
def test_changed_conditions_never_publish_a_mixed_run(change):
    meter, fd, settings, rec = fps.Comparison(), object(), (2400000, 800, 300, False), writer()
    meter.begin(1, 0, fd, settings, None)
    meter.paint(1)
    meter.poll(32, 1, fd, settings, None)
    assert "first" in meter.begin(35, 1, fd, (100,), rec)
    meter.begin(40, 1, fd, settings, rec)
    meter.paint(2)
    rec.meta["bytes"] += 500
    if change == "cancel":
        meter.cancel()
    elif change == "capture":
        fd = object()
    elif change == "settings":
        settings = (100,)
    elif change == "writer":
        rec = writer()
    else:
        rec.stopped = "low_disk"
    meter.poll(71, 2, fd, settings, rec)
    assert not meter.running and not meter.report


def test_no_data_and_no_writer_progress_are_reported():
    meter, fd, settings = fps.Comparison(), object(), (2400000, 800, 300, False)
    meter.begin(0, 1, fd, settings, None)
    assert "No fresh" in meter.poll(31, 1, fd, settings, None)
    assert not meter.report
    meter.begin(32, 1, fd, settings, None)
    meter.paint(2)
    meter.poll(63, 2, fd, settings, None)
    rec = writer()
    meter.begin(65, 2, fd, settings, rec)
    meter.paint(3)
    assert "No valid" in meter.poll(95, 3, fd, settings, rec)
    assert not meter.report


def test_offscreen_menu_and_real_paint(tmp_path, monkeypatch):
    from PyQt6.QtCore import QPoint
    from PyQt6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel, QPushButton
    from ops_gui import sdr_panel
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    copies = []
    win = SimpleNamespace(theme="dark", copy_text=lambda text, note: copies.append(text))
    page, _, _ = sdr_panel.build_panel(win, QCheckBox)
    page.sched_timer.stop()
    page.resize(1280, 720)
    page.show()
    app.processEvents()
    try:
        e = SimpleNamespace(sample_rate=2400000, freq_mhz=98.0, modulation="WFM", if_bw_khz=120,
                            effective_rf_gain_db=lambda: 15, rf_gain_mode="manual", upconverter_mhz=0,
                            audio_enabled=False, iq_recorder=None, audio_recorder=None,
                            panadapter_fd=object(), spectrum=[-60, -50, -40, -50] * 128)
        page.sdr = e
        v = page.view
        def menu():
            return dict(clicks.context_menu_items(*v.menu_target_at(QPoint(50, 20))))
        assert "Measure" in menu()["fps"] and "fps_report" not in menu()
        v.menu_do("fps")
        assert "Cancel" in menu()["fps"]
        v.push(e)
        v.push(e)
        v.repaint()
        v.repaint()
        assert v.fps.painted == 1
        v.fps.start_at -= 31
        page.measure_fps()
        assert v.fps.baseline.received == 2
        assert "fps_report" in menu()
        assert e.iq_recorder is None
        e.iq_recorder = writer()
        v.menu_do("fps")
        v.push(e)
        v.repaint()
        e.iq_recorder.meta.update(bytes=1000, dropped_bytes=15)
        v.fps.start_at -= 31
        page.measure_fps()
        assert e.iq_recorder.meta["bytes"] == 1000
        v.menu_do("fps_report")
        dialog = next(d for d in page.findChildren(QDialog) if d.windowTitle() == "Waterfall FPS")
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        app.processEvents()
        label = dialog.findChild(QLabel)
        assert "98.000000 MHz WFM" in label.text() and "manual 15 dB" in label.text()
        assert label.heightForWidth(label.width()) <= label.height()
        assert dialog.width() <= 1280 and dialog.height() <= 720
        assert not copies
        buttons["Copy report"].click()
        assert copies == [v.fps.report] and "5 dropped bytes" in copies[0]
        buttons["Close"].click()
    finally:
        page.sdr = None
        page.close()


def test_bad_writer_rate_and_counter_resets_never_publish_false_deltas():
    meter, fd, settings, rec = fps.Comparison(), object(), (2400000, 1232, 379, True), writer()
    meter.begin(0, 10, fd, settings, None)
    meter.paint(11)
    assert "reset" in meter.poll(30, 9, fd, settings, None)
    assert not meter.running and not meter.report
    meter.begin(40, 10, fd, settings, None)
    meter.paint(11)
    meter.poll(70, 11, fd, settings, None)
    rec.meta["sample_rate"] = 1200000
    assert "rate differs" in meter.begin(75, 12, fd, settings, rec)
    assert not meter.running
    rec.meta["sample_rate"] = settings[0]
    meter.begin(80, 13, fd, settings, rec)
    meter.paint(14)
    rec.meta["bytes"] = 900
    assert meter.poll(81, 14, fd, settings, rec) is None
    rec.meta["bytes"] = 800  # higher than the baseline, lower than the preceding sample
    assert "reset" in meter.poll(82, 14, fd, settings, rec)
    assert not meter.report and not meter.running


@pytest.mark.parametrize("points, width, height", [(10, 1280, 720), (14, 1280, 720), (18, 640, 360)])
def test_report_fits_font_and_scrolls_on_short_screens(tmp_path, monkeypatch, points, width, height):
    from PyQt6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel, QPushButton, QScrollArea
    from ops_gui import sdr_panel

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    page, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), QCheckBox)
    page.sched_timer.stop()
    try:
        page.resize(width, height)
        page.setStyleSheet(f"QDialog QLabel, QDialog QPushButton {{ font-size: {points}pt; }}")
        page.view.fps.report = "98.000000 MHz WFM manual 15 dB\n" + "A synthetic report line with counters.\n" * 6
        page.show_fps()
        app.processEvents()
        dialog = page.findChild(QDialog)
        label = dialog.findChild(QLabel)
        scroll = dialog.findChild(QScrollArea)
        assert label.font().pointSize() == points
        assert label.heightForWidth(label.width()) <= label.height()
        assert dialog.width() <= width and dialog.height() <= height
        assert (scroll.verticalScrollBar().maximum() > 0) == (height == 360)
        for button in dialog.findChildren(QPushButton):
            assert dialog.rect().contains(button.geometry())
        dialog.close()
    finally:
        page.close()
