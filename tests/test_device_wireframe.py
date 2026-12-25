"""The device line drawing: positions follow the app's glow map, and the screen is never altered."""
import importlib.util
import os
import sys

import pytest
from PyQt6.QtGui import QColor, QImage

from ops_gui import edge_glow, top_ports

_spec = importlib.util.spec_from_file_location(
    "device_wireframe", os.path.join(os.path.dirname(__file__), "..", "tools", "device_wireframe.py"))
dw = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = dw  # newer Pythons look the module up by name when they hand work to another process
_spec.loader.exec_module(dw)


def _screen():
    image = QImage(dw.SCREEN_W, dw.SCREEN_H, QImage.Format.Format_RGB32)
    image.fill(QColor("#101418"))
    for y in range(image.height()):
        for x in range(0, image.width(), 7):
            image.setPixelColor(x, y, QColor((x * 3) % 256, (y * 5) % 256, (x + y) % 256))
    return image


def test_sockets_match_the_glow_map():
    glow = {p["id"]: p for p in edge_glow.UCONSOLE_PORT_MAP}
    for name, (edge, along, *_rest) in dw.SOCKETS.items():
        port = glow["charge" if name == "charge" else name]
        assert edge == port["edge"]
        assert along == port["offset"] + port["length"] // 2
    assert dw.ANTENNAS == list(zip(top_ports.SEVEN, top_ports.CENTRES[7]))
    assert dw.ANTENNA_CENTRES[4] == top_ports.CENTRES[4]
    assert dw.SIDE_ANTENNA[0] in top_ports.LABELS and 80 <= dw.SIDE_ANTENNA[1] <= 136


def test_the_tracing_keeps_the_photograph_in_proportion():
    left, top, right, bottom = dw.P_BODY
    assert (dw.BODY_R - dw.BODY_L, dw.BODY_B - dw.BODY_T) == ((right - left) * dw.PHOTO, (bottom - top) * dw.PHOTO)
    assert dw.BODY_B - dw.BODY_T > dw.BODY_R - dw.BODY_L
    assert dw.SX - dw.BODY_L == (dw.PX - left) * dw.PHOTO and dw.SY - dw.BODY_T == (dw.PY - top) * dw.PHOTO
    assert dw.SCREEN_W == 640 * dw.PHOTO


def test_everything_fits_and_lines_up():
    assert dw.BODY_L > 0 and dw.BODY_R < dw.CANVAS_W and dw.BODY_T > 160 and dw.BODY_B < dw.CANVAS_H
    for name, (edge, _along, *_rest) in dw.SOCKETS.items():
        x, y = dw.socket_point(name)
        if edge in ("left", "right"):
            assert x == (dw.BODY_L if edge == "left" else dw.BODY_R)
            assert dw.SY < y < dw.SY + dw.SCREEN_H
        else:
            assert dw.SX < x < dw.SX + dw.SCREEN_W
    assert dw.socket_name("power") == "charge"
    assert dw.antenna_list(["wifi", "sdr@1000"]) == [("wifi", 320), ("sdr", 1000)]


def test_screen_pixels_are_kept_exactly():
    screen = _screen()
    drawing = dw.Wireframe()
    assert drawing.screen_rect() == (dw.SX, dw.SY, dw.SCREEN_W, dw.SCREEN_H)
    states = dw.plug_states({"charge": {"device": "charger", "watts": 18.4}, "usb-a": "flipper",
                             "usb-c": "iphone", "audio": "headphones", "hdmi": "hdmi", "ethernet": "ethernet"},
                            None, 0)
    picture = drawing.frame(screen, states)
    assert (picture.width(), picture.height()) == (dw.CANVAS_W, dw.CANVAS_H)
    assert picture.copy(dw.SX, dw.SY, dw.SCREEN_W, dw.SCREEN_H) == screen
    assert picture != drawing.frame(screen, {})


def test_a_plug_appears_at_its_frame_and_leaves():
    timeline = [{"frame": 5, "socket": "usb-a", "device": "flipper"},
                {"frame": 6, "socket": "power", "device": "charger", "watts": 9.4},
                {"frame": 9, "socket": "power", "device": "charger", "watts": 12.0},
                {"frame": 20, "socket": "usb-a", "device": None}]
    assert dw.plug_states(None, timeline, 4) == {}
    assert dw.plug_states(None, timeline, 5)["usb-a"] == ("flipper", None, 1 / dw.SLIDE_FRAMES)
    assert dw.plug_states(None, timeline, 5 + dw.SLIDE_FRAMES)["usb-a"][2] == 1.0
    assert dw.plug_states(None, timeline, 12)["charge"] == ("charger", 12.0, 1.0)
    assert 0 < dw.plug_states(None, timeline, 20)["usb-a"][2] < 1
    assert "usb-a" not in dw.plug_states(None, timeline, 20 + dw.SLIDE_FRAMES)
    assert dw.plug_states({"hdmi": "hdmi"}, timeline, 0) == {"hdmi": ("hdmi", None, 1.0)}

    screen = _screen()
    drawing = dw.Wireframe(scale=0.5)
    before = drawing.frame(screen, dw.plug_states(None, timeline, 4))
    after = drawing.frame(screen, dw.plug_states(None, timeline, 8))
    x, y = dw.socket_point("usb-a")
    box = (round((x + 4) * 0.5), round((y - 50) * 0.5), 100, 50)
    assert before.copy(*box) != after.copy(*box)
    assert before.copy(0, 0, 100, drawing.height) == after.copy(0, 0, 100, drawing.height)


def test_still_from_a_png_file(tmp_path):
    source = str(tmp_path / "screen.png")
    _screen().save(source, "PNG")
    out, count, size, scale = dw.render(source, str(tmp_path / "out.png"), plugged={"usb-a": "storage"})
    assert (count, scale) == (1, 1.0) and size > 0
    assert QImage(out).copy(dw.SX, dw.SY, dw.SCREEN_W, dw.SCREEN_H) == _screen()
    assert len(list(dw.wireframe(source, scale=0.25, frames=3))) == 3


def test_gif_from_a_folder_of_frames(tmp_path):
    pytest.importorskip("PIL")
    for i in range(3):
        _screen().save(str(tmp_path / f"frame-{i:04d}.png"), "PNG")
    out, count, size, _scale = dw.render(str(tmp_path), str(tmp_path / "out.gif"), scale=0.25, jobs=1,
                                         timeline=[{"frame": 1, "socket": "usb-a", "device": "camera"}])
    assert count == 3 and size > 0
    assert dw.Source(out).count >= 2
