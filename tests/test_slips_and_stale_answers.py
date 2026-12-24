"""Presses that slip, answers that arrive late and work done for nothing, on Home, Everything, GPS, the mesh radar, the
SDR presets and the offline maps page."""
import os
from types import SimpleNamespace
from unittest import mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
widgets = pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402

LEFT = Qt.MouseButton.LeftButton


@pytest.fixture
def app(monkeypatch, tmp_path):
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    yield widgets.QApplication.instance() or widgets.QApplication([])


def test_home_acts_only_when_press_and_release_are_on_the_same_control(app):
    from ops_gui import home_panel
    win = mock.Mock(theme="dark", names=[], snap={}, settings={}, presentation_suspended=False)
    home = home_panel.build_panel(win)
    home = home[0] if isinstance(home, tuple) else home
    try:
        home.resize(901, 480)
        home.activate = mock.Mock()
        one, two = (home.rect_of(("key", i)).center() for i in (1, 2))
        off = next(p for p in (home.rect().topLeft(), home.rect().center()) if home.hit(p.x(), p.y()) is None)
        for start, end in ((one, two), (off, two), (two, off)):
            QTest.mousePress(home, LEFT, pos=start)
            QTest.mouseRelease(home, LEFT, pos=end)
        QTest.mouseRelease(home, LEFT, pos=two)              # a release whose press was somewhere else entirely
        home.activate.assert_not_called()
        QTest.mouseClick(home, LEFT, pos=two)
        home.activate.assert_called_once_with(("key", 2))
    finally:
        home.close()


def test_gps_keeps_how_a_press_went_for_a_few_seconds(app, monkeypatch):
    from ops_gui import gps_panel
    from tests.test_gps_actions import handler
    now = [100.0]
    clock = SimpleNamespace(monotonic=lambda: now[0])
    page = SimpleNamespace(status=mock.Mock())
    handler("ops_gui/gps_panel.py", "LivePage", "tell", time=clock, NOTE_SECONDS=gps_panel.NOTE_SECONDS)(page, "Coordinates copied.")
    page.status.setText.assert_called_once_with("Coordinates copied.")

    class Stop(Exception):
        pass
    engine = mock.Mock(last_valid_tpv={}, connected=True)
    engine.read.return_value = None
    engine.has_live_fix.side_effect = Stop                  # the status line is all this looks at
    engine.get_status.return_value = "Connected"
    page.gps = engine
    tick = handler("ops_gui/gps_panel.py", "LivePage", "tick", time=SimpleNamespace(monotonic=clock.monotonic, time=lambda: 0))
    for later, shown in ((0.5, "Coordinates copied."), (gps_panel.NOTE_SECONDS + 0.1, "Connected")):
        now[0] = 100.0 + later
        with pytest.raises(Stop):
            tick(page)
        assert page.status.setText.call_args.args[0] == shown


def test_presets_tune_on_enter_once_and_on_a_click_once(app, monkeypatch):
    from ops_gui import sdr_panel
    page, _, _ = sdr_panel.build_panel(SimpleNamespace(theme="dark"), widgets.QCheckBox)
    page.sched_timer.stop()
    page.sdr = SimpleNamespace(FM_PRESETS=[("One", 98.0), ("Two", 99.0)], band_profiles=lambda: [])
    page.tune_preset = mock.Mock()
    rows = [{"index": 4, "name": "One"}, {"index": 7, "name": "Two"}]
    monkeypatch.setattr(sdr_panel, "preset_rows", lambda *_a: rows)
    monkeypatch.setattr(sdr_panel, "filter_preset_rows", lambda all_rows, _text: all_rows)
    monkeypatch.setattr(sdr_panel, "preset_row_label", lambda row: row["name"])

    def use(press):
        def run(dialog):
            dialog.show()
            app.processEvents()
            dialog.list.setCurrentRow(1)
            press(dialog.list)
            assert dialog.result() == widgets.QDialog.DialogCode.Accepted.value
            return dialog.result()
        with mock.patch.object(widgets.QDialog, "exec", run):
            page.open_preset_browser()
        page.tune_preset.assert_called_once_with(7)
        page.tune_preset.reset_mock()
    try:
        use(lambda box: QTest.keyClick(box, Qt.Key.Key_Return))
        use(lambda box: QTest.mouseClick(box.viewport(), LEFT, pos=box.visualItemRect(box.item(1)).center()))
        use(lambda box: (box.itemClicked.emit(box.item(1)), box.itemActivated.emit(box.item(1))))
    finally:
        page.sdr = None
        page.close()
        page.deleteLater()


def test_the_size_of_the_offline_maps_is_not_added_up_on_every_tick(app, monkeypatch):
    from ops_agent import tiles
    from ops_gui import mapview, tiles_panel
    store = mock.Mock(max_bytes=0, upstream="x")
    store.size.return_value = 2048
    store.estimate_area.return_value = SimpleNamespace(describe=lambda: "")
    monkeypatch.setattr(mapview, "shared_cache", lambda _s: store)
    now = [100.0]
    monkeypatch.setattr(tiles_panel.time, "monotonic", lambda: now[0])
    whole, _, _ = tiles_panel.build_panel(SimpleNamespace(theme="dark", settings={}))
    page = getattr(whole, "panel", whole)                   # the controls sit in a page that scrolls
    for _ in range(20):
        page.timer.timeout.emit()
        now[0] += 0.4
    assert store.size.call_count == 1 and page.coverage.text() == "2.0 KiB cached"
    store.size.return_value = 4096
    page._on_done(tiles.DownloadResult(fetched=2))          # the tiles changed
    assert store.size.call_count == 2 and page.coverage.text() == "4.0 KiB cached"
    now[0] += tiles_panel.SIZE_SECONDS
    page.timer.timeout.emit()
    assert store.size.call_count == 3
    page.close()


def test_mesh_radar_names_do_not_lie_on_each_other(app):
    from ops_gui import lora_panel

    class Switch(widgets.QCheckBox):
        def show_state(self, on):
            self.setChecked(on)
    built = lora_panel.build_panel(mock.Mock(theme="dark", settings={}, names=[], snap={}), Switch)
    page = built[0] if isinstance(built, tuple) else built
    try:
        radar = next(w for w in page.findChildren(widgets.QWidget) if type(w).__name__ == "Radar")
        radar.setParent(None)
        radar.resize(420, 320)
        radar.waiting = False
        radar.points = [{"name": f"Node {i}", "x": .2 + i * .004, "y": .2, "stale": False, "inside": True, "position_time": None}
                        for i in range(5)]
        radar.grab()
        rects = [chip["rect"] for chip in radar.names]
        assert len(rects) == 5
        for i, (x, y, w, h) in enumerate(rects):
            assert x >= 0 and x + w <= radar.width()
            for x2, y2, w2, h2 in rects[i + 1:]:
                assert x + w <= x2 or x2 + w2 <= x or y + h <= y2 or y2 + h2 <= y
        radar.points *= 12                                  # more than there is room for: none is drawn over another
        radar.grab()
        assert len(radar.names) < 60
    finally:
        built[2]()
        page.close()
