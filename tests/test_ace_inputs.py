import pytest

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QPlainTextEdit, QStyle, QStyleOptionButton, QTextEdit

from ops_gui import ace_controls, ace_inputs, spectral_style, style


@pytest.fixture
def app():
    app = QApplication.instance()
    style.set_depth_controls(False)
    yield app
    style.set_depth_controls(False)
    style.switch(app, None, save=False)


def test_stylesheet(app):
    assert ace_inputs.stylesheet() == ""
    style.set_depth_controls(True)
    sheet = ace_inputs.stylesheet()
    assert sheet == ace_inputs.stylesheet()
    assert sheet.count("{") == sheet.count("}")
    for selector in (
        "QCheckBox::indicator", "QCheckBox::indicator:checked",
        "QSlider::groove:horizontal", "QSlider::sub-page:horizontal", "QSlider::handle:horizontal",
        "QRadioButton::indicator:checked", "QLineEdit", "QComboBox", "QPlainTextEdit", "QTextEdit",
        "QLineEdit:focus", "QTextEdit:focus",
    ):
        assert selector in sheet
    for key in ("text", "muted", "accent", "accent2"):
        assert style.TOKENS[style.theme()][key] in sheet


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_input_rules_follow_depth_toggle(app, mode):
    style.switch(app, None, mode, save=False)
    pixel_sheet = app.styleSheet()
    style.set_depth_controls(True)
    style.switch(app, None, mode, save=False)
    assert app.styleSheet().endswith(ace_inputs.stylesheet())
    for look in spectral_style.look_ids():
        style.switch(app, look, mode, save=False)
        assert app.styleSheet().endswith(ace_inputs.stylesheet())
        assert style.TOKENS[mode]["accent"] in ace_inputs.stylesheet()
    style.set_depth_controls(False)
    style.switch(app, None, mode, save=False)
    assert app.styleSheet() == pixel_sheet


def test_switch_indicator_moves(app):
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    checkbox = QCheckBox("Switch")
    checkbox.show()
    app.processEvents()
    option = QStyleOptionButton()
    checkbox.initStyleOption(option)
    indicator = checkbox.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, checkbox)
    assert (indicator.width(), indicator.height()) == (48, 28)
    x, y = indicator.x(), indicator.y()
    unchecked = checkbox.grab().toImage()
    assert unchecked.pixelColor(x + 14, y + 14).name() == style.TOKENS[style.theme()]["muted"]
    assert unchecked.pixelColor(x + 34, y + 14).name() == ace_controls.KEYWAY_PALETTE[style.theme()][0]
    checkbox.setChecked(True)
    checked = checkbox.grab().toImage()
    assert checked.pixelColor(x + 14, y + 14).name() == ace_controls.KEYWAY_PALETTE[style.theme()][0]
    assert checked.pixelColor(x + 34, y + 14).name() == style.TOKENS[style.theme()]["accent"]
    checkbox.close()


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("look", [None, "orbiter", "cyber", "terminal"])
def test_field_keyway(app, mode, look):
    style.set_depth_controls(True)
    style.switch(app, look, mode, save=False)
    field = QLineEdit()
    field.resize(160, 40)
    field.show()
    app.processEvents()
    image = field.grab().toImage()
    tokens = style.TOKENS[mode]
    seat, frame = ace_controls.KEYWAY_PALETTE[mode]
    if look == "terminal":
        seat = ace_controls.mix(QColor(tokens["bg"]), QColor(tokens["accent"]), 0.90).name()
    else:
        assert image.pixelColor(80, 3).name() == frame
    assert image.pixelColor(80, 20).name() == seat
    field.setFocus()
    app.processEvents()
    assert field.grab().toImage().pixelColor(80, 0).name() == tokens["accent2"]
    field.close()


def test_font_override(app):
    previous = style.FONT_OVERRIDE
    try:
        style.set_depth_controls(True)
        style.set_font("DejaVu Sans")
        for look in (None, "orbiter", "cyber", "terminal"):
            style.switch(app, look, save=False)
            field = QLineEdit()
            field.ensurePolished()
            assert field.font().family() == "DejaVu Sans"
    finally:
        style.set_font(previous)


@pytest.mark.parametrize("widget_type", [QLineEdit, QComboBox, QPlainTextEdit, QTextEdit])
def test_validation_rim(app, widget_type):
    style.set_depth_controls(True)
    style.switch(app, None, save=False)
    field = widget_type()
    field.setProperty("error", True)
    field.resize(160, 48)
    field.show()
    field.setFocus()
    app.processEvents()
    image = field.grab().toImage()
    assert image.pixelColor(80, 0).name() == style.TOKENS[style.theme()]["toast_hot"]
    assert image.pixelColor(80, 3).name() == ace_controls.KEYWAY_PALETTE[style.theme()][1]
    field.close()
