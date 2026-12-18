"""Small Qt factories shared by the Ops panels."""


def no_focus_button(text, slot):
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QPushButton

    button = QPushButton(text)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.clicked.connect(slot)
    return button


def compact_card():
    from PyQt6.QtWidgets import QFrame, QVBoxLayout

    box = QFrame()
    box.setObjectName("card")
    layout = QVBoxLayout(box)
    layout.setContentsMargins(10, 4, 10, 4)
    layout.setSpacing(3)
    return box, layout


def paint_card(widget, mode, title, lines, *, title_colour="text", wide_title=False,
               padding=12, body_top=32, line_spacing=20, wrap_last=False, status=None):
    """Paint a card using the current skin, with optional right-aligned (text, colour token) status.

    Lines are stacked below the title. The final line can wrap into the remaining card height.
    Pixel layouts keep their original spacing and relative type sizes.
    """
    import re

    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import QColor, QFont, QPainter, QPainterPath, QPolygonF

    from . import style
    from .sdr_panel import chamfer_points

    t = style.TOKENS[mode]
    p = QPainter(widget)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QColor(t["border"]))
    p.setBrush(QColor(t["card"]))
    frame = QRectF(1, 1, widget.width() - 2, widget.height() - 2)
    title_font = QFont(widget.font())
    body_font = QFont(widget.font())
    if style.spectral_on():
        # The skin stylesheet supplies its own radius and base typography.
        sheet = style.stylesheet(mode)
        card_rule = re.search(r"#card\s*\{([^}]+)\}", sheet).group(1)
        radius = int(re.search(r"border-radius:\s*(\d+)px", card_rule).group(1))
        path = QPainterPath()
        path.addRoundedRect(frame, radius, radius)
        p.drawPath(path)
        size = int(re.search(r"font-size:\s*(\d+)px", sheet).group(1))
        for font in (title_font, body_font):
            font.setFamilies(style.families())
            font.setPixelSize(size)
    else:
        points = chamfer_points(frame.x(), frame.y(), frame.width(), frame.height())
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in points]))
        for font in (title_font, body_font):
            font.setFamilies(style.families())
        title_font.setPointSize(style.BASE_POINT_SIZE + (1 if wide_title else -1))
        body_font.setPointSize(style.BASE_POINT_SIZE - 2)
    title_font.setBold(True)
    body_font.setBold(False)

    width = widget.width() - 2 * padding
    title_height = 22 if wide_title else 20
    status_width = 160 if status else 0
    p.setFont(title_font)
    p.setPen(QColor(t[title_colour]))
    p.drawText(QRectF(padding, 8, width - status_width, title_height),
               Qt.AlignmentFlag.AlignVCenter, title)
    if status:
        status_font = QFont(body_font)
        status_font.setBold(True)
        p.setFont(status_font)
        p.setPen(QColor(t[status[1]]))
        p.drawText(QRectF(padding + width - status_width, 8, status_width, title_height),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, status[0])

    p.setFont(body_font)
    p.setPen(QColor(t["muted"]))
    y = body_top
    for index, line in enumerate(lines):
        if wrap_last and index == len(lines) - 1:
            p.drawText(QRectF(padding, y, width, widget.height() - y - 4),
                       int(Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap), line)
        else:
            p.drawText(QRectF(padding, y, width, 18), Qt.AlignmentFlag.AlignVCenter, line)
        y += line_spacing
    p.end()
