"""Native input styling for depth controls."""

from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from . import style
from .ace_controls import mix

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPen


# A checkbox has just one indicator subcontrol in QSS. Draw the track and
# thumb together so the label retains its normal layout and click target.
@lru_cache(maxsize=16)
def _switch_images(field, muted, accent, ink, panel, border, hi, lo):
    directory = TemporaryDirectory(prefix="ace-inputs-")
    for state, track, thumb, x in (
        ("unchecked", field, muted, 6),
        ("checked", accent, ink, 26),
        ("indeterminate", panel, accent, 16),
    ):
        image = QImage(48, 28, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(border), 2))
        painter.setBrush(QColor(track))
        painter.drawRoundedRect(QRectF(1, 1, 46, 26), 13, 13)
        gradient = QLinearGradient(0, 6, 0, 22)
        gradient.setColorAt(0, QColor(hi))
        gradient.setColorAt(0.125, QColor(thumb))
        gradient.setColorAt(0.875, QColor(thumb))
        gradient.setColorAt(1, QColor(lo))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(QRectF(x, 6, 16, 16), 6, 6)
        painter.end()
        image.save(str(Path(directory.name) / f"{state}.png"))
    # Keep the temporary images available for Qt's lazy stylesheet loading.
    return directory


def stylesheet():
    """Return recessed input rules for the active theme."""
    t = style.TOKENS[style.theme()]
    ink = style.readable_text(t["accent"])
    hi = mix(QColor(t["border"]), QColor("white"), 0.65).name()
    lo = mix(QColor(t["field"]), QColor("black"), 0.65).name()
    images = Path(_switch_images(t["field"], t["muted"], t["accent"], ink,
                                 t["panel"], t["border"], hi, lo).name).as_posix()
    return f"""
QCheckBox, QRadioButton {{ color: {t['text']}; spacing: 10px; border: 2px solid transparent; }}
QCheckBox:focus, QRadioButton:focus {{ border: 2px solid {t['accent2']}; border-radius: 6px; }}
QCheckBox::indicator {{
    width: 48px; height: 28px; border: none; background: transparent;
    image: url("{images}/unchecked.png");
}}
QCheckBox::indicator:checked {{
    border: none; background: transparent; image: url("{images}/checked.png");
}}
QCheckBox::indicator:indeterminate {{ image: url("{images}/indeterminate.png"); }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {t['muted']}; }}

QRadioButton::indicator {{
    width: 16px; height: 16px; border: 2px solid {t['border']};
    border-radius: 10px; background: {t['field']};
}}
QRadioButton::indicator:checked {{
    background: qradialgradient(cx: 0.5, cy: 0.5, fx: 0.5, fy: 0.5, radius: 0.5,
        stop: 0 {t['accent']}, stop: 0.55 {t['accent']}, stop: 0.56 {t['field']});
}}

QSlider::groove:horizontal, QSlider::groove:vertical {{
    background: {t['field']}; border: 2px solid {t['border']}; border-radius: 6px;
}}
QSlider::groove:horizontal {{ height: 8px; }}
QSlider::groove:vertical {{ width: 8px; }}
QSlider::sub-page:horizontal, QSlider::add-page:vertical {{
    background: {t['accent']}; border-radius: 4px;
}}
QSlider::handle:horizontal, QSlider::handle:vertical {{
    background: {t['muted']}; border: 2px solid {t['border']};
    border-top-color: {hi}; border-bottom-color: {lo}; border-radius: 6px;
}}
QSlider::handle:horizontal {{ width: 16px; margin: -6px 0; }}
QSlider::handle:vertical {{ height: 16px; margin: 0 -6px; }}
QSlider::handle:focus {{ border-color: {t['accent2']}; }}

QLineEdit, QComboBox, QPlainTextEdit, QTextEdit,
#drawer QLineEdit, #drawer QPlainTextEdit, QLineEdit#tabfield {{
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
        stop: 0 {lo}, stop: 0.08 {t['panel']},
        stop: 0.92 {t['panel']}, stop: 1 {hi});
    color: {t['text']}; border-image: none; border: 2px solid {t['field']}; border-radius: 6px;
    border-right-color: {t['border']}; border-bottom-color: {t['border']};
    outline: 2px solid {t['border']};
    selection-background-color: {t['accent']}; selection-color: {ink};
}}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus,
QLineEdit#tabfield:focus {{ border: 2px solid {t['accent2']}; outline: 2px solid {t['accent2']}; }}
QLineEdit[error="true"], QComboBox[error="true"],
QPlainTextEdit[error="true"], QTextEdit[error="true"] {{ border: 2px solid {t['toast_hot']}; }}
QComboBox QAbstractItemView {{
    background: {t['card']}; color: {t['text']}; border: 2px solid {t['border']};
    selection-background-color: {t['accent']}; selection-color: {ink};
}}
QLineEdit:disabled, QComboBox:disabled, QPlainTextEdit:disabled, QTextEdit:disabled {{
    color: {t['muted']};
}}
"""
