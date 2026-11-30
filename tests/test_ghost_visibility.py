"""The Ghost tab stops its one-second reading while it is hidden, unless a recording or a running playback
still needs it, and starts a fresh baseline on return. Plain logic and a look at build()'s wiring: no display."""
import inspect
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ops_gui import ghost  # noqa: E402


class ShouldSampleTests(unittest.TestCase):
    def test_a_shown_tab_always_reads(self):
        self.assertTrue(ghost.should_sample(True))
        self.assertTrue(ghost.should_sample(True, recording=True))
        self.assertTrue(ghost.should_sample(True, playing=True))

    def test_a_hidden_idle_tab_stops(self):
        self.assertFalse(ghost.should_sample(False))
        self.assertFalse(ghost.should_sample(False, recording=False, playing=False))

    def test_a_hidden_tab_keeps_reading_while_a_recording_runs(self):
        self.assertTrue(ghost.should_sample(False, recording=True))

    def test_a_hidden_tab_keeps_reading_while_a_playback_runs(self):
        self.assertTrue(ghost.should_sample(False, playing=True))

    def test_a_hidden_paused_playback_stops(self):
        self.assertFalse(ghost.should_sample(False, recording=False, playing=False))


class BuildWiringTests(unittest.TestCase):
    """build() is Qt, so (as the other Ghost tests do) assert its source wires the gate the plain helper
    describes, rather than driving a screen."""
    def setUp(self):
        self.src = inspect.getsource(ghost.build)

    def test_the_gate_uses_the_plain_helper(self):
        self.assertIn("should_sample(page.isVisible()", self.src)

    def test_hiding_the_tab_pauses_and_showing_it_resumes(self):
        self.assertIn("def hideEvent", self.src)
        self.assertIn("pause_sampling()", self.src)
        self.assertIn("resume_sampling()", self.src)

    def test_a_running_job_keeps_the_reading_while_hidden(self):
        self.assertIn('st["rec"] is not None, replaying() and st["playing"]', self.src)

    def test_pausing_only_stops_when_nothing_needs_it(self):
        self.assertIn("if timer.isActive() and not sampling_wanted():", self.src)
        self.assertIn("timer.stop()", self.src)

    def test_resuming_starts_a_fresh_baseline(self):
        self.assertIn('st["history"], st["radar_prev"] = [], None', self.src)

    def test_a_job_ending_while_hidden_still_stops_the_reading(self):
        self.assertIn("refresh()\n        pause_sampling()", self.src)


if __name__ == "__main__":
    unittest.main()
