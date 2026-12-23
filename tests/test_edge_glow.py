"""Render the port overlay at the short-screen size in both skins."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

from ops_gui import style
from ops_gui.edge_glow import UCONSOLE_PORT_MAP, build


@pytest.fixture(params=[None, "terminal"], ids=["pixel", "spectral"])
def skin(request):
    original = style.SPECTRAL
    style.set_spectral(request.param)
    try:
        yield
    finally:
        style.set_spectral(original)


@pytest.fixture
def window():
    win = QWidget()
    win.resize(1280, 480)
    win.setStyleSheet("background: #000000;")
    win.show()
    try:
        yield win
    finally:
        win.close()


def test_default_ports(window, skin):
    overlay = build(window)
    image = window.grab().toImage()
    tokens = style.TOKENS[style.theme()]
    role_tokens = {"power-in": "toast_good", "data-out": "accent2", "data-in": "toast_info"}
    assert {port["role"] for port in UCONSOLE_PORT_MAP} == set(role_tokens)
    for port in UCONSOLE_PORT_MAP:
        x = 0 if port["edge"] == "left" else 1279
        start, length = port["offset"], port["length"]
        expected = QColor(tokens[role_tokens[port["role"]]])
        if port["edge"] == "bottom":
            assert image.pixelColor(start, 479) == expected
            assert image.pixelColor(start + length - 1, 479) == expected
            continue
        assert image.pixelColor(x, start) == expected
        assert image.pixelColor(x, start + length - 1) == expected
        assert image.pixelColor(x, start - 1) == QColor("black")
        assert image.pixelColor(x, start + length) == QColor("black")
    assert image.pixelColor(640, 240) == QColor("black")
    assert overlay.geometry() == window.rect()


def test_custom_geometry_and_colours(window, skin):
    ports = [dict(edge=edge, offset=30, length=40, role="data-in", colour=colour)
             for edge, colour in zip(("left", "right", "top", "bottom"),
                                     ("#ff0000", "#00ff00", "#0000ff", "#ffff00"))]
    for port in ports:
        port["id"] = "gps"
    overlay = build(window, ports, use_theme=False)
    overlay.activity = {"gps": set()}
    image = window.grab().toImage()
    for x, y, colour in [(0, 30, "red"), (1279, 30, "lime"),
                         (30, 0, "blue"), (30, 479, "yellow")]:
        assert image.pixelColor(x, y) == QColor(colour)
    assert image.pixelColor(0, 69) == QColor("red")
    assert image.pixelColor(0, 70) == QColor("black")
    assert image.pixelColor(1, 30).red() < image.pixelColor(1, 50).red()  # soft end
    assert 0 < image.pixelColor(1, 50).red() < 255
    assert 0 < image.pixelColor(7, 50).red() < image.pixelColor(1, 50).red()
    assert 0 < image.pixelColor(22, 50).red() < image.pixelColor(8, 50).red()
    assert image.pixelColor(36, 50) == QColor("black")


def test_live_tokens_and_resize(window, skin, monkeypatch):
    button = QPushButton("Under glow", window)
    button.setGeometry(0, 30, 100, 40)
    # An earlier app window can leave a pixel border image over the test background.
    button.setStyleSheet("background: #334455; border: none; border-image: none;")
    button.show()
    overlay = build(window, [dict(edge="right", offset=45, length=30,
                                  role="data-in", colour="#ff0000")])
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert overlay.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert window.childAt(10, 50) is button
    assert window.grab().toImage().pixelColor(10, 35) == QColor("#334455")
    monkeypatch.setitem(style.TOKENS[style.theme()], "toast_info", "#112233")
    overlay.update()
    assert window.grab().toImage().pixelColor(1279, 50) == QColor("#112233")
    window.resize(640, 240)
    QApplication.processEvents()
    assert overlay.geometry() == window.rect()
    assert window.grab().toImage().pixelColor(639, 50) == QColor("#112233")


def test_empty_and_clipped_map(window, skin):
    empty = build(window, [])
    assert window.grab().toImage().pixelColor(0, 0) == QColor("black")
    empty.hide()
    build(window, [dict(edge="left", offset=-10, length=14, role="data-in", colour="#ff0000"),
                   dict(edge="right", offset=500, length=10, role="data-in", colour="#ff0000")],
          use_theme=False)
    image = window.grab().toImage()
    assert image.pixelColor(0, 0) == QColor("red")
    assert image.pixelColor(0, 3) == QColor("red")
    assert image.pixelColor(0, 4) == QColor("black")
    assert image.pixelColor(1279, 479) == QColor("black")


@pytest.fixture(autouse=True)
def offline_top(monkeypatch):
    monkeypatch.setattr("ops_gui.top_activity.sample", lambda *args: {})


def test_physical_layout_and_activity(window, skin, monkeypatch):
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    overlay = build(window, use_theme=False)
    overlay.refresh_ports({"edge_glow_v2": False}, {})
    assert [p["id"] for p in UCONSOLE_PORT_MAP if p["edge"] == "right"] == ["audio", "hdmi", "charge", "usb-a"]
    window.resize(1280, 720)
    QApplication.processEvents()
    image = window.grab().toImage()
    assert image.pixelColor(0, 450) == QColor("black")
    assert image.pixelColor(1279, 438).green() < 100
    overlay.refresh_ports({}, {"source": "AC"})
    image = window.grab().toImage()
    assert image.pixelColor(0, 450) != QColor("black")
    assert image.pixelColor(1279, 438) == QColor("#62e06b")
    assert image.pixelColor(1265, 438) != QColor("black")
    assert not overlay._pulse.isActive()
    for y in (390, 415, 470):
        assert image.pixelColor(1274, y) == QColor("#62e06b")
    overlay.refresh_ports({}, None)
    assert window.grab().toImage().pixelColor(1279, 438).green() < 100


def test_request_dash_is_distinct_from_usb_direction(window, skin, monkeypatch):
    counters = {("9", "urbnum"): (1,), ("9", "sda"): (1, 1)}
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {"usb-a": dict(counters)})
    overlay = build(window, use_theme=False)
    overlay.refresh_ports({}, None)
    counters["9", "urbnum"] = (2,)
    overlay.refresh_ports({}, None)
    image = window.grab().toImage()
    assert image.pixelColor(1274, 412) == QColor("#e95420")
    assert image.pixelColor(1265, 412) == QColor("black")
    assert not overlay._pulse.isActive()
    assert image.pixelColor(1274, 390) == image.pixelColor(1274, 430) != QColor("#e95420")
    counters["9", "sda"] = (3, 4)
    overlay.refresh_ports({}, None)
    image = window.grab().toImage()
    assert image.pixelColor(1274, 390) == QColor(style.TOKENS[style.theme()]["toast_info"])
    assert image.pixelColor(1274, 430) == QColor(style.TOKENS[style.theme()]["accent2"])


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_top_activity_cache_and_motion(window, skin, mode, monkeypatch):
    monkeypatch.setattr(style, "_MODE", mode)
    port = dict(id="top", edge="top", offset=200, length=100, role="data-in", colour="#ff0000")
    overlay = build(window, [port])
    counters = {"device": (1, 1)}
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {"top": dict(counters)})
    overlay.refresh_ports({}, None)
    assert not overlay._pulse.isActive()
    dirty = []
    monkeypatch.setattr(overlay, "update", dirty.append)
    counters["device"] = (2, 2)
    overlay.refresh_ports({}, None)
    assert dirty[-1].contains(250, 20)
    assert overlay._pulse.isActive()
    tokens = style.TOKENS[mode]
    image = window.grab().toImage()
    assert image.pixelColor(224, 4) == QColor(tokens["toast_info"])
    assert image.pixelColor(275, 4) == QColor(tokens["accent2"])
    tile = overlay._tiles[0][1]
    for _ in range(10):
        overlay._tick()
    assert window.grab().toImage().pixelColor(250, 10) != image.pixelColor(250, 10)
    assert overlay._tiles[0][1] is tile
    counters["device"] = (3, 3)
    overlay.refresh_ports({"reduce_motion": True}, None)
    assert not overlay._pulse.isActive()
    assert window.grab().toImage().pixelColor(250, 10) == image.pixelColor(250, 10)
    counters["device"] = (4, 4)
    overlay.refresh_ports({}, None)
    assert overlay._pulse.isActive()
    overlay.hide()
    assert not overlay._pulse.isActive()


def test_ethernet_forty_pixels_higher_at_720(window):
    window.resize(1280, 720)
    overlay = build(window)
    ethernet = next(p for p in overlay._ports if p["id"] == "ethernet")
    assert overlay._geometry(ethernet).top() == 606 - 40
    charge = next(p for p in overlay._ports if p["id"] == "charge")
    for height in (480, 720, 800):
        window.resize(1280, height)
        rect = overlay._geometry(charge)
        assert rect.top() == round(255 * height / 480)
        assert rect.bottom() + 1 == round(319 * height / 480)


def test_connected_idle_is_a_line_not_a_halo(window, skin, monkeypatch):
    readings = {"usb-a": {}, "ethernet": {}, "hdmi": {}}
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: readings.copy())
    overlay = build(window, use_theme=False)
    overlay.refresh_ports({}, None)
    image = window.grab().toImage()
    for x, y, colour in [(1279, 412, "#e95420"), (0, 428, "#6ab5ff"), (1279, 198, "#ffbc4c")]:
        assert image.pixelColor(x, y) == QColor(colour)
        assert image.pixelColor(1 if x == 0 else 1278, y) == QColor("black")
    assert not overlay._tiles
    assert not overlay._pulse.isActive()
    readings.clear()
    overlay.refresh_ports({}, None)
    assert window.grab().toImage().pixelColor(1279, 412).red() < 100


def test_top_power_without_traffic_is_steady(window, skin, monkeypatch):
    monkeypatch.setattr("ops_gui.port_activity.sample", lambda *args: {})
    rails = {"gps": {}, "lora": {}, "sdr": {}}
    monkeypatch.setattr("ops_gui.top_activity.sample", lambda *args: rails.copy())
    overlay = build(window, use_theme=False)
    overlay.refresh_ports({}, {})
    image = window.grab().toImage()
    assert not overlay._pulse.isActive()
    assert 0 < image.pixelColor(160, 0).green() < 100
    assert image.pixelColor(160, 1) == QColor("black")
    for x in (480, 800, 1120):
        assert image.pixelColor(x, 12) != QColor("black")
    rails.clear()
    overlay.refresh_ports({}, {})
    image = window.grab().toImage()
    for x in (480, 800, 1120):
        assert image.pixelColor(x, 12) == QColor("black")


def test_edge_power_only_uses_current_snapshots(monkeypatch):
    from types import SimpleNamespace

    from ops_gui import app

    win = SimpleNamespace(refresh_seconds=5, snap={"power": {"charging": True}})
    monkeypatch.setattr(app.time, "monotonic", lambda: 100)
    assert app.edge_power(win) is None
    for stamp in (89, 101, -float("inf")):
        win._edge_snapshot_time = stamp
        assert app.edge_power(win) is None
    for stamp in (90, 100):
        win._edge_snapshot_time = stamp
        assert app.edge_power(win) == {"charging": True}


@pytest.mark.parametrize("height", (480, 720))
@pytest.mark.parametrize("mode,contrast", [("dark", False), ("light", False), ("dark", True), ("light", True)])
def test_device_icon_on_each_usb_socket(window, monkeypatch, height, mode, contrast):
    from ops_gui import port_activity, usb_kind
    from ops_gui.edge_glow import _ICON_UNIT, _PLATE

    kinds = {"usb-a": "flipper", "usb-c": "iphone", "internal-usb-c": "storage"}

    def sample(*args):
        ports = port_activity._PortSample({"usb-a": {}, "usb-c": {}, "internal-usb-c": {}, "hdmi": {}}, {})
        ports.kinds = dict(kinds, hdmi="camera", m2="storage")        # only named USB sockets may show one
        return ports

    monkeypatch.setattr("ops_gui.port_activity.sample", sample)
    monkeypatch.setattr(style, "_MODE", mode)
    original = style.HIGH_CONTRAST
    style.set_contrast(contrast)
    try:
        window.resize(1280, height)
        QApplication.processEvents()
        overlay = build(window, use_theme=False)
        overlay.refresh_ports({}, None)
        assert overlay.kinds == kinds
        assert overlay.accessibleDescription() == "USB-A: Flipper. AIO USB-C: iPhone or iPad. Internal USB-C: storage drive"
        image = window.grab().toImage()
        tokens = style.TOKENS[style.theme()]
        ink, panel = QColor(tokens["text"]), QColor(tokens["panel"])
        assert ink != panel
        for port in UCONSOLE_PORT_MAP:
            rect = overlay._geometry(port)
            plate = overlay._plate(port, rect)
            if port["id"] not in kinds:
                continue
            assert rect.contains(plate) and plate.width() == plate.height() == _PLATE
            assert window.rect().contains(plate)
            # The plate keeps clear of the edge line and the direction stripes.
            gap = {"left": plate.left(), "right": 1279 - plate.right(),
                   "bottom": height - 1 - plate.bottom()}[port["edge"]]
            assert gap >= 8
            assert image.pixelColor(plate.topLeft()) == QColor(port["colour"])
            for row, line in enumerate(usb_kind.ICONS[kinds[port["id"]]]):
                for column, mark in enumerate(line):
                    got = image.pixelColor(plate.x() + 2 + column * _ICON_UNIT, plate.y() + 2 + row * _ICON_UNIT)
                    assert got == (ink if mark == "#" else panel), (port["id"], row, column)
        # Unplugging removes the icon and the words.
        kinds.clear()
        overlay.refresh_ports({}, None)
        assert overlay.kinds == {} and overlay.accessibleDescription() == ""
        usb = next(port for port in UCONSOLE_PORT_MAP if port["id"] == "usb-a")
        centre = overlay._plate(usb, overlay._geometry(usb)).center()
        assert window.grab().toImage().pixelColor(centre) == QColor("black")
    finally:
        style.set_contrast(original)


def test_the_sdr_port_glows_with_a_real_signal_only(window, monkeypatch):
    from types import SimpleNamespace
    level = [0.0]
    window.pages = {"SDR": SimpleNamespace(sdr=SimpleNamespace(heard_level=lambda: level[0]))}
    overlay = build(window, [dict(id="sdr", edge="top", offset=200, length=100, role="data-in", colour="#ff0000")])
    count = [0]

    def sample(*_args):
        count[0] += 1
        return {"sdr": {"engine": (count[0], 0)}}
    monkeypatch.setattr("ops_gui.port_activity.sample", sample)
    overlay.refresh_ports({}, None)
    overlay.refresh_ports({}, None)
    overlay._tick()
    assert overlay._pulse.isActive() and overlay.signal == 0
    hiss = overlay._shine("sdr")
    level[0] = .9
    overlay._tick()
    loud = overlay._shine("sdr")
    level[0] = 0
    overlay._tick()
    assert hiss < .2 < overlay._shine("sdr") < loud and loud > .9             # up at once, down gently
    for _ in range(9):
        overlay._tick()
    assert overlay.signal == 0
