"""The hardware clock controls in the GPS tab (#529): they only ask the controller, and say plainly what came back."""
import inspect
from types import SimpleNamespace

from ops_gui import gps_panel as g

RTC_OK = """aiov2_ctl hardware clock (read only)
------------------------------------
System time: 2026-12-21 21:40:00 UTC (synchronised)
OK    rtc0 (rtc-pcf85063) agrees with system time to within 1 s.
------------------------------------
Set it from system time: sudo aiov2_ctl --sync-rtc    From GPS: sudo aiov2_ctl --rtc-from-gps
"""


def test_readout_keeps_only_the_findings():
    assert g.clock_readout(0, RTC_OK) == "Hardware clock: rtc0 (rtc-pcf85063) agrees with system time to within 1 s."
    two = "WARN  rtc0 is 3 h behind.\nINFO  The backup battery may be flat.\n"
    assert g.clock_readout(1, two) == "Hardware clock: rtc0 is 3 h behind. The backup battery may be flat."


def test_readout_says_so_when_nothing_could_be_read():
    assert g.clock_readout(1, "") == "Hardware clock: could not be read."
    assert g.clock_readout(127, "aiov2_ctl: command not found") == "Hardware clock: could not be read."
    assert g.clock_readout(0, None) == "Hardware clock: could not be read."


def test_set_result_reports_success_with_the_controllers_last_line():
    assert g.clock_set_result(0, "GPS time: x\nHardware clock set and read back.\n") == (
        "Hardware clock: Hardware clock set and read back.")
    assert g.clock_set_result(0, "") == "Hardware clock: set from GPS."


def test_set_result_never_claims_a_change_on_failure():
    out = g.clock_set_result(1, "No GPS fix yet, so there is no GPS time to use. Nothing was changed.\n")
    assert out.startswith("Hardware clock not changed: ") and "No GPS fix" in out
    assert g.clock_set_result(1, "") == "Hardware clock not changed: the command did not run."


def test_set_result_points_to_a_terminal_when_sudo_wants_a_password():
    assert g.clock_set_result(1, "sudo: a password is required\n") == g.CLOCK_NEEDS_TERMINAL
    assert g.clock_set_result(1, "sudo: a terminal is required to read the password") == g.CLOCK_NEEDS_TERMINAL
    assert "sudo aiov2_ctl --rtc-from-gps" in g.CLOCK_NEEDS_TERMINAL


def test_clock_run_returns_code_and_both_streams():
    seen = []

    def run(args, **kw):
        seen.append((args, kw))
        return SimpleNamespace(returncode=3, stdout="out\n", stderr="err\n")
    assert g.clock_run(("a", "b"), run) == (3, "out\nerr\n")
    assert seen[0][0] == ["a", "b"] and seen[0][1]["timeout"] == 90


def test_the_card_asks_first_and_only_ever_runs_the_two_controller_commands():
    source = inspect.getsource(g)
    assert '[CLOCK_CONTROLLER, "--rtc"]' in source
    assert '["sudo", "-n", CLOCK_CONTROLLER, "--rtc-from-gps", "--yes"]' in source
    ask = source.index("dialogs.confirm(self, CLOCK_SET_QUESTION")
    assert ask < source.index('"--rtc-from-gps", "--yes"]')
    for word in ("hwclock", "settimeofday", "--sync-rtc\"", "timedatectl"):
        assert word not in source
    assert "system clock is not changed" in g.CLOCK_SET_QUESTION
