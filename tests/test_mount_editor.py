import pytest


qt = pytest.importorskip("PyQt6.QtWidgets")
from ops_gui import data, dialogs, top_ports  # noqa: E402


def click(box, name):
    next(b for b in box.findChildren(qt.QPushButton) if b.text() == name).click()


@pytest.fixture
def editor(monkeypatch):
    app = qt.QApplication.instance() or qt.QApplication([])
    win = qt.QWidget()
    win.settings = {"edge_glow_left": ["gps", 136]}
    saved = {}
    monkeypatch.setattr(top_ports, "suggest", lambda snap: (top_ports.DEFAULT, []))
    monkeypatch.setattr(data, "load_settings", lambda: {"theme": "dark"})
    monkeypatch.setattr(data, "save_settings", lambda values: saved.update(values) or True)

    def run(height, action):
        win.resize(1280, height)

        def show(box):
            box.show()
            app.processEvents()
            action(box)
            app.processEvents()
            assert box.height() <= height
            box.close()

        monkeypatch.setattr(qt.QDialog, "exec", show)
        top_ports.edit(win)

    yield win, saved, run
    win.close()


@pytest.mark.parametrize("height", [480, 720])
def test_preset_and_drag_both_ways(editor, height):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    win, saved, run = editor

    def action(box):
        click(box, "7 top + left SDR")
        qt.QApplication.processEvents()
        strip = next(w for w in box.findChildren(qt.QWidget) if hasattr(w, "left_marker"))
        side = box.findChildren(qt.QComboBox)[-1]
        top, left = QPoint(64, 28), strip.left_marker().center()
        for src, dst, role in [(top, left, "wifi"), (left, top, "sdr")]:
            QTest.mousePress(strip, Qt.MouseButton.LeftButton, pos=src)
            QTest.mouseMove(strip, dst)
            QTest.mouseRelease(strip, Qt.MouseButton.LeftButton, pos=dst)
            assert side.currentData() == role
        assert not saved and win.settings == {"edge_glow_left": ["gps", 136]}
        click(box, "Save layout")

    run(height, action)
    assert saved["edge_glow_left"] == ["sdr", 100]
    assert saved["theme"] == "dark"
    roles = ["wifi", "gps", "lora", "", "wifi", "wifi", "bt"]
    assert saved["edge_glow_top"] == [[r, x] for r, x in zip(roles, top_ports.CENTRES[7])]


def test_left_alone_and_cancel(editor):
    win, saved, run = editor
    run(480, lambda box: (click(box, "7 top + left SDR"), click(box, "Cancel")))
    assert not saved and win.settings == {"edge_glow_left": ["gps", 136]}

    def action(box):
        click(box, "Use suggestion")
        box.findChildren(qt.QComboBox)[0].setCurrentIndex(0)
        pos = box.findChildren(qt.QSpinBox)[-1]
        assert pos.value() == 136
        pos.setValue(80)
        click(box, "Save layout")

    run(480, action)
    assert saved["edge_glow_top"] == [] and saved["edge_glow_left"] == ["gps", 80]


def test_invalid_saved_left_and_no_role_selected(editor, monkeypatch):
    win, saved, run = editor
    win.settings["edge_glow_left"] = [[], 42]
    errors = []
    monkeypatch.setattr(dialogs, "info", lambda box, msg: errors.append(msg))

    def action(box):
        side = box.findChildren(qt.QComboBox)[-1]
        assert side.currentData() == "" and box.findChildren(qt.QSpinBox)[-1].value() == 100
        side.setCurrentIndex(-1)
        click(box, "Save layout")

    run(720, action)
    assert errors and not saved
