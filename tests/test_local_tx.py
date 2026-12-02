import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from ops_agent.lora import LoRa
from ops_gui import ghost_tools, local_tx, radio_snapshot


class LocalTransmissionsTests(unittest.TestCase):
    def test_only_wifi_counters_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, has_radio in (("wlan0", True), ("eth0", False), ("wlan1", True)):
                interface = root / name
                (interface / "statistics").mkdir(parents=True)
                if has_radio:
                    (interface / "wireless").mkdir()
                (interface / "statistics" / "tx_packets").write_text("invalid" if name == "wlan1" else "14")
            self.assertEqual(local_tx.wifi_packets(root), {"wlan0": 14})

    def test_new_and_reset_interfaces_do_not_look_like_transmissions(self):
        observer = local_tx.WifiTransmissions()
        self.assertIsNone(observer.observe(10, {"wlan0": 5}))
        self.assertIsNone(observer.observe(11, {"wlan0": 2, "wlan1": 15}))
        self.assertEqual(observer.observe(12, {"wlan1": 16}), (11, 12))
        self.assertIsNone(observer.observe(60, {"wlan1": 100}))

    def test_snapshot_and_recording_preserve_recent_context_without_identifiers(self):
        mesh = LoRa()
        mesh.last_tx_ok, mesh.last_tx_time = True, 100
        sdr = SimpleNamespace(freq_mhz=98.7, spectrum=[-80, -70], last_fft_success_time=101)
        win = SimpleNamespace(pages={"SDR": SimpleNamespace(sdr=sdr)}, mesh_hub=SimpleNamespace(engine=mesh))
        reading = radio_snapshot.capture(win, wall_now=102, wifi_tx_interval=(100, 102))
        self.assertEqual(reading["sdr"]["data"]["local_tx"], ("mesh", "wifi"))
        static = ghost_tools.static(radio_snapshot.ghost_sources(reading)["sdr"], ghost_tools.new_memory())
        self.assertIn("Local LoRa and Wi-Fi traffic nearby.", static["short"])
        self.assertIn("sent LoRa and Wi-Fi traffic near this reading", static["really"])
        self.assertEqual(ghost_tools.for_session(static)["data"]["local_tx"], ["mesh", "wifi"])
        static["data"]["local_tx"] = ["mesh", "unrecognised interface"]
        self.assertEqual(ghost_tools.for_session(static)["data"]["local_tx"], ["mesh"])

    def test_stale_or_failed_transmission_is_omitted(self):
        mesh = LoRa()
        mesh.last_tx_ok, mesh.last_tx_time = False, 101
        sdr = SimpleNamespace(freq_mhz=98.7, spectrum=[-80, -70], last_fft_success_time=102)
        win = SimpleNamespace(pages={"SDR": SimpleNamespace(sdr=sdr)}, mesh_hub=SimpleNamespace(engine=mesh))
        reading = radio_snapshot.capture(win, wall_now=103, wifi_tx_interval=(95, 98))
        self.assertEqual(reading["sdr"]["data"]["local_tx"], ())
