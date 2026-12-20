import pytest

from ops_gui import top_ports


def test_no_false_mapping_from_invalid_positions():
    assert len(top_ports.ports(top_ports.DEFAULT)) == 4
    assert not top_ports.ports([])
    for bogus in (None, False, 2, {}, [["wifi", 100]] * 4, [[[], 60]] * 4):
        assert not top_ports.ports(bogus)


def test_coverage_and_switching_layout(monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import edge_glow
    app = widgets.QApplication.instance() or widgets.QApplication([])
    win = widgets.QWidget()
    win.resize(1280, 720)
    win.show()
    monkeypatch.setattr(edge_glow.port_activity, "sample", lambda *args: {})
    values = iter([{"sdr": {1: (1, 0)}}, {"sdr": {1: (2, 0)}}])
    monkeypatch.setattr(edge_glow.top_activity, "sample", lambda *args: next(values))
    overlay = edge_glow.build(win)
    cfg = {"edge_glow_top": [["sdr", 104], ["", 220], ["gps", 440], ["wifi", 1180]]}
    overlay.refresh_ports(cfg, {})
    overlay.refresh_ports(cfg, {})
    app.processEvents()
    assert overlay.activity["sdr"] == {"in"}
    assert overlay._ports[-3]["offset"] == 72
    assert overlay._pulse.isActive()
    overlay.refresh_ports({"edge_glow_top": []}, {})
    assert not overlay._pulse.isActive()
    assert not any(p["edge"] == "top" for p in overlay._ports)
    win.close()


@pytest.mark.parametrize("action", ["manual", "Use suggestion", "7 top + left SDR"])
def test_socket_editor_saves_a_seven_position_mount(monkeypatch, tmp_path, action):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import data

    app = widgets.QApplication.instance() or widgets.QApplication([])
    win = widgets.QWidget()
    win.resize(1280, 480)
    win.settings = {}
    saved = {}
    for phy in ("phy0", "phy1"):
        (tmp_path / "class/ieee80211" / phy).mkdir(parents=True)
    proposal = top_ports.suggest({}, tmp_path)
    monkeypatch.setattr(top_ports, "suggest", lambda snap: proposal if action == "Use suggestion" else (top_ports.DEFAULT, []))
    monkeypatch.setattr(data, "load_settings", lambda: {"theme": "dark"})
    monkeypatch.setattr(data, "save_settings", lambda s: saved.update(s) or True)

    def choose(box):
        controls = box.findChildren(widgets.QComboBox)
        if action == "manual":
            controls[0].setCurrentIndex(controls[0].findData(7))
            assert [c.currentData() for c in controls[1:8]] == [role for role, _ in proposal[0]]
            assert controls[-1].currentData() == "sdr"
            controls[1].setCurrentIndex(controls[1].findData("sdr"))
        else:
            next(b for b in box.findChildren(widgets.QPushButton) if b.text() == action).click()
        app.processEvents()
        assert box.height() <= 480
        next(b for b in box.findChildren(widgets.QPushButton) if b.text() == "Save layout").click()

    monkeypatch.setattr(widgets.QDialog, "exec", choose)
    top_ports.edit(win)
    assert saved["theme"] == "dark"
    assert len(saved["edge_glow_top"]) == 7
    if action == "manual":
        assert saved["edge_glow_top"][0] == ["sdr", 32]
    else:
        assert saved["edge_glow_top"] == proposal[0]
        assert saved["edge_glow_left"] == ["sdr", 100]


def test_suggest_offline_board_and_second_wifi(tmp_path):
    snapshot = {"board_profile": "v2", "rails": {"LORA": "off"}}
    standard, seen = top_ports.suggest(snapshot, tmp_path)
    assert standard == top_ports.DEFAULT
    assert "LoRa" in seen
    assert "Bluetooth" not in seen
    for phy in ("phy0", "phy1"):
        (tmp_path / "class/ieee80211" / phy).mkdir(parents=True)
    expanded, seen = top_ports.suggest(snapshot, tmp_path)
    roles = ("bt", "bt", "wifi", "wifi", "wifi", "lora", "gps")
    expected = [[role, centre] for role, centre in zip(roles, top_ports.CENTRES[7])]
    assert top_ports.valid(expanded) and expanded == expected
    assert "Wi-Fi" in seen and "Bluetooth" not in seen
    # A suggested cable layout is independent of which radios are powered.
    (tmp_path / "class/bluetooth/hci0").mkdir(parents=True)
    expanded, seen = top_ports.suggest(snapshot, tmp_path)
    assert expanded == expected and "Bluetooth" in seen


def test_drag_limits_and_swap():
    rows = top_ports.DEFAULT
    assert top_ports.move(rows, 0, 0)[0] == ["wifi", 32]
    assert top_ports.move(rows, 0, 460)[:2] == [["gps", 160], ["wifi", 480]]
    assert top_ports.move(rows, 1, 790)[2][0] == "gps"
    assert rows[0] == ["wifi", 160]


def test_pointer_reorders_labels_and_moves_centres():
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    app = widgets.QApplication.instance() or widgets.QApplication([])
    rows = list(top_ports.DEFAULT)
    strip = top_ports.preview_strip(lambda: rows.copy(), lambda new: rows.__setitem__(slice(None), new))
    strip.resize(1280, 64)
    strip.show()
    app.processEvents()
    for x, dest in [(160, 480), (480, 420)]:
        QTest.mousePress(strip, Qt.MouseButton.LeftButton, pos=QPoint(x, 28))
        QTest.mouseMove(strip, QPoint(dest, 28))
        QTest.mouseRelease(strip, Qt.MouseButton.LeftButton, pos=QPoint(dest, 28))
    assert rows[:2] == [["gps", 160], ["wifi", 420]]
    strip.close()


def test_reopening_a_custom_seven_does_not_apply_preset(monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import data

    app = widgets.QApplication.instance() or widgets.QApplication([])
    win = widgets.QWidget()
    win.resize(1280, 480)
    saved = {}
    custom = {"edge_glow_top": [["gps", 70], ["", 200], ["bt", 360], ["wifi", 480],
                               ["sdr", 640], ["lora", 900], ["wifi", 1180]],
              "edge_glow_left": ["bt", 125], "edge_glow_labels": {"top:1": "Position"}}
    win.settings = custom.copy()
    monkeypatch.setattr(data, "load_settings", lambda: custom.copy())
    monkeypatch.setattr(data, "save_settings", lambda values: saved.update(values) or True)

    def save(box):
        box.show()
        app.processEvents()
        next(b for b in box.findChildren(widgets.QPushButton) if b.text() == "Save layout").click()

    monkeypatch.setattr(widgets.QDialog, "exec", save)
    top_ports.edit(win)
    assert saved == custom
    win.close()


@pytest.mark.parametrize("height", [480, 720])
def test_seven_socket_corner_lights_and_hover(monkeypatch, height):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtGui import QHoverEvent
    from ops_gui import edge_glow

    app = widgets.QApplication.instance() or widgets.QApplication([])
    win = widgets.QWidget()
    win.resize(1280, height)
    monkeypatch.setattr(edge_glow.port_activity, "sample", lambda *_: {})
    monkeypatch.setattr(edge_glow.top_activity, "sample", lambda *_: {"gps": {}, "bt": {}})
    monkeypatch.setattr(edge_glow.bt_indicator.Monitor, "request", lambda *_: None)
    win.show()
    overlay = edge_glow.build(win, use_theme=False)
    rows = [[role, x] for role, x in zip(top_ports.SEVEN, top_ports.CENTRES[7])]
    try:
        overlay.refresh_ports({"edge_glow_top": rows}, {})
        app.processEvents()
        overlay._inspect(None)
        image = overlay.grab().toImage()
        for x, role in ((0, "bt"), (63, "bt"), (1216, "gps"), (1279, "gps")):
            assert image.pixelColor(x, 0).name() == top_ports.COLOURS[role]
            event = QHoverEvent(QEvent.Type.HoverMove, QPointF(x, 0), QPointF(-1, -1), Qt.KeyboardModifier.NoModifier)
            app.sendEvent(win, event)
            assert overlay._tab.isVisible() and overlay._tab.content[0] == top_ports.LABELS[role]
            assert overlay.rect().contains(overlay._tab.geometry())
        for x in (32, 1248):
            assert image.pixelColor(x, 10) != image.pixelColor(100, 10)
        for x in (64, 1215):
            assert image.pixelColor(x, 0) == image.pixelColor(100, 0)
    finally:
        win.close()
        win.deleteLater()
