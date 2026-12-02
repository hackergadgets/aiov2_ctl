import unittest
from types import SimpleNamespace

from ops_gui import assess, home_awareness


def snapshot(wifi=None, bluetooth=(), mesh=(), gps=None, gps_state="off", now=1000):
    return {
        "wifi": {"data": {"assessment_at": now, "assessment_findings": wifi or []}},
        "bt": {"data": {"devices": bluetooth}},
        "mesh": {"data": {"recent_alerts": mesh}},
        "gps": {"state": gps_state, "data": {"fix": gps}},
    }


class HomeAwarenessTests(unittest.TestCase):
    def test_own_router_radios_leave_the_awareness_strip_calm(self):
        owned = "00:11:22:aa:bb:01"
        ours = {"bssid": owned, "ssid": "Home", "security": "WPA2"}
        second_band = dict(ours, bssid="00:11:22:aa:bb:02")
        findings = assess.evil_twin_findings([ours, second_band], my_bssids=[owned])
        self.assertEqual([row[:2] for row in home_awareness.indicators(snapshot(wifi=findings), None, 1000)],
                         [("GPS", "OFF")])

    def test_asks_for_attention_only_for_current_evidence(self):
        findings = [{"category": "evil_twin", "severity": "high"},
                    {"category": "other", "severity": "high"}]
        bluetooth = [{"addr": "track", "last": 999}, {"addr": "own", "last": 998},
                     {"addr": "old", "last": 1}, {"addr": "track", "last": 999}]
        page = SimpleNamespace(travel=SimpleNamespace(tracker_facts=lambda _addr: [1]),
                               memory=SimpleNamespace(is_mine=lambda addr: addr == "own"))
        mesh = [{"kind": "info", "recorded_at": 999}, {"kind": "proximity", "recorded_at": 999},
                {"kind": "proximity", "recorded_at": 1}]
        gps = {"mode": 3, "lat": 53, "lon": -1}
        result = home_awareness.indicators(snapshot(findings, bluetooth, mesh, gps, gps_state="active"), page, 1000)
        self.assertEqual([row[:2] for row in result], [("WI-FI", 1), ("BT", 1), ("MESH", 1), ("GPS", "3D")])
        stale = home_awareness.indicators(snapshot(findings, gps_state="waiting", now=1), page, 1000)
        self.assertEqual([row[:2] for row in stale], [("GPS", "NO FIX")])
