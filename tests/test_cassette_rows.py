"""Adjacent native keys keep their own keyboard, pointer and checked state."""
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from ops_gui import ace_controls, style


@pytest.fixture
def strip():
    app = QApplication.instance()
    style.set_depth_controls(False)
    root = QWidget()
    row = QHBoxLayout(root)
    row.setSpacing(9)
    buttons = [cls(title) for cls, title in zip((QPushButton, ace_controls.DepthButton, QPushButton),
                                                 ("Economy", "Balanced", "Performance"))]
    for b in buttons:
        row.addWidget(b)
    yield app, root, row, buttons
    style.set_depth_controls(False)
    style.switch(app, None, save=False)
    root.close()
    root.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
@pytest.mark.parametrize("visible", [True, False])
def test_adjacent_keys_fit_and_restore(strip, look, visible):
    app, root, row, buttons = strip
    if visible:
        root.show()
    style.set_depth_controls(True)
    style.switch(app, look, save=False)
    root.show()
    app.processEvents()
    first, mid, last = buttons
    assert row.spacing() == 0
    assert [b._ace_shoulder for b in buttons] == ["first", "middle", "last"]
    assert all(b.height() == ace_controls.COMPACT_HEIGHT for b in buttons)
    assert first.geometry().right() + 1 == mid.x()
    assert mid.geometry().right() + 1 == last.x()
    calls = []
    mid.clicked.connect(lambda: calls.append(True))
    QTest.mouseClick(mid, Qt.MouseButton.LeftButton)
    QTest.keyClick(mid, Qt.Key.Key_Space)
    assert calls == [True, True]
    first.hide()
    app.processEvents()
    assert mid._ace_shoulder == "first"
    last.hide()
    app.processEvents()
    assert not hasattr(mid, "_ace_shoulder")
    first.show()
    last.show()
    app.processEvents()
    assert mid._ace_shoulder == "middle"
    style.set_depth_controls(False)
    style.switch(app, look, save=False)
    app.processEvents()
    assert row.spacing() == 9
    assert all(not hasattr(b, "_ace_shoulder") and b.property("aceCompact") is None for b in buttons)


def test_separate_actions_and_explicit_pair(strip):
    app, root, row, buttons = strip
    row.insertStretch(1)
    assert not ace_controls.cassette_group(row)
    row.takeAt(1)
    row.removeWidget(buttons.pop())
    row.setProperty("aceCassette", True)
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    root.show()
    app.processEvents()
    assert all(b.height() == ace_controls.COMPACT_HEIGHT for b in buttons)


def test_stacked_actions_fit_their_panel(strip):
    from PyQt6.QtWidgets import QVBoxLayout
    app, _, _, _ = strip
    panel = QWidget()
    stack = QVBoxLayout(panel)
    stack.setSpacing(4)
    buttons = [QPushButton(f"Action {i}") for i in range(7)]
    for b in buttons:
        stack.addWidget(b)
    panel.setFixedSize(380, 300)
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    panel.show()
    app.processEvents()
    for b in buttons:
        assert b.height() == ace_controls.COMPACT_HEIGHT
        assert panel.rect().contains(b.geometry())
    assert all(a.geometry().bottom() < b.y() for a, b in zip(buttons, buttons[1:]))
    assert stack.spacing() == 4
    panel.close()
    panel.deleteLater()


def test_checked_depth_keys_keep_same_height(strip):
    app, root, row, buttons = strip
    for b in buttons:
        b.setCheckable(True)
    buttons[0].setChecked(True)
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    root.show()
    for b in buttons:
        b.setChecked(True)
        app.processEvents()
        assert {key.height() for key in buttons} == {ace_controls.COMPACT_HEIGHT}
        b.setChecked(False)


def test_form_actions_and_caption_keys_are_compact(strip):
    from PyQt6.QtWidgets import QFormLayout, QLabel, QVBoxLayout
    app, _, _, _ = strip
    panel = QWidget()
    stack = QVBoxLayout(panel)
    form = QFormLayout()
    action = QPushButton("Apply")
    form.addRow("System", action)
    stack.addLayout(form)
    row = QHBoxLayout()
    row.addWidget(QLabel("Status"))
    review = QPushButton("Review")
    row.addWidget(review)
    stack.addLayout(row)
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    panel.show()
    app.processEvents()
    assert action.height() == review.height() == ace_controls.COMPACT_HEIGHT
    panel.close()
    panel.deleteLater()


@pytest.mark.parametrize("stretch", [False, True])
def test_separate_strips_keep_their_own_shoulders(strip, stretch):
    app, root, row, buttons = strip
    if stretch:
        row.addStretch()
    else:
        row.addSpacing(18)
    pair = [QPushButton("Previous"), QPushButton("Next")]
    for b in pair:
        row.addWidget(b)
    assert not ace_controls.cassette_group(row)
    root.resize(900, 100)
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    root.show()
    app.processEvents()
    assert [b._ace_shoulder for b in buttons + pair] == ["first", "middle", "last", "first", "last"]
    assert buttons[-1].geometry().right() + 1 < pair[0].x()
    assert pair[0].geometry().right() + 1 == pair[1].x()
    buttons[-1].hide()
    pair[0].hide()
    app.processEvents()
    assert buttons[1]._ace_shoulder == "last"
    assert not hasattr(pair[1], "_ace_shoulder")
    pair[0].show()
    app.processEvents()
    assert [b._ace_shoulder for b in pair] == ["first", "last"]
    style.set_depth_controls(False)
    style.switch(app, None, save=False)
    app.processEvents()
    assert row.spacing() == 9
    assert all(not hasattr(b, "_ace_shoulder") and b.property("aceCompact") is None for b in buttons + pair)


def test_spacer_does_not_turn_mixed_inputs_into_a_strip(strip):
    from PyQt6.QtWidgets import QLineEdit
    app, root, row, buttons = strip
    row.addStretch()
    row.addWidget(QLineEdit())
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    root.show()
    app.processEvents()
    assert row.spacing() == 9
    assert all(not hasattr(b, "_ace_shoulder") for b in buttons)
