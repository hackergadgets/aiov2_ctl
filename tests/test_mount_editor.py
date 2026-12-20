import pytest


qt = pytest.importorskip("PyQt6.QtWidgets")
from ops_gui import data, dialogs, top_ports  # noqa: E402


def control(box, name):
    return next(w for w in box.findChildren(qt.QWidget) if w.accessibleName() == name)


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
        side = control(box, "Left socket radio")
        top, left = QPoint(32, 28), strip.left_marker().center()
        for src, dst, role in [(top, left, "bt"), (left, top, "sdr")]:
            QTest.mousePress(strip, Qt.MouseButton.LeftButton, pos=src)
            QTest.mouseMove(strip, dst)
            QTest.mouseRelease(strip, Qt.MouseButton.LeftButton, pos=dst)
            assert side.currentData() == role
        assert not saved and win.settings == {"edge_glow_left": ["gps", 136]}
        click(box, "Save layout")

    run(height, action)
    assert saved["edge_glow_left"] == ["sdr", 100]
    assert saved["theme"] == "dark"
    roles = ["bt", "bt", "wifi", "wifi", "wifi", "lora", "gps"]
    assert saved["edge_glow_top"] == [[r, x] for r, x in zip(roles, top_ports.CENTRES[7])]


def test_left_alone_and_cancel(editor):
    win, saved, run = editor
    run(480, lambda box: (click(box, "7 top + left SDR"), click(box, "Cancel")))
    assert not saved and win.settings == {"edge_glow_left": ["gps", 136]}

    def action(box):
        click(box, "Use suggestion")
        control(box, "Mount size").setCurrentIndex(0)
        pos = control(box, "Left socket centre from top in 480ths of height")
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
        side = control(box, "Left socket radio")
        assert side.currentData() == "" and control(box, "Left socket centre from top in 480ths of height").value() == 100
        side.setCurrentIndex(-1)
        click(box, "Save layout")

    run(720, action)
    assert errors and not saved


def drag(strip, src, dst):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    QTest.mousePress(strip, Qt.MouseButton.LeftButton, pos=src)
    QTest.mouseMove(strip, dst)
    QTest.mouseRelease(strip, Qt.MouseButton.LeftButton, pos=dst)


def test_drag_left_centre_with_and_without_top_sockets(editor):
    from PyQt6.QtCore import QPoint

    win, saved, run = editor

    def action(box):
        click(box, "7 top + left SDR")
        qt.QApplication.processEvents()
        strip = next(w for w in box.findChildren(qt.QWidget) if hasattr(w, "left_marker"))
        pos = control(box, "Left socket centre from top in 480ths of height")
        start = strip.left_marker().center()
        drag(strip, start, start + QPoint(0, 19))
        assert pos.value() == 119
        assert strip.left_marker().center() == start + QPoint(0, 19)
        drag(strip, strip.left_marker().center(), QPoint(100, strip.height() - 1))
        assert pos.value() == 136 and strip.rect().contains(strip.left_marker())
        control(box, "Mount size").setCurrentIndex(0)
        drag(strip, strip.left_marker().center(), QPoint(100, 62))
        assert pos.value() == 80 and strip.rect().contains(strip.left_marker())
        assert not saved and win.settings["edge_glow_left"] == ["gps", 136]
        click(box, "Save layout")

    run(480, action)
    assert saved["edge_glow_left"] == ["sdr", 80]
    assert saved["edge_glow_top"] == []


def test_drag_wide_marker_edges_and_swap_without_moving_centres(editor):
    from PyQt6.QtCore import QPoint

    _, saved, run = editor

    def action(box):
        click(box, "7 top + left SDR")
        qt.QApplication.processEvents()
        strip = next(w for w in box.findChildren(qt.QWidget) if hasattr(w, "left_marker"))
        scale = strip.width() / 1280
        start = QPoint(round(208 * scale) + 47, 28)
        end = start + QPoint(40, 0)
        drag(strip, start, end)
        expected = 208 + round(end.x() / scale) - round(start.x() / scale)
        assert control(box, "Socket 2 centre").value() == expected
        drag(strip, strip.left_marker().center(), end)
        assert control(box, "Left socket radio").currentData() == "bt"
        drag(strip, end, QPoint(round(384 * scale) + 46, 28))
        click(box, "Save layout")

    run(720, action)
    assert saved["edge_glow_left"] == ["bt", 100]
    assert saved["edge_glow_top"][1:3] == [["wifi", 248], ["sdr", 384]]


def test_crossing_top_marker_then_cancelling_preserves_saved_layout(editor):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    win, saved, run = editor

    def action(box):
        click(box, "7 top + left SDR")
        qt.QApplication.processEvents()
        strip = next(w for w in box.findChildren(qt.QWidget) if hasattr(w, "left_marker"))
        start = strip.left_marker().center()
        side = control(box, "Left socket radio")
        second = control(box, "Socket 2 radio")
        QTest.mousePress(strip, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(strip, QPoint(208, 28))
        assert side.currentData() == "bt"
        QTest.mouseRelease(strip, Qt.MouseButton.LeftButton, pos=start + QPoint(0, 10))
        assert side.currentData() == "sdr" and second.currentData() == "bt"
        assert control(box, "Left socket centre from top in 480ths of height").value() == 110
        click(box, "Cancel")

    run(480, action)
    assert not saved and win.settings == {"edge_glow_left": ["gps", 136]}


@pytest.mark.parametrize("secondary", ["RightButton", "MiddleButton"])
def test_secondary_release_does_not_drop_a_primary_drag(editor, secondary):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest

    _, saved, run = editor

    def action(box):
        click(box, "7 top + left SDR")
        qt.QApplication.processEvents()
        strip = next(w for w in box.findChildren(qt.QWidget) if hasattr(w, "left_marker"))
        side = control(box, "Left socket radio")
        second = control(box, "Socket 2 radio")
        QTest.mousePress(strip, Qt.MouseButton.LeftButton, pos=QPoint(208, 28))
        QTest.mouseClick(strip, getattr(Qt.MouseButton, secondary), pos=strip.left_marker().center())
        assert second.currentData() == "bt" and side.currentData() == "sdr"
        QTest.mouseRelease(strip, Qt.MouseButton.LeftButton, pos=QPoint(384, 28))
        assert not saved
        click(box, "Save layout")

    run(480, action)
    assert saved["edge_glow_top"][1:3] == [["wifi", 208], ["bt", 384]]
    assert saved["edge_glow_left"] == ["sdr", 100]


@pytest.mark.parametrize("height", [480, 720])
def test_custom_mount_labels_and_spare_sockets(editor, monkeypatch, height):
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    win, saved, run = editor
    original = {"edge_glow_top": [["wifi", 90], ["wifi", 450], ["", 900]],
                "edge_glow_left": ["", 120], "edge_glow_labels": {"top:1": "Front", "usb-a": "Drive"}}
    win.settings.update(original)
    monkeypatch.setattr(data, "load_settings", lambda: dict(win.settings))

    def action(box):
        fields = {field.accessibleName(): field for field in box.findChildren(qt.QLineEdit)}
        assert fields["Socket 1 label"].text() == "Front"
        assert not fields["Socket 4 label"].isVisible()
        fields["Socket 2 label"].setText("  Rear  ")
        fields["Socket 3 label"].setText("Spare")
        fields["Left socket label"].setText("Custom")
        strip = next(w for w in box.findChildren(qt.QWidget) if hasattr(w, "left_marker"))
        QTest.mousePress(strip, Qt.MouseButton.LeftButton, pos=QPoint(90, 30))
        QTest.mouseRelease(strip, Qt.MouseButton.LeftButton, pos=QPoint(170, 30))
        assert win.settings == original
        assert box.findChild(qt.QScrollArea).horizontalScrollBar().maximum() == 0
        click(box, "Save layout")

    run(height, action)
    assert saved["edge_glow_top"][0] == ["wifi", 170]
    assert saved["edge_glow_labels"]["usb-a"] == "Drive"
    assert [top_ports.label(saved, p) for p in top_ports.ports(saved["edge_glow_top"])] == ["Front", "Rear"]
    spare = top_ports.unassigned(saved)
    assert [top_ports.label(saved, p) for p in spare] == ["Spare", "Custom"]
    assert all(p["id"] == "unassigned" for p in spare)

    def clear(box):
        field = next(w for w in box.findChildren(qt.QLineEdit) if w.accessibleName() == "Socket 2 label")
        assert field.text() == "Rear"
        field.clear()
        click(box, "Save layout")

    run(height, clear)
    assert "top:2" not in saved["edge_glow_labels"]


def test_mount_counts_and_invalid_labels():
    for n, centres in top_ports.CENTRES.items():
        assert top_ports.valid([["", x] for x in centres]) and len(centres) == n
    assert not top_ports.valid([["", 100 * x] for x in range(1, 9)])
    for value in ([], "x" * 33, "broken\nlabel", 1):
        assert top_ports.label({"edge_glow_labels": {"left": value}}, {"edge": "left", "id": "gps"}) == ""


@pytest.mark.parametrize("finish", ["save", "escape"])
def test_return_in_label_keeps_socket_edits_open(editor, finish):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    win, saved, run = editor

    def action(box):
        field = next(w for w in box.findChildren(qt.QLineEdit) if w.accessibleName() == "Socket 1 label")
        field.setFocus()
        QTest.keyClicks(field, "Garden")
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            QTest.keyClick(field, key)
            qt.QApplication.processEvents()
            assert box.isVisible() and field.text() == "Garden"
            assert not saved and "edge_glow_labels" not in win.settings
        if finish == "save":
            click(box, "Save layout")
        else:
            QTest.keyClick(field, Qt.Key.Key_Escape)
        assert not box.isVisible()

    run(480, action)
    if finish == "save":
        assert saved["edge_glow_labels"] == {"top:1": "Garden"}
    else:
        assert not saved and "edge_glow_labels" not in win.settings


@pytest.mark.parametrize("height", [480, 720])
@pytest.mark.parametrize("depth", [False, True])
def test_save_reachable_while_scrolling_all_sockets(editor, height, depth):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    from ops_gui import style

    win, saved, run = editor
    win.settings["edge_glow_top"] = []
    app = qt.QApplication.instance()
    previous = style.DEPTH_CONTROLS, style.SPECTRAL, style.theme()

    def action(box):
        before = box.frameGeometry()
        count = control(box, "Mount size")
        assert count.currentData() == 0
        count.setCurrentIndex(count.findData(7))
        app.processEvents()
        assert box.frameGeometry() == before
        assert not saved and win.settings["edge_glow_left"] == ["gps", 136]
        scroll = box.findChild(qt.QScrollArea)
        bar = scroll.verticalScrollBar()
        if height == 480:
            assert bar.maximum() > 0
        assert scroll.horizontalScrollBar().maximum() == 0
        save = next(b for b in box.findChildren(qt.QPushButton) if b.text() == "Save layout")
        for pos in (0, bar.maximum()):
            bar.setValue(pos)
            app.processEvents()
            assert box.height() <= height and box.width() <= 1280
            assert save.isEnabled() and save.visibleRegion().contains(save.rect())
            centre = save.mapTo(box, save.rect().center())
            assert box.childAt(centre) is save
        last = control(box, "Socket 7 label")
        assert scroll.viewport().rect().contains(last.mapTo(scroll.viewport(), last.rect().center()))
        last.setText("Rear")
        QTest.mouseClick(box.childAt(centre), Qt.MouseButton.LeftButton)
        assert not box.isVisible()

    try:
        style.set_depth_controls(depth)
        style.switch(app, None, "dark", save=False)
        run(height, action)
        assert saved["edge_glow_labels"] == {"top:7": "Rear"}
        assert saved["edge_glow_left"] == ["sdr", 100]
        assert [role for role, _ in saved["edge_glow_top"]] == ["bt", "bt", "wifi", "wifi", "wifi", "lora", "gps"]
    finally:
        style.set_depth_controls(previous[0])
        style.switch(app, previous[1], previous[2], save=False)


def test_drag_corner_markers_independently(editor):
    from PyQt6.QtCore import QPoint

    _, saved, run = editor

    def action(box):
        click(box, "7 top + left SDR")
        qt.QApplication.processEvents()
        strip = next(w for w in box.findChildren(qt.QWidget) if hasattr(w, "top_marker"))
        for x, delta in ((32, 40), (1248, -60)):
            drag(strip, QPoint(x, 28), QPoint(x + delta, 28))
        click(box, "Save layout")

    run(480, action)
    assert [x for _, x in saved["edge_glow_top"]] == [72, 208, 384, 560, 736, 992, 1188]
    assert saved["edge_glow_left"] == ["sdr", 100]
