"""Kit-status header chips (#2): pure chip text/kind, token colours, and a degrading state reader."""
from types import SimpleNamespace as NS

from ops_gui import radio_snapshot as rs, statusbar as s, style


def kinds(kit):
    return {k: (t, kind) for k, t, kind in s.kit_chips(kit)}


def test_nothing_known():
    assert s.kit_chips(None) == []
    c = kinds({"sdr": None, "mesh": None, "gps": None, "wifi": {}, "clock": "12:05"})
    assert c["sdr"] == ("SDR ?", "")
    assert c["mesh"] == ("MESH off", "")
    assert c["gps"] == ("GPS off", "")
    assert c["wifi"] == ("WIFI —", "")
    assert c["clock"] == ("12:05", "on")
    assert c["settings"][0].endswith("SETTINGS")


def test_live_kit():
    c = kinds({"sdr": True, "mesh": {"kind": "MC", "unread": 3}, "gps": {"mode": 3, "sats": 9},
               "wifi": {"monitor": False, "up": True}, "clock": "01:00"})
    assert c["sdr"] == ("SDR on", "on")
    assert c["mesh"] == ("MESH MC ✉3", "warn")
    assert c["gps"] == ("GPS 3D 9", "on")
    assert c["wifi"] == ("WIFI up", "on")
    c = kinds({"sdr": False, "mesh": {"kind": "MT", "unread": 0}, "gps": {"mode": 1, "sats": None},
               "wifi": {"monitor": True}})
    assert c["sdr"] == ("SDR off", "")
    assert c["mesh"] == ("MESH MT", "on")
    assert c["gps"] == ("GPS no fix", "warn")
    assert c["wifi"] == ("WIFI MON", "warn")
    assert kinds({"gps": {"mode": 2, "sats": None}})["gps"] == ("GPS 2D", "on")
    assert kinds({"wifi": {"ssid": "averyveryverylongname"}})["wifi"] == ("WIFI averyveryv", "on")


def test_colours_come_from_tokens():
    for mode in ("dark", "light"):
        t = style.TOKENS[mode]
        assert s.kit_colour("on", t) == t["toast_good"]
        assert s.kit_colour("warn", t) == t["toast_warn"]
        assert s.kit_colour("bad", t) == t["toast_hot"]
        assert s.kit_colour("", t) == t["muted"]


def test_settings_chip_is_a_link_and_text_is_escaped():
    extra = s.kit_extra({"wifi": {"ssid": "<b>x"}}, style.TOKENS["dark"])
    html = s.chips_html([], extra, "#000000")
    assert f'href="{s.SETTINGS_LINK}"' in html
    assert "&lt;b&gt;x" in html and "<b>x" not in html


def test_kit_state_degrades_and_reads():
    st = rs.kit_state(NS(), clock=0, wifi_up=False)
    assert st["sdr"] is None and st["mesh"] is None and st["gps"] is None
    assert st["wifi"] == {"monitor": False, "up": False}
    assert len(st["clock"]) == 5

    class MeshCoreEngine:
        active = True

    class Tabs:
        def count(self):
            return 2

        def tabText(self, i):
            return ["Mesh", "Messages (4)"][i]

    win = NS(snap={"rails": {"SDR": "on", "GPS": "off"}}, res_held={"wifi_monitor": "Wi-Fi"},
             mesh_hub=NS(engine=MeshCoreEngine()), pages={"LoRa": Tabs()})
    st = rs.kit_state(win, clock=0, wifi_up=True)
    assert st["sdr"] is True
    assert st["mesh"] == {"kind": "MC", "unread": 4}
    assert st["gps"] is None                 # rail off
    assert st["wifi"]["monitor"] is True
