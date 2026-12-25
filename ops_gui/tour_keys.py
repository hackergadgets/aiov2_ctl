"""Keep tour actions at one readable size in both the help dialog and the tour."""

from . import ace_controls, style

LABEL_PX = 16
SIDE_PADDING = 16


def size_tour_keys(*buttons):
    """Measure the same face used for compact keys before allocating any widths."""
    height = ace_controls.COMPACT_HEIGHT
    # Measure without a width constraint. A long caption gets a wider key,
    # never a smaller font than its neighbours.
    font, metrics, _ = ace_controls._fit_label_font(
        style.pixel_font(LABEL_PX), "M", 1024, height - 5, 0, False, True)
    for button in buttons:
        text = button.text()
        width = max(metrics.horizontalAdvance(text), metrics.boundingRect(text).width())
        button.setProperty("aceCompact", True)
        # A global Qt skin can override setFont when the widget is polished.
        sheet = f"font-size: {font.pixelSize()}px; padding: 0px 6px;"
        if button.styleSheet() != sheet:
            button.setStyleSheet(sheet)
        button.setFont(font)
        if not style.DEPTH_CONTROLS:
            # Qt draws these itself, and on some systems picks a wider font than the one asked for.
            button.ensurePolished()
            drawn = button.fontMetrics()
            width = max(width, drawn.horizontalAdvance(text), drawn.boundingRect(text).width())
        button.setFixedSize(width + 2 * SIDE_PADDING, height)


def close_key(parent):
    """A standalone top-right control, outside any cassette."""
    button = ace_controls.DepthButton("X", parent)
    button.setAccessibleName("Close")
    button.setToolTip("Close (Esc)")
    size_tour_keys(button)
    button.setFixedWidth(ace_controls.COMPACT_HEIGHT)
    return button


def guidance_choice(win, name, index):
    """Keep Close and Escape equivalent, with the optional section and general tours on one strip."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout
    from . import dialogs, helpview
    from .tour import GENERAL, section_available

    box = QDialog(win)
    box.setWindowTitle(name)
    box.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    dialogs.opaque_panel(box)
    layout = QVBoxLayout(box)
    layout.setContentsMargins(18, 16, 18, 16)
    layout.setSpacing(16)
    header = QHBoxLayout()
    title = QLabel(name)
    title.setTextFormat(Qt.TextFormat.PlainText)
    title.setObjectName("title")
    header.addWidget(title, 1)
    close = close_key(box)
    close.clicked.connect(box.reject)
    header.addWidget(close)
    layout.addLayout(header)
    purpose, keys = helpview.tab_guidance(name, index)
    message = QLabel(f"{purpose}\n\n{keys}")
    message.setTextFormat(Qt.TextFormat.PlainText)
    message.setWordWrap(True)
    layout.addWidget(message)

    choices = []
    if section_available(win, name):
        choices.append(("Tour this section", name))
    choices.append(("General tour", GENERAL))
    row = QHBoxLayout()
    row.setProperty("aceCassette", True)
    row.setSpacing(0 if style.DEPTH_CONTROLS else 6)
    buttons = []
    for i, (text, _) in enumerate(choices):
        button = ace_controls.DepthButton(text, box)
        if style.DEPTH_CONTROLS and len(choices) > 1:
            button._ace_shoulder = "first" if i == 0 else "last" if i == len(choices) - 1 else "middle"
        button.clicked.connect(lambda checked=False, result=i + 1: box.done(result))
        row.addWidget(button)
        buttons.append(button)
    size_tour_keys(*buttons)
    layout.addLayout(row)
    layout.setAlignment(row, Qt.AlignmentFlag.AlignHCenter)
    close.setDefault(True)
    close.setFocus()
    result = box.exec()
    box.deleteLater()
    return choices[result - 1][1] if 0 < result <= len(choices) else None
