import json
import unittest

from ops_gui import everything, recovery_bundle, walkmap


class MeshMapTests(unittest.TestCase):
    def test_self_reported_positions_are_validated_and_aged_from_fix_time(self):
        snapshot = {"self_id": "!aa", "node_info": {
            "!aa": {"position": {"latitude": 52, "longitude": -1}},
            "!bb": {"user": {"longName": "Peer"}, "position": {"latitude": 51, "longitude": -2, "time": 100},
                    "lastHeard": 160},
            "!cc": {"position": {"latitude": 53, "longitude": -1}, "lastHeard": 159},
            "!dd": {"position": {"latitude": 121, "longitude": -1}},
        }}
        positions = walkmap.mesh_positions(snapshot, 160)
        sample = everything.build_sample(160, {"mesh"}, mesh_nodes=4, mesh_positions=positions)
        rows = walkmap.mesh_marks([sample])
        by_id = {row["addr"]: row for row in rows}
        self.assertEqual(set(by_id), {"!bb", "!cc"})
        self.assertIn("1m", walkmap.mark_text(by_id["!bb"]))
        self.assertIn("fix age unknown", walkmap.mark_text(by_id["!cc"]))
        self.assertIn("reported by the mesh node itself", walkmap.mark_text(by_id["!bb"]))
        self.assertIn("self-reported", str(walkmap.legend_lines(mesh=True)))

    def test_peer_report_exports_without_local_track_and_is_not_a_wifi_capture(self):
        sample = {"ts": 160, "mesh": {"positions": [{"addr": "peer", "lat": 52, "lon": -1, "fix_time": 140}]}}
        rows = walkmap.mesh_marks([sample])
        self.assertEqual(walkmap.track_of([sample]), [])
        geo = json.loads(walkmap.geojson_text([], rows))["features"][0]
        self.assertEqual(geo["properties"]["kind"], "mesh_position")
        self.assertIn("<type>Mesh node</type>", walkmap.gpx_text([], rows))
        self.assertIsNone(recovery_bundle.observation(rows[0]))
