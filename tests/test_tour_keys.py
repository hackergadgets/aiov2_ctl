from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import QPushButton

from ops_gui import ace_controls, tour_keys


def test_each_tour_label_gets_its_own_width_and_the_same_padding():
    labels = ("Back", "Finish", "General tour", "Tour this section", "Close")
    keys = [QPushButton(text) for text in labels]
    tour_keys.size_tour_keys(*keys)
    assert len({key.font().pixelSize() for key in keys}) == 1
    assert keys[0].width() < keys[1].width() < keys[2].width() < keys[3].width()
    for key in keys:
        metrics = QFontMetrics(key.font())
        width = max(metrics.horizontalAdvance(key.text()), metrics.boundingRect(key.text()).width())
        assert key.width() == width + 2 * tour_keys.SIDE_PADDING
        assert key.height() == ace_controls.COMPACT_HEIGHT
        assert key.property("aceCompact")
    before = keys[1].width()
    keys[1].setText("Next")
    tour_keys.size_tour_keys(*keys)
    assert keys[1].width() < before
