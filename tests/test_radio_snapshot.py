import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from ops_agent.lora import LoRa
from ops_gui import radio_snapshot


class RadioSnapshotTests(unittest.TestCase):
    def test_only_held_readings_are_used_and_changes_do_not_escape(self):
        mesh = LoRa()
        mesh.active = True
        mesh.last_rx_time = 95
        mesh.node_info = {"!00000001": {"snr": 4.5}}
        mesh._update_deliveries_locked = Mock(side_effect=AssertionError("advanced deliveries"))
        gps = SimpleNamespace(connected=True, last_message_time=98)
        gps.read = Mock(side_effect=AssertionError("polled GPS"))
        gps.has_live_fix = lambda _now: True
        gps.last_tpv = {"mode": 2, "lat": 53.4, "lon": -1.5}
        win = SimpleNamespace(
            snap={"rails": {"LORA": "on", "GPS": "on", "SDR": "off"}},
            res_held={"lora": "LoRa", "gps": "Ghost"},
            mesh_hub=SimpleNamespace(engine=mesh),
            gps_widget=SimpleNamespace(live=SimpleNamespace(gps=gps)),
        )

        reading = radio_snapshot.capture(win, wall_now=100, monotonic_now=10)

        self.assertEqual(reading["mesh"]["state"], "active")
        self.assertEqual(reading["mesh"]["age"], 5)
        self.assertEqual(reading["mesh"]["holder"], "LoRa")
        self.assertEqual(reading["gps"]["holder"], "Ghost")
        self.assertEqual(reading["gps"]["data"]["fix"]["mode"], 2)
        self.assertEqual(reading["gps"]["age"], 2)
        self.assertEqual(reading["sdr"]["reason"], "Power rail is off")
        self.assertIsNone(reading["sdr"]["age"])
        reading["mesh"]["data"]["node_info"]["!00000001"]["snr"] = 0
        reading["gps"]["data"]["fix"]["mode"] = 1
        self.assertEqual(mesh.node_info["!00000001"]["snr"], 4.5)
        self.assertEqual(gps.last_tpv["mode"], 2)
        mesh._update_deliveries_locked.assert_not_called()
        gps.read.assert_not_called()

    def test_gps_rail_and_age_gate_cached_fix_without_polling(self):
        held = SimpleNamespace(tpv={"mode": 3, "lat": 53.4, "lon": -1.5}, got_at=10)
        held.poll = Mock(side_effect=AssertionError("polled position"))
        win = SimpleNamespace(snap={"rails": {"GPS": "on"}}, position=held)

        fresh = radio_snapshot.capture(win, monotonic_now=12, include=("gps",))
        stale = radio_snapshot.capture(win, monotonic_now=100, include=("gps",))
        win.snap["rails"]["GPS"] = "off"
        off = radio_snapshot.capture(win, monotonic_now=12, include=("gps",))

        self.assertEqual(fresh["gps"]["data"]["fix"]["mode"], 3)
        self.assertIsNone(stale["gps"]["data"]["fix"])
        self.assertIsNone(off["gps"]["data"]["fix"])
        held.poll.assert_not_called()

    def test_home_summary_does_not_copy_mesh_nodes_or_read_fft_bins(self):
        mesh = LoRa()
        mesh.node_info = {"!00000001": {"snr": 4.5}}
        mesh.recent_alerts = [{"kind": "proximity"}]
        class Receiver:
            freq_mhz = 99.4

            @property
            def spectrum(self):
                raise AssertionError("Home does not need spectrum bins")

        win = SimpleNamespace(mesh_hub=SimpleNamespace(engine=mesh),
                              pages={"SDR": SimpleNamespace(sdr=Receiver())})
        reading = radio_snapshot.capture(win, include=("mesh", "sdr"), summary=True)
        self.assertEqual(reading["mesh"]["data"]["node_info"], {})
        self.assertEqual(reading["mesh"]["data"]["recent_alerts"], [{"kind": "proximity"}])
        self.assertEqual(reading["sdr"]["data"], {"mhz": 99.4, "floor": None})

    def test_retained_fft_is_not_reported_against_a_pending_tune(self):
        capture = object()
        engine = SimpleNamespace(panadapter_fd=capture, pending_freq=100.0, center_mhz=99.4,
                                 spectrum_center_mhz=99.4, spectrum=[-70, -65, -66], freq_mhz=99.4)
        frames = SimpleNamespace(current=True, capture=capture, label=lambda now: "")
        win = SimpleNamespace(pages={"SDR": SimpleNamespace(sdr=engine, frames=frames)})

        reading = radio_snapshot.capture(win, include=("sdr",))
        self.assertIsNone(reading["sdr"]["data"]["floor"])
        engine.pending_freq = None
        reading = radio_snapshot.capture(win, include=("sdr",))
        self.assertEqual(reading["sdr"]["data"]["floor"], -70)

    def test_invalid_receipt_times_and_missing_views_are_distinct_from_empty_views(self):
        bt = SimpleNamespace(last_snap={"t": 101, "devices": []})
        win = SimpleNamespace(pages={"Bluetooth": bt})
        reading = radio_snapshot.capture(win, wall_now=100)
        self.assertIsNone(reading["bt"]["age"])
        self.assertEqual(radio_snapshot.heard(reading), {"wifi": None, "bt": [], "mesh": None, "gps": None})


if __name__ == "__main__":
    unittest.main()
