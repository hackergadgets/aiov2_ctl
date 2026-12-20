"""The optional left antenna follows its assigned receiver independently of top sockets."""
import pytest
from PyQt6.QtWidgets import QWidget

from ops_gui import edge_glow, top_ports


@pytest.mark.parametrize("bad", [None, [], ["gps"], ["other", 80], ["gps", 79], ["gps", 137],
                                 ["gps", 100.0], ["gps", True], [[], 100], {"gps": 100}])
def test_invalid_mount_stays_unused(bad):
    assert edge_glow.left_mount(bad) == ("", 100)
    assert not edge_glow.left_ports(bad)


@pytest.mark.parametrize("role", top_ports.LABELS)
def test_left_mount_roles(role):
    ports = edge_glow.left_ports([role, 80])
    if not role:
        assert not ports
        return
    assert ports == ({"id": role, "edge": "left", "offset": 54, "length": 52,
                      "role": "data-out" if role in ("wifi", "lora") else "data-in",
                      "colour": top_ports.COLOURS[role]},)


@pytest.fixture
def panel(monkeypatch):
    win = QWidget()
    win.resize(1280, 480)
    win.setStyleSheet("background: black;")
    win.snap = {"rails": {"GPS": True}}
    win.show()
    monkeypatch.setattr(edge_glow.port_activity, "sample", lambda *args: {})
    try:
        yield win, edge_glow.build(win)
    finally:
        win.close()
        win.deleteLater()


def test_left_only_power_and_activity(panel, monkeypatch):
    win, overlay = panel
    readings = iter([2, 3])

    def sample(parent, rails):
        assert parent is win
        return {"gps": {1: (next(readings), 0)}} if rails.get("GPS") else {}

    monkeypatch.setattr(edge_glow.top_activity, "sample", sample)
    cfg = {"edge_glow_top": [], "edge_glow_left": ["gps", 100]}
    overlay.refresh_ports(cfg, None)
    assert "gps" not in overlay.activity
    assert win.grab().toImage().pixelColor(5, 100).value() == 0
    overlay.refresh_ports(cfg, {})
    assert overlay.activity["gps"] == set()
    assert win.grab().toImage().pixelColor(5, 100).value() > 0
    assert not overlay._pulse.isActive()
    overlay.refresh_ports(cfg, {})
    assert overlay.activity["gps"] == {"in"}
    assert overlay._pulse.isActive()
    cfg["edge_glow_v2"] = False
    overlay.refresh_ports(cfg, {})
    assert overlay._ports == tuple(edge_glow.UCONSOLE_PORT_MAP)
    assert not overlay._pulse.isActive()


def test_left_reposition_and_removal_preserve_top(panel, monkeypatch):
    win, overlay = panel
    calls = []
    monkeypatch.setattr(edge_glow.top_activity, "sample", lambda *args: calls.append(args) or {})
    overlay.refresh_ports({}, {})
    original = tuple(edge_glow.UCONSOLE_PORT_MAP) + top_ports.ports(top_ports.DEFAULT)
    assert overlay._ports == original
    overlay.refresh_ports({"edge_glow_left": ["gps", 80]}, {})
    assert overlay._ports[:-1] == original
    assert overlay._geometry(overlay._ports[-1]).getRect() == (0, 54, 36, 52)
    win.resize(1280, 720)
    overlay.refresh_ports({"edge_glow_left": ["wifi", 136]}, {})
    assert overlay._ports[-1]["id"] == "wifi"
    assert overlay._geometry(overlay._ports[-1]).getRect() == (0, 165, 36, 78)
    overlay.refresh_ports({"edge_glow_left": ["", 100]}, {})
    assert overlay._ports == original
    assert len(calls) == 4
