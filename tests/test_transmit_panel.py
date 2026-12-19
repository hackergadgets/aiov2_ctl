"""The Transmit screen's pure gating helpers: that the callsign rail follows the ACTUAL frequency entered (not
the nominal mode) and that the RDS band rail reuses the backend's own 88.1 to 107.9 MHz check. No Qt is built
here; only the pure helpers are exercised."""
import unittest

from ops_agent import rdstx
from ops_gui import transmit_panel as tp


class CallsignRailFollowsFrequency(unittest.TestCase):
    def test_ism_mode_on_a_ham_frequency_needs_a_callsign(self):
        # Selective call is a nominally non-ham mode, but typed onto a 2 m amateur frequency it is a ham
        # transmission, and txguard will demand a callsign. The rail must agree.
        selcall = tp.MODE_BY_KEY["selcall"]
        ok, _ = tp.callsign_state(145.0, "")
        self.assertFalse(ok)
        ok2, _ = tp.callsign_state(145.0, "M0ABC")
        self.assertTrue(ok2)
        # the mode object is unused by callsign_state now, kept here to show selcall is not inherently ham
        self.assertFalse(selcall.ham)

    def test_ism_frequency_needs_no_callsign(self):
        ok, _ = tp.callsign_state(433.92, "")
        self.assertTrue(ok)

    def test_fm_frequency_is_not_a_ham_frequency(self):
        ok, _ = tp.callsign_state(98.1, "")
        self.assertTrue(ok)


class RdsBandRailMatchesBackend(unittest.TestCase):
    def test_between_the_edges_is_refused_like_the_backend(self):
        rds_mode = tp.MODE_BY_KEY["rds"]
        # 88.05 is inside 88.0 to 108.0 but outside the backend's carrier range 88.1 to 107.9, so the backend
        # refuses it; the rail must refuse it too.
        with self.assertRaises(rdstx.Refused):
            rdstx.check_fm_band(88.05)
        ok, _ = tp.band_state(rds_mode, 88.05)
        self.assertFalse(ok)

    def test_a_real_fm_channel_passes(self):
        rds_mode = tp.MODE_BY_KEY["rds"]
        ok, _ = tp.band_state(rds_mode, 98.1)
        self.assertTrue(ok)
        self.assertEqual(rdstx.check_fm_band(98.1), 98.1)


class SetupHelpers(unittest.TestCase):
    def test_device_suggestions_use_the_soapy_tx_path(self):
        devices = tp.transmit_devices()
        self.assertEqual([name for name, _, _ in devices],
                         ["LimeSDR Micro", "LimeSDR Mini 2.0", "LimeSDR USB"])
        for _, url, detail in devices:
            self.assertTrue(url.startswith("https://limemicro.com/"))
            self.assertTrue(detail)

    def test_setup_state(self):
        self.assertIn("Connect a TX-capable", tp.setup_state_text([], "", False))
        radio = [{"label": "stand-in"}]
        self.assertIn("callsign", tp.setup_state_text(radio, "", False))
        self.assertIn("callsign", tp.setup_state_text(radio, "INVALID CALL", True))
        self.assertIn("Allow sending", tp.setup_state_text(radio, "M0ABC", False))
        self.assertIn("Sending enabled", tp.setup_state_text(radio, "M0ABC", True))


if __name__ == "__main__":
    unittest.main()
