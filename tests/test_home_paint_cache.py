"""Home paint caches preserve the original pixels at native and compressed heights."""
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication

from ops_gui import home_panel, pixel, style
from tests._settle import close_widget

_app = QApplication.instance() or QApplication([])


@pytest.mark.parametrize("look", [None, "orbiter"])
@pytest.mark.parametrize("depth", [False, True])
@pytest.mark.parametrize("height", [320, 480, 481, 560])
def test_cached_home_matches_direct_paint(look, depth, height):
    app = _app
    previous = style.theme(), style.SPECTRAL, style.DEPTH_CONTROLS
    sheet, font, palette = app.styleSheet(), app.font(), app.palette()
    with patch.object(home_panel, "safe_shutdown_state", return_value=False):
        home = home_panel.build_panel(SimpleNamespace(presentation_suspended=True))
    try:
        home.resize(1256, height)
        home.show()
        app.processEvents()
        style.set_depth_controls(depth)
        for mode in ("dark", "light"):
            style.switch(app, look, mode=mode, save=False)
            home.set_mode(mode)
            home.refresh_palette()
            for active in (False, True):
                home.content = {
                    "clock": ("12:35" if active else "12:34", "MON 19 DEC", "HOST"),
                    "power": (72, "CHARGING", "4W", "good", active, active, 2, active),
                    "ticker": ("READY", "NETWORK", "good", active, (("GPS", 12, "good", ""),)),
                    "view": False,
                    **{("key", i): 0 for i in range(6)},
                    **{("rack", i): (name, "good" if active else "off", "ON" if active else "OFF",
                                     i < 4, (active and i == 1) or (not active and i == 2), None)
                       for i, name in enumerate(pixel.RACK_NAMES)},
                    **{("vit", i): (name, "42", 42, "good", (1, 5, 3, 8))
                       for i, name in enumerate(("CPU", "TEMP", "RAM", "DISK"))},
                    ("link", 0): tuple(sorted(dict(name="wlan0", state="UP", detail="Other network" if active else "Example",
                                                   ip="192.168.1.1", level="good", history=(0, 1, 4, 2),
                                                   tab="Wi-Fi").items())),
                    ("link", 1): (),
                    ("link", 3): tuple(range(17)),
                }
                home.content["rack", 4] = ("FLIPPER", "good", "READY", False, False,
                                           ("FLIPPER", "READY", "CONNECTED"))
                home.hover_level = {("row", 0): 3, ("key", 2): 4} if active else {}
                home.pressed = ("interface", 0) if active else None
                for tiles in (False, True):
                    home.tiles_view = tiles
                    if tiles:
                        home.tiles = (("Wi-Fi", "Running", "3 networks"), ("GPS", "Idle", "Ready"))
                        home.content = {k: v for k, v in home.content.items()
                                        if isinstance(k, str) or k[0] == "key"}
                        home.content.update({("tile", i): tile for i, tile in enumerate(home.tiles)})
                        home.content["view"] = True
                        home.pressed = ("key", 2) if active else None
                    home.static = None
                    home.panel_geometry.clear()
                    home.leds.clear()
                    home.scan = None
                    with patch.object(home, "paint_block", home.draw_block), \
                            patch.object(home, "pixel_switch", home.draw_switch):
                        direct = home.grab().toImage()
                    cold = home.grab().toImage()
                    with patch.object(home, "draw_block", wraps=home.draw_block) as draw:
                        warm = home.grab().toImage()
                    assert all(depth and call.args[1][0] == "link" and call.args[1][1] < 3
                               for call in draw.call_args_list)
                    assert cold == direct, (mode, depth, height, active, tiles, "cold")
                    assert warm == direct, (mode, depth, height, active, tiles, "warm")

                    # A text-only change rebuilds that block and reuses the others.
                    old_clock = home.content["clock"]
                    home.content["clock"] = ("23:59", *old_clock[1:])
                    with patch.object(home, "draw_block", wraps=home.draw_block) as draw:
                        changed_clock = home.grab().toImage()
                    assert any(call.args[1] == "clock" for call in draw.call_args_list)
                    assert all(call.args[1] == "clock" or
                               (depth and call.args[1][0] == "link" and call.args[1][1] < 3)
                               for call in draw.call_args_list)
                    with patch.object(home, "paint_block", home.draw_block), \
                            patch.object(home, "pixel_switch", home.draw_switch):
                        fresh_clock = home.grab().toImage()
                    assert changed_clock == fresh_clock
                    assert changed_clock != warm
                    home.content["clock"] = old_clock

                    # A live token edit must miss the cache without a palette refresh.
                    with patch.dict(style.TOKENS[mode], {"text": "#aa55ee"}):
                        changed = home.grab().toImage()
                        with patch.object(home, "paint_block", home.draw_block), \
                                patch.object(home, "pixel_switch", home.draw_switch):
                            fresh = home.grab().toImage()
                        assert changed == fresh
                        assert changed != warm
    finally:
        close_widget(home)
        style.set_depth_controls(previous[2])
        style.switch(app, previous[1], mode=previous[0], save=False)
        app.setStyleSheet(sheet)
        app.setFont(font)
        app.setPalette(palette)


@pytest.mark.parametrize("depth", [False, True])
def test_home_only_frames_reported_interfaces_and_one_empty_message(depth):
    """Unplugging an interface removes the card, without reporting a radio fault."""
    with patch.object(home_panel, "safe_shutdown_state", return_value=False):
        home = home_panel.build_panel(SimpleNamespace(presentation_suspended=True, names=("Home", "Wi-Fi")))
    try:
        home.resize(1256, 480)
        home.show()
        _app.processEvents()
        cards = [tuple(sorted(dict(name=f"wlan{i}", state="UP", detail="Example", ip="", level="good",
                                   history=(), tab="Wi-Fi").items())) for i in range(3)]
        with patch.object(style, "DEPTH_CONTROLS", depth):
            for count in (0, 1, 3, 2, 1, 0):
                for i, card in enumerate(cards):
                    home.content["link", i] = card if i < count else ()
                home.paint_cache.clear()
                with patch.object(home, "text", wraps=home.text) as text:
                    current = home.grab().toImage()
                labels = [call.args[3] for call in text.call_args_list]
                assert "NO RADIO" not in labels
                assert labels.count("NO NETWORK DATA") == int(count == 0)
                assert [f"WLAN{i}" in labels for i in range(3)] == [i < count for i in range(3)]
                home.static = None
                with patch.object(home, "panel", wraps=home.panel) as panel:
                    assert home.grab().toImage() == current
                frames = {call.args[1] for call in panel.call_args_list}
                assert [tuple(rect) in frames for rect in home.draw_lay["links"]] == [
                    True, count >= 2, count >= 3, True]
    finally:
        home.close()
        home.deleteLater()
        _app.processEvents()
