"""Test the clock source independently of the machine's PPS hardware."""
import os
from types import SimpleNamespace

import pytest

from ops_agent import cli_geo, gpstime


@pytest.mark.parametrize("name", ["ptp1", "ptp0", "ptp12", "ktimer"])
def test_other_clock_is_not_a_direct_gps_input(tmp_path, monkeypatch, name):
    source = tmp_path / "name"
    source.write_text(name + "\n")
    monkeypatch.setattr(gpstime, "PPS_NAME", str(source), raising=False)
    assert gpstime.detect_pps(os.devnull) is None


def test_explicit_gpio_and_missing_metadata(tmp_path, monkeypatch):
    source = tmp_path / "name"
    monkeypatch.setattr(gpstime, "PPS_NAME", str(source), raising=False)
    assert gpstime.detect_pps(os.devnull) == os.devnull
    source.write_text("pps-gpio.0\n")
    assert gpstime.detect_pps(os.devnull) == os.devnull


def test_recheck_before_applying_cli_rules(monkeypatch):
    responses = iter([gpstime.PPS_DEVICE, None])
    monkeypatch.setattr(gpstime, "detect_pps", lambda: next(responses))
    monkeypatch.setattr(gpstime, "read_status", lambda: ({"stratum": 2}, []))
    monkeypatch.setattr(gpstime, "read_fragment", lambda: None)
    monkeypatch.setattr(gpstime, "apply_fragment", lambda _: pytest.fail("clock settings changed"))
    with pytest.raises(cli_geo.CliError, match="PPS input changed"):
        cli_geo._do_gpstime({"apply": True, "pps": True}, SimpleNamespace(gpstime=gpstime))
