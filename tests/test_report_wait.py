"""The report page's waiting text (ops_gui/reports.py). The health check inside the report takes about half a
minute, and a button that only said "Preparing..." looked frozen."""
import unittest

from ops_gui import reports


class WaitingTests(unittest.TestCase):
    def test_the_button_counts_the_seconds(self):
        self.assertEqual(reports.preparing_text(0), "Preparing... 0 s")
        self.assertEqual(reports.preparing_text(12.9), "Preparing... 12 s")
        self.assertEqual(reports.preparing_text(-3), "Preparing... 0 s")

    def test_the_note_says_how_long_it_usually_takes(self):
        self.assertIn("about 30 seconds", reports.preparing_note(5))
        self.assertIn("health check", reports.preparing_note(5))

    def test_a_long_wait_is_owned_up_to(self):
        late = reports.preparing_note(reports.PREPARE_USUAL_S * 2 + 1)
        self.assertIn("longer than usual", late)
        self.assertIn("gives up by itself", late)


if __name__ == "__main__":
    unittest.main()
