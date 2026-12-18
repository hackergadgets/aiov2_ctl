import pytest

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from ops_gui import ace_controls, spectral_style, style


@pytest.fixture
def app():
    app = QApplication.instance()
    yield app
    style.switch(app, None, save=False)


def test_tokens_and_live_switch(app):
    before = style.stylesheet("dark")
    assert style.switch(app, style.ACE_CONTROLS, "dark", save=False) == style.ACE_CONTROLS
    assert style.TOKENS["dark"]["accent"] == "#f39510"
    assert style.TOKENS["light"]["bg"] == "#f4f3f0"
    assert style.spectral_palette()["Window"] == "#1b1d1e"
    app.setStyleSheet(style.stylesheet("light"))
    assert style.spectral_palette()["Window"] == "#f4f3f0"
    assert style.switch(app, "terminal", save=False) == "terminal"
    assert app.styleSheet() == spectral_style.stylesheet("terminal")
    assert ace_controls._filter is None
    style.switch(app, None, save=False)
    assert app.styleSheet() == before


def test_native_buttons_and_transport_restore(app):
    root = QWidget()
    row = QHBoxLayout(root)
    row.setSpacing(10)
    play, stop = QPushButton("Play"), QPushButton("Stop")
    row.addWidget(play)
    row.addWidget(stop)
    clicks = []
    play.clicked.connect(lambda: clicks.append(True))
    root.show()
    style.switch(app, style.ACE_CONTROLS, save=False)
    app.processEvents()
    assert row.spacing() == 0
    assert play._ace_shoulder == "first"
    assert stop._ace_shoulder == "last"
    assert not play.grab().isNull()
    QTest.mousePress(play, Qt.MouseButton.LeftButton)
    QTest.qWait(150)
    assert play._ace_motion.currentValue() == pytest.approx(1.0)
    QTest.mouseRelease(play, Qt.MouseButton.LeftButton)
    QTest.qWait(150)
    assert clicks == [True]
    assert play._ace_motion.currentValue() < 1.0
    style.switch(app, None, save=False)
    assert row.spacing() == 10
    assert not hasattr(play, "_ace_shoulder")
    assert not hasattr(play, "_ace_motion")
    root.close()


def test_depth_subclass_and_dynamic_button(app):
    style.switch(app, style.ACE_CONTROLS, save=False)
    root = QWidget()
    row = QHBoxLayout(root)
    for cls in (ace_controls.DepthButton, QPushButton):
        button = cls("Action")
        row.addWidget(button)
    root.show()
    app.processEvents()
    for index in range(row.count()):
        button = row.itemAt(index).widget()
        assert not button.grab().isNull()
        assert hasattr(button, "_ace_motion")
    root.close()


def test_radio_transport_pairs(app):
    style.switch(app, style.ACE_CONTROLS, save=False)
    root = QWidget()
    row = QHBoxLayout(root)
    row.setSpacing(4)
    for text, name in (("-", "Tune down"), ("+", "Tune up")):
        button = QPushButton(text)
        button.setAccessibleName(name)
        row.addWidget(button)
    root.show()
    app.processEvents()
    assert row.spacing() == 0
    assert row.itemAt(0).widget()._ace_shoulder == "first"
    assert row.itemAt(1).widget()._ace_shoulder == "last"
    style.switch(app, "cyber", save=False)
    assert row.spacing() == 4
    root.close()


def test_small_controls_and_colour_swatches(app):
    root = QWidget()
    row = QHBoxLayout(root)
    button = QPushButton("Play")
    button.setFixedHeight(20)
    swatch = QPushButton("")
    swatch.setFixedSize(44, 44)
    swatch.setStyleSheet("QPushButton { background: #3366ff; border: none; }")
    row.addWidget(button)
    row.addWidget(swatch)
    root.show()
    style.switch(app, style.ACE_CONTROLS, save=False)
    app.processEvents()
    assert button.height() == 20
    assert swatch.grab().toImage().pixelColor(22, 22).name() == "#3366ff"
    style.switch(app, None, save=False)
    root.close()


def test_saved_skin_startup(app, tmp_path):
    import json

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"theme": "light"}))
    style.save_spectral(style.ACE_CONTROLS, str(path))
    settings = json.loads(path.read_text())
    assert style.set_spectral(settings[style.SPECTRAL_KEY]) == style.ACE_CONTROLS
    app.setStyleSheet(style.stylesheet(settings["theme"]))
    button = QPushButton("Play")
    button.show()
    app.processEvents()
    assert hasattr(button, "_ace_motion")
    assert style.spectral_palette()["Window"] == "#f4f3f0"
    button.close()
