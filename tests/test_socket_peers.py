from ops_gui import port_activity as io


def pair(root):
    devices = root / "bus/usb/devices"
    slow, fast = [devices / f"{bus}-0:1.0/usb{bus}-port1" for bus in (2, 3)]
    for path in (slow, fast):
        path.mkdir(parents=True)
    (slow / "peer").symlink_to(fast)
    (fast / "peer").symlink_to(slow)
    (devices / "3-1").mkdir()
    (devices / "3-1/devnum").write_text("4")
    return devices


def test_both_speeds_share_one_marker_without_counter_spikes(tmp_path):
    devices = pair(tmp_path)
    routes = {"usb-c": "2-1"}
    (devices / "3-1/urbnum").write_text("12")
    old = io.sample(routes, True, tmp_path)
    assert "usb-c" in old
    (devices / "3-1").rename(devices / "2-1")
    (devices / "2-1/urbnum").write_text("90")
    new = io.sample(routes, True, tmp_path)
    assert io.activity(old, new)["usb-c"] == set()
    assert "internal-usb-c" in io.sample({"internal-usb-c": "3-1"}, True, tmp_path)


def test_explicit_peer_and_remapping(tmp_path):
    pair(tmp_path)
    routes = {"usb-c": "2-1", "internal-usb-c": "3-1"}
    assert set(io.sample(routes, True, tmp_path)) == {"internal-usb-c"}
    assert io.map_socket(routes, "usb-a", set(), {"3-1"}, root=tmp_path) == {"usb-a": "3-1"}


def test_no_inference_without_reciprocal_kernel_link(tmp_path):
    devices = pair(tmp_path)
    (devices / "3-0:1.0/usb3-port1/peer").unlink()
    assert not io.sample({"usb-c": "2-1"}, True, tmp_path)
