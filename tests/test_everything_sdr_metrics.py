import json
import unittest

from ops_agent.sdr import SDR
from ops_gui import everything, sdr_panel, walkmap


class EverythingSDRTests(unittest.TestCase):
    def test_measurement_requires_current_input_and_does_not_change_picker(self):
        engine = SDR()
        engine.active = True
        engine.panadapter_fd = object()
        engine.center_mhz = engine.spectrum_center_mhz = engine.freq_mhz = 98
        engine.station_candidates = ["picker"]
        spectrum = [-42.5] * 256
        spectrum[150] = -10
        engine.spectrum, engine.peaks = spectrum, [150]
        frames = sdr_panel.SpectrumFrames()
        frames.bind(engine.panadapter_fd, [])
        frames.received(10)
        frames.accept(engine.panadapter_fd, spectrum)
        self.assertEqual(sdr_panel.receive_metrics(engine, frames, 11),
                         {"mhz": 98, "noise_db": -42.5, "stations": 1})
        self.assertEqual(engine.station_candidates, ["picker"])
        self.assertEqual(sdr_panel.receive_metrics(engine, frames, 12), {})
        engine.pending_freq = 99
        self.assertEqual(sdr_panel.receive_metrics(engine, frames, 11), {})
        engine.pending_freq, engine.peaks = None, []
        spectrum[150] = -42.5                   # broadcast FM is read from the spectrum, channel by channel
        self.assertEqual(sdr_panel.receive_metrics(engine, frames, 11)["stations"], 0)
        engine.panadapter_fd = object()
        self.assertEqual(sdr_panel.receive_metrics(engine, frames, 11), {})

    def test_readings_chart_and_exports_preserve_zero_and_only_map_a_real_fix(self):
        now = 1750000000
        sample = everything.build_sample(now, {"sdr"}, sdr_mhz=98,
                                         sdr_metrics={"mhz": 98.7, "noise_db": -42.5, "stations": 0})
        self.assertIn("-42.5 dB", everything.readout(sample))
        self.assertIn("station candidates 0", everything.readout(sample))
        self.assertEqual(walkmap.track_of([sample]), [])
        old = everything.build_sample(now + 1, {"sdr"}, sdr_mhz=98)
        session = everything.Session()
        session.add({**sample, "lat": 52, "lon": -1})
        session.add({**old, "lat": 52.1, "lon": -1})
        self.assertEqual(everything.series(session, "sdr.stations"), [(now, 0), (now + 1, None)])
        self.assertIn("sdr.noise_db,sdr.stations", everything.csv_text(session))
        track = walkmap.track_of(session.samples)
        self.assertIn("-42.5 dB relative", walkmap.sdr_point_text(track[0]))
        self.assertNotIn("sdr", track[1])
        geojson = json.loads(walkmap.geojson_text(track, []))
        self.assertEqual(geojson["features"][1]["properties"]["stations"], 0)
        self.assertIn("0 station candidates", walkmap.gpx_text(track, []))
