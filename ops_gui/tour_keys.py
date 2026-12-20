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
        button.setFixedSize(width + 2 * SIDE_PADDING, height)
