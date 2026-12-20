from ops_gui import port_activity as io
from ops_gui.port_tab import describe


def test_stock_socket_override_and_unplug(tmp_path):
    devices = tmp_path / "bus/usb/devices"
    for route, props in {
        "4-3": dict(idVendor="05e3", idProduct="0608", maxchild="4"),
        "4-3.1": dict(idVendor="1eaf", idProduct="0024", product="uConsole"),
        "4-3.2": dict(devnum="5"),
    }.items():
        path = devices / route
        path.mkdir(parents=True)
        for key, value in props.items():
            (path / key).write_text(value)
    assert io.sample({}, False, tmp_path) == {"usb-a": {}}
    assert io.sample({"usb-c": "4-3.2"}, True, tmp_path) == {"usb-c": {}}
    assert io.sample({"usb-a": "2-4"}, True, tmp_path) == {}
    (devices / "4-3.1/product").write_text("Unknown")
    assert io.sample({}, True, tmp_path) == {}
    (devices / "4-3.1/product").write_text("uConsole")
    (devices / "4-3.2").rename(devices / "gone")
    assert io.sample({}, True, tmp_path) == {}


def test_live_flags_do_not_linger():
    idle = {"usb-a": {("4", "pcm", "card1"): (0, 0)}}
    live = {"usb-a": {("4", "pcm", "card1"): (-1, 0)},
            "audio": {("output", "pcm", "analogue"): (0, -1)},
            "hdmi": {("output", "pcm"): (0, -1)}}
    for old in (idle, live):
        states = io.activity(old, live)
        assert states == {"usb-a": {"in"}, "audio": {"out", "analogue"}, "hdmi": {"out"}}
        assert "Jack unknown" in describe({"id": "audio"}, states, {})[1]
        assert "Display active" in describe({"id": "hdmi"}, states, {})[1]
    assert io.activity(live, idle) == {"usb-a": set()}
