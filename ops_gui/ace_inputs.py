"""Native input styling for depth controls."""

from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QPainter, QPolygonF

from . import ace_controls, scratch, style


# The controls-form rim and frame widths at a 16px text reference.
# Qt scales these logical pixels for the display; nine-slicing keeps the
# rim and frame at their intended thickness as the field grows.
RIM = 2
FRAME = 4
INSET = RIM + FRAME
RADII = {"pixel": 0, "vector": 3, "soft": 6, "wireframe": 3}


def _contour(rect, variant, radius):
    if variant == "pixel":
        return ace_controls.shape(rect, 1)
    return ace_controls.rounded_shape(rect, radius, None)


def _paint_socket(painter, rect, variant, seat, frame, rim, background, focus=None):
    """Paint the stationary keyway, using the same contour and rim as the keys."""
    radius = RADII[variant]
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, variant != "pixel")
    outer = _contour(rect, variant, radius)
    if variant == "wireframe":
        painter.fillPath(outer, QColor(focus or rim))
        inner = rect.adjusted(1, 1, -1, -1)
        painter.fillPath(_contour(inner, variant, radius - 1), QColor(seat))
        return

    inner = rect.adjusted(RIM, RIM, -RIM, -RIM)
    painter.fillPath(outer, QColor(background))
    painter.save()
    painter.setClipPath(outer)
    if focus:
        painter.fillPath(outer, QColor(focus))
    else:
        for top, bottom, colour in rim:
            painter.fillRect(QRectF(rect.left(), rect.top() + top,
                                    rect.width(), bottom - top), QColor(colour))
    painter.restore()
    painter.fillPath(_contour(inner, variant, max(0, radius - RIM)), QColor(frame))
    # At the innermost edge the frame meets the flat floor of the aperture.
    painter.fillRect(rect.adjusted(INSET, INSET, -INSET, -INSET), QColor(seat))


@lru_cache(maxsize=32)
def _images(variant, seat, frame, edge, background, rim, accent, muted, text, disabled_text, focus, error):
    directory = TemporaryDirectory(prefix=scratch.prefix("ace-inputs-"))

    def save(name, width, height, state=None, thumb=None):
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        _paint_socket(painter, QRectF(0, 0, width, height), variant,
                      seat, frame, rim if variant != "wireframe" else edge, background, state)
        if thumb:
            x, colour = thumb
            size = height - 2 * INSET
            painter.fillPath(_contour(QRectF(x, INSET, size, size), variant, RADII[variant]),
                             QColor(colour))
        painter.end()
        image.save(str(Path(directory.name) / f"{name}.png"))

    for name, state in (("field", None), ("focus", focus), ("error", error)):
        save(name, 32, 32, state)
    # A checkbox has one indicator subcontrol. Paint the track and thumb
    # together, leaving the native label layout and click target intact.
    for name, x, colour in (("unchecked", 6, muted), ("checked", 26, accent),
                            ("indeterminate", 16, accent)):
        save(name, 48, 28, thumb=(x, colour))
        save(name + "-disabled", 48, 28,
             thumb=(x, ace_controls.mix(QColor(colour), QColor(seat), 0.5).name()))

    for name, colour in (("radio", None), ("radio-checked", accent),
                         ("radio-disabled", muted)):
        save(name, 24, 24, thumb=(6, colour) if colour else None)
    for name, colour in (("arrow", text), ("arrow-disabled", disabled_text)):
        image = QImage(12, 8, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, variant != "pixel")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        painter.drawPolygon(QPolygonF([QPointF(0, 0), QPointF(12, 0), QPointF(6, 8)]))
        painter.end()
        image.save(str(Path(directory.name) / f"{name}.png"))
    return directory


def stylesheet():
    """Return native input rules for the active depth-control variant."""
    if not style.DEPTH_CONTROLS:
        return ""

    t = style.TOKENS[style.theme()]
    variant = ace_controls.active_variant()
    seat, frame = ace_controls.KEYWAY_PALETTE[style.theme()]
    edge = ace_controls.mix(QColor(t["text"]), QColor(t["accent"]), 0.56).name()
    if variant == "wireframe":
        seat = ace_controls.mix(QColor(t["bg"]), QColor(t["accent"]), 0.90).name()
    # Light-mode text tokens may be dark, even though the keyway is dark.
    text = (t["text"] if style.readable_text(t["text"]) != style.readable_text(seat)
            else style.readable_text(seat))
    muted = ace_controls.mix(QColor(text), QColor(t["muted"]), 0.7).name()
    ink = style.readable_text(t["accent"])
    rim = tuple(ace_controls.rim_bands(32, 1, RIM, False))
    # QColor is mutable and unhashable; cache the immutable band specifications.
    rim = tuple((top, bottom, colour.name(QColor.NameFormat.HexArgb)) for top, bottom, colour in rim)
    images = Path(_images(variant, seat, frame, edge, t["bg"], rim, t["accent"],
                          t["muted"], text, muted, t["accent2"], t["toast_hot"]).name).as_posix()
    radius = RADII[variant]
    font = (f'font-family: "{style.families()[0]}";' if style.FONT_OVERRIDE or style.SPECTRAL
            else 'font-family: "Spleen 8x16"; font-size: 16px;')
    tab_font = ('font-size: 24px;' if variant == "pixel" and not style.FONT_OVERRIDE else "")
    fields = ("QLineEdit", "QComboBox", "QPlainTextEdit", "QTextEdit",
              "#drawer QLineEdit", "#drawer QPlainTextEdit", "QLineEdit#tabfield")

    def selectors(state=""):
        return ", ".join(field + state for field in fields)

    def socket_image(name):
        return f'border-image: url("{images}/{name}.png") {INSET} {INSET} {INSET} {INSET} stretch stretch;'

    return f"""
QCheckBox, QRadioButton {{ color: {t['text']}; {font} spacing: 10px; border: 2px solid transparent; }}
QCheckBox:focus, QRadioButton:focus {{ border: 2px solid {t['accent2']}; border-radius: {radius}px; }}
QCheckBox::indicator {{
    width: 48px; height: 28px; border: none; background: transparent;
    image: url("{images}/unchecked.png");
}}
QCheckBox::indicator:checked {{ image: url("{images}/checked.png"); }}
QCheckBox::indicator:indeterminate {{ image: url("{images}/indeterminate.png"); }}
QCheckBox::indicator:disabled {{ image: url("{images}/unchecked-disabled.png"); }}
QCheckBox::indicator:checked:disabled {{ image: url("{images}/checked-disabled.png"); }}
QCheckBox::indicator:indeterminate:disabled {{ image: url("{images}/indeterminate-disabled.png"); }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {t['muted']}; }}

QRadioButton::indicator {{
    width: 24px; height: 24px; border: none; background: transparent;
    image: url("{images}/radio.png");
}}
QRadioButton::indicator:checked {{ image: url("{images}/radio-checked.png"); }}
QRadioButton::indicator:checked:disabled {{ image: url("{images}/radio-disabled.png"); }}

QSlider::groove:horizontal, QSlider::groove:vertical {{
    background: transparent; border: {INSET}px solid {frame}; {socket_image("field")}
}}
QSlider::groove:horizontal {{ height: 4px; }}
QSlider::groove:vertical {{ width: 4px; }}
QSlider::sub-page:horizontal, QSlider::add-page:vertical {{
    background: {t['accent']}; border-radius: {radius}px;
}}
QSlider::handle:horizontal, QSlider::handle:vertical {{
    background: {t['accent']}; border: {RIM}px solid {edge}; border-radius: {radius}px;
}}
QSlider::handle:horizontal {{ width: 16px; margin: -6px 0; }}
QSlider::handle:vertical {{ height: 16px; margin: 0 -6px; }}
QSlider::handle:focus {{ border-color: {t['accent2']}; }}
QSlider::handle:disabled {{ background: {t['muted']}; }}

{selectors()} {{
    background: transparent; color: {text}; {font}
    border: {INSET}px solid {frame}; border-radius: 0px; {socket_image("field")}
    placeholder-text-color: {muted};
    selection-background-color: {t['accent']}; selection-color: {ink};
}}
QLineEdit#tabfield {{ {tab_font} }}
{selectors(":focus")} {{ border: {INSET}px solid {frame}; {socket_image("focus")} }}
{selectors('[error="true"]')} {{ {socket_image("error")} }}
{selectors('[error="true"]:focus')} {{ {socket_image("error")} }}
QComboBox {{ padding-right: 24px; }}
QComboBox::drop-down {{
    subcontrol-origin: padding; subcontrol-position: top right;
    width: 20px; border: none; background: transparent;
}}
QComboBox::down-arrow {{ image: url("{images}/arrow.png"); width: 12px; height: 8px; }}
QComboBox::down-arrow:disabled {{ image: url("{images}/arrow-disabled.png"); }}
QComboBox QAbstractItemView {{
    background: {seat}; color: {text}; {font}
    border: {INSET}px solid {frame}; {socket_image("field")}
    selection-background-color: {t['accent']}; selection-color: {ink};
}}
{selectors(":disabled")}, QComboBox QAbstractItemView:disabled {{ color: {muted}; }}
"""
