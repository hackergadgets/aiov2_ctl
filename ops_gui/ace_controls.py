"""Ace Controls depth keys and cassette transport controls."""

from weakref import WeakKeyDictionary, WeakSet

from PyQt6 import sip
from PyQt6.QtCore import QEasingCurve, QEvent, QObject, QRectF, Qt, QVariantAnimation
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QLinearGradient, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPushButton

from . import style


# The sheet reserves space for the painted keys. The face itself is drawn in Qt.
STYLESHEET = """
QPushButton, QPushButton#row {
    background: transparent; border: none; padding: 0px 25px;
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


def shape(rect, radius, shoulder=None):
    path = QPainterPath()
    if shoulder is None:
        path.addRoundedRect(rect, radius, radius)
        return path
    x, y, right, bottom = rect.left(), rect.top(), rect.right(), rect.bottom()
    step = min(4, rect.width() / 4, rect.height() / 4)
    left = step if shoulder == "first" else 0
    end = step if shoulder == "last" else 0
    path.moveTo(x + left, y)
    path.lineTo(right - end, y)
    path.lineTo(right - end, y + step)
    path.lineTo(right, y + step)
    path.lineTo(right, bottom - step)
    path.lineTo(right - end, bottom - step)
    path.lineTo(right - end, bottom)
    path.lineTo(x + left, bottom)
    path.lineTo(x + left, bottom - step)
    path.lineTo(x, bottom - step)
    path.lineTo(x, y + step)
    path.lineTo(x + left, y + step)
    path.closeSubpath()
    return path


class DepthButton(QPushButton):
    """A native push button with the Ace Controls painted face."""

    def paintEvent(self, event):
        if style.SPECTRAL == style.ACE_CONTROLS:
            self.paint_depth(self)
        else:
            super().paintEvent(event)

    @staticmethod
    def paint_depth(button):
        tokens = style.TOKENS[style.ACE_MODE]
        accent = QColor(tokens["accent"])
        black, white = QColor(Qt.GlobalColor.black), QColor(Qt.GlobalColor.white)
        line = QColor(tokens["border"])
        socket = mix(line, black, 0.30)
        lip = mix(accent, black, 0.46)
        hi, lo = mix(accent, white, 0.55), mix(accent, black, 0.74)
        shoulder = getattr(button, "_ace_shoulder", None)
        small = button.height() < 52
        u, depth, travel = (2, 8, 19) if small else (3, 12, 24)
        if shoulder:
            u, depth, travel = 2, 3, 8
        # The status bar also has transport keys with an explicit 20px height.
        if button.height() < 30:
            u, depth, travel = 1, 2, 3
        # Preserve the label area on compact and explicitly fixed-height controls.
        travel = min(travel, max(0, button.height() - 2 * u - 14))
        target = 1.0 if button.isDown() or button.isChecked() else (
            min(1.0, (3 if small else 4) / max(1, travel)) if button.underMouse() else 0.0)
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
        shift = float(motion.currentValue() or 0) * travel

        painter = QPainter(button)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        frame = QRectF(button.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = 4 * u
        if shoulder:
            # Adjacent keyways meet at the same recess, with a rim at either end.
            frame = QRectF(button.rect())
            painter.fillRect(frame, line)
            rim = 2 if button.height() < 30 else 4
            frame.adjust(rim if shoulder == "first" else 0, rim,
                         -rim if shoulder == "last" else 0, -rim)
        painter.fillPath(shape(frame, radius, shoulder), socket)
        if not button.isEnabled():
            painter.setOpacity(0.48)

        cap = frame.adjusted(u, u, -u, -u - travel)
        cap.translate(0, shift)
        slab = cap.adjusted(-u, -u, u, min(u + depth, travel - shift + u))
        painter.save()
        painter.setClipPath(shape(frame, radius, shoulder))
        painter.fillPath(shape(slab, radius, shoulder), lip)
        gradient = QLinearGradient(cap.topLeft(), cap.bottomLeft())
        if button.isDown() or button.isChecked():
            hi, accent, lo = (mix(c, black, 0.77) for c in (hi, accent, lo))
        edge = min(0.25, 2 / max(1, cap.height()))
        gradient.setColorAt(0, hi)
        gradient.setColorAt(edge, accent)
        gradient.setColorAt(1 - edge, accent)
        gradient.setColorAt(1, lo)
        face = shape(cap, max(1, radius - u), shoulder)
        painter.fillPath(face, gradient)
        if button.hasFocus():
            painter.setPen(QPen(QColor(tokens["accent2"]), 2))
            painter.drawPath(face)
        painter.restore()

        font = QFont(button.font())
        font.setFamilies(style.families())
        font.setStyleStrategy(QFont.StyleStrategy.PreferDefault)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        label = cap.adjusted(3, 0, -3, 0)
        text = button.text()
        icon = button.icon()
        if not icon.isNull():
            size = button.iconSize().boundedTo(label.size().toSize())
            text_width = min(metrics.horizontalAdvance(text), max(0, int(label.width()) - size.width() - 4))
            x = label.center().x() - (size.width() + (text_width + 4 if text else 0)) / 2
            pixmap = icon.pixmap(size, icon.Mode.Normal if button.isEnabled() else icon.Mode.Disabled)
            painter.drawPixmap(int(x), int(label.center().y() - size.height() / 2), pixmap)
            label.setLeft(x + size.width() + 4)
        if text:
            flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextShowMnemonic)
            text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(0, int(label.width())))
            for dy, colour in ((-1, lip), (1, hi), (0, QColor(tokens["on_accent"]))):
                painter.setPen(colour)
                painter.drawText(label.translated(0, dy), flags, text)
        if button.menu():
            painter.setPen(QColor(tokens["on_accent"]))
            x, y = int(cap.right() - 8), int(cap.center().y())
            painter.drawLine(x - 3, y - 2, x, y + 1)
            painter.drawLine(x, y + 1, x + 3, y - 2)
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
