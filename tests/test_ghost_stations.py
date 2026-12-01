import unittest
from unittest.mock import patch

from ops_agent.sdr import SDR
from ops_gui import ghost, ghost_tools as gt, sdr_panel


class GhostStationsTests(unittest.TestCase):
    def test_current_fm_fft_records_peak_once_per_pass_without_changing_picker(self):
        engine = SDR()
        engine.band_profile_name = "Airband"
        engine.center_mhz = engine.spectrum_center_mhz = 100.0
        engine.freq_mhz = 100.0
        engine.sample_rate = 2400000
        engine.spectrum = [-55.0] * 256
        engine.spectrum[149] = -29.0
        engine.peaks = [149]
        engine.station_candidates = ["keep picker"]
        engine.last_fft_success_time = 100
        state = gt.new_sweep(100, 100)
        found, pending = {}, {}
        with patch.object(sdr_panel, "group_stations", wraps=sdr_panel.group_stations) as groups:
            first = gt.capture_stations(engine, state, found, 1, 0, 100.1, pending)
            gt.capture_stations(engine, state, found, 2, first, 100.2, pending)
            groups.assert_called_once()
        self.assertEqual(gt.station_rows(found), [[100.2, 26.0, 1]])
        engine.last_fft_success_time = 101
        engine.spectrum[149] = -27.0
        gt.capture_stations(engine, state, found, 1, first, 101, pending)
        self.assertEqual(gt.station_rows(found), [[100.2, 28.0, 1]])
        engine.last_fft_success_time = 102
        gt.capture_stations(engine, state, found, 2, 101, 102, pending)
        self.assertEqual(gt.station_rows(found), [[100.2, 28.0, 2]])
        self.assertEqual(pending, {100.2: (102, 2)})
        self.assertEqual(engine.station_candidates, ["keep picker"])
        self.assertEqual(engine.band_profile_name, "Airband")

    def test_stale_wrong_window_and_non_candidate_frames_do_not_count(self):
        engine = SDR()
        engine.spectrum_center_mhz = 98
        engine.last_fft_success_time = 1
        engine.spectrum = [-50.0] * 256
        engine.peaks = []
        state = gt.new_sweep(98, 98)
        found = {}
        self.assertEqual(gt.capture_stations(engine, state, found, 1, 0, 4), 0)
        self.assertEqual(gt.capture_stations(engine, gt.new_sweep(97, 97), found, 1, 0, 1), 0)
        self.assertEqual(gt.capture_stations(engine, state, found, 1, 0, 1), 1)
        self.assertEqual(found, {})
        self.assertEqual(gt.hardware_needs(["stations"]), set())

    def test_stations_round_trip_even_when_the_tile_is_off(self):
        frame = ghost.make_frame({}, 110)
        text = ghost.session_line(frame, ghost.instruments([]), 100,
                                  stations=[[101.5, 13.2, 2], [400, 5, 1], [99, 5, True]])
        record = ghost._record_from_line(text)
        self.assertEqual(record["stations"], [[101.5, 13.2, 2]])
        self.assertNotIn("stations", [r["id"] for r in ghost.replay_readings(record)])
        reading = gt.stations_reading(record["stations"])
        self.assertIn("uncalibrated noise floor", reading["really"])
        self.assertEqual(gt.for_session(reading)["data"]["stations"], record["stations"])
        self.assertEqual(ghost.grid_toggle("N"), ("toggle", gt.IDS.index("stations")))
