import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

from ops_agent import sensors433
from ops_gui import decoders_panel as dp
from ops_gui import sensors_view as sv

LINES = [
    '{"time":"t","model":"Acurite-Tower","id":7,"channel":"A","temperature_C":12.5,"humidity":60,"battery_ok":1}',
    '{"time":"t","model":"Acurite-Tower","id":7,"channel":"A","temperature_C":13.0,"humidity":61}',
    '{"time":"t","model":"Schrader","id":"1A2B","pressure_kPa":220.0}',
    'rtl_433 version 23.11 banner',
    '{"time":"t","model":"Acurite-Tower","id":9,"channel":"B","temperature_C":4.0}',
]


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def tracker(tmp_path):
    clock = Clock()
    t = sensors433.SensorTracker(store=sensors433.SensorStore(str(tmp_path / "s.json")), clock=clock)
    for line in LINES:
        clock.now += 10
        t.add_line(line)
    return t


def test_groups_by_model_id_channel(app, tracker):
    view = sv.SensorsView(tracker)
    assert view.table.rowCount() == 3
    labels = [view.table.item(i, 0).text() for i in range(3)]
    assert labels[0] == "Acurite-Tower 9 chB"          # most recently heard first
    row = view.keys.index("Acurite-Tower|7|A")
    assert view.table.item(row, 4).text() == "2"
    assert "Temperature" in view.table.item(row, 2).text() or "13.0" in view.table.item(row, 2).text()
    assert view.table.item(row, 1).text() == "A"


def test_pin_moves_device_first_and_persists(app, tracker, tmp_path):
    view = sv.SensorsView(tracker)
    view.table.selectRow(view.keys.index("Schrader|1A2B|"))
    view.table.setFocus()
    QApplication.sendEvent(view.table, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_P,
                                                 Qt.KeyboardModifier.NoModifier, "p"))
    assert view.keys[0] == "Schrader|1A2B|"
    assert view.table.item(0, 0).text().startswith("* ")
    assert view.selected_key() == "Schrader|1A2B|"
    assert "Schrader|1A2B|" in sensors433.SensorStore(str(tmp_path / "s.json")).pinned
    view.toggle_pin()
    assert "Schrader|1A2B|" not in tracker.store.pinned


def test_rename_persists_to_store(app, tracker, tmp_path):
    asked = []
    view = sv.SensorsView(tracker, ask_name=lambda cur: asked.append(cur) or "Garden")
    view.table.selectRow(view.keys.index("Acurite-Tower|7|A"))
    QApplication.sendEvent(view.table, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_R,
                                                 Qt.KeyboardModifier.NoModifier, "r"))
    assert asked == ["Acurite-Tower 7 chA"]
    assert sensors433.SensorStore(str(tmp_path / "s.json")).names["Acurite-Tower|7|A"] == "Garden"
    assert view.table.item(view.keys.index("Acurite-Tower|7|A"), 0).text() == "Garden"
    view.ask_name = lambda cur: None                    # cancelled dialog leaves the name alone
    assert view.rename() is False
    assert tracker.name("Acurite-Tower|7|A") == "Garden"


def test_detail_shows_history_and_sparklines(app, tracker):
    view = sv.SensorsView(tracker)
    view.table.selectRow(view.keys.index("Acurite-Tower|7|A"))
    fields = [s.series for s in view.sparks]
    assert [v for _, v in fields[sv.numeric_fields(tracker.devices["Acurite-Tower|7|A"]).index("temperature_C")]] \
        == [12.5, 13.0]
    assert view.history.count() == 2
    assert "13.0" in view.history.item(0).text()        # newest first
    assert "Acurite-Tower 7 chA" in view.title.text()


def test_spark_points_scale_and_flat():
    pts = sv.spark_points([(0, 1.0), (1, 3.0)], 104, 24)
    assert pts == [(2, 22), (102, 2)]
    assert [y for _, y in sv.spark_points([(0, 5.0), (1, 5.0)], 50, 20)] == [10, 10]
    assert sv.spark_points([(0, 1.0)], 50, 20) == []


def test_tick_ages_out_silent_devices(app, tracker):
    view = sv.SensorsView(tracker)
    tracker.clock.now += sensors433.AGE_OUT_S + 1
    view.tick()
    assert view.table.rowCount() == 0
    assert view.title.text() == "No sensors heard yet"


def test_make_sensors_feeds_tracker(tmp_path):
    t = sensors433.SensorTracker(store=sensors433.SensorStore(str(tmp_path / "s.json")))
    a = dp.make_sensors(tracker=t)
    assert a.tracker is t
    for line in LINES:
        a.runner.on_line(line)
    assert sorted(t.devices) == ["Acurite-Tower|7|A", "Acurite-Tower|9|B", "Schrader|1A2B|"]
    assert t.devices["Acurite-Tower|7|A"].count == 2
    assert len(a.lines()) == 4


def test_make_sensors_default_uses_shared_tracker(monkeypatch, tmp_path):
    t = sensors433.SensorTracker(store=sensors433.SensorStore(str(tmp_path / "s.json")))
    monkeypatch.setattr(dp, "_SENSOR_TRACKER", t)
    assert dp.make_sensors().tracker is t
    assert dp.make_sensors().tracker is dp.sensor_tracker()


def test_sensor_card_only_refreshes_while_running(app, tracker, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(dp, "_SENSOR_TRACKER", tracker)
    monkeypatch.setattr(dp, "decoder_status", lambda *args: (True, []))
    panel, activate, deactivate = dp.build_panel(SimpleNamespace(theme="dark"))
    card = next(c for c in panel.cards if c.spec.key == "sensors")
    card.adapter = dp._Adapter()
    try:
        activate()
        monkeypatch.setattr(dp, "start_decoder", lambda *a, **kw: (False, "Cancelled"))
        card.toggle()
        assert card.sensors.isHidden() and not card.sensors.timer.isActive()

        def start(adapter, *a, **kw):
            adapter.busy = True
            return True, "Listening"

        monkeypatch.setattr(dp, "start_decoder", start)
        card.toggle()
        assert not card.sensors.isHidden() and card.sensors.timer.isActive()
        tracker.add_line('{"model":"Outdoor","id":10,"humidity":38}')
        card.toggle()
        assert not card.sensors.timer.isActive()
        assert "Outdoor|10|" in card.sensors.keys
    finally:
        deactivate()
        panel.close()


def test_failed_save_is_visible(app, tracker, monkeypatch):
    monkeypatch.setattr(tracker.store, "save", lambda: False)
    view = sv.SensorsView(tracker, ask_name=lambda _: "Garden")
    view.rename()
    assert "Next edit retries" in view.hint.text()
    view.toggle_pin()
    assert "Next edit retries" in view.hint.text()


def test_sensor_shortcuts_and_wrapped_history_in_handheld_window(app, tmp_path):
    from PyQt6.QtGui import QKeySequence, QShortcut
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QVBoxLayout, QWidget

    clock = Clock()
    path = str(tmp_path / "fixture.json")
    store = sensors433.SensorStore(path)
    tracker = sensors433.SensorTracker(store=store, clock=clock)
    for _ in range(14):
        clock.now += 1
        tracker.add_line('{"model":"Fixture","id":1,"temperature_C":12.7,"humidity":40,'
                         '"wind_dir_deg":100,"wind_avg_km_h":20,"pressure_hPa":1003.1,"battery_ok":1}')
    window = QWidget()
    window.resize(1280, 720)
    layout = QVBoxLayout(window)
    view = sv.SensorsView(tracker, ask_name=lambda current: "Garden")
    view.setFixedHeight(240)  # the decoder card's shortest allowed height
    layout.addWidget(view)
    refreshes = []
    QShortcut(QKeySequence("R"), window, activated=lambda: refreshes.append(True))
    try:
        window.show()
        window.activateWindow()
        view.table.setFocus()
        app.processEvents()
        assert (window.width(), window.height()) == (1280, 720)
        QTest.keyClick(view.table, Qt.Key.Key_R)
        QTest.keyClick(view.table, Qt.Key.Key_P)
        assert not refreshes
        loaded = sensors433.SensorStore(path)
        assert loaded.names == {"Fixture|1|": "Garden"}
        assert loaded.pinned == {"Fixture|1|"}
        history = view.history
        assert history.count() == sv.HISTORY_ROWS
        history.setFocus()
        history.setCurrentRow(5)
        app.processEvents()
        item = history.visualItemRect(history.item(5))
        assert item.height() > history.fontMetrics().height()
        assert item.width() <= history.viewport().width()
        assert history.horizontalScrollBar().maximum() == 0
        assert "Temperature" in history.item(5).text()
        before = history.verticalScrollBar().value()
        clock.now += 2
        view.tick()
        app.processEvents()
        assert history.currentRow() == 5 and history.verticalScrollBar().value() == before
        assert not window.grab().isNull()
        QTest.keyClick(history, Qt.Key.Key_R)
        assert refreshes == [True]
    finally:
        window.close()


def test_selected_history_reading_survives_new_packets_until_evicted(app, tracker):
    # Different packets can have the same timestamp, so age alone cannot identify one.
    def add(humidity):
        tracker.add_reading({"model": "Fixture", "id": 1, "humidity": humidity,
                             "temperature_C": 14, "pressure_hPa": 1000, "wind_dir_deg": 70})

    for i in range(sv.HISTORY_ROWS):
        add(i)
    view = sv.SensorsView(tracker)
    view.resize(900, 240)
    try:
        view.show()
        view.table.selectRow(view.keys.index("Fixture|1|"))
        history = view.history
        history.setFocus()
        history.setCurrentRow(5)
        app.processEvents()
        assert "Humidity 6 " in history.currentItem().text()
        initial_y = history.visualItemRect(history.currentItem()).top()
        add(12)
        view.tick()
        app.processEvents()
        assert history.currentRow() == 6
        assert "Humidity 6 " in history.currentItem().text()
        assert history.visualItemRect(history.currentItem()).top() == initial_y
        assert "Humidity 12 " in history.item(0).text()
        for i in range(sv.HISTORY_ROWS):
            add(i + 13)
        view.tick()
        app.processEvents()
        assert not history.selectedItems()
        assert history.currentRow() == -1
        assert "Humidity 24 " in history.item(0).text()
    finally:
        view.close()


def test_pending_rename_does_not_hide_newer_name_on_pin(app, tracker, monkeypatch):
    view = sv.SensorsView(tracker, ask_name=lambda _: "Patio")
    key = view.selected_key()
    def full(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(sensors433, "atomic_write_text", full)
        view.rename()
    assert "Next edit retries" in view.hint.text()
    assert sensors433.SensorStore(tracker.store.path).set_name(key, "Balcony")
    view.toggle_pin()
    assert tracker.name(key) == "Balcony"
    assert "newer" in view.hint.text()
    view.toggle_pin()
    assert view.hint.text() == "R rename  P pin"


def test_expired_selection_does_not_redirect_pin_or_rename(app, tmp_path):
    clock = Clock()
    store = sensors433.SensorStore(str(tmp_path / "weather.json"))
    tracker = sensors433.SensorTracker(store=store, clock=clock, age_out_s=10)
    tracker.add_reading({"model": "Weather", "id": 1, "humidity": 50})
    view = sv.SensorsView(tracker, ask_name=lambda current: "Garden")
    assert view.selected_key() == "Weather|1|"
    clock.now += 11
    tracker.add_reading({"model": "Weather", "id": 2, "humidity": 30})
    for _ in range(2):
        view.tick()
        assert view.keys == ["Weather|2|"]
        assert view.selected_key() is None
        assert view.history.count() == 0
        assert not view.toggle_pin()
        assert not view.rename()
        assert not store.pinned and not store.names
    view.show()
    view.table.setFocus()
    app.processEvents()
    assert view.selected_key() is None
    view.table.selectRow(0)
    assert view.toggle_pin()
    assert view.rename()
    assert store.pinned == {"Weather|2|"}
    assert store.names == {"Weather|2|": "Garden"}
    view.close()
