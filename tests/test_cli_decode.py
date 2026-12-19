"""The --decode CLI: argument parsing, text/JSON formatting, kind dispatch, and the fail-closed and
missing-tool paths, all with the radio backend faked. No dongle, no Qt, no external tools are touched."""
import json

import pytest

from ops_agent import cli_decode as cd


# --- argument parsing ---------------------------------------------------------------------------------

def test_parse_defaults():
    kind, seconds, as_json = cd.parse_args(["ais"])
    assert kind == "ais"
    assert seconds == cd.DEFAULT_SECONDS
    assert as_json is False


def test_parse_seconds_and_json_any_order():
    assert cd.parse_args(["--json", "ais", "--seconds", "5"]) == ("ais", 5, True)
    assert cd.parse_args(["ais", "--seconds=7"]) == ("ais", 7, False)


def test_default_seconds_is_finite():
    assert cd.MIN_SECONDS <= cd.DEFAULT_SECONDS <= cd.MAX_SECONDS


def test_missing_kind_is_usage_error():
    with pytest.raises(cd.DecodeError) as e:
        cd.parse_args(["--json"])
    assert e.value.code == cd.EXIT_USAGE


def test_unknown_kind_is_usage_error():
    with pytest.raises(cd.DecodeError) as e:
        cd.parse_args(["frobnicate"])
    assert e.value.code == cd.EXIT_USAGE


def test_bad_seconds_rejected():
    for bad in ["0", "-1", "nonsense", str(cd.MAX_SECONDS + 1)]:
        with pytest.raises(cd.DecodeError) as e:
            cd.parse_args(["ais", "--seconds", bad])
        assert e.value.code == cd.EXIT_USAGE


def test_seconds_without_value_rejected():
    with pytest.raises(cd.DecodeError) as e:
        cd.parse_args(["ais", "--seconds"])
    assert e.value.code == cd.EXIT_USAGE


def test_unknown_flag_rejected():
    with pytest.raises(cd.DecodeError) as e:
        cd.parse_args(["ais", "--loud"])
    assert e.value.code == cd.EXIT_USAGE


def test_every_kind_parses():
    for kind in cd.KINDS:
        assert cd.parse_args([kind])[0] == kind


# --- formatting ---------------------------------------------------------------------------------------

def test_format_json_is_a_list():
    out = cd.format_output("ais", [{"mmsi": 123, "lat": 50.1}], as_json=True)
    assert json.loads(out) == [{"mmsi": 123, "lat": 50.1}]


def test_format_json_empty_is_empty_list():
    assert json.loads(cd.format_output("ais", [], as_json=True)) == []


def test_format_text_one_line_each_skips_blanks():
    out = cd.format_output("ais", [{"mmsi": 123, "name": None, "lat": 50.1, "tags": []}], as_json=False)
    assert "mmsi=123" in out
    assert "lat=50.1" in out
    assert "name=" not in out and "tags=" not in out


def test_format_text_empty_message():
    assert "No ais readings" in cd.format_output("ais", [], as_json=False)


def test_format_json_handles_non_serialisable():
    class Odd:
        def __str__(self):
            return "odd"
    out = cd.format_output("sensors", [{"v": Odd()}], as_json=True)
    assert "odd" in out


# --- outcome classification ---------------------------------------------------------------------------

def test_runner_outcome_ok_is_quiet():
    cd._runner_outcome(True, "Listening")


def test_runner_outcome_busy_fails_closed():
    with pytest.raises(cd.DecodeError) as e:
        cd._runner_outcome(False, "Busy: another sensor screen has the dongle")
    assert e.value.code == cd.EXIT_BUSY


def test_runner_outcome_missing_tool():
    with pytest.raises(cd.DecodeError) as e:
        cd._runner_outcome(False, "rtl_433 not found (apt install rtl-433)")
    assert e.value.code == cd.EXIT_MISSING_TOOL


def test_runner_outcome_other_error():
    with pytest.raises(cd.DecodeError) as e:
        cd._runner_outcome(False, "the tuner fell over")
    assert e.value.code == cd.EXIT_ERROR


# --- dispatch through main, with the driver faked --------------------------------------------------------

def test_main_dispatches_to_kind_and_prints_json(monkeypatch, capsys):
    seen = {}

    def fake(seconds, as_json):
        seen["seconds"] = seconds
        seen["as_json"] = as_json
        return [{"mmsi": 42}]

    monkeypatch.setitem(cd.KINDS, "ais", cd.Kind("faked", fake))
    rc = cd.main(["ais", "--seconds", "3", "--json"])
    assert rc == cd.EXIT_OK
    assert seen == {"seconds": 3, "as_json": True}
    assert json.loads(capsys.readouterr().out) == [{"mmsi": 42}]


def test_main_reports_busy_without_traceback(monkeypatch, capsys):
    def busy(seconds, as_json):
        raise cd.DecodeError("Busy: another SDR screen has the dongle", cd.EXIT_BUSY)

    monkeypatch.setitem(cd.KINDS, "vor", cd.Kind("faked", busy))
    rc = cd.main(["vor"])
    assert rc == cd.EXIT_BUSY
    err = capsys.readouterr().err
    assert "Busy" in err
    assert "Traceback" not in err


def test_main_reports_missing_tool_plainly(monkeypatch, capsys):
    def missing(seconds, as_json):
        raise cd.DecodeError("rtl_fm not found (apt install rtl-sdr)", cd.EXIT_MISSING_TOOL)

    monkeypatch.setitem(cd.KINDS, "morse", cd.Kind("faked", missing))
    rc = cd.main(["morse"])
    assert rc == cd.EXIT_MISSING_TOOL
    assert "not found" in capsys.readouterr().err


def test_main_usage_error_for_unknown_kind(capsys):
    rc = cd.main(["nope"])
    assert rc == cd.EXIT_USAGE
    assert "unknown kind" in capsys.readouterr().err


# --- the collect window stops on its own --------------------------------------------------------------

def test_collect_window_is_finite():
    ticks = []
    fake_now = [0.0]

    def now():
        return fake_now[0]

    def sleep(dt):
        fake_now[0] += max(dt, 0.001)
        ticks.append(dt)

    list(cd._collect_window(2, poll=0.5, sleep=sleep, now=now))
    assert ticks  # it ran
    assert fake_now[0] >= 2  # and it reached the deadline


# Cross-command CLI contracts, exercised without starting any backend.
from ops_agent import cli_geo, cli_link, cli_sdr, cli_sense, cli_tx


CLI_COMMANDS = [
    (cd.main, ["ais"]),
    (cli_sdr.main, ["--record"]),
    (cli_sdr.main, ["--calibrate"]),
    (cli_sdr.main, ["--fm"]),
    (cli_geo.main, ["--satpasses"]),
    (cli_geo.main, ["--tiles", "download"]),
    (cli_geo.main, ["--gps-time"]),
    (cli_link.main, ["--webaccess", "start"]),
    (cli_link.main, ["--mqtt", "set"]),
    (cli_link.main, ["--meshcore", "engine"]),
    (cli_sense.main, ["--csi", "run"]),
    (cli_sense.main, ["--traffic"]),
    (cli_sense.main, ["--ble-adv"]),
    (cli_sense.main, ["--remote-id"]),
    (cli_sense.main, ["--wardrive"]),
    (cli_sense.main, ["--flock"]),
] + [(cli_tx.main, [mode]) for mode in cli_tx.MODES]


@pytest.mark.parametrize("main,args", CLI_COMMANDS)
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_each_command_help(main, args, flag, capsys):
    assert main(args + [flag]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out.startswith("Usage: aiov2_ctl ")
    assert "Options:" in captured.out
    assert "-h, --help" in captured.out
    assert "--json" in captured.out
    assert "\u2013" not in captured.out and "\u2014" not in captured.out


@pytest.mark.parametrize("main,args", CLI_COMMANDS)
def test_each_command_argument_error(main, args, capsys):
    assert main(args + ["--bad-option"]) == 2
    captured = capsys.readouterr()
    error = captured.err or captured.out
    assert error.startswith("Error: ")
    assert "see --help for usage" in error
    assert len(error.splitlines()) == 1


def test_duration_equals_form_across_commands():
    assert cd.parse_args(["ais", "--seconds=7", "--json"]) == ("ais", 7, True)
    assert cli_sdr.parse_fm(["--mhz", "98", "--seconds=7.5", "--json"])["seconds"] == 7.5
    assert cli_sense.parse_capture(["--seconds=7", "--json"]) == {"seconds": 7, "json": True}
    opts = cli_tx.parse_fm(["--mhz", "145.5", "--target", "G0ABC", "--seconds=7.5", "--json"])
    assert opts["seconds"] == 7.5 and opts["json"] and opts["dry_run"]
