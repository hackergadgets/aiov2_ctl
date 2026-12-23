from ops_gui import port_activity as io


def write(root, path, value):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(str(value))


def test_usb_identification():
    assert io.map_socket({}, "usb-a", None, set()) is None
    assert io.map_socket({}, "usb-a", set(), {"1-1", "1-2"}) is None
    assert io.map_socket({}, "usb-a", {"1-1"}, {"1-2"}) is None
    assert io.map_socket({}, "usb-a", set(), {"../path"}) is None
    assert io.map_socket({"usb-c": "2-1"}, "usb-a", set(), {"2-1"}) == {"usb-a": "2-1"}


def test_storage_directions(tmp_path):
    root = tmp_path
    port = root / "bus/usb/devices/1-2.3"
    write(port, "devnum", 4)
    write(port, "disk/stat", "1 0 3 0 0 0 0")
    (root / "class/block").mkdir(parents=True)
    (root / "class/block/sda").symlink_to(port / "disk")
    write(root, "class/block/unrelated/stat", "2 0 9 0 1 0 9")
    assert io.usb_sockets(root) == {"1-2.3"}
    assert io.sample({}, True, root) == {}
    routes = {"usb-c": "1-2.3"}
    assert io.sample(routes, False, root) == {}
    first = io.sample(routes, True, root)
    assert io.activity({}, first) == {"usb-c": set()}
    write(port, "disk/stat", "1 0 5 0 0 0 7")
    second = io.sample(routes, True, root)
    assert io.activity(first, second) == {"usb-c": {"in", "out"}}
    assert io.activity(second, first) == {"usb-c": set()}
    write(port, "devnum", 5)
    assert io.activity(first, io.sample(routes, True, root)) == {"usb-c": set()}
    write(port, "disk/stat", "truncated")
    assert io.sample(routes, True, root) == {"usb-c": {}}


def test_ethernet_and_hdmi(tmp_path):
    root = tmp_path
    net = root / "class/net/eth0"
    (net / "device").mkdir(parents=True)
    write(net, "carrier", 1)
    write(net, "type", 1)
    write(net, "statistics/rx_bytes", 20)
    write(net, "statistics/tx_bytes", 24)
    write(root, "class/drm/card1-HDMI-A-1/status", "connected")
    first = io.sample({}, True, root)
    write(net, "statistics/rx_bytes", 32)
    second = io.sample({}, True, root)
    assert io.activity(first, second) == {"ethernet": {"in"}, "hdmi": set()}
    write(net, "statistics/tx_bytes", 25)
    third = io.sample({}, True, root)
    assert io.activity(second, third)["ethernet"] == {"out"}
    assert io.sample({}, False, root) == {"hdmi": {}}
    write(net, "carrier", 0)
    assert io.sample({}, True, root) == {"hdmi": {}}


def test_cm5_multiple_hdmi_connectors(tmp_path):
    a = "class/drm/card2-HDMI-A-1/status"
    b = "class/drm/card2-HDMI-A-2/status"
    for first, second, active in [("disconnected", "disconnected", False), ("connected", "disconnected", True),
                                  ("disconnected", "connected", True), ("connected", "connected", False),
                                  ("connected", "unknown", False)]:
        write(tmp_path, a, first)
        write(tmp_path, b, second)
        assert ("hdmi" in io.sample({}, True, tmp_path)) is active


def test_requests_are_undirected_and_usb_net_is_not_rj45(tmp_path):
    port = tmp_path / "bus/usb/devices/1-2"
    write(port, "devnum", 8)
    write(port, "urbnum", 90)
    net = tmp_path / "class/net/eth1"
    write(net, "type", 1)
    write(net, "carrier", 1)
    write(net, "statistics/rx_bytes", 64)
    write(net, "statistics/tx_bytes", 0)
    (net / "device").symlink_to(port)

    def sample():
        return io.sample({"usb-a": "1-2"}, True, tmp_path)

    first = sample()
    write(port, "urbnum", 91)
    second = sample()
    assert io.activity(first, second) == {"usb-a": {"request"}}
    write(net, "statistics/tx_bytes", 20)
    third = sample()
    assert io.activity(second, third) == {"usb-a": {"out"}}
    write(port, "devnum", 9)
    write(port, "urbnum", 110)
    write(net, "statistics/rx_bytes", 114)
    assert io.activity(third, sample()) == {"usb-a": set()}


def test_strength_follows_how_much_went_through():
    def at(rx, tx=0):
        return {"wifi": {("wlan0", 1): (rx, tx)}, "usb-a": {("g", "urbnum"): (rx,)}}
    assert io.strength({}, at(5)) == {} == io.strength(at(5), at(5))
    trickle, busy = io.strength(at(0), at(10)), io.strength(at(0), at(3_000_000, 9_000_000))
    assert trickle == {"wifi": .25} and busy == {"wifi": 1.0}                 # counted requests are not data
    assert .5 < io.strength({}, {"audio": {("card", "pcm"): (0, -1)}})["audio"] < 1
