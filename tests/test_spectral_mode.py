# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
import json
import re

import pytest

from ops_gui import colour, pixel, skin, spectral_style, style
from tests._settle import restyle


@pytest.fixture(autouse=True)
def reset():
    yield
    style.set_spectral(None)
    pixel.set_spectral(None)
    style.set_contrast(False)


def test_off_is_unchanged():
    before = style.stylesheet("dark")
    dark = dict(style.TOKENS["dark"])
    style.set_spectral("cyber")
    style.set_spectral(None)
    assert style.stylesheet("dark") == before
    assert style.TOKENS["dark"] == dark
    assert style.families() == style.FONT_FAMILIES
    assert pixel.palette("dark") is pixel.PALETTES["dark"]


def test_on_swaps_sheet_tokens_fonts_and_pixel_palette():
    assert style.set_spectral("Terminal") == "terminal"
    assert style.stylesheet("light") == spectral_style.stylesheet("terminal")
    assert style.TOKENS["light"]["accent"] == spectral_style.look("terminal")["green"]
    assert style.families()[0] == spectral_style.SANS[0]
    pixel.set_spectral("terminal")
    assert pixel.palette("light")["bg"] == spectral_style.look("terminal")["bg"]
    assert style.spectral_palette()["Window"] == spectral_style.look("terminal")["bg"]


def test_unknown_look_is_off():
    assert style.set_spectral("nope") is None and style.set_spectral(3) is None
    assert style.spectral_palette() is None


def test_feature_colour_survives_spectral():
    style.set_feature("#3366ff")
    want = style.TOKENS["dark"]["accent"]
    style.set_spectral("orbiter")
    style.set_feature("#ff0000")                       # picked while Spectral is on: kept for later
    assert style.TOKENS["dark"]["accent"] == spectral_style.look("orbiter")["green"]
    style.set_spectral(None)
    assert style.TOKENS["dark"]["accent"] != want
    assert style.TOKENS["dark"]["accent"] == style.BASE_TOKENS["dark"]["accent"]
    style.set_feature(want)


def test_contrast_with_spectral():
    style.set_spectral("cyber")
    style.set_contrast(True)
    assert style.TOKENS["dark"]["bg"] == "#000000"
    style.set_contrast(False)
    assert style.TOKENS["dark"]["bg"] == spectral_style.look("cyber")["bg"]


def contrast(first, second):
    low, high = sorted((colour.luminance(first), colour.luminance(second)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("look_id", [None, *spectral_style.look_ids()])
def test_muted_helper_contrast(mode, look_id):
    style.set_spectral(look_id)
    if look_id:
        look = spectral_style.look(look_id)
        expected = look["muted"]
        surfaces = [look[key] for key in ("panel2", "tileTop", "tileBottom")]
    else:
        expected = style.BASE_MUTED[mode]
        surfaces = [style.TOKENS[mode]["card"], style.TOKENS[mode]["row"]]

    assert style.MUTED[mode] == expected
    previous_colours = [*style.BASE_MUTED.values(), *(look["muted"] for look in spectral_style.LOOKS)]
    for previous in previous_colours:
        sheet = style.muted_sheet(f"font-size: 13pt; color: {previous};", mode)
        assert sheet == f"font-size: 13pt; color: {expected};"
        assert style.is_caption(sheet, "Nodes heard")
    for surface in surfaces:
        assert contrast(expected, surface) >= 4.5


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("look_id", spectral_style.look_ids())
def test_spectral_checked_button_contrast(mode, look_id):
    style.set_spectral(look_id)
    rule = re.search(r"QPushButton:checked\s*\{([^}]+)\}", style.stylesheet(mode)).group(1)
    ink = re.search(r"\bcolor: (#[0-9a-f]{6});", rule).group(1)
    face = re.search(r"background: (#[0-9a-f]{6});", rule).group(1)
    assert contrast(ink, face) >= 4.5


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("accent", [colour.DEFAULT, "#68ffe0"])
def test_pixel_checked_button_contrast(mode, accent):
    previous = style.BASE_TOKENS[mode]["accent"]
    try:
        style.set_spectral(None)
        style.set_feature(accent)
        tokens = style.TOKENS[mode]
        paths = {name: f"/tmp/{name}.png" for name in skin.SPECS}
        for paths_or_none in (None, paths):
            rule = re.search(r"QPushButton:checked\s*\{([^}]+)\}",
                             style.stylesheet(mode, paths_or_none)).group(1)
            ink = re.search(r"\bcolor: (#[0-9a-f]{6});", rule).group(1)
            if paths_or_none:
                assert 'url("/tmp/button_press.png")' in rule
                pixels = skin.pixel_map("button_press", tokens)
                centre = skin.image_size(skin.SPECS["button_press"][0]) // 2
                face = pixels[centre, centre]
            else:
                face = re.search(r"background: (#[0-9a-f]{6});", rule).group(1)
            assert contrast(ink, face) >= 4.5
    finally:
        style.set_feature(previous)


def test_pixelise_sheet_left_alone_under_spectral():
    sheet = "font-size: 16pt; font-weight: bold;"
    style.set_spectral("cyber")
    assert style.pixelise_sheet(sheet) == sheet          # Spectral sets its own type: never force the pixel font
    assert style.pixelise_sheet(sheet, force=True) == sheet
    style.set_spectral(None)
    assert "Spleen" in style.pixelise_sheet(sheet)       # back on the pixel skin it pixelises as before


def test_crisp_fonts_strips_and_restores_pixel_font():
    from PyQt6.QtWidgets import QLabel, QWidget
    root = QWidget()
    lab = QLabel("Heading", root)
    pixel_sheet = style.pixelise_sheet("font-size: 16pt; font-weight: bold;")
    assert "Spleen" in pixel_sheet
    lab.setStyleSheet(pixel_sheet)
    style.set_spectral("cyber")
    style.crisp_fonts(root)                              # switching to Spectral takes the baked pixel font out
    assert "Spleen" not in lab.styleSheet()
    style.set_spectral(None)
    style.crisp_fonts(root)                              # switching back puts the pixel font override back
    assert lab.styleSheet() == pixel_sheet


def test_skin_build_skipped(tmp_path):
    style.set_spectral("orbiter")
    assert skin.build("dark", style.TOKENS["dark"], str(tmp_path)) is None


def test_save_spectral(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"theme": "dark"}))
    style.save_spectral("cyber", str(path))
    assert json.loads(path.read_text())["spectral_look"] == "cyber"
    style.save_spectral(None, str(path))
    assert "spectral_look" not in json.loads(path.read_text())
    assert json.loads(path.read_text())["theme"] == "dark"


def test_switch_live(tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    pixel_sheet = style.stylesheet("dark")
    restyle(app, sheet=pixel_sheet)
    assert style.switch(app, "cyber", "dark") == "cyber"
    assert app.styleSheet() == spectral_style.stylesheet("cyber")
    assert style.switch(app, None, "dark") is None
    assert app.styleSheet() == pixel_sheet
    assert not spectral_style.is_on()
