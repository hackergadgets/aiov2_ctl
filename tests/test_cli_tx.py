"""Tests for the headless transmit CLI (cli_tx): argument parsing, the dry-run-by-default safety
rule, output formatting and the main dispatch, all with the transmit backends faked, so no radio,
no numpy modulation and no Qt are needed."""
import json

import pytest

from ops_agent import cli_tx
from ops_agent.cli_tx import CliError


# ---- argument parsing ----------------------------------------------------------------------------

def test_parse_fm_defaults_and_dry_run_default():
    opts = cli_tx.parse_fm(["--mhz", "145.5", "--target", "G0ABC"])
    assert opts["mhz"] == 145.5 and opts["target"] == "G0ABC"
    assert opts["tone"] == cli_tx.FM_TONE_DEFAULT_HZ
    assert opts["dry_run"] is True and opts["yes"] is False     # dry run is the default


def test_parse_fm_yes_turns_off_dry_run():
    opts = cli_tx.parse_fm(["--mhz", "145.5", "--target", "G0ABC", "--yes"])
    assert opts["dry_run"] is False and opts["yes"] is True


def test_parse_fm_dry_run_wins_over_yes():
    opts = cli_tx.parse_fm(["--mhz", "145.5", "--target", "X", "--yes", "--dry-run"])
    assert opts["dry_run"] is True


def test_parse_fm_needs_mhz():
    with pytest.raises(CliError):
        cli_tx.parse_fm(["--target", "X"])


def test_parse_fm_needs_target():
    with pytest.raises(CliError):
        cli_tx.parse_fm(["--mhz", "145.5"])


def test_parse_fm_rejects_junk():
    with pytest.raises(CliError):
        cli_tx.parse_fm(["--mhz", "145.5", "--target", "X", "--wat"])


def test_parse_fsk_bits_validated():
    opts = cli_tx.parse_fsk(["--mhz", "433.92", "--target", "dev", "--bits", "01010"])
    assert opts["bits"] == "01010" and opts["baud"] == cli_tx.FSK_BAUD_DEFAULT
    with pytest.raises(CliError):
        cli_tx.parse_fsk(["--mhz", "433.92", "--target", "dev", "--bits", "012"])


def test_parse_afsk_callsign_and_gain():
    opts = cli_tx.parse_afsk(["--mhz", "144.8", "--target", "APRS1", "--bits", "1100",
                              "--callsign", "M0ABC", "--gain", "5"])
    assert opts["callsign"] == "M0ABC" and opts["gain"] == "5"


def test_parse_rds_hex_pi():
    opts = cli_tx.parse_rds(["--mhz", "98.1", "--pi", "0x1234", "--ps", "ACE FM", "--rt", "hello"])
    assert opts["pi"] == 0x1234 and opts["ps"] == "ACE FM"


def test_parse_rds_needs_pi_and_ps():
    with pytest.raises(CliError):
        cli_tx.parse_rds(["--mhz", "98.1", "--ps", "ACE"])


def test_parse_signalling_exactly_one_protocol():
    with pytest.raises(CliError):
        cli_tx.parse_signalling(["--mhz", "433.92"])
    with pytest.raises(CliError):
        cli_tx.parse_signalling(["--mhz", "433.92", "--dtmf", "123", "--mdc", "4321"])


def test_parse_signalling_selcall_needs_digits():
    with pytest.raises(CliError):
        cli_tx.parse_signalling(["--mhz", "433.92", "--selcall", "CCIR"])
    opts = cli_tx.parse_signalling(["--mhz", "433.92", "--selcall", "CCIR", "--digits", "12345"])
    assert opts["protocol"] == "selcall" and opts["digits"] == "12345"


def test_parse_signalling_pocsag():
    opts = cli_tx.parse_signalling(["--mhz", "433.92", "--pocsag", "123456", "--text", "hi",
                                    "--baud", "1200"])
    assert opts["protocol"] == "pocsag" and opts["ric"] == 123456 and opts["text"] == "hi"


def test_parse_remote_exactly_one_kind():
    with pytest.raises(CliError):
        cli_tx.parse_remote([])
    with pytest.raises(CliError):
        cli_tx.parse_remote(["--secplus", "10", "--counter", "3", "--keeloq"])


def test_parse_remote_secplus_needs_counter():
    with pytest.raises(CliError):
        cli_tx.parse_remote(["--secplus", "100"])
    opts = cli_tx.parse_remote(["--secplus", "100", "--counter", "6"])
    assert opts["kind"] == "secplus" and opts["counter"] == 6


def test_parse_remote_keeloq_fields():
    opts = cli_tx.parse_remote(["--keeloq", "--serial", "0x12345", "--button", "1", "--hop", "0x9"])
    assert opts["kind"] == "keeloq" and opts["serial"] == 0x12345 and opts["hop"] == 0x9


# ---- output formatting ---------------------------------------------------------------------------

def test_format_result_dry_run_mentions_preview():
    text = cli_tx.format_result({"mode": "fm"},
                                {"dry_run": True, "mhz": 145.5, "target": "X", "secs": 2.0})
    assert "145.5000 MHz" in text and "dry run" in text and "--yes" in text
    assert "Audit: fm" in text


def test_format_result_sent():
    text = cli_tx.format_result({"mode": "rds"},
                                {"sent": True, "dry_run": False, "mhz": 98.1,
                                 "target": "RDS1234", "secs": 6.0, "gain": 0})
    assert "sent" in text and "RDS1234" in text


def test_no_em_or_en_dashes_in_output():
    samples = [
        cli_tx.format_result({"mode": "fm"}, {"dry_run": True, "mhz": 145.5, "target": "X",
                                              "secs": 2.0, "callsign": "M0ABC"}),
        cli_tx.format_result({"mode": "signalling"}, {"sent": True, "dry_run": False, "mhz": 433.92,
                                                      "target": "12345", "secs": 1.0}),
    ]
    for text in samples:
        assert chr(0x2014) not in text and chr(0x2013) not in text


# ---- a fake backend and the main dispatch --------------------------------------------------------

class _FakeRefused(Exception):
    pass


class _FakeUnknown(Exception):
    pass


class _FakeNp:
    """Only what _tone_audio touches; it never runs because fm's run uses the real txguard path
    only through the fake below."""


class FakeTxguard:
    Refused = _FakeRefused

    def __init__(self, refuse=None):
        self._refuse = refuse
        self.sent = []

    def _np(self):
        import numpy as np
        return np

    def fm_iq(self, audio, audio_rate, dev_hz=5000.0):
        return ("fm_iq", len(audio))

    def fsk_iq(self, bits, baud, dev):
        return ("fsk_iq", bits)

    def afsk_audio(self, bits, baud=1200.0, rate=48000):
        return ("afsk_audio", bits)

    def send(self, samples, mhz, **kw):
        if self._refuse:
            raise _FakeRefused(self._refuse)
        rec = {"samples": samples, "mhz": mhz, **kw}
        self.sent.append(rec)
        return {"sent": not kw.get("dry_run"), "dry_run": bool(kw.get("dry_run")),
                "mhz": mhz, "secs": 1.0, "target": kw.get("target"),
                "callsign": kw.get("callsign"), "gain": kw.get("gain")}


def _backends(txg=None, refuse=None):
    txg = txg or FakeTxguard(refuse=refuse)
    return lambda: {"txguard": txg, "txmodes": None, "rdstx": None, "remotes_tx": None,
                    "signalling": None, "errors": (_FakeRefused, _FakeUnknown)}


def test_main_unknown_mode():
    errs = []
    assert cli_tx.main(["nope"], load_backends=_backends(), err=errs.append) == 2
    assert errs and "usage" in errs[0]


def test_main_fm_dry_run_default_does_not_set_sent():
    out = []
    code = cli_tx.main(["fm", "--mhz", "145.5", "--target", "G0ABC"],
                       load_backends=_backends(), out=out.append)
    assert code == 0
    assert "dry run" in out[0]


def test_main_fm_yes_sends_through_txguard():
    txg = FakeTxguard()
    out = []
    code = cli_tx.main(["fm", "--mhz", "145.5", "--target", "G0ABC", "--yes"],
                       load_backends=_backends(txg=txg), out=out.append)
    assert code == 0 and len(txg.sent) == 1
    assert txg.sent[0]["dry_run"] is False and txg.sent[0]["target"] == "G0ABC"


def test_main_refusal_is_plain_one_line():
    errs = []
    code = cli_tx.main(["fm", "--mhz", "145.5", "--target", "X", "--yes"],
                       load_backends=_backends(refuse="no radio with a transmit channel is on this kit"),
                       err=errs.append)
    assert code == 1 and errs == ["no radio with a transmit channel is on this kit"]


def test_main_bad_args_exit_two():
    errs = []
    code = cli_tx.main(["fm", "--mhz", "145.5"], load_backends=_backends(), err=errs.append)
    assert code == 2 and errs


def test_main_fm_json_output():
    out = []
    code = cli_tx.main(["fm", "--mhz", "145.5", "--target", "G0ABC", "--json"],
                       load_backends=_backends(), out=out.append)
    assert code == 0
    data = json.loads(out[0])
    assert data["mode"] == "fm" and data["dry_run"] is True
