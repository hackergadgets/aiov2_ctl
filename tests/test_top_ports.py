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
    monkeypatch.setattr(data, "load_settings", lambda: {"theme": "dark"})
    monkeypatch.setattr(data, "save_settings", lambda s: saved.update(s) or True)

    def choose(box):
        controls = box.findChildren(widgets.QComboBox)
        controls[0].setCurrentIndex(2)
        controls[1].setCurrentIndex(controls[1].findData("sdr"))
        app.processEvents()
        assert box.height() <= 480
        next(b for b in box.findChildren(widgets.QPushButton) if b.text() == "Save layout").click()

    monkeypatch.setattr(widgets.QDialog, "exec", choose)
    top_ports.edit(win)
    assert saved["theme"] == "dark"
    assert len(saved["edge_glow_top"]) == 7
    assert saved["edge_glow_top"][0] == ["sdr", 64]
