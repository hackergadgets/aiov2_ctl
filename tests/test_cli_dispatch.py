"""
Dispatch tests for the radio CLI flags wired into aiov2_ctl.main().

Each new flag must be recognised by main() and routed to the matching
ops_agent CLI handler module, with the correct argv slice. The handler is
replaced by a stub via _ops_agent_module, so no backend, dongle, Qt or
external tool is touched. --help must list the new commands.
"""
import os
import sys
import types
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import aiov2_ctl as a  # noqa: E402


# Which handler module each flag routes to, and the argv slice its main() gets.
# argv[0] of the slice is shown relative to the full command line below.
EXPECTED_MODULE = {
    "--decode": "cli_decode",
    "--transmit": "cli_tx",
    "--record": "cli_sdr",
    "--calibrate": "cli_sdr",
    "--fm": "cli_sdr",
    "--receivers": "cli_receivers",
    "--satpasses": "cli_geo",
    "--tiles": "cli_geo",
    "--gps-time": "cli_geo",
    "--webaccess": "cli_link",
    "--mqtt": "cli_link",
    "--meshcore": "cli_link",
    "--csi": "cli_sense",
    "--wardrive": "cli_sense",
    "--traffic": "cli_sense",
    "--ble-adv": "cli_sense",
    "--remote-id": "cli_sense",
    "--flock": "cli_sense",
    "--lorawan": "cli_lorawan",
}

# cli_decode and cli_tx take argv[2:] (the mode is a separate word); the
# others take argv[1:] (the flag itself is the mode selector).
SLICE_FROM_2 = {"--decode", "--transmit"}


def _run_main(argv):
    """Run main() with a stubbed _ops_agent_module; return (module_name, argv_passed)."""
    seen = {}

    def fake_module(name):
        mod = types.ModuleType("ops_agent." + name)

        def _main(argv_in):
            seen["name"] = name
            seen["argv"] = list(argv_in)
            return 0

        mod.main = _main
        return mod

    with mock.patch.object(a, "_ops_agent_module", side_effect=fake_module), \
            mock.patch.object(a, "apply_configured_resistance", lambda: None), \
            mock.patch.object(a, "unfinished_notice_for", lambda *x, **k: None), \
            mock.patch.object(sys, "argv", ["aiov2_ctl"] + argv):
        with self_exit_guard() as code:
            a.main()
    seen["exit"] = code.value
    return seen


class _Code:
    value = None


class self_exit_guard:
    def __enter__(self):
        self._c = _Code()
        return self._c

    def __exit__(self, exc_type, exc, tb):
        if exc_type is SystemExit:
            self._c.value = exc.code
            return True
        return False


class DispatchTests(unittest.TestCase):
    def test_each_flag_routes_to_its_handler(self):
        for flag, module in EXPECTED_MODULE.items():
            with self.subTest(flag=flag):
                seen = _run_main([flag, "status", "--json"])
                self.assertEqual(seen.get("name"), module,
                                 f"{flag} should route to {module}")
                if flag in SLICE_FROM_2:
                    self.assertEqual(seen["argv"], ["status", "--json"])
                else:
                    self.assertEqual(seen["argv"], [flag, "status", "--json"])
                self.assertEqual(seen["exit"], 0)

    def test_missing_checkout_is_a_plain_message(self):
        with mock.patch.object(a, "_ops_agent_module", lambda name: None), \
                mock.patch.object(a, "apply_configured_resistance", lambda: None), \
                mock.patch.object(a, "unfinished_notice_for", lambda *x, **k: None), \
                mock.patch.object(sys, "argv", ["aiov2_ctl", "--decode", "ais"]):
            with self.assertRaises(SystemExit) as cm:
                a.main()
            self.assertNotEqual(cm.exception.code, 0)

    def test_help_lists_the_new_commands(self):
        for flag in EXPECTED_MODULE:
            self.assertIn(flag, a.HELP_TEXT, f"--help should mention {flag}")

    def test_help_has_no_em_or_en_dashes_in_new_lines(self):
        for line in a.HELP_TEXT.splitlines():
            if any(f in line for f in EXPECTED_MODULE):
                self.assertNotIn("—", line)
                self.assertNotIn("–", line)


if __name__ == "__main__":
    unittest.main()
