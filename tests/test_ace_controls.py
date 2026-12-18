import pytest

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from ops_gui import ace_controls, spectral_style, style


@pytest.fixture
def app():
    app = QApplication.instance()
    style.set_depth_controls(False)
    yield app
    style.set_depth_controls(False)
    style.switch(app, None, save=False)


def test_tokens_and_live_switch(app):
    before = style.stylesheet("dark")
    original = dict(style.TOKENS["dark"])
    style.set_depth_controls(True)
    assert style.switch(app, None, "dark", save=False) is None
    assert style.TOKENS["dark"] == original
    assert ace_controls._filter is not None
    for look, variant in (("orbiter", "vector"), ("cyber", "soft"), ("terminal", "wireframe")):
        assert style.switch(app, look, save=False) == look
        assert ace_controls.active_variant() == variant
        assert ace_controls.pixel_colours()[0].name() == style.TOKENS["dark"]["accent"]
        assert app.styleSheet().startswith(spectral_style.stylesheet(look))
        assert ace_controls._filter is not None
        button = QPushButton("Action")
        button.resize(150, 52)
        button.show()
        assert not button.grab().isNull()
        button.close()
    style.set_depth_controls(False)
    style.switch(app, "terminal", save=False)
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
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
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
    style.set_depth_controls(False)
    style.switch(app, None, save=False)
    assert row.spacing() == 10
    assert not hasattr(play, "_ace_shoulder")
    assert not hasattr(play, "_ace_motion")
    root.close()


def test_depth_subclass_and_dynamic_button(app):
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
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
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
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
    assert row.spacing() == 0
    style.set_depth_controls(False)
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
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    app.processEvents()
    assert button.height() == 20
    assert swatch.grab().toImage().pixelColor(22, 22).name() == "#3366ff"
    style.switch(app, None, save=False)
    root.close()


def test_saved_skin_startup(app, tmp_path):
    import json

    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"theme": "light", "spectral_look": "ace_controls",
                                "depth_controls": True}))
    settings = json.loads(path.read_text())
    assert style.set_spectral(settings[style.SPECTRAL_KEY]) is None
    style.save_spectral(settings[style.SPECTRAL_KEY], str(path))
    assert style.SPECTRAL_KEY not in json.loads(path.read_text())
    style.set_depth_controls(settings[style.DEPTH_KEY])
    app.setStyleSheet(style.stylesheet(settings["theme"]))
    button = QPushButton("Play")
    button.show()
    app.processEvents()
    assert hasattr(button, "_ace_motion")
    assert style.spectral_palette() is None
    assert style.theme() == "light"
    button.close()


@pytest.mark.parametrize("height,u,depth,travel,hover", [
    (52, 3, 12, 24, 4),
    (40, 2, 8, 19, 3),
    (20, 1, 2, 3, 3),
])
def test_depth_geometry(height, u, depth, travel, hover):
    from PyQt6.QtCore import QRectF

    assert ace_controls.depth_metrics(height) == (u, depth, travel, hover)
    cap, socket, lip = ace_controls.depth_rects(QRectF(0, 0, 150, height), u, depth, travel)
    assert socket == cap.adjusted(-u, depth - u, u, depth + u)
    assert lip == cap.adjusted(-u, -u, u, depth + u)
    assert cap.translated(0, travel).bottom() == height
    _, first_socket, _ = ace_controls.depth_rects(
        QRectF(0, 0, 150, height), u, depth, travel, "first")
    assert first_socket.right() == 150


def test_staircase_polygons():
    from PyQt6.QtCore import QPointF, QRectF

    rect = QRectF(0, 0, 90, 60)
    cap = ace_controls.shape(rect, 3)
    points = {(cap.elementAt(i).x, cap.elementAt(i).y) for i in range(cap.elementCount())}
    assert {(9, 0), (81, 0), (81, 3), (84, 3), (84, 6),
            (87, 6), (87, 12), (90, 12)} <= points
    assert not cap.contains(QPointF(1, 1))
    assert cap.contains(QPointF(4, 7))
    lip = ace_controls.shape(rect, 3, corner=ace_controls.LIP_CORNER)
    socket = ace_controls.shape(rect, 3, corner=ace_controls.SOCKET_CORNER)
    assert lip.contains(QPointF(10, 4))
    assert not lip.contains(QPointF(7, 2))
    assert not socket.contains(QPointF(1, 13))
    assert ace_controls.shape(rect, 3, "middle").contains(QPointF(1, 1))
    assert ace_controls.shape(rect, 3, "first").contains(QPointF(89, 1))
    assert ace_controls.shape(rect, 3, "last").contains(QPointF(1, 1))


def test_pressed_dither_brush(app):
    brush = ace_controls.dither_brush()
    assert brush is ace_controls.dither_brush()
    image = brush.textureImage()
    assert (image.width(), image.height()) == (9, 6)
    assert image.pixelColor(0, 0) == image.pixelColor(2, 2)
    assert image.pixelColor(0, 0) == image.pixelColor(3, 3)
    assert image.pixelColor(0, 3) != image.pixelColor(0, 0)
    assert image.pixelColor(3, 0) != image.pixelColor(3, 3)
    assert image.pixelColor(6, 0).name() == style.TOKENS[style.theme()]["accent"]


def test_native_pixel_button_render(app):
    from PyQt6.QtGui import QPixmap

    style.set_depth_controls(True)
    style.switch(app, None, "dark", save=False)
    button = QPushButton("Action")
    button.resize(150, 52)
    button.show()
    app.processEvents()
    pixmap = QPixmap(button.size())
    pixmap.fill(Qt.GlobalColor.transparent)
    button.render(pixmap)
    assert not pixmap.isNull()
    assert pixmap.toImage().pixelColor(30, 10).name() == style.TOKENS[style.theme()]["accent"]
    button.setDown(True)
    button.update()
    QTest.qWait(150)
    pixmap.fill(Qt.GlobalColor.transparent)
    button.render(pixmap)
    assert button._ace_motion.currentValue() == pytest.approx(1.0)
    image = pixmap.toImage()
    assert image.pixelColor(30, 18).name() == ace_controls.pixel_colours()[-1].name()
    assert image.pixelColor(30, 30) != image.pixelColor(33, 30)
    button.close()


def test_home_soft_keys_share_depth_faces(app):
    from types import SimpleNamespace

    from ops_gui import home_panel, pixel

    clicks = []
    home = home_panel.build_panel(SimpleNamespace(presentation_suspended=True, home_key=clicks.append))
    home.resize(900, 480)
    home.show()
    home.content = {("key", i): 0 for i in range(len(pixel.SOFT_KEYS))}
    home.sync_accessible_controls({})
    style.switch(app, None, "dark", save=False)
    flat = home.grab().toImage()
    targets = home.nav_targets()
    proxies = dict(home.accessible_controls)

    style.set_depth_controls(True)
    style.switch(app, None, "dark", save=False)
    raised = home.grab().toImage()
    assert home.nav_targets() == targets
    assert home.accessible_controls == proxies
    for i in range(len(pixel.SOFT_KEYS)):
        rect = home.rect_of(("key", i))
        assert raised.copy(rect) != flat.copy(rect)
        assert raised.pixelColor(rect.x() + 20, rect.y() + 4).name() == style.TOKENS["dark"]["accent"]
        QTest.mousePress(home, Qt.MouseButton.LeftButton, pos=rect.center())
        assert home.grab().toImage().copy(rect) != raised.copy(rect)
        QTest.mouseRelease(home, Qt.MouseButton.LeftButton, pos=rect.center())
        assert clicks[-1] == i
        home.hover_level.clear()
        assert home.grab().toImage().copy(rect) == raised.copy(rect)

    style.set_depth_controls(False)
    style.switch(app, None, "dark", save=False)
    assert home.grab().toImage() == flat
    home.close()
