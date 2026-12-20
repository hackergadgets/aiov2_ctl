"""A phone's USB tether read from a fake sysfs tree. No phone, no command, no write."""
from ops_gui import usb_kind, usb_tether

RNDIS, NCM, ECM = ("e0", "01", "03"), ("02", "0d", "00"), ("02", "06", "00")


def device(root, route, vendor="1234", product="abcd", interfaces=()):
    path = root / "bus/usb/devices" / route
    path.mkdir(parents=True, exist_ok=True)
    for name, value in dict(idVendor=vendor, idProduct=product, bDeviceClass="00").items():
        (path / name).write_text(value + "\n")
    for index, triple in enumerate(interfaces):
        iface = path / f"{route}:1.{index}"
        iface.mkdir()
        for field, value in zip(("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol"), triple):
            (iface / field).write_text(value + "\n")
    return path


def tether(root, route, name, driver, carrier="1", index=0):
    """Give the device's interface a network device bound to `driver`, as the kernel lays it out."""
    iface = root / "bus/usb/devices" / route / f"{route}:1.{index}"
    drv = root / "bus/usb/drivers" / driver
    drv.mkdir(parents=True, exist_ok=True)
    (iface / "driver").symlink_to(drv)
    net = root / "class/net" / name
    net.mkdir(parents=True)
    (net / "device").symlink_to(iface)
    (net / "carrier").write_text(carrier + "\n")


def addresses(table):
    return lambda name: table.get(name, "")


def test_android_rndis_tether_is_a_link_with_its_address(tmp_path):
    device(tmp_path, "1-1.2", vendor="18d1", product="4ee3", interfaces=[RNDIS, ("0a", "00", "00")])
    tether(tmp_path, "1-1.2", "usb0", "rndis_host")
    assert usb_tether.links(tmp_path) == [
        {"name": "usb0", "kind": "android", "mode": "RNDIS", "carrier": True, "route": "1-1.2"}]
    rows = usb_tether.status(tmp_path, addresses({"usb0": "192.168.42.17"}))
    assert rows == [{"kind": "android", "state": "linked", "name": "usb0", "address": "192.168.42.17",
                     "mode": "RNDIS"}]
    assert usb_tether.status_text(rows) == (
        "Android phone USB tether: linked on usb0 (RNDIS), address 192.168.42.17.")


def test_pixel_ncm_tether_is_an_android_phone(tmp_path):
    device(tmp_path, "1-1.3", vendor="18d1", product="4eec", interfaces=[NCM, ("0a", "00", "01")])
    assert usb_kind.classify("1-1.3", tmp_path) == "android"
    tether(tmp_path, "1-1.3", "usb0", "cdc_ncm")
    rows = usb_tether.status(tmp_path, addresses({}))
    assert rows[0]["kind"] == "android" and rows[0]["state"] == "joining" and rows[0]["mode"] == "NCM"
    assert "has no address yet" in usb_tether.status_text(rows)


def test_no_carrier_never_reads_an_address(tmp_path):
    device(tmp_path, "1-1", vendor="04e8", interfaces=[RNDIS])
    tether(tmp_path, "1-1", "usb0", "rndis_host", carrier="0")

    def address(name):
        raise AssertionError("no address is read without a carrier")

    assert usb_tether.status(tmp_path, address)[0]["state"] == "joining"


def test_phone_plugged_in_without_tethering_says_how_to_enable_it(tmp_path):
    device(tmp_path, "1-1.2", vendor="18d1", interfaces=[("06", "01", "01"), ("ff", "42", "01")])
    device(tmp_path, "1-1.4", vendor="05ac", product="12a8", interfaces=[("06", "01", "01"), ("ff", "fe", "02")])
    rows = usb_tether.status(tmp_path, addresses({}))
    assert [(r["kind"], r["state"]) for r in rows] == [("android", "idle"), ("iphone", "idle")]
    text = usb_tether.status_text(rows).splitlines()
    assert text[0].startswith("Android phone on USB, not tethering. Switch on USB tethering on the phone")
    assert text[1].startswith("iPhone on USB, not tethering. Switch on Personal Hotspot")


def test_iphone_usb_tether_uses_the_same_line(tmp_path):
    device(tmp_path, "1-1.4", vendor="05ac", product="12a8", interfaces=[("ff", "fd", "01"), ("ff", "fe", "02")])
    tether(tmp_path, "1-1.4", "eth1", "ipheth")
    rows = usb_tether.status(tmp_path, addresses({"eth1": "172.20.10.2"}))
    assert usb_tether.status_text(rows) == "iPhone USB tether: linked on eth1 (iPhone USB), address 172.20.10.2."


def test_a_usb_ethernet_adapter_is_not_a_phone(tmp_path):
    device(tmp_path, "1-1.1", vendor="0bda", interfaces=[ECM, ("0a", "00", "00")])
    tether(tmp_path, "1-1.1", "eth1", "cdc_ether")
    device(tmp_path, "1-1.2", vendor="0b95", interfaces=[NCM])
    tether(tmp_path, "1-1.2", "eth2", "cdc_ncm")
    device(tmp_path, "1-1.3", vendor="0bda", interfaces=[("ff", "ff", "00")])
    tether(tmp_path, "1-1.3", "eth3", "r8152")
    assert usb_tether.links(tmp_path) == [] and usb_tether.status_text(usb_tether.status(tmp_path)) == ""


def test_rndis_from_an_unlisted_maker_is_still_a_phone_tether(tmp_path):
    device(tmp_path, "1-1.2", vendor="9999", interfaces=[RNDIS])
    assert usb_kind.classify("1-1.2", tmp_path) == "network"
    tether(tmp_path, "1-1.2", "usb0", "rndis_host")
    rows = usb_tether.status(tmp_path, addresses({"usb0": "192.168.1.5"}))
    assert usb_tether.status_text(rows).startswith("Phone USB tether: linked on usb0")


def test_nothing_plugged_in_and_an_unreadable_tree_show_nothing(tmp_path):
    assert usb_tether.read_text(tmp_path) == ""
    assert usb_tether.read_text(tmp_path / "missing") == ""
    assert usb_tether.ipv4("not a name") == "" and usb_tether.ipv4("nosuchif0") == ""


def test_phone_card_and_network_page_word_the_usb_link(tmp_path, monkeypatch):
    from ops_gui import net_panel
    monkeypatch.setattr(usb_tether, "read_text", lambda root="/sys": "Android phone USB tether: linked on usb0 (RNDIS), address 10.0.0.2.")
    assert net_panel.usb_tether_status() == "Android phone USB tether: linked on usb0 (RNDIS), address 10.0.0.2."
    monkeypatch.setattr(usb_tether, "read_text", lambda root="/sys": "")
    assert net_panel.usb_tether_status() == ""
