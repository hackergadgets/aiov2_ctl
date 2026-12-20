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


def test_socket_editor_saves_a_seven_position_mount(monkeypatch):
    widgets = pytest.importorskip("PyQt6.QtWidgets")
    from ops_gui import data

    app = widgets.QApplication.instance() or widgets.QApplication([])
    win = widgets.QWidget()
    win.resize(1280, 480)
    win.settings = {}
    saved = {}
    monkeypatch.setattr(top_ports, "suggest", lambda snap: (top_ports.DEFAULT, []))
    monkeypatch.setattr(data, "load_settings", lambda: {"theme": "dark"})
    monkeypatch.setattr(data, "save_settings", lambda s: saved.update(s) or True)

    def choose(box):
        controls = box.findChildren(widgets.QComboBox)
        controls[0].setCurrentIndex(controls[0].findData(7))
        controls[1].setCurrentIndex(controls[1].findData("sdr"))
        app.processEvents()
        assert box.height() <= 480
        next(b for b in box.findChildren(widgets.QPushButton) if b.text() == "Save layout").click()

    monkeypatch.setattr(widgets.QDialog, "exec", choose)
    top_ports.edit(win)
    assert saved["theme"] == "dark"
    assert len(saved["edge_glow_top"]) == 7
    assert saved["edge_glow_top"][0] == ["sdr", 64]


def test_suggest_offline_board_and_second_wifi(tmp_path):
    snapshot = {"board_profile": "v2", "rails": {"LORA": "off"}}
    standard, seen = top_ports.suggest(snapshot, tmp_path)
    assert standard == top_ports.DEFAULT
    assert "LoRa" in seen
    assert "Bluetooth" not in seen
    for phy in ("phy0", "phy1"):
        (tmp_path / "class/ieee80211" / phy).mkdir(parents=True)
    expanded, seen = top_ports.suggest(snapshot, tmp_path)
    assert top_ports.valid(expanded) and len(expanded) == 7 and "Wi-Fi" in seen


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
