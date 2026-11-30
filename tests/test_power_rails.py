"""
Tests for bounded, honest rail commands in ops_agent/power.py.

A rail command must time out rather than hang, must not block on a password
prompt, must reject an unknown feature, and must read the rail back before
reporting success - saying "unknown" when the state cannot be read rather
than guessing.

    python3 -m unittest discover -s tests
"""
import os
import subprocess
import sys
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

from ops_agent import power  # noqa: E402


def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        args=["sudo", "-n", "aiov2_ctl"], returncode=returncode,
        stdout=stdout, stderr=stderr,
    )


class ValidationTests(unittest.TestCase):
    def test_unknown_feature_is_rejected_without_running_anything(self):
        with mock.patch("ops_agent.power.subprocess.run") as run:
            result = power.set_feature("ROCKET", True)
        run.assert_not_called()
        self.assertFalse(result.ok)
        self.assertIsNone(result.state)
        self.assertIn("unknown feature", result.detail)

    def test_feature_name_is_case_insensitive(self):
        self.assertTrue(power.valid_feature("lora"))
        self.assertTrue(power.valid_feature("GPS"))
        self.assertFalse(power.valid_feature(None))
        self.assertFalse(power.valid_feature("nope"))


class CommandShapeTests(unittest.TestCase):
    def test_command_is_non_interactive_and_bounded(self):
        with mock.patch("ops_agent.power.subprocess.run", return_value=_completed()) as run, \
                mock.patch("ops_agent.power.read_rail", return_value=True):
            power.set_feature("LORA", True)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["sudo", "-n", "aiov2_ctl", "LORA", "on"])
        self.assertEqual(kwargs["timeout"], power.RAIL_TIMEOUT)
        self.assertEqual(kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(kwargs["stderr"], subprocess.PIPE)


class HonestReportingTests(unittest.TestCase):
    def test_success_is_confirmed_by_reading_the_rail_back(self):
        with mock.patch("ops_agent.power.subprocess.run", return_value=_completed()), \
                mock.patch("ops_agent.power.read_rail", side_effect=[False, True]):
            result = power.set_feature("GPS", True)
        self.assertTrue(result.ok)
        self.assertTrue(result.state)
        self.assertTrue(result.changed)
        self.assertTrue(bool(result))

    def test_rail_that_did_not_move_is_not_reported_as_success(self):
        # Command exits 0 but the rail stayed off.
        with mock.patch("ops_agent.power.subprocess.run", return_value=_completed()), \
                mock.patch("ops_agent.power.read_rail", side_effect=[False, False]):
            result = power.set_feature("GPS", True)
        self.assertFalse(result.ok)
        self.assertFalse(result.state)
        self.assertIn("still off", result.detail)

    def test_unreadable_state_is_unknown_not_a_guess(self):
        with mock.patch("ops_agent.power.subprocess.run", return_value=_completed()), \
                mock.patch("ops_agent.power.read_rail", return_value=None):
            result = power.set_feature("USB", True)
        self.assertFalse(result.ok)
        self.assertIsNone(result.state)
        self.assertIn("could not be read", result.detail)

    def test_non_zero_exit_carries_stderr_and_fails(self):
        with mock.patch("ops_agent.power.subprocess.run",
                        return_value=_completed(returncode=1, stderr="a password is required\n")), \
                mock.patch("ops_agent.power.read_rail", return_value=False):
            result = power.set_feature("SDR", True)
        self.assertFalse(result.ok)
        self.assertIn("password is required", result.detail)

    def test_timeout_fails_honestly(self):
        with mock.patch("ops_agent.power.subprocess.run",
                        side_effect=subprocess.TimeoutExpired(cmd="aiov2_ctl", timeout=power.RAIL_TIMEOUT)), \
                mock.patch("ops_agent.power.read_rail", return_value=True):
            result = power.set_feature("SDR", False)
        self.assertFalse(result.ok)
        self.assertIn("timed out", result.detail)


class WrapperTests(unittest.TestCase):
    def test_enable_and_disable_delegate_to_set_feature(self):
        with mock.patch("ops_agent.power.set_feature") as sf:
            power.enable_feature("GPS")
            power.disable_feature("GPS")
        self.assertEqual(sf.call_args_list,
                         [mock.call("GPS", True), mock.call("GPS", False)])


class ReadRailTests(unittest.TestCase):
    def test_read_rail_returns_none_for_unknown_feature(self):
        self.assertIsNone(power.read_rail("ROCKET"))

    def test_read_rail_returns_none_when_status_is_empty(self):
        with mock.patch("ops_agent.power.get_aio_status", return_value={}):
            self.assertIsNone(power.read_rail("GPS"))

    def test_read_rail_reflects_status(self):
        with mock.patch("ops_agent.power.get_aio_status", return_value={"GPS": True}):
            self.assertTrue(power.read_rail("GPS"))


if __name__ == "__main__":
    unittest.main()
