"""Fake engines and temporary sysfs only."""
from threading import Lock
from types import SimpleNamespace as NS

from ops_gui.port_activity import activity
from ops_gui.top_activity import sample


def test_only_confirmed_power_or_link(tmp_path):
    win = NS()
    assert sample(win, None, tmp_path) == {}
    assert sample(win, {"GPS": "on", "LORA": "unknown", "SDR": "off"}, tmp_path) == {"gps": {}}
    assert sample(win, {"GPS": True, "LORA": "on", "SDR": "on"}, tmp_path) == {"lora": {}, "sdr": {}}


def test_receiver_deltas_only_with_same_live_owners(tmp_path):
    gps = NS(connected=True, message_count=12, sock=object())
    sdr = NS(active=True, last_fft_success_time=10., panadapter_fd=object())
    mesh = NS(active=True, last_rx_time=None, last_tx_time=None, last_tx_ok=None, lock=Lock())
    win = NS(gps_widget=NS(live=NS(gps=gps)), pages={"SDR": NS(sdr=sdr)}, mesh_hub=NS(engine=mesh))
    rails = dict(GPS="on", LORA="on", SDR="on")
    old = sample(win, rails, tmp_path)
    assert not any(activity({}, old).values())
    gps.message_count += 1
    sdr.last_fft_success_time += 1
    mesh.last_rx_time = 11
    mesh.last_tx_time, mesh.last_tx_ok = 11, False
    new = sample(win, rails, tmp_path)
    assert activity(old, new) == {"gps": {"in"}, "sdr": {"in"}, "lora": {"in"}}
    assert not any(activity(new, new).values())
    mesh.last_rx_time, mesh.last_tx_time, mesh.last_tx_ok = 12, 12, True
    gps.sock, sdr.panadapter_fd = object(), object()
    gps.message_count += 1
    sdr.last_fft_success_time += 1
    assert activity(new, sample(win, rails, tmp_path)) == {"gps": set(), "sdr": set(), "lora": {"in", "out"}}
    gps.connected = False
    sdr.last_fft_success_time = float("nan")
    with mesh.lock:
        assert sample(win, rails, tmp_path) == {"gps": {}, "sdr": {}, "lora": {}}
    assert sample(win, {}, tmp_path) == {}


def test_only_wifi_carrier_and_valid_counters(tmp_path):
    net = tmp_path / "class/net"
    for name in ("eth0", "wlan0"):
        path = net / name
        (path / "statistics").mkdir(parents=True)
        (path / "carrier").write_text("1")
        (path / "ifindex").write_text("3")
        (path / "statistics/rx_bytes").write_text("40")
        (path / "statistics/tx_bytes").write_text("30")
    assert not sample(NS(), {}, tmp_path)
    (path / "wireless").mkdir()
    old = sample(NS(), {}, tmp_path)
    (path / "statistics/tx_bytes").write_text("41")
    assert activity(old, sample(NS(), {}, tmp_path)) == {"wifi": {"out"}}
    (path / "ifindex").write_text("4")
    assert activity(old, sample(NS(), {}, tmp_path)) == {"wifi": set()}
    (path / "statistics/rx_bytes").write_text("invalid")
    assert sample(NS(), {}, tmp_path) == {"wifi": {}}
    (path / "carrier").write_text("0")
    assert not sample(NS(), {}, tmp_path)
