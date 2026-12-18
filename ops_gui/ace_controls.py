"""Ace Controls depth keys and cassette transport controls."""

from functools import lru_cache
from weakref import WeakKeyDictionary, WeakSet

from PyQt6 import sip
from PyQt6.QtCore import QEasingCurve, QEvent, QObject, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PyQt6.QtGui import (QBrush, QColor, QFont, QFontMetrics, QImage, QLinearGradient,
                         QPainter, QPainterPath, QPen, QPolygonF)
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPushButton

from . import style


# The sheet reserves space for the painted keys. The face itself is drawn in Qt.
STYLESHEET = """
QPushButton, QPushButton#row {
    background: transparent; border: none; border-image: none; padding: 0px 25px;
    min-height: 52px; font-family: sans-serif; font-weight: 600;
}
QPushButton#iconbtn {
    min-height: 0px; padding: 0px;
}
QPushButton[aceCompact="true"] {
    min-height: 40px; padding: 0px 8px;
}
QPushButton[aceFixed="true"], QPushButton#row[aceFixed="true"] {
    min-height: 0px; padding: 0px 4px;
}
"""


def mix(colour, other, amount):
    return QColor.fromRgbF(
        colour.redF() * amount + other.redF() * (1 - amount),
        colour.greenF() * amount + other.greenF() * (1 - amount),
        colour.blueF() * amount + other.blueF() * (1 - amount),
    )


# Corner points run from the top edge towards the left edge, in units of u.
CAP_CORNER = ((3, 0), (3, 1), (2, 1), (2, 2), (1, 2), (1, 4), (0, 4))
SOCKET_CORNER = ((3, 0), (3, 1), (2, 1), (2, 2), (1, 2), (1, 5), (0, 5))
LIP_CORNER = ((5, 0), (5, 1), (3, 1), (3, 2), (2, 2), (2, 3),
              (1, 3), (1, 5), (0, 5))


@lru_cache(maxsize=9)
def corner_pixels(u, corner):
    return tuple((x * u, y * u) for x, y in corner)


def shape(rect, u, shoulder=None, corner=CAP_CORNER):
    """Build an orthogonal staircase, with square joins between cassette keys."""
    points = corner_pixels(u, corner)
    # Narrow or fixed-height keys retain the staircase within their available area.
    sx = min(1, rect.width() / (2 * points[0][0]))
    sy = min(1, rect.height() / (2 * points[-1][1]))
    points = tuple((int(x * sx), int(y * sy)) for x, y in points)
    left = points if shoulder in (None, "first") else ((0, 0),)
    right = points if shoulder in (None, "last") else ((0, 0),)
    x, y, end, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    polygon = (
        [QPointF(x + dx, y + dy) for dx, dy in reversed(left)]
        + [QPointF(end - dx, y + dy) for dx, dy in right]
        + [QPointF(end - dx, bottom - dy) for dx, dy in reversed(right)]
        + [QPointF(x + dx, bottom - dy) for dx, dy in left]
    )
    path = QPainterPath()
    path.addPolygon(QPolygonF(polygon))
    path.closeSubpath()
    return path


def depth_metrics(height):
    if height < 30:
        # Status bar keys have an explicit 20px height.
        return 1, 2, 3, 3
    if height < 52:
        return 2, 8, min(19, height - 16), 3
    return 3, 12, 24, 4


def depth_rects(frame, u, depth, travel, shoulder=None):
    """Return the resting cap, fixed socket and moving lip rectangles."""
    side = min(u + 3, max(0, int(frame.width() - 1) // 2))
    left = side if shoulder in (None, "first") else min(side, u)
    right = side if shoulder in (None, "last") else min(side, u)
    cap = frame.adjusted(left, u, -right, -travel)
    socket = cap.adjusted(-u, depth - u, u, depth + u)
    lip = cap.adjusted(-u, -u, u, depth + u)
    return cap, socket, lip


def pixel_colours():
    tokens = style.TOKENS[style.theme()]
    accent = QColor(tokens["accent"])
    black, white = QColor("black"), QColor("white")
    line = QColor(tokens["border"])
    hi = mix(accent, white, 0.55)
    lo = mix(accent, black, 0.74)
    return accent, hi, lo, mix(accent, black, 0.46), mix(line, black, 0.70)


def dither_brush():
    return _dither_brush(style.TOKENS[style.theme()]["accent"])


@lru_cache(maxsize=16)
def _dither_brush(face):
    accent = QColor(face)
    hi = mix(accent, QColor("white"), 0.55)
    dark = mix(accent, QColor("black"), 0.68)
    light = mix(accent, QColor("black"), 0.85)
    # Two rows of 3px cells, with a catch highlight and exposed base face.
    image = QImage(9, 6, QImage.Format.Format_RGB32)
    image.fill(accent)
    painter = QPainter(image)
    for x, y, colour in ((0, 0, dark), (3, 0, hi),
                         (0, 3, light), (3, 3, dark)):
        painter.fillRect(x, y, 3, 3, colour)
    painter.end()
    return QBrush(image)


def rim_stops():
    return _rim_stops(style.TOKENS[style.theme()]["accent"])


@lru_cache(maxsize=16)
def _rim_stops(face):
    accent = QColor(face)
    tint = mix(QColor("white"), accent, 0.95)
    stops = []
    for index in range(23):
        colour = QColor(tint)
        colour.setAlphaF((0.59, 0.44, 0.32, 0.23)[index % 4])
        stops.extend(((index / 23, colour), ((index + 1) / 23 - 0.00001, colour)))
    return stops


def active_variant():
    return {None: "pixel", "orbiter": "vector", "cyber": "soft",
            "terminal": "wireframe"}[style.SPECTRAL]


def rounded_shape(rect, radius, shoulder):
    radius = min(radius, rect.width() / 2, rect.height() / 2)
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    # Interior cassette joins remain square.
    for side in ("first", "last"):
        if shoulder not in (None, side):
            x = rect.left() if side == "first" else rect.right() - radius
            join = QPainterPath()
            join.addRect(QRectF(x, rect.top(), radius, rect.height()))
            path = path.united(join)
    return path


def paint_depth_face(painter, rect, *, variant=None, pressed=False, text=None,
                     font=None, enabled=True, shift=None, shoulder=None,
                     focused=False, icon=None, icon_size=None, menu=False):
    """Draw a depth key in an existing painter, with optional animated travel in pixels."""
    variant = variant or active_variant()
    tokens = style.TOKENS[style.theme()]
    accent, hi, lo, lip, socket = pixel_colours()
    frame = QRectF(rect)
    u, depth, travel, _ = depth_metrics(frame.height())
    if shift is None:
        shift = travel if pressed and enabled else 0
    painter.save()
    painter.setClipRect(frame, Qt.ClipOperation.IntersectClip)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, variant != "pixel")
    cap, recess, slab = depth_rects(frame, u, depth, travel, shoulder)
    rim = recess.adjusted(-3, -3, 3, 3)
    if variant == "pixel":
        recess_path = shape(recess, u, shoulder, SOCKET_CORNER)
        rim_path = shape(rim, u, shoulder, SOCKET_CORNER)
    else:
        recess_path = rounded_shape(recess, 5 * u, shoulder)
        rim_path = rounded_shape(rim, 5 * u, shoulder)
    outline = QColor(tokens["border"])
    painter.fillPath(rim_path, outline)
    if variant == "pixel":
        gradient = QLinearGradient(rim.topLeft(), rim.bottomLeft())
        gradient.setStops(rim_stops())
        painter.fillPath(rim_path, gradient)
    painter.fillPath(recess_path, socket)
    if not enabled:
        painter.setOpacity(0.48)

    cap.translate(0, shift)
    slab.translate(0, shift)
    if variant == "pixel":
        painter.fillPath(shape(slab, u, shoulder, LIP_CORNER), lip)
        face = shape(cap, u, shoulder)
        painter.save()
        painter.setClipPath(face, Qt.ClipOperation.IntersectClip)
        if pressed:
            painter.setBrushOrigin(cap.topLeft())
            painter.fillPath(face, dither_brush())
            for x, y in ((cap.left() + 3 * u, cap.top()),
                         (cap.right() - 3 * u - 1, cap.top()),
                         (cap.left() + 3 * u, cap.bottom() - 1),
                         (cap.right() - 3 * u - 1, cap.bottom() - 1)):
                painter.fillRect(QRectF(x, y, 1, 1), hi)
        else:
            painter.fillPath(face, accent)
            painter.fillRect(QRectF(cap.left(), cap.top(), cap.width(), 1), hi)
            painter.fillRect(QRectF(cap.left(), cap.bottom() - 2, cap.width(), 2), lo)
        painter.restore()
    else:
        face = rounded_shape(cap, 4 * u, shoulder)
        slab_path = rounded_shape(slab, 4 * u, shoulder)
        if variant == "wireframe":
            # The CSS wireframe uses a near-background face and a thin edge.
            wire_face = mix(QColor(tokens["bg"]), accent, 0.90)
            edge = mix(QColor(tokens["text"]), accent, 0.56)
            painter.fillPath(slab_path, mix(wire_face, QColor("black"), 0.70))
            painter.setPen(QPen(edge, 1))
            painter.drawPath(slab_path)
            painter.fillPath(face, mix(wire_face, socket, 0.75) if pressed else wire_face)
            painter.drawPath(face)
        else:
            bevel = QLinearGradient(slab.topLeft(), slab.bottomLeft())
            bevel.setColorAt(0, lip)
            bevel.setColorAt(1, socket)
            painter.fillPath(slab_path, bevel)
            gradient = QLinearGradient(cap.topLeft(), cap.bottomLeft())
            band = min(0.45, 2 * u / max(1, cap.height()))
            if variant == "soft":
                gradient.setColorAt(0, mix(accent, hi, 0.5) if not pressed else lo)
                gradient.setColorAt(0.5, accent)
                gradient.setColorAt(1, lo)
            else:
                gradient.setColorAt(0, mix(accent, QColor("black"), 0.55) if pressed else hi)
                gradient.setColorAt(band, accent)
                gradient.setColorAt(1 - band, accent)
                gradient.setColorAt(1, accent if pressed else lo)
            painter.fillPath(face, gradient)
    label_ink = QColor(tokens["text"] if variant == "wireframe" else
                       style.readable_text(tokens["accent"]))
    if focused:
        painter.setPen(QPen(QColor(tokens["accent2"]), 1))
        painter.drawPath(face)

    font = QFont(font if font is not None else painter.font())
    font.setFamilies(style.families())
    font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    metrics = QFontMetrics(font)
    label = cap.adjusted(3, 0, -3, 0)
    text = text or ""
    if icon is not None and not icon.isNull():
        size = (icon_size if icon_size is not None else QSize(16, 16)).boundedTo(label.size().toSize())
        text_width = min(metrics.horizontalAdvance(text), max(0, int(label.width()) - size.width() - 4))
        x = label.center().x() - (size.width() + (text_width + 4 if text else 0)) / 2
        pixmap = icon.pixmap(size, icon.Mode.Normal if enabled else icon.Mode.Disabled)
        painter.drawPixmap(int(x), int(label.center().y() - size.height() / 2), pixmap)
        label.setLeft(x + size.width() + 4)
    if text:
        flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextShowMnemonic)
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, int(label.width())))
        for dy, colour in (((0, label_ink),) if variant == "wireframe" else
                           ((-1, lip), (1, hi), (0, label_ink))):
            painter.setPen(colour)
            painter.drawText(label.translated(0, dy), flags, text)
    if menu:
        painter.setPen(label_ink)
        x, y = int(cap.right() - 8), int(cap.center().y())
        painter.drawLine(x - 3, y - 2, x, y + 1)
        painter.drawLine(x, y + 1, x + 3, y - 2)
    painter.restore()


class DepthButton(QPushButton):
    """A native push button with the Ace Controls painted face."""

    def __init__(self, *args, variant=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.variant = variant

    def paintEvent(self, event):
        if style.DEPTH_CONTROLS:
            self.paint_depth(self, self.variant)
        else:
            super().paintEvent(event)

    @staticmethod
    def paint_depth(button, variant=None):
        shoulder = getattr(button, "_ace_shoulder", None)
        _, _, travel, hover = depth_metrics(button.height())
        pressed = button.isDown() or button.isChecked()
        target = 1.0 if pressed else (
            hover / travel if button.underMouse() else 0.0)
        if not button.isEnabled():
            target = 0.0
        motion = getattr(button, "_ace_motion", None)
        if motion is None:
            motion = QVariantAnimation(button)
            motion.setStartValue(0.0)
            motion.setEndValue(0.0)
            motion.setDuration(120)
            motion.setEasingCurve(QEasingCurve.Type.OutCubic)
            motion.valueChanged.connect(button.update)
            button._ace_motion = motion
        if motion.endValue() != target:
            current = motion.currentValue()
            motion.stop()
            motion.setStartValue(current)
            motion.setEndValue(target)
            motion.start()
        shift = round(float(motion.currentValue() or 0) * travel)

        painter = QPainter(button)
        paint_depth_face(painter, button.rect(), variant=variant, pressed=pressed,
                         text=button.text(), font=button.font(), enabled=button.isEnabled(),
                         shift=shift, shoulder=shoulder, focused=button.hasFocus(),
                         icon=button.icon(), icon_size=button.iconSize(), menu=bool(button.menu()))
        painter.end()


def transport_group(layout):
    """Find a contiguous set of actual playback or radio tuning controls."""
    if not isinstance(layout, QHBoxLayout):
        return []
    group = []
    for index in range(layout.count()):
        button = layout.itemAt(index).widget()
        if not isinstance(button, QPushButton):
            if group:
                break
            continue
        name = (button.accessibleName() or button.text()).lower().strip()
        if (name in ("play", "pause", "stop", "|<", ">|", "previous", "next")
                or name.startswith(("tune ", "seek "))
                or " tune" in name or " seek" in name or name == "★ save"):
            group.append(button)
        elif group:
            break
    return group if len(group) >= 2 else []


def layouts(layout):
    if layout is not None:
        yield layout
        for index in range(layout.count()):
            yield from layouts(layout.itemAt(index).layout())


class SkinFilter(QObject):
    """Paint existing native buttons without changing ownership, focus or connections."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.rows = WeakKeyDictionary()
        self.buttons = WeakSet()

    def register_rows(self, widget):
        for layout in layouts(widget.layout()):
            if layout in self.rows:
                continue
            group = transport_group(layout)
            if not group:
                continue
            self.rows[layout] = layout.spacing()
            layout.setSpacing(0)
            for index, button in enumerate(group):
                button._ace_shoulder = ("first" if index == 0 else
                                        "last" if index == len(group) - 1 else "middle")
                self.register_button(button)

    def register_button(self, button):
        self.buttons.add(button)
        if button.maximumHeight() < 52 and not button.property("aceFixed"):
            button.setProperty("aceFixed", True)
            button.style().unpolish(button)
            button.style().polish(button)
            button.updateGeometry()

    def eventFilter(self, obj, event):
        kind = event.type()
        if type(obj) is QPushButton or isinstance(obj, DepthButton):
            # Colour swatches carry their actual colour in their own sheet.
            swatch = not obj.text() and obj.icon().isNull() and "background:" in obj.styleSheet()
            if swatch:
                return False
            if kind == QEvent.Type.Show:
                self.register_button(obj)
            if kind == QEvent.Type.Paint:
                self.register_button(obj)
                if type(obj) is QPushButton:
                    DepthButton.paint_depth(obj)
                    return True
            if kind in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.EnabledChange):
                obj.update()
        if kind == QEvent.Type.Show and hasattr(obj, "layout"):
            self.register_rows(obj)
        return False

    def restore(self):
        self.app.removeEventFilter(self)
        for row, spacing in list(self.rows.items()):
            if not sip.isdeleted(row):
                row.setSpacing(spacing)
        for button in list(self.buttons):
            if sip.isdeleted(button):
                continue
            motion = getattr(button, "_ace_motion", None)
            if motion is not None:
                motion.stop()
                motion.deleteLater()
                del button._ace_motion
            if hasattr(button, "_ace_shoulder"):
                del button._ace_shoulder
            if button.property("aceFixed"):
                button.setProperty("aceFixed", None)
            button.update()
        self.rows.clear()
        self.buttons.clear()


_filter = None


def install():
    global _filter
    app = QApplication.instance()
    if app is None or _filter is not None:
        return
    _filter = SkinFilter(app)
    app.installEventFilter(_filter)
    for widget in app.allWidgets():
        _filter.register_rows(widget)
        if isinstance(widget, QPushButton):
            _filter.register_button(widget)
            widget.update()


def uninstall():
    global _filter
    if _filter is not None:
        _filter.restore()
        _filter.deleteLater()
        _filter = None
