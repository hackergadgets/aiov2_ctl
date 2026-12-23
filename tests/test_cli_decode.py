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


def test_track_store_unplaced_records_use_real_api():
    from ops_agent.maplayer import TrackStore
    store = TrackStore()
    store.update("ais:123", {"source": "ais", "name": "Vessel"})
    assert cd._track_rows(store)[0]["key"] == "ais:123"


def test_p25_keeps_lock_for_backend_sweep(monkeypatch):
    from ops_agent import police
    held = []
    class Lock:
        def _drop_lock(self):
            held.pop()
    class Kit:
        def snapshot(self):
            return {"installed": True, "p25": [{"key": "site", "name": "Site"}]}
        def site(self, key):
            return [851.5], "Site"
    def claim():
        held.append(True)
        return Lock()
    def sweep(freqs, **kwargs):
        assert held and freqs == [851.5]
        return {851.5: 15}
    monkeypatch.setattr(cd, "_require_tool", lambda *args: None)
    monkeypatch.setattr(cd, "_acquire_dongle", claim)
    monkeypatch.setattr(police, "Police", Kit)
    monkeypatch.setattr(police, "run_check", sweep)
    assert cd.drive_p25(2, True)[0]["heard_db"] == 15
    assert not held


def test_tetra_capture_converts_unsigned_iq_to_backend_wav(monkeypatch, tmp_path):
    import wave
    from ops_agent import tetra
    capture = tmp_path / "raw.cu8"
    capture.write_bytes(bytes([0, 128, 255, 64]))
    monkeypatch.setattr(tetra, "have_decoder", lambda: True)
    monkeypatch.setattr(cd, "_rtl_sdr_record", lambda *a, **kw: (str(capture), capture.unlink))
    def decode(path, **kwargs):
        with wave.open(path, "rb") as stream:
            assert stream.getnchannels() == 2
            assert stream.getsampwidth() == 2
            assert stream.getframerate() == 240000
            assert stream.readframes(2) == b"\x00\x80\x00\x00\x00\x7f\x00\xc0"
        return {"decoder": {"synced": True}, "rows": [{"channel": "SCH"}]}
    monkeypatch.setattr(tetra, "read_recording", decode)
    assert cd.drive_tetra(1, True) == [{"channel": "SCH"}]
    assert not capture.exists()


def test_fox_hunt_uses_signal_meter_backend(monkeypatch, tmp_path):
    from ops_agent import sdr
    capture = tmp_path / "raw.cu8"
    capture.write_bytes(bytes([127, 140]) * 100)
    monkeypatch.setattr(cd, "_rtl_sdr_record", lambda *a, **kw: (str(capture), capture.unlink))
    monkeypatch.setattr(sdr, "channel_snr_db", lambda *a: 12.0)
    result = cd.drive_fox_hunt(1, True)
    assert result[0]["peak_db"] == 12.0
    assert not capture.exists()


def test_frequency_passed_to_tunable_driver(monkeypatch, capsys):
    def driver(seconds, as_json, mhz):
        assert seconds == 3 and mhz == 99.5
        return [{"mhz": mhz}]
    monkeypatch.setitem(cd.KINDS, "rds", cd.Kind("test", driver))
    assert cd.main(["rds", "--mhz", "99.5", "--seconds", "3", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [{"mhz": 99.5}]
    assert cd.main(["ais", "--mhz", "99.5"]) == cd.EXIT_USAGE


def test_epirb_uses_beacon_list_from_real_backend_shape(monkeypatch, tmp_path):
    from ops_agent import epirb
    capture = tmp_path / "raw.cu8"
    capture.touch()
    monkeypatch.setattr(cd, "_rtl_sdr_record", lambda *a, **kw: (str(capture), capture.unlink))
    monkeypatch.setattr(epirb, "beacons_in", lambda *a, **kw: {
        "file": {}, "beacons": [{"hex": "123"}], "skipped": [], "summary": "one beacon"})
    assert cd.drive_epirb(1, True) == [{"hex": "123"}]
    assert not capture.exists()


def test_dmr_detects_split_sync_and_reports_no_payload(monkeypatch):
    import numpy as np

    def capture(seconds, mode, frequency, rate, feed):
        assert (seconds, mode, frequency, rate) == (2, "fm", 433450000, 48000)
        bits = format(0x755FD7DF75F7, "048b")
        sync = np.repeat([1800 if bit == "0" else -1800 for bit in bits[::2]], 10)
        noise = np.random.default_rng(513).normal(0, 90, 500)
        samples = np.r_[noise, sync, noise, sync, noise].astype("<i2")
        for i in range(0, len(samples), 53):
            feed(samples[i:i + 53].tobytes())

    monkeypatch.setattr(cd, "_rtl_fm_capture", capture)
    assert cd.drive_dmr(2, True) == [{"source": "bs", "sync": "voice", "slot": None, "count": 2}]


def test_dmr_noise_and_silence_are_not_readings(monkeypatch):
    import numpy as np

    def capture(seconds, mode, frequency, rate, feed):
        feed(bytes(2000))
        feed(np.random.default_rng(1).normal(0, 900, 48000).astype("<i2").tobytes())

    monkeypatch.setattr(cd, "_rtl_fm_capture", capture)
    assert cd.drive_dmr(1, False) == []


def test_audio_receiver_never_opens_when_busy(monkeypatch):
    def busy(**kw):
        raise cd.DecodeError("Busy", cd.EXIT_BUSY)
    monkeypatch.setattr(cd, "_acquire_dongle", busy)
    monkeypatch.setattr(cd, "_require_tool", lambda *args: None)
    monkeypatch.setattr(cd.subprocess, "Popen", lambda *a, **kw: pytest.fail("used device"))
    assert cd.main(["dmr", "--seconds", "1"]) == cd.EXIT_BUSY


@pytest.mark.parametrize("kind", sorted(cd.KINDS))
def test_every_mode_reports_a_missing_receiver_without_starting_it(kind, monkeypatch, capsys):
    from ops_agent import tetra
    monkeypatch.setattr(cd.shutil, "which", lambda *args: None)
    if kind == "ais":
        monkeypatch.setattr("ops_agent.ais_setup.local_binary", lambda: None)
    if kind == "hfdl":
        monkeypatch.setattr("ops_agent.hfdl_setup.local_binary", lambda: None)
    monkeypatch.setattr(tetra, "have_decoder", lambda: False)
    monkeypatch.setattr(cd.subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected child"))
    assert cd.main([kind, "--seconds", "1", "--json"]) == cd.EXIT_MISSING_TOOL
    result = capsys.readouterr()
    assert result.err.strip() and "Traceback" not in result.err and not result.out


@pytest.mark.parametrize("kind", ["vor", "morse", "same"])
def test_real_audio_decoders_report_no_readings_for_silence(kind, monkeypatch, capsys):
    def silence(seconds, mode, frequency, rate, feed):
        feed(bytes(2 * rate))
    monkeypatch.setattr(cd, "_rtl_fm_capture", silence)
    assert cd.main([kind, "--seconds", "1", "--json"]) == cd.EXIT_OK
    assert json.loads(capsys.readouterr().out) == []


def test_iq_failure_releases_lock_and_removes_incomplete_capture(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from ops_agent import sdr
    released = []
    monkeypatch.setattr(cd.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(cd, "_require_tool", lambda *args: None)
    monkeypatch.setattr(cd, "_acquire_dongle", lambda: SimpleNamespace(_drop_lock=lambda: released.append(True)))
    monkeypatch.setattr(sdr, "load_upconverter_mhz", lambda: 0)
    monkeypatch.setattr(cd.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    with pytest.raises(cd.DecodeError, match="incomplete"):
        cd._rtl_sdr_record(1, 98000000, 240000)
    assert released == [True] and not list(tmp_path.iterdir())


def test_survey_keeps_classification_without_raw_frames(monkeypatch):
    from types import SimpleNamespace
    from ops_agent import subghz_survey
    monkeypatch.setattr(cd, "_require_tool", lambda *args: None)
    monkeypatch.setattr(cd, "_acquire_dongle", lambda: SimpleNamespace(_drop_lock=lambda: None))
    monkeypatch.setattr(subghz_survey, "run_analyzer", lambda **kw: [
        {"modulation": "OOK", "bits": 24, "decoded": {"serial": "private"}, "rows": ["raw"]}])
    assert cd.drive_subghz_survey(1, True) == [{"modulation": "OOK", "bits": 24}]


def test_check_tools_lists_all_without_starting_a_driver(monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("tool check attempted to use a receiver or run a command")

    for entry in cd.KINDS.values():
        monkeypatch.setattr(entry, "driver", forbidden)
    monkeypatch.setattr(cd, "_acquire_dongle", forbidden)
    monkeypatch.setattr(cd.subprocess, "Popen", forbidden)
    monkeypatch.setattr("ops_agent.hfdl_setup.local_binary", lambda: None)
    monkeypatch.setattr("ops_agent.ais_setup.local_binary", lambda: None)
    absent = {"AIS-catcher", "direwolf", "dumphfdl", "tetra-decoder"}
    monkeypatch.setattr(cd.shutil, "which", lambda name: None if name in absent else "/private/" + name)
    assert cd.main(["--json", "--check-tools"]) == cd.EXIT_MISSING_TOOL
    result = capsys.readouterr()
    assert "/private" not in result.out and not result.err
    rows = json.loads(result.out)
    assert [row["kind"] for row in rows] == sorted(cd.KINDS)
    assert len(rows) == 17 and all(row["tools"] for row in rows)
    assert {row["kind"]: row["missing"] for row in rows if row["missing"]} == {
        "ais": ["AIS-catcher"], "aprs": ["direwolf"], "hfdl": ["dumphfdl"]}
    assert cd.main(["--check-tools", "tetra"]) == 0
    assert "found: rtl_sdr, tetra-decoder or tetra-rx" in capsys.readouterr().out
    absent.add("tetra-rx")
    assert cd.main(["tetra", "--check-tools"]) == 3
    assert "missing: tetra-decoder or tetra-rx" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["unknown"], ["ais", "aprs"], ["--seconds", "1"], ["--mhz=100"],
                                   ["--json", "--json"], ["--check-tools"]])
def test_check_tools_rejects_mixed_or_invalid_arguments(monkeypatch, capsys, args):
    monkeypatch.setattr(cd.shutil, "which", lambda name: pytest.fail("unexpected tool check"))
    assert cd.main(["--check-tools", *args]) == 2
    assert "Error:" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["numpy", "scipy.signal", "ops_agent.navtex"])
def test_missing_library_error_distinguishes_internal_failures(monkeypatch, capsys, name):
    def fail(*args):
        raise ModuleNotFoundError("missing", name=name)

    monkeypatch.setattr(cd.KINDS["navtex"], "driver", fail)
    external = name != "ops_agent.navtex"
    expected = cd.EXIT_MISSING_TOOL if external else cd.EXIT_ERROR
    assert cd.main(["navtex", "--json"]) == expected
    result = capsys.readouterr()
    assert not result.out
    assert ("aiov2_ctl --features preview add wxalerts" in result.err) == external


def test_dab_setup_hint_is_read_only_and_keeps_json_schema(monkeypatch, capsys):
    monkeypatch.setattr(cd.shutil, "which", lambda name: None)
    assert cd.main(["--check-tools", "dab"]) == cd.EXIT_MISSING_TOOL
    assert "aiov2_ctl --features preview add dab" in capsys.readouterr().out
    assert cd.main(["--check-tools", "dab", "--json"]) == cd.EXIT_MISSING_TOOL
    assert json.loads(capsys.readouterr().out) == [
        {"kind": "dab", "tools": ["welle-cli"], "missing": ["welle-cli"]}]


def test_local_hfdl_check_and_missing_setup_hint(monkeypatch, capsys):
    monkeypatch.setattr(cd.shutil, "which", lambda name: None)
    monkeypatch.setattr("ops_agent.hfdl_setup.local_binary", lambda: "/private/dumphfdl")
    assert cd.main(["hfdl", "--check-tools", "--json"]) == cd.EXIT_OK
    assert json.loads(capsys.readouterr().out) == [{"kind": "hfdl", "tools": ["dumphfdl"], "missing": []}]
    monkeypatch.setattr("ops_agent.hfdl_setup.local_binary", lambda: None)
    for args in (["hfdl", "--check-tools"], ["hfdl", "--json"]):
        assert cd.main(args) == cd.EXIT_MISSING_TOOL
        result = capsys.readouterr()
        message = result.out if "--check-tools" in args else result.err
        assert "python3 -m ops_agent.hfdl_setup" in message and "Decoders > HFDL > Set up" in message


def test_ais_local_binary_preflight_and_setup(monkeypatch, capsys):
    monkeypatch.setattr(cd.shutil, "which", lambda name: None)
    monkeypatch.setattr("ops_agent.ais_setup.local_binary", lambda: "/private/AIS-catcher")
    assert cd.main(["ais", "--check-tools", "--json"]) == cd.EXIT_OK
    assert json.loads(capsys.readouterr().out) == [{"kind": "ais", "tools": ["AIS-catcher"], "missing": []}]
    monkeypatch.setattr("ops_agent.ais_setup.local_binary", lambda: None)
    for args in (["ais", "--check-tools"], ["ais", "--json"]):
        assert cd.main(args) == cd.EXIT_MISSING_TOOL
        result = capsys.readouterr()
        message = result.out if "--check-tools" in args else result.err
        assert "python3 -m ops_agent.ais_setup" in message and "Decoders > AIS > Set up" in message


def _survey(monkeypatch, windows):
    from types import SimpleNamespace
    from ops_agent import subghz_survey as sg
    dropped, tuned = [], []
    monkeypatch.setattr(cd, "_require_tool", lambda *args: None)
    monkeypatch.setattr(cd, "_acquire_dongle", lambda: SimpleNamespace(_drop_lock=lambda: dropped.append(True)))
    left = iter(windows)

    def analyse(mhz, secs, runner):
        tuned.append(mhz)
        return [sg.assess({"bits": 24, "rows": [{"bits": 24, "hex": code, "binary": sg.hex_to_bits(code, 24)}],
                           "flex": {"m": "OOK_PWM", "s": 320, "l": 960}}) for code in next(left)]

    monkeypatch.setattr(sg, "run_analyzer", analyse)
    return dropped, tuned


def test_survey_judges_presses_and_writes_a_clean_report(tmp_path, monkeypatch, capsys):
    dropped, tuned = _survey(monkeypatch, [["8e1cb4"], [], ["8e1cb4"]])
    path = tmp_path / "walk.csv"
    assert cd.main(["subghz-survey", "--presses", "3", "--mhz", "315", "--report", str(path), "--json"]) == 0
    out, err = capsys.readouterr()
    row, = json.loads(out)
    assert row["repeats"] == "fixed" and row["presses"] == 2 and row["replayable"] is True
    assert "Press 3 of 3" in err and "No remote read" in err
    assert dropped == [True] and tuned == [315.0] * 3
    assert "FIXED" in path.read_text() and "8e1cb4" not in (out + err + path.read_text()).lower()


def test_survey_without_a_reading_writes_no_report(tmp_path, monkeypatch, capsys):
    dropped, _ = _survey(monkeypatch, [[], []])
    path = tmp_path / "walk.csv"
    assert cd.main(["subghz-survey", "--presses=2", "--report=%s" % path]) == cd.EXIT_ERROR
    assert dropped == [True] and not path.exists()


@pytest.mark.parametrize("args", [["ais", "--presses", "2"], ["subghz-survey", "--presses", "1"],
                                  ["subghz-survey", "--presses"], ["subghz-survey", "--report", "x.csv"],
                                  ["subghz-survey", "--presses", "2", "--report", "x.txt"]])
def test_survey_options_are_checked(args, capsys):
    assert cd.main(args) == cd.EXIT_USAGE
