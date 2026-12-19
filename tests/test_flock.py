# Portions copyright (c) 2026 Stephen Paul, from Spectral (github.com/stephenbuildsstuff/spectral), used under the MIT licence.
"""Flock signatures and scores on made up frames and adverts (ported from Spectral's test_flocksig and framekit)."""
import uuid

import pytest

from ops_agent import flock as F


# ---- frame kit (from Spectral's test/flock/framekit.py)
def m(s): return bytes.fromhex(s.replace(":", ""))
def ie(t, v): return bytes([t, len(v)]) + v
def rt(dbm=-60, fcs=False, tsft=False, bad=False):
    fl = (0x10 if fcs else 0) | (0x40 if bad else 0)
    if tsft:
        return bytes([0, 0, 18, 0, 0x23, 0, 0, 0]) + bytes(8) + bytes([fl, dbm & 0xff])
    return bytes([0, 0, 10, 0, 0x22, 0, 0, 0, fl, dbm & 0xff])
BC = m("ff:ff:ff:ff:ff:ff")
def probe(src, el): return bytes([0x40, 0]) + bytes(2) + BC + m(src) + BC + bytes(2) + el
def beacon(bssid, ssid, sub=0x80, dst=None):
    return bytes([sub, 0]) + bytes(2) + (m(dst) if dst else BC) + m(bssid) + m(bssid) + bytes(2) + bytes(12) + ie(0, ssid.encode())
RATES = ie(1, bytes([0x02, 0x04, 0x0b, 0x16]))
WILD = ie(0, b"") + RATES
PATTERN = ie(0, b"") + RATES + ie(50, b"\x0c\x12") + ie(127, bytes(8)) + ie(221, m("506f9a16030103") + b"\x00") \
    + ie(45, bytes(26)) + ie(191, bytes(12)) + ie(221, m("0050f208000000") + b"\x01")
def data(ta, ra, payload=bytes(8)): return bytes([0x08, 0x01]) + bytes(2) + m(ra) + m(ta) + m(ra) + bytes(2) + payload
def assoc(ta, ap): return bytes([0x00, 0]) + bytes(2) + m(ap) + m(ta) + m(ap) + bytes(2) + bytes(4) + ie(0, b"Net")
def rts(ta, ra): return bytes([0xb4, 0]) + bytes(2) + m(ra) + m(ta)
def adv(*fields): return "".join(bytes([len(v) + 1, t]).hex() + v.hex() for t, v in fields)
def u128(text): return uuid.UUID(text).bytes[::-1]


def hit(buf):
    r = F.from_radio(buf)
    return (r[0], F.level(r[0]), r[2], r[3], r[5]) if r else None


@pytest.mark.parametrize("buf,score,lvl,src", [
    (rt(-58) + probe("70:c9:4e:11:22:33", WILD), 62, "high", "probe"),
    (rt() + probe("70:c9:4e:11:22:33", PATTERN), 80, "high", "probe"),
    (rt() + probe("70:c9:4e:11:22:33", ie(0, b"Home") + RATES), 40, "probable", "probe"),
    (rt() + probe("00:03:7f:12:34:56", WILD), 20, "low", "probe"),
    (rt() + probe("00:03:7f:50:00:01", WILD), 55, "probable", "probe"),
    (rt() + probe("82:6b:f2:00:00:01", WILD), 62, "high", "probe"),
    (rt() + beacon("10:20:30:40:50:60", "Flock-AB12CD"), 60, "high", "beacon"),
    (rt() + beacon("10:20:30:40:50:60", "Flock-AB12"), 32, "probable", "beacon"),
    (rt() + beacon("02:11:22:33:44:55", "Flock Camera net."), 57, "probable", "beacon"),
    (rt() + beacon("70:c9:4e:aa:bb:cc", "MyHomeWiFi"), 20, "low", "beacon"),
    (rt() + beacon("70:c9:4e:aa:bb:cc", ""), 40, "probable", "hidden"),
    (rt() + beacon("b4:1e:52:aa:bb:cc", ""), 80, "high", "hidden"),
    (rt() + data("b4:1e:52:01:02:03", "10:20:30:40:50:60"), 60, "high", "traffic"),
    (rt() + assoc("70:c9:4e:11:22:33", "10:20:30:40:50:60"), 20, "low", "traffic"),
    (rt() + probe("b4:1e:52:11:22:33", WILD), 100, "high", "probe"),
    (rt(-71, tsft=True) + probe("70:c9:4e:11:22:33", WILD), 62, "high", "probe"),
    (rt(-50, fcs=True) + probe("70:c9:4e:11:22:33", PATTERN) + b"\xde\xad\xbe\xef", 80, "high", "probe"),
])
def test_frames(buf, score, lvl, src):
    h = hit(buf)
    assert h and h[0] == score and h[1] == lvl and h[3] == src


@pytest.mark.parametrize("buf", [
    rt() + probe("7a:12:34:56:78:9a", WILD),
    rt() + probe("00:1b:63:01:02:03", WILD),
    rt() + beacon("10:20:30:40:50:60", "MyHomeWiFi"),
    rt() + beacon("10:20:30:40:50:60", ""),
    b"\x01" + bytes(40),
    rt() + bytes([0x08, 0]) + bytes(30),
    rt() + data("10:20:30:40:50:60", "10:20:30:40:50:61"),
    rt() + data("10:20:30:40:50:60", "71:c9:4e:00:00:01"),
    rt() + rts("70:c9:4e:11:22:33", "10:20:30:40:50:60"),
    rt(bad=True) + probe("70:c9:4e:11:22:33", PATTERN),
])
def test_frames_ignored(buf):
    assert F.from_radio(buf) is None


def test_frame_details():
    assert hit(rt(-58) + probe("70:c9:4e:11:22:33", WILD))[4] == -58
    h = hit(rt() + beacon("10:20:30:40:50:60", "SomeNet", sub=0x50, dst="70:c9:4e:11:22:33"))
    assert h[0] == 18 and h[2] == "70:c9:4e:11:22:33" and h[3] == "answer"
    r = F.from_radio(rt() + beacon("70:c9:4e:aa:bb:cc", "\x00\x00\x00\x00"))
    assert r[0] == 40 and r[3] == "hidden" and r[4] == ""
    h = hit(rt(-66) + data("70:c9:4e:11:22:33", "10:20:30:40:50:60"))
    assert h[:5] == (20, "low", "70:c9:4e:11:22:33", "traffic", -66)
    assert hit(rt() + data("10:20:30:40:50:60", "70:c9:4e:11:22:33"))[2] == "70:c9:4e:11:22:33"
    third = rt() + bytes([0x08, 0x02]) + bytes(2) + m("10:20:30:40:50:61") + m("10:20:30:40:50:60") \
        + m("70:c9:4e:11:22:33") + bytes(2) + bytes(8)
    assert hit(third)[:3] == (20, "low", "70:c9:4e:11:22:33")
    assert F.ie_pattern(F.ies(PATTERN))
    assert not F.ie_pattern(F.ies(ie(0, b"") + ie(127, bytes(8)) + ie(45, bytes(26))))


@pytest.mark.parametrize("p", ["04:0d:84", "f0:82:c0", "1c:34:f1", "38:5b:44", "94:34:69", "b4:e3:f9"])
def test_battery_prefixes(p):
    assert hit(rt() + probe(p + ":11:22:33", WILD))[0] == 62


@pytest.mark.parametrize("p", ["00:f4:8d", "d0:39:57", "e8:d0:fc", "e0:0a:f6"])
def test_maker_prefixes_weak(p):
    assert hit(rt() + probe(p + ":11:22:33", WILD))[:2] == (20, "low")


@pytest.mark.parametrize("name,want", [
    ("Flock", 32), ("FlockOS", 32), ("flocksafety-guest", 32), ("Flock-1A2B3C", 60), ("FLOCK-1a2b3c", 60),
    ("test_flck", 60), ("my_test_flck_net", 60), ("Flock Camera net.", 45), ("Starbucks", 0), ("Penguin Home", 32)])
def test_ssid_names(name, want):
    assert F.ssid_match(name, "10:20:30:40:50:60")[0] == want


def test_named_versus_hidden_on_prefixes():
    # A named network on a Flock prefix stays weak, so smart home gear is not flagged; hidden keeps 40.
    assert F.ssid_match("Kitchen Plug", "70:c9:4e:aa:bb:cc")[0] == 20
    assert F.ssid_match("\\x00\\x00\\x00", "70:c9:4e:aa:bb:cc")[0] == 40
    assert F.wifi_row_match({"ssid": "<hidden>", "bssid": "70:c9:4e:aa:bb:cc"})[0] == 40
    # Maker only prefixes are not checked for named or hidden access points at all.
    assert F.ssid_match("Kitchen Plug", "00:03:7f:aa:bb:cc")[0] == 0
    assert F.ssid_match("", "00:03:7f:aa:bb:cc")[0] == 0


def test_ble_raw_adverts():
    assert F.ble_match("", [], "a4:cf:12:01:02:03", True)[0] == 20
    assert F.ble_match("", [], "a4:cf:12:01:02:03", False)[0] == 0
    assert F.ble_match("", [], "b4:1e:52:01:02:03", True)[0] == 60
    s, w = F.ble_match("", [adv((0x07, u128("00003100-0000-1000-8000-00805f9b34fb")
                                 + u128("00003200-0000-1000-8000-00805f9b34fb")))])
    assert s == 45 and "0x3100 (GPS)" in w[0][0]
    assert F.ble_match("", [adv((0x07, u128("00001800-0000-1000-8000-00805f9b34fb")))])[0] == 0
    assert F.ble_match("FS-1A2B", [])[0] == 35
    assert F.ble_match("FS-Galaxy", [])[0] == 0
    assert F.ble_match("Raven-0042", [])[0] == 35
    assert F.ble_match("DfuTarg", [])[0] == 20
    assert F.ble_match("", [adv((0xFF, bytes([0xC8, 0x09]) + b"TN72023022000771"))])[0] == 80
    assert F.ble_match("", [adv((0xFF, bytes([0x4C, 0x00]) + b"TN72023022000771"))])[0] == 0
    assert F.ble_match("", [adv((0x07, u128("00001530-1212-efde-1523-785feabcd123")))])[0] == 20
    assert F.ble_match("", [adv((0x01, b"\x06"), (0xFF, bytes([0xC8, 0x09, 1, 2, 3])))])[0] == 45
    assert F.ble_match("FS Ext Battery", [])[0] == 35
    assert F.ble_match("", [adv((0x09, b"Penguin-1234567890"), (0xFF, bytes([0xC8, 0x09])))])[0] == 80
    assert F.ble_match("", [adv((0x03, bytes([0x50, 0x31])))])[0] == 20
    gatt = bytes.fromhex("e8ccbb38123456789abcdef012345678")[::-1]
    assert F.ble_match("", [adv((0x07, gatt))])[0] == 45
    assert F.ble_match("", [adv((0x01, b"\x1a"), (0xFF, bytes([0x4C, 0x00, 0x10, 0x05])))]) == (0, [])
    assert F.ble_match("1234567890", [])[0] == 20
    assert F.ble_match("", ["zz-not-hex"])[0] == 0


def test_ble_snapshot_dict():
    assert F.ble_device_match({"mfr_data": {"09c8": "544e3732303233303232303030373731"}})[0] == 80
    assert F.ble_device_match({"service_uuids": ["3100", "0x3200"]})[0] == 45
    assert F.ble_device_match({"service_uuids": ["00003300-0000-1000-8000-00805f9b34fb"]})[0] == 45
    assert F.ble_device_match({"service_uuids": ["e8ccbb38-1234-5678-9abc-def012345678"]})[0] == 45
    assert F.ble_device_match({"service_data": {"3150": "00"}})[0] == 20
    assert F.ble_device_match({"addr": "B4:1E:52:01:02:03", "kind": "Public"})[0] == 60
    assert F.ble_device_match({"addr": "B4:1E:52:01:02:03", "kind": "Random"})[0] == 0
    assert F.ble_device_match({"name": "AirPods", "mfr_data": {"004c": "1005"}}) == (0, [])


def test_levels_cap_cross():
    assert (F.level(29), F.level(30), F.level(60)) == ("low", "probable", "high")
    assert F._total([["a", 62], ["b", 55]]) == 100
    s, w = F.with_cross(45, [["maker", 45]])
    assert s == 65 and w[-1][1] == 20
    assert F.with_cross(0, []) == (0, [])
    assert F.with_cross(95, [["x", 95]])[0] == 100


def test_watch_cross_rate_limit_and_ttl():
    w = F.Watch(ttl=600, repeat=60)
    assert w.ble({"addr": "aa:bb:cc:dd:ee:ff", "mfr_data": {"09c8": "00"}}, now=0)["score"] == 45
    h = w.wifi({"ssid": "Flock-AB12CD", "bssid": "10:20:30:40:50:60"}, now=10)
    assert h["alert"] and h["level"] == "high"
    h = w.ble({"addr": "aa:bb:cc:dd:ee:ff", "mfr_data": {"09c8": "00"}}, now=20)
    assert h["score"] == 65 and not h["alert"]                 # alerted at 0, inside the repeat window
    assert w.ble({"addr": "aa:bb:cc:dd:ee:ff", "mfr_data": {"09c8": "00"}}, now=200)["score"] == 45
    assert w.wifi({"ssid": "Home", "bssid": "10:20:30:40:50:61"}, now=200) is None
    assert w.frame(rt() + probe("70:c9:4e:11:22:33", WILD), now=300)["src"] == "probe"
    w.wifi({"ssid": "Flock", "bssid": "10:20:30:40:50:62"}, now=2000)
    assert [h["addr"] for h in w.hits()] == ["10:20:30:40:50:62"]
    assert len(w.alerted) == 1


def test_signatures_file_is_dated():
    assert F.SIGS.version == "2026-11-18"
    assert "b4:1e:52" in F.SIGS.oui_high


def test_monitor_ready_mocked(monkeypatch):
    class R:
        stdout = "Wiphy phy0\n\tSupported interface modes:\n\t\t * managed\n\t\t * AP\n\t\t * monitor\n\tBand 1:\n"
    calls = []
    def run(argv, **kw):
        calls.append(argv)
        return R()
    monkeypatch.setattr(F.os, "geteuid", lambda: 0)
    assert F.monitor_ready(run=run, which=lambda n: "/usr/sbin/iw")[0]
    assert calls == [["iw", "list"]]
    R.stdout = "\tSupported interface modes:\n\t\t * managed\n\tBand 1:\n\t\t * monitor-ish\n"
    assert not F.monitor_ready(run=run, which=lambda n: "/usr/sbin/iw")[0]
    assert not F.monitor_ready(run=run, which=lambda n: None)[0]
