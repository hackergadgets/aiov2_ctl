import pytest

from PyQt6.QtWidgets import QApplication, QCheckBox, QStyle, QStyleOptionButton

from ops_gui import ace_inputs, spectral_style, style


@pytest.fixture
def app():
    app = QApplication.instance()
    style.set_depth_controls(False)
    yield app
    style.set_depth_controls(False)
    style.switch(app, None, save=False)


def test_stylesheet():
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
    for key in ("card", "text", "muted", "border", "field", "panel", "accent", "accent2", "toast_hot"):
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
    assert unchecked.pixelColor(x + 34, y + 14).name() == style.TOKENS[style.theme()]["field"]
    checkbox.setChecked(True)
    checked = checkbox.grab().toImage()
    assert checked.pixelColor(x + 14, y + 14).name() == style.TOKENS[style.theme()]["accent"]
    assert checked.pixelColor(x + 34, y + 14).name() == style.readable_text(style.TOKENS[style.theme()]["accent"])
    checkbox.close()
