import pytest

from PyQt6.QtCore import QElapsedTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QHBoxLayout,
                             QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from ops_gui import ace_controls, spectral_style, style
from tests._settle import restyle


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
        assert ace_controls.pixel_colours()[0] == ace_controls.cap_colour()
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


def wait_for_travel(button, pressed=True):
    # The animation starts on paint. A loaded worker may not paint immediately.
    deadline = QElapsedTimer()
    deadline.start()
    while deadline.elapsed() < 2000:
        motion = getattr(button, "_ace_motion", None)
        if motion is not None:
            value = motion.currentValue()
            if (pressed and value == 1.0) or (not pressed and value < 1.0):
                return
        QTest.qWait(10)
    pytest.fail("Depth button travel did not reach the expected state within 2 seconds")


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
    wait_for_travel(play)
    assert play._ace_motion.currentValue() == pytest.approx(1.0)
    QTest.mouseRelease(play, Qt.MouseButton.LeftButton)
    wait_for_travel(play, pressed=False)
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
    restyle(app, sheet=style.stylesheet(settings["theme"]))
    button = QPushButton("Play")
    button.show()
    app.processEvents()
    assert hasattr(button, "_ace_motion")
    assert style.spectral_palette() is None
    assert style.theme() == "light"
    button.close()


@pytest.mark.parametrize("height,u,depth,travel,hover", [
    (64, 3, 12, 24, 4),
    (52, 3, 12, 24, 4),
    (40, 2, 8, 19, 3),
    (34, 1, 4, 7, 2),
    (20, 1, 2, 3, 3),
])
def test_depth_geometry(height, u, depth, travel, hover):
    from PyQt6.QtCore import QRectF

    assert ace_controls.depth_metrics(height) == (u, depth, travel, hover)
    cap, socket, lip = ace_controls.depth_rects(QRectF(0, 0, 150, height), u, depth, travel)
    rim, border = ace_controls.keyway_widths(QRectF(0, 0, 150, height))
    assert (rim, border) == {64: (3, 5), 52: (3, 5), 40: (2, 4), 34: (1, 2), 20: (1, 2)}[height]
    inset = rim + border
    assert socket == QRectF(inset, depth, 150 - 2 * inset, height - depth - u)
    assert cap == QRectF(inset, 0, 150 - 2 * inset, height - u - depth)
    assert lip == cap.adjusted(0, 0, 0, depth)
    pressed = cap.translated(0, travel)
    assert pressed.height() == cap.height()
    assert pressed.bottom() - socket.bottom() == travel - depth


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
    assert socket.contains(QPointF(1, 13))
    assert not socket.contains(QPointF(1, 11))
    assert ace_controls.shape(rect, 3, "middle").contains(QPointF(1, 1))
    assert ace_controls.shape(rect, 3, "first").contains(QPointF(89, 1))
    assert ace_controls.shape(rect, 3, "last").contains(QPointF(1, 1))


def test_pressed_dither_brush(app):
    brush = ace_controls.dither_brush()
    assert brush is ace_controls.dither_brush()
    image = brush.textureImage()
    assert (image.width(), image.height()) == (6, 6)
    assert image.pixelColor(0, 0) == image.pixelColor(2, 2)
    assert image.pixelColor(0, 0) == image.pixelColor(3, 3)
    assert image.pixelColor(0, 3) != image.pixelColor(0, 0)
    assert image.pixelColor(3, 0) != image.pixelColor(3, 3)
    assert ace_controls.dither_brush(2).textureImage().size().width() == 4


def test_native_pixel_button_render(app):
    from PyQt6.QtGui import QPixmap

    style.set_depth_controls(True)
    style.switch(app, None, "dark", save=False)
    button = QPushButton("Action")
    button.resize(150, 64)
    button.show()
    app.processEvents()
    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    button.clearFocus()
    button.update()
    QTest.qWait(150)
    assert button.minimumHeight() == 67
    pixmap = QPixmap(button.size())
    pixmap.fill(Qt.GlobalColor.transparent)
    button.render(pixmap)
    assert not pixmap.isNull()
    resting = pixmap.toImage()
    assert resting.pixelColor(30, 10).name() == ace_controls.cap_colour().name()
    assert resting.pixelColor(5, 24).name() == ace_controls.KEYWAY_PALETTE[style.theme()][1]
    assert resting.pixelColor(30, 5).name() == ace_controls.cap_colour().name()
    assert resting.pixelColor(30, 56) != resting.pixelColor(33, 56)
    button.setDown(True)
    button.update()
    wait_for_travel(button)
    pixmap.fill(Qt.GlobalColor.transparent)
    button.render(pixmap)
    assert button._ace_motion.currentValue() == pytest.approx(1.0)
    image = pixmap.toImage()
    assert image.pixelColor(30, 18).name() == ace_controls.pixel_colours()[-1].name()
    assert image.pixelColor(30, 25) != image.pixelColor(33, 25)
    assert image.pixelColor(30, 40).lightness() > image.pixelColor(30, 62).lightness()
    assert image.pixelColor(30, 63) == ace_controls.pixel_colours()[-1]
    assert resting.pixelColor(30, 63) == ace_controls.pixel_colours()[-1]
    assert image.pixelColor(30, 64).name() == "#ffffff"
    assert image.pixelColor(30, 8).name() == ace_controls.KEYWAY_PALETTE[style.theme()][1]
    button.close()


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
def test_translated_label_and_fixed_floor(app, variant):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QFont, QImage, QPainter

    style.switch(app, None, "dark", save=False)
    font = QFont()
    font.setPixelSize(30)
    height = 52
    u, depth, travel, _ = ace_controls.depth_metrics(height)
    frame = QRectF(0, 0, 150, height)
    cap, recess, _ = ace_controls.depth_rects(frame, u, depth, travel)

    def render(shift, text=""):
        image = QImage(150, height, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        ace_controls.paint_depth_face(painter, frame, variant=variant,
                                      pressed=bool(shift), shift=shift, text=text, font=font)
        painter.end()
        return image

    rest, pressed = render(0), render(travel)
    rest_label, pressed_label = render(0, "Hg"), render(travel, "Hg")
    empty_keyway = render(height + travel)

    def label_rows(face, label):
        return [y for y in range(height) if any(face.pixel(x, y) != label.pixel(x, y)
                                            for x in range(40, 110))]

    resting_rows = label_rows(rest, rest_label)
    pressed_rows = label_rows(pressed, pressed_label)
    floor = int(recess.bottom()) - u
    assert min(pressed_rows) == min(resting_rows) + travel
    assert max(resting_rows) + travel >= floor
    assert max(pressed_rows) == floor - 1
    for x in range(int(cap.left()), int(cap.right())):
        side = min(x - cap.left(), cap.right() - 1 - x)
        side_floor = floor
        if variant == "pixel":
            side_floor -= 4 * u if side < u else 2 * u if side < 2 * u else u if side < 4 * u else 0
        for y in range(side_floor, height):
            assert pressed_label.pixel(x, y) == empty_keyway.pixel(x, y)


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
@pytest.mark.parametrize("mode,front", [("dark", "#ffffff"), ("light", "#9e9e9e")])
def test_floor_lighting_through_travel(app, variant, mode, front):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QColor, QImage, QPainter

    style.switch(app, None, mode, save=False)
    for height in (20, 34, 40, 67):
        u, _, travel, _ = ace_controls.depth_metrics(height)
        floor = height - u
        edges = []
        for shift in (0, 1, travel // 2 + 1, travel):
            image = QImage(150, height, QImage.Format.Format_ARGB32)
            image.fill(QColor(style.TOKENS[mode]["bg"]))
            painter = QPainter(image)
            ace_controls.paint_depth_face(painter, QRectF(0, 0, 150, height),
                                          variant=variant, shift=shift, pressed=shift > 0)
            painter.end()
            for y in range(floor - u, floor):
                assert image.pixelColor(75, y) == ace_controls.pixel_colours()[-1]
            edges.append(image.pixelColor(75, floor).lightness())
        assert edges == sorted(edges)
        assert edges[0] < edges[-1]
        assert image.pixelColor(75, floor) == QColor(front)


@pytest.mark.parametrize("look,available,override,expected", [
    (None, ["Spleen 8x16", "Spleen 16x32", "Terminus"], None, "Spleen 16x32"),
    (None, ["Terminus"], None, "Terminus"),
    (None, [], None, "sans-serif"),
    ("orbiter", [], None, spectral_style.SANS[0]),
    ("cyber", [], None, spectral_style.SANS[0]),
    ("terminal", [], None, spectral_style.SANS[0]),
    (None, ["Spleen 8x16"], "DejaVu Sans", "DejaVu Sans"),
    ("orbiter", [], "DejaVu Sans", "DejaVu Sans"),
])
def test_depth_label_font(app, monkeypatch, look, available, override, expected):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QFont, QImage, QPainter

    class LabelPainter(QPainter):
        def setFont(self, font):
            self.label_font = QFont(font)
            super().setFont(font)

    style.switch(app, look, save=False)
    monkeypatch.setattr(style, "FONT_OVERRIDE", override)
    monkeypatch.setattr(ace_controls.QFontDatabase, "families", lambda: available)
    image = QImage(150, 52, QImage.Format.Format_ARGB32)
    painter = LabelPainter(image)
    original = QFont("sans-serif")
    original.setPixelSize(16)
    ace_controls.paint_depth_face(painter, QRectF(0, 0, 150, 60), text="Go", font=original)
    painter.end()
    assert painter.label_font.family() == expected
    if look is None and override is None:
        assert painter.label_font.pixelSize() == 32
        assert painter.label_font.styleStrategy() == QFont.StyleStrategy.NoAntialias
        assert painter.label_font.weight() == QFont.Weight.Bold
    else:
        assert painter.label_font.weight() == QFont.Weight.DemiBold


@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
def test_home_soft_keys_share_cassette(app, look):
    from types import SimpleNamespace

    from ops_gui import home_panel, pixel

    clicks = []
    home = home_panel.build_panel(SimpleNamespace(presentation_suspended=True, home_key=clicks.append))
    home.resize(900, 480)
    home.show()
    home.content = {("key", i): 0 for i in range(len(pixel.SOFT_KEYS))}
    home.sync_accessible_controls({})
    style.switch(app, look, "dark", save=False)
    home.refresh_palette()
    flat = home.grab().toImage()
    targets = home.nav_targets()
    proxies = dict(home.accessible_controls)

    style.set_depth_controls(True)
    style.switch(app, look, "dark", save=False)
    raised = home.grab().toImage()
    # Depth soft keys fill the gaps in the flat layout while keeping their actions.
    raised_targets = home.nav_targets()
    assert [target for target, _ in raised_targets] == [target for target, _ in targets]
    assert [(target, geom) for target, geom in raised_targets if target[0] != "key"] == [
        (target, geom) for target, geom in targets if target[0] != "key"]
    raised_keys = [geom for target, geom in raised_targets if target[0] == "key"]
    flat_keys = [geom for target, geom in targets if target[0] == "key"]
    assert raised_keys[0][:2] == flat_keys[0][:2]
    assert raised_keys[-1][0] + raised_keys[-1][2] == flat_keys[-1][0] + flat_keys[-1][2]
    assert all(left[0] + left[2] == right[0] for left, right in zip(raised_keys, raised_keys[1:]))
    assert home.accessible_controls == proxies
    for i in range(len(pixel.SOFT_KEYS)):
        rect = home.rect_of(("key", i))
        assert raised.copy(rect) != flat.copy(rect)
        QTest.mousePress(home, Qt.MouseButton.LeftButton, pos=rect.center())
        held = home.grab().toImage()
        assert held.copy(rect) != raised.copy(rect)
        other = home.rect_of(("key", (i + 3) % len(pixel.SOFT_KEYS)))
        u, _, _, _ = ace_controls.depth_metrics(other.height())
        floor_edge = other.y() + other.height() - u
        assert held.pixelColor(other.center().x(), floor_edge) != raised.pixelColor(
            other.center().x(), floor_edge)
        QTest.mouseRelease(home, Qt.MouseButton.LeftButton, pos=rect.center())
        assert clicks[-1] == i
        home.hover_level.clear()
        assert home.grab().toImage().copy(rect) == raised.copy(rect)

    style.set_depth_controls(False)
    style.switch(app, look, "dark", save=False)
    assert home.nav_targets() == targets
    assert home.grab().toImage() == flat
    home.close()
    # Closing hides the widget. Its child callbacks can keep the whole tree alive
    # across the next application-wide stylesheet replacement.
    from PyQt6.QtCore import QCoreApplication, QEvent
    home.deleteLater()
    QCoreApplication.sendPostedEvents(home, QEvent.Type.DeferredDelete.value)


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
def test_cassette_shared_seat_and_fitted_labels(app, variant):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QColor, QFontMetrics, QImage, QPainter
    from ops_gui import pixel

    style.switch(app, None, "dark", save=False)
    labels = [" ".join(key) for key in pixel.SOFT_KEYS]
    frame = QRectF(0, 0, 870, 48)

    class LabelPainter(QPainter):
        def drawText(self, rect, flags, label):
            metrics = QFontMetrics(self.font())
            assert metrics.horizontalAdvance(label) <= rect.width()
            assert metrics.height() <= rect.height()
            self.labels.add(label)
            return super().drawText(rect, flags, label)

    def render(pressed):
        image = QImage(870, 48, QImage.Format.Format_ARGB32)
        image.fill(QColor(style.TOKENS["dark"]["bg"]))
        painter = LabelPainter(image)
        painter.labels = set()
        ace_controls.paint_cassette(painter, frame,
                                    [(label, i == pressed, True, None)
                                     for i, label in enumerate(labels)], variant=variant)
        painter.end()
        assert painter.labels == set(labels)
        return image

    rest, held = render(None), render(2)
    seat = ace_controls.pixel_colours()[-1]
    u, depth, _, _ = ace_controls.depth_metrics(frame.height())
    for x in range(145, 870, 145):
        # Every join is dark throughout the common aperture, even during travel.
        for y in range(depth, 48 - u):
            assert rest.pixelColor(x, y) == seat
            assert held.pixelColor(x, y) == seat
    for x in (72, 362, 797):
        for y in range(48 - 2 * u, 48 - u):
            assert rest.pixelColor(x, y) == held.pixelColor(x, y) == seat
        assert held.pixelColor(x, 48 - u) == QColor("white")
        assert rest.pixelColor(x, 48 - u) != held.pixelColor(x, 48 - u)
    # The wireframe uses a dark tinted face too, so all variants are graded.
    samples = [rest.pixelColor(20 + i * 145, 11).lightness() for i in range(6)]
    assert samples == sorted(samples)
    assert samples[0] < samples[-1]


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
def test_cassette_cap_travel_matches_single_key(app, variant):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QColor, QFont, QImage, QPainter

    style.switch(app, None, "dark", save=False)
    height = 52
    u, depth, travel, _ = ace_controls.depth_metrics(height)
    floor = height - 2 * u
    frame = QRectF(0, 0, 450, height)
    font = QFont()
    font.setPixelSize(32)
    # The middle cap of three uses the untinted accent and square joins.
    cap_width = 150 - u

    def render(shift, label="", single=False):
        image = QImage(450, height, QImage.Format.Format_ARGB32)
        image.fill(QColor(style.TOKENS["dark"]["bg"]))
        painter = QPainter(image)
        if single:
            inset = sum(ace_controls.keyway_widths(frame))
            single_frame = QRectF(150 + u / 2 - inset, 0,
                                  cap_width + 2 * inset, height)
            ace_controls.paint_depth_face(painter, single_frame, variant=variant,
                                          pressed=bool(shift), shift=shift,
                                          shoulder="middle", font=font)
        else:
            ace_controls.paint_cassette(painter, frame,
                                        [("", False, True, 0),
                                         (label, bool(shift), True, shift),
                                         ("", False, True, 0)],
                                        variant=variant, font=font)
        painter.end()
        return image

    for shift in (0, 4, travel):
        cassette = render(shift)
        single = render(shift, single=True)
        # The central strip includes the crown, face, bevel, and fixed floor.
        assert cassette.copy(200, 0, 50, height) == single.copy(200, 0, 50, height)
    rest, held = render(0), render(travel)
    assert rest.pixelColor(225, 0) != held.pixelColor(225, 0)
    assert rest.pixelColor(225, 0) != rest.pixelColor(150, 0)
    for y in range(floor, height - u):
        assert rest.pixelColor(225, y) == held.pixelColor(225, y) == ace_controls.pixel_colours()[-1]

    def label_rows(face, labelled):
        return [y for y in range(height) if any(face.pixel(x, y) != labelled.pixel(x, y)
                                                for x in range(175, 275))]

    resting_rows = label_rows(rest, render(0, "Hg"))
    pressed_rows = label_rows(held, render(travel, "Hg"))
    assert min(pressed_rows) == min(resting_rows) + travel
    assert max(resting_rows) + travel >= floor
    assert max(pressed_rows) == floor - 1


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
def test_circle_geometry_and_fixed_floor(app, variant):
    from PyQt6.QtCore import QPointF, QRectF
    from PyQt6.QtGui import QImage, QPainter

    style.switch(app, None, "dark", save=False)
    rect = QRectF(0, 0, 48, 44)
    frame = ace_controls.circle_frame(rect)
    assert frame == QRectF(8, 5, 32, 34)
    assert ace_controls.circle_frame(QRectF(0, 0, 36, 44)).size() == frame.size()
    u, depth, travel, _ = ace_controls.circle_metrics(frame)
    cap, recess, slab = ace_controls.circle_rects(frame, depth)
    assert cap.width() == cap.height() == recess.width() == recess.height() == 30
    assert ace_controls.circle_keyway_widths(frame) == (1, 0)
    assert (u, depth, travel) == (1, 3, 4)
    assert cap.translated(0, depth) == recess == slab
    assert cap.top() == frame.top()
    path = ace_controls.circle_shape(frame, variant)
    assert not path.contains(QPointF(8, 5))
    assert path.contains(QPointF(24, 6))
    assert path.contains(QPointF(9, 22))

    def render(shift):
        image = QImage(48, 44, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        ace_controls.paint_depth_face(painter, rect, variant=variant,
                                      circle=True, shift=shift, pressed=shift > 0)
        painter.end()
        return image

    rest, held = render(0), render(travel)
    assert rest.pixelColor(0, 22).alpha() == 0
    assert rest.pixelColor(8, 5).alpha() == 0
    assert rest.pixelColor(9, 22).alpha() > 0
    assert rest.pixelColor(39, 22).alpha() > 0
    assert rest.pixelColor(24, 38).alpha() > 0
    assert rest.pixelColor(24, 6) != held.pixelColor(24, 6)
    seat = ace_controls.pixel_colours()[-1]
    # Smooth variants antialias the narrow seat into the rim and pressed edge.
    for image, tolerance in ((rest, 1), (held, 8)):
        floor = image.pixelColor(24, int(recess.bottom()) - u)
        assert max(abs(a - b) for a, b in zip(floor.getRgb(), seat.getRgb())) <= tolerance


@pytest.mark.parametrize("cls", [QPushButton, ace_controls.DepthButton])
@pytest.mark.parametrize("named", [True, False])
def test_round_button_entry_points(app, cls, named):
    from PyQt6.QtGui import QColor, QIcon, QPixmap

    button = cls("?" if named else "")
    if named:
        button.setObjectName("iconbtn")
    else:
        glyph = QPixmap(16, 16)
        glyph.fill(QColor("red"))
        button.setIcon(QIcon(glyph))
    button.setFixedSize(48, 44)
    style.set_depth_controls(True)
    style.switch(app, "orbiter", "dark", save=False)
    button.show()
    app.processEvents()
    assert ace_controls.round_key(button.rect(), button.text(), button.icon(), button.objectName())
    assert not ace_controls.round_key(button.rect(), "Action", button.icon())
    assert not ace_controls.round_key(button.rect().adjusted(0, 0, 80, 0), "", button.icon())
    assert not ace_controls.round_key(button.rect(), "", button.icon(), shoulder="first")
    button.clearFocus()
    button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    QTest.qWait(150)
    rest = button.grab().toImage()
    button.setDown(True)
    button.update()
    wait_for_travel(button)
    assert button._ace_motion.currentValue() == pytest.approx(1.0)
    assert button.grab().toImage() != rest
    button.close()


@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("accent", [None, "#d70a53", "#181818", "#ffffff"])
def test_rectangular_cap_label_contrast(app, monkeypatch, look, mode, accent):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QImage, QPainter
    from ops_gui.colour import luminance

    style.switch(app, look, mode, save=False)
    variant = ace_controls.active_variant()
    if accent is not None:
        monkeypatch.setitem(style.TOKENS[mode], "accent", accent)

    class LabelPainter(QPainter):
        def drawText(self, rect, flags, label):
            # The main ink is the final pass, after the engraved edges.
            self.labels[label] = (rect.center().toPoint(), self.pen().color())
            super().drawText(rect, flags, label)

    for cassette in (False, True):
        frame = QRectF(0, 0, 450 if cassette else 150, 48)
        labels = ["Play", "Stop", "Save"] if cassette else ["Tune"]
        for pressed in (False, True):
            def render(with_labels):
                image = QImage(frame.size().toSize(), QImage.Format.Format_ARGB32)
                image.fill(Qt.GlobalColor.transparent)
                painter = LabelPainter(image)
                painter.labels = {}
                if cassette:
                    ace_controls.paint_cassette(painter, frame,
                                                [(label if with_labels else "", pressed, True, None)
                                                 for label in labels], variant=variant)
                else:
                    ace_controls.paint_depth_face(painter, frame, variant=variant, pressed=pressed,
                                                  text=labels[0] if with_labels else "")
                painter.end()
                return image, painter.labels

            face, _ = render(False)
            _, inks = render(True)
            assert set(inks) == set(labels)
            for point, ink in inks.values():
                background = face.pixelColor(point).name()
                low, high = sorted((luminance(background), luminance(ink.name())))
                assert (high + 0.05) / (low + 0.05) >= 4.5, (background, ink.name())


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
@pytest.mark.parametrize("mode,accent", [("dark", "#181818"), ("light", "#ffffff")])
@pytest.mark.parametrize("circle", [False, True])
def test_cap_ink_and_tone(app, monkeypatch, variant, mode, accent, circle):
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap

    style.switch(app, None, mode, save=False)
    monkeypatch.setitem(style.TOKENS[mode], "accent", accent)
    cap = ace_controls.cap_colour()
    assert cap.lightness() < QColor(accent).lightness()
    expected_face = cap
    if variant == "wireframe":
        expected_face = ace_controls.mix(QColor(style.TOKENS[mode]["bg"]), cap, 0.90)
    ink = QColor(style.readable_text(expected_face.name()))
    assert ink == QColor("white" if mode == "dark" else "black")
    glyph = QPixmap(8, 8)
    glyph.fill(QColor("red"))
    frame = QRectF(0, 0, 44 if circle else 150, 44)
    image = QImage(frame.size().toSize(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    ace_controls.paint_depth_face(painter, frame, variant=variant, icon=QIcon(glyph), circle=circle)
    painter.end()
    if circle:
        frame = ace_controls.circle_frame(frame)
        _, depth, _, _ = ace_controls.circle_metrics(frame)
        crown, _, _ = ace_controls.circle_rects(frame, depth)
    else:
        u, depth, travel, _ = ace_controls.depth_metrics(frame.height())
        crown, _, _ = ace_controls.depth_rects(frame, u, depth, travel)
    assert image.pixelColor(crown.center().toPoint()) == ink


@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
def test_circle_toolbar_footprint_and_restore(app, look):
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QIcon, QPixmap

    root = QWidget()
    row = QHBoxLayout(root)
    row.setSpacing(10)
    guide = QPushButton("?")
    guide.setAccessibleName("Help for the current tab")
    guide.setFixedSize(36, 44)
    row.addWidget(guide)
    for _ in range(3):
        button = QPushButton()
        button.setObjectName("iconbtn")
        button.setFixedSize(48, 44)
        glyph = QPixmap(32, 32)
        glyph.fill(Qt.GlobalColor.white)
        button.setIcon(QIcon(glyph))
        row.addWidget(button)
    root.show()
    style.set_depth_controls(True)
    style.switch(app, look, save=False)
    app.processEvents()
    assert row.spacing() == 4
    for i in range(row.count()):
        button = row.itemAt(i).widget()
        assert button.size() == QSize(32, 34)
        assert ace_controls.round_key(button.rect(), button.text(), button.icon(), button.objectName())
        assert not button.grab().isNull()
    style.set_depth_controls(False)
    style.switch(app, look, save=False)
    assert row.spacing() == 10
    app.processEvents()
    assert guide.maximumSize() == QSize(36, 44)
    assert all(row.itemAt(i).widget().maximumSize() == QSize(48, 44) for i in range(1, 4))
    root.close()


@pytest.mark.parametrize("variant", ["pixel", "vector", "soft", "wireframe"])
def test_circle_glyph_size_independent_of_caller(app, variant):
    from PyQt6.QtCore import QRectF, QSize
    from PyQt6.QtGui import QFont, QIcon, QImage, QPainter, QPixmap

    style.switch(app, None, "dark", save=False)
    glyph = QPixmap(32, 32)
    glyph.fill(Qt.GlobalColor.white)
    icon = QIcon(glyph)

    def render(size, text=None, icon=None, shift=0):
        image = QImage(36, 36, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        font = QFont()
        font.setPixelSize(size)
        painter = QPainter(image)
        ace_controls.paint_depth_face(painter, QRectF(0, 0, 36, 36), variant=variant,
                                      circle=True, font=font, text=text, icon=icon,
                                      icon_size=QSize(size, size),
                                      shift=shift, pressed=bool(shift))
        painter.end()
        return image

    frame = ace_controls.circle_frame(QRectF(0, 0, 36, 36))
    _, depth, travel, _ = ace_controls.circle_metrics(frame)
    cap, _, _ = ace_controls.circle_rects(frame, depth)
    assert ace_controls.circle_glyph_size(cap) == 17
    assert ace_controls.circle_glyph_size(QRectF(0, 0, 20, 20)) == 11
    assert ace_controls.circle_glyph_size(QRectF(0, 0, 8, 8)) == 8
    assert ace_controls.circle_glyph_size(QRectF(0, 0, 60, 60)) == 24
    assert render(8, text="?") == render(32, text="?")
    assert render(8, icon=icon) == render(32, icon=icon)

    from ops_gui import data, pixelicon

    toolbar_icons = [pixelicon.bitmap_icon(rows, Qt.GlobalColor.white, 2)
                     for rows in (data.TERMINAL, data.FULLSCREEN, data.SUN, data.MOON)]
    for shift in (0, travel):
        blank = render(17, shift=shift)
        for content in ({"text": "?"}, {"icon": icon},
                        *({"icon": item} for item in toolbar_icons)):
            marked = render(17, shift=shift, **content)
            points = [(x, y) for y in range(36) for x in range(36)
                      if blank.pixel(x, y) != marked.pixel(x, y)]
            left, right = min(x for x, _ in points), max(x for x, _ in points) + 1
            top, bottom = min(y for _, y in points), max(y for _, y in points) + 1
            assert (left + right) / 2 == pytest.approx(cap.center().x(), abs=1)
            assert (top + bottom) / 2 == pytest.approx(cap.center().y() + shift, abs=1)
            assert max(right - left, bottom - top) == 17
            if content.get("icon") is icon:
                assert right - left == bottom - top == 17


@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
def test_compact_depth_button_size_and_paint(app, look):
    style.set_depth_controls(True)
    style.switch(app, look, "dark", save=False)
    normal = QPushButton("Action")
    compact = QPushButton("Action")
    compact.setProperty("aceCompact", True)
    for button in (normal, compact):
        button.ensurePolished()
        button.resize(button.sizeHint())
        button.show()
    app.processEvents()
    assert compact.sizeHint().height() == ace_controls.COMPACT_HEIGHT
    assert compact.height() < normal.height()
    assert compact.width() < normal.width()
    compact.clearFocus()
    compact.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    QTest.qWait(150)
    rest = compact.grab().toImage()
    QTest.mousePress(compact, Qt.MouseButton.LeftButton)
    wait_for_travel(compact)
    assert compact._ace_motion.currentValue() == pytest.approx(1.0)
    assert compact.grab().toImage() != rest
    QTest.mouseRelease(compact, Qt.MouseButton.LeftButton)
    compact.close()
    normal.close()


class SlideSwitch(QAbstractButton):
    """The same Qt base class and dimensions as the application's slide switch."""

    def __init__(self):
        super().__init__()
        from ops_gui import slideswitch

        self.setCheckable(True)
        self.setFixedSize(slideswitch.WIDTH, slideswitch.HEIGHT)

    def paintEvent(self, event):
        pass


@pytest.mark.parametrize("field_type", [QComboBox, QLineEdit, QPlainTextEdit, QCheckBox,
                                        QSpinBox, SlideSwitch])
@pytest.mark.parametrize("already_visible", [True, False])
def test_mixed_rows_auto_compact_and_restore(app, field_type, already_visible):
    root = QWidget()
    outer = QVBoxLayout(root)
    mixed = QHBoxLayout()
    actions = QHBoxLayout()
    outer.addLayout(mixed)
    outer.addLayout(actions)
    field = field_type()
    if field_type is not SlideSwitch:
        field.setStyleSheet("min-height: 0px;")
        field.setFixedHeight(40)
    button = ace_controls.DepthButton("Apply")
    button.setObjectName("row")
    explicit = QPushButton("Reset")
    explicit.setProperty("aceCompact", True)
    normal = QPushButton("Primary action")
    other = QPushButton("Cancel")
    for widget in (field, button, explicit):
        mixed.addWidget(widget)
    for widget in (normal, other):
        actions.addWidget(widget)
    style.switch(app, None, "dark", save=False)
    if already_visible:
        root.show()
        app.processEvents()
    original_alignment = mixed.itemAt(1).alignment()
    original_height = button.sizeHint().height()
    style.set_depth_controls(True)
    style.switch(app, None, "dark", save=False)
    root.show()
    app.processEvents()
    assert button.property("aceCompact") is True
    assert button.height() == explicit.height() == ace_controls.COMPACT_HEIGHT
    assert abs(button.geometry().center().y() - field.geometry().center().y()) <= 1
    assert normal.height() >= 67 and other.height() >= 67
    assert normal.property("aceCompact") is None
    style.set_depth_controls(False)
    style.switch(app, None, "dark", save=False)
    app.processEvents()
    assert button.property("aceCompact") is None
    assert explicit.property("aceCompact") is True
    assert mixed.itemAt(1).alignment() == original_alignment
    assert button.sizeHint().height() == original_height
    root.close()


def test_mixed_combo_switch_row_created_with_depth_on(app):
    style.set_depth_controls(True)
    style.switch(app, None, "dark", save=False)
    root = QWidget()
    row = QHBoxLayout(root)
    button = QPushButton("Apply")
    combo = QComboBox()
    combo.addItem("Choice")
    combo.setStyleSheet("min-height: 0px;")
    combo.setFixedHeight(40)
    switch = SlideSwitch()
    for widget in (button, combo, switch):
        row.addWidget(widget)
    root.show()
    app.processEvents()
    assert (button.height(), combo.height(), switch.height()) == (34, 40, 36)
    assert len({widget.geometry().center().y() for widget in (button, combo, switch)}) == 1
    assert not button.grab().isNull()
    root.close()


@pytest.mark.parametrize("runtime, clear_first", [("6.4.2", False), ("6.5.0", True), ("6.8.2", False), ("6.8.3", False), ("6.10.1", True)])
def test_app_sheet_replacement_respects_qt_runtime(monkeypatch, runtime, clear_first):
    from PyQt6 import QtCore

    class SheetRecorder:
        def __init__(self):
            self.calls = ["old"]

        def styleSheet(self):
            return self.calls[-1]

        def setStyleSheet(self, value):
            self.calls.append(value)

    monkeypatch.setattr(QtCore, "qVersion", lambda: runtime)
    recorder = SheetRecorder()
    assert style.apply_app_sheet(recorder, "new")
    assert recorder.calls == (["old", "", "new"] if clear_first else ["old", "new"])
    assert not style.apply_app_sheet(recorder, "new")
    assert style.apply_app_sheet(recorder, "")
    assert recorder.calls[-2:] == ["new", ""]


@pytest.mark.parametrize("runtime", ["6.4.2", "6.8.2"])
def test_depth_switch_keeps_sheet_installed_on_debian(app, monkeypatch, runtime):
    from PyQt6 import QtCore

    monkeypatch.setattr(QtCore, "qVersion", lambda: runtime)
    style.switch(app, None, "dark", save=False)
    calls = []
    original = QApplication.setStyleSheet

    def replace(qt, sheet):
        calls.append(sheet)
        original(qt, sheet)

    monkeypatch.setattr(QApplication, "setStyleSheet", replace)
    root = QWidget()
    row = QHBoxLayout(root)
    field = QComboBox()
    field.setStyleSheet("min-height: 0px;")
    row.addWidget(field)
    row.addWidget(ace_controls.DepthButton("Apply"))
    root.show()
    try:
        for enabled in (True, False, True, False):
            style.set_depth_controls(enabled)
            style.switch(app, None, "dark", save=False)
            app.processEvents()
        assert len(calls) == 4 and all(calls)
        assert calls[0] == calls[2] and calls[1] == calls[3]
    finally:
        root.close()
