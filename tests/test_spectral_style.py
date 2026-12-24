# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
import os
import re

import pytest

from ops_gui import spectral_style as ss
from tests._settle import restyle

THEME = os.environ.get("SPECTRAL_THEME_QML",
                       "/tmp/claude-1000/-var-www-html/446bfb72-0c41-467b-8b85-b288575707fc/scratchpad/spectral/native/qml/Theme.qml")

SAMPLE = '''
QtObject {
    readonly property var looks: [{
        id: "orbiter", name: "Orbiter", stars: true, corners: true,
        bg: "#03060d", amber: "#ffb642"
    }, {
        id: "cyber", name: "Cyber", stars: false, corners: false,
        bg: "#0b0b14", amber: "#ff3da6"
    }]
    readonly property int tiny: px(12)        // floor
    readonly property int giant: px(42)
}
'''


def test_parse_sample():
    looks, scale = ss.parse_theme_qml(SAMPLE)
    assert [l["id"] for l in looks] == ["orbiter", "cyber"]
    assert looks[0]["corners"] is True and looks[1]["stars"] is False
    assert looks[1]["amber"] == "#ff3da6"
    assert scale == {"tiny": 12, "giant": 42}


@pytest.mark.skipif(not os.path.exists(THEME), reason="no Spectral checkout")
def test_copy_matches_spectral():
    looks, scale = ss.parse_theme_qml(open(THEME, encoding="utf-8").read())
    assert looks == ss.LOOKS
    assert scale == ss.TYPE


def test_looks_complete_and_hex():
    assert ss.look_ids() == ["orbiter", "cyber", "terminal"]
    for l in ss.LOOKS:
        for k in ss.COLOUR_KEYS:
            assert re.match(r"^#[0-9a-f]{6}$", l[k]), (l["id"], k)


def test_unknown_look_falls_back():
    assert ss.look("nope")["id"] == "orbiter"
    assert ss.look(None)["id"] == "orbiter"


def test_tokens_cover_style_names():
    from ops_gui import style
    for lid in ss.look_ids():
        assert set(style.TOKENS["dark"]) <= set(ss.tokens(lid))


@pytest.mark.parametrize("lid", ["orbiter", "cyber", "terminal"])
def test_stylesheet(lid):
    sheet = ss.stylesheet(lid)
    assert sheet.count("{") == sheet.count("}")
    p = ss.look(lid)
    assert p["amber"] in sheet and p["green"] in sheet
    assert "Stephen Paul" in sheet
    assert "border-radius: 6px" in sheet and "border-radius: 4px" in sheet
    assert "Spleen" not in sheet
    for name in ("#card", "#tile", "#row", "QTabBar::tab:selected", "#chip[kind=\"warn\"]", "#setting", "QPushButton:focus"):
        assert name in sheet
    assert "—" not in sheet and "–" not in sheet


def test_stylesheet_scales():
    assert "border-radius: 9px" in ss.stylesheet("orbiter", scale=1.5)
    assert f"font-size: {round(14 * 1.5)}px" in ss.stylesheet("orbiter", scale=1.5)


@pytest.mark.parametrize("lid", [None, *ss.look_ids()])
@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("high_contrast", [False, True])
def test_status_bar_paints_directly_on_background(lid, mode, high_contrast, tmp_path):
    from PyQt6.QtGui import QColor, QPalette
    from PyQt6.QtWidgets import QApplication, QFrame, QLabel, QWidget
    from ops_gui import skin, style
    from ops_gui.statusbar import contrast

    previous = style.SPECTRAL, style.HIGH_CONTRAST
    app = QApplication.instance()
    window = QWidget()
    try:
        style.set_spectral(lid)
        style.set_contrast(high_contrast)
        tokens = style.TOKENS[mode]
        paths = None if lid else skin.build(mode, tokens, str(tmp_path))
        window.setStyleSheet(style.stylesheet(mode, paths))
        palette = window.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(tokens["bg"]))
        window.setPalette(palette)
        window.setAutoFillBackground(True)
        window.resize(1280, 480)
        bar = QFrame(window)
        bar.setObjectName("statusbar")
        bar.setGeometry(0, 456, 1280, 24)
        foot = QLabel("Status", bar)
        foot.setObjectName("statusFoot")
        foot.setGeometry(6, 0, 100, 24)
        stats = QLabel("CPU", bar)
        stats.setObjectName("statusStats")
        stats.setGeometry(1100, 0, 100, 24)
        window.show()
        app.processEvents()
        assert bar.contentsRect() == bar.rect()
        image = window.grab().toImage()
        for y in range(456, 480):
            for x in (0, 640, 1279):
                assert image.pixelColor(x, y).name() == tokens["bg"]
        for label in (foot, stats):
            ink = label.palette().color(QPalette.ColorRole.WindowText).name()
            assert contrast(ink, tokens["bg"]) >= 4.5
        assert foot.palette().color(QPalette.ColorRole.WindowText).name() == tokens["muted"]
    finally:
        window.close()
        style.set_spectral(previous[0])
        style.set_contrast(previous[1])


def test_brackets():
    bars = ss.bracket_rects(100, 50)
    assert len(bars) == 8
    assert bars[2] == (86, 0, 14, 2, 1.0)
    assert bars[-1] == (98, 36, 2, 14, 0.6)


def test_apply_and_back():
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    restyle(app, sheet="QLabel { color: red; }")
    assert ss.apply(app, True, "cyber") == "cyber"
    assert ss.is_on() and "#ff3da6" in app.styleSheet()
    assert ss.apply(app, True, "terminal") == "terminal"
    assert ss.apply(app, False) is None
    assert app.styleSheet() == "QLabel { color: red; }"
    assert not ss.is_on()
